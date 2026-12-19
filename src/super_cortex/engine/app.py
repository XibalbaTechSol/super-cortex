"""HTTP API for the SuperCortex engine, shaped like Supermemory Local's.

Same paths and payloads as the subset super-cortex's `SupermemoryClient` uses, so pointing
SUPERMEMORY_URL at this server swaps engines with no client change, and the retrieval eval can
run identical requests against both.

Differences, all deliberate:
- `limit` is honoured up to 100 (the client never sent it to Supermemory, which capped at 10).
- `searchMode` also accepts `lexical` and `vector` (single-channel ablations for the eval).
- `searchMode: "memories"` searches learned memories; each hit lists the quotes behind it.
- `searchMode: "combined"` ranks memories and chunks together; each hit says which `kind` it is.
- Retention is a per-namespace policy (GET/PUT /ns/{ns}/policy; presets audit, standard,
  research; see policy.py). Kept versions are served at GET /ns/{ns}/document/{id}/versions.
- Learned memories are written by the dreaming worker, which is OFF unless SUPER_CORTEX_DREAMING=on,
  or by an agent session using its own model: POST /ns/{ns}/extraction/claim, then
  POST /extraction/claims/{id}/submit (or /release). See session_extraction.py.
- Authorization is a *principal*, not a shared key: each token in the principals file
  (see principals.py) carries a fixed namespace list, and the path namespace must be one
  of them. The path may say `self`, which the engine resolves from the principal's subject,
  so a caller cannot name a corpus it does not own. Every decision is appended to the
  access log. This runs in the daemon, which is stronger than the in-process `scope.py`
  checkpoint, but it is still not isolation: the daemon runs as the same user as the
  agents, so the boundary is described honestly in principals.py.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import time
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .principals import (
    NAMESPACE_RE,
    ROLE_OPERATOR,
    Principal,
    PrincipalError,
    PrincipalRegistry,
    describe as describe_principals,
)
from .profile import DYNAMIC_LIMIT, build_profile
from .search import combined_search, hybrid_search, memory_search
from .session_extraction import DEFAULT_LEASE_SECONDS, claim, release, submit
from .store import EngineStore

# The one namespace name a caller may invent: the engine resolves it from the principal.
SELF_NAMESPACE = "self"

ACCESS_LOG_ENV = "SUPER_CORTEX_ENGINE_ACCESS_LOG"

_log = logging.getLogger(__name__)


def create_app(
    store: EngineStore,
    api_key: str | None = None,
    allow_anonymous: bool = False,
    principals_path: str | None = None,
    allow_legacy_key: bool | None = None,
) -> Starlette:
    key = api_key if api_key is not None else os.getenv("SUPER_CORTEX_ENGINE_API_KEY", "")
    registry = PrincipalRegistry(principals_path)
    # The single-key path is a DOWNGRADE, not a compatibility nicety: it authenticates anyone
    # holding a secret every harness on the host can read, and grants every namespace. So it is
    # opt-in, never a fallback. Absent a principals file and this flag, the engine refuses to
    # start rather than quietly reopening every corpus.
    if allow_legacy_key is None:
        allow_legacy_key = os.getenv(ALLOW_LEGACY_ENV, "").strip().lower() in ("1", "true", "yes", "on")
    if not registry.configured() and not allow_anonymous and not allow_legacy_key:
        raise RuntimeError(
            f"no principals file at {registry.path}: the engine has no way to decide who may read "
            "which namespace. Write a principals file, or set "
            f"{ALLOW_LEGACY_ENV}=1 to accept the single shared key again (allow_anonymous=True is "
            "for local tests only)"
        )
    access_log = os.getenv(ACCESS_LOG_ENV, "") or str(registry.path.with_name("engine-access.log"))
    audit_mode = os.getenv(AUDIT_MODE_ENV, "strict").strip().lower()
    audit_limit = int(os.getenv(AUDIT_MAX_BYTES_ENV, str(32 * 1024 * 1024)))
    failures = {"audit": 0}
    # One-way latch: once this process has seen a principals file, its disappearance is a fault,
    # never a reason to fall back to the wildcard key.
    state = {"ever_configured": registry.configured()}

    def _write(record: dict[str, Any]) -> bool:
        line = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
        try:
            with audit_lock:
                _rotate(access_log, audit_limit)
                fd = os.open(access_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                try:
                    os.write(fd, line)
                finally:
                    os.close(fd)
            return True
        except OSError as exc:
            failures["audit"] += 1
            _log.warning("access log %s is unwritable (%s); the decision was not recorded", access_log, exc)
            return audit_mode != "strict"

    def _record(principal: Principal | None, request: Request, namespace: str | None,
                decision: str, reason: str, status: int) -> dict[str, Any]:
        return {
            "ts": round(time.time(), 3),
            "principal": principal.id if principal else None,
            "role": principal.role if principal else None,
            "subject": principal.subject if principal else None,
            "method": request.method,
            "path": request.url.path,
            "namespace": namespace,
            "decision": decision,
            "reason": reason,
            "status": status,
        }

    def audit(principal: Principal | None, request: Request, namespace: str | None,
              decision: str, reason: str, status: int) -> bool:
        """Record one decision. Returns False when a strict-mode record could not be written."""
        return _write(_record(principal, request, namespace, decision, reason, status))

    def authenticate(request: Request) -> Principal | JSONResponse:
        """A Principal, or the denial response to return (401/503)."""
        header = request.headers.get("authorization", "")
        configured = registry.configured()
        if configured:
            state["ever_configured"] = True
        elif state["ever_configured"]:
            # The file was here a moment ago. Do not downgrade; report the fault.
            audit(None, request, None, "deny", "principals_file_disappeared", 503)
            return JSONResponse(
                {"error": "the principals file disappeared while the engine was running; "
                          "refusing every request until it is restored"},
                status_code=503,
            )
        if configured:
            try:
                principal = registry.authenticate(header)
            except PrincipalError as exc:
                audit(None, request, None, "deny", f"principals_unusable: {exc}", 503)
                return JSONResponse(
                    {"error": "authorization configuration is unusable", "detail": str(exc)},
                    status_code=503,
                )
            if principal is None:
                audit(None, request, None, "deny", "unknown_token", 401)
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return principal
        # Opt-in legacy single-key mode (see the note at the top of create_app).
        if not key:
            return Principal(id="anonymous", role=ROLE_OPERATOR, subject=None, namespaces=("*",))
        if not (header.startswith("Bearer ") and hmac.compare_digest(header[7:].strip(), key)):
            audit(None, request, None, "deny", "bad_or_missing_bearer_key", 401)
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return Principal(id="engine-operator", role=ROLE_OPERATOR, subject=None, namespaces=("*",))

    def guard(handler, *, claim_scoped: bool = False):
        async def wrapped(request: Request) -> JSONResponse:
            outcome = authenticate(request)
            if isinstance(outcome, JSONResponse):
                return outcome
            principal = outcome
            request.state.principal = principal
            ns = request.path_params.get("ns")
            if claim_scoped:
                # No namespace in the path: the claim row names one, and that is what the
                # principal must be allowed to touch. Skipping this check would leave the
                # memory-writing route open to any principal that learned a claim id.
                found = store.get_claim(request.path_params["claim_id"])
                if found is None:
                    # Same class the handler itself returns for a lapsed or already-submitted
                    # claim: the identity of the claim is not live, and saying so leaks nothing.
                    audit(principal, request, None, "deny", "unknown_or_spent_claim", 409)
                    return JSONResponse(
                        {"error": "unknown, expired, or already submitted claim"}, status_code=409
                    )
                ns = found["namespace"]
                if (found.get("expires_at") or "") <= datetime.now(timezone.utc).isoformat():
                    audit(principal, request, ns, "deny", "claim_expired", 409)
                    return JSONResponse(
                        {"error": "claim expired; its documents are back in the queue"}, status_code=409
                    )
                if not principal.is_operator and found.get("claimed_by") != principal.id:
                    # A claim is a lease held by a principal, not a bearer capability. Without
                    # this, any co-member of a shared namespace could submit into -- or release
                    # -- another principal's claim. A claim with no recorded claimant (written
                    # before this check existed) cannot be attributed, so it is refused here
                    # rather than guessed.
                    audit(principal, request, ns, "deny", "claim_belongs_to_another_principal", 403)
                    return JSONResponse(
                        {"error": f"claim {request.path_params['claim_id']!r} is not held by this "
                                  "principal", "principal": principal.id, "namespace": ns},
                        status_code=403,
                    )
            if ns is not None:
                if not NAMESPACE_RE.fullmatch(ns):
                    audit(principal, request, ns, "deny", "invalid_namespace_syntax", 400)
                    return JSONResponse({"error": "invalid namespace"}, status_code=400)
                if ns == SELF_NAMESPACE:
                    own = registry.self_namespace(principal)
                    if own is None:
                        audit(principal, request, ns, "deny", "self_without_subject", 400)
                        return JSONResponse(
                            {"error": "namespace 'self' needs a principal bound to a subject"},
                            status_code=400,
                        )
                    ns = own
                    request.scope["path_params"]["ns"] = ns
                if not principal.allows(ns):
                    audit(principal, request, ns, "deny", "namespace_not_in_principal_scope", 403)
                    return JSONResponse(
                        {"error": f"namespace {ns!r} is not in this principal's scope",
                         "principal": principal.id, "namespace": ns},
                        status_code=403,
                    )
            # Durable-or-deny: the intent line is written BEFORE the handler touches the store, so
            # a memory mutation cannot happen unrecorded. In strict mode an unwritable log refuses
            # the request; best-effort mode counts the failure and proceeds, and /healthz shows it.
            if not audit(principal, request, ns, "allow", f"{handler.__name__}:intent", 0):
                return JSONResponse(
                    {"error": "the access log is unwritable, so this request was refused rather "
                              "than served unrecorded"},
                    status_code=503,
                )
            try:
                response = await handler(request)
            except PermissionError as exc:
                audit(principal, request, ns, "deny", f"permission_error: {exc}", 409)
                return JSONResponse({"error": str(exc)}, status_code=409)
            except ValueError as exc:
                audit(principal, request, ns, "deny", f"bad_request: {exc}", 400)
                return JSONResponse({"error": str(exc)}, status_code=400)
            # Outcome line: the mutation already happened, so a failure here cannot be undone by
            # refusing. It is counted and published, and a missing outcome next to a matching
            # intent line is the visible signature.
            audit(principal, request, ns, "allow", f"{handler.__name__}:outcome", response.status_code)
            return response

        return wrapped


    async def body(request: Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception as exc:
            raise ValueError("request body must be JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("request body must be a JSON object")
        return data

    async def healthz(request: Request) -> JSONResponse:
        # Liveness only: no principal ids, no digests, no tokens. A caller without a token
        # must still be able to tell whether the process is up.
        auth = (
            describe_principals(registry)
            if registry.configured()
            else {"mode": "legacy-single-key", "ok": True}
        )
        return JSONResponse({"ok": True, "engine": "supercortex", "embedding_model": store.embedder.model_key,
                             "vector_backend": store.vector_backend, "dreaming": dreaming_state,
                             "auth": {**auth, "audit_failures": failures["audit"]}})

    async def namespaces(request: Request) -> JSONResponse:
        # Filtered: an unfiltered list is a census of every corpus on the host.
        principal = getattr(request.state, "principal", None)
        listed = [n for n in store.list_namespaces() if principal is None or principal.allows(n)]
        return JSONResponse({"namespaces": [{"namespace": n} for n in listed]})

    async def add_document(request: Request) -> JSONResponse:
        data = await body(request)
        content = data.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content is required")
        result = store.upsert_document(request.path_params["ns"], content, data.get("id"), data.get("metadata"),
                                       **_task_options(data))
        # Echo the namespace the daemon actually resolved, so a caller using `self` learns
        # which corpus it wrote to instead of guessing.
        result = {**result, "namespace": request.path_params["ns"]}
        return JSONResponse(result, status_code=201 if result["status"] == "created" else 200)

    async def add_batch(request: Request) -> JSONResponse:
        data = await body(request)
        docs = data.get("documents")
        if not isinstance(docs, list) or not docs:
            raise ValueError("documents must be a non-empty list")
        if len(docs) > 100:
            raise ValueError("at most 100 documents per batch")
        ns = request.path_params["ns"]
        options = _task_options(data)
        results = []
        for d in docs:
            if not isinstance(d, dict) or not isinstance(d.get("content"), str):
                raise ValueError("each document needs string content")
            results.append(store.upsert_document(ns, d["content"], d.get("id"), d.get("metadata"),
                                                 **{**options, **_task_options(d)}))
        return JSONResponse({"results": results})

    async def get_document(request: Request) -> JSONResponse:
        doc = store.get_document(request.path_params["ns"], request.path_params["doc_id"])
        if doc is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse(doc)

    async def delete_documents(request: Request) -> JSONResponse:
        data = await body(request)
        ids = data.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError("ids must be a list of strings")
        return JSONResponse({"deleted": store.delete_documents(request.path_params["ns"], ids)})

    async def search(request: Request) -> JSONResponse:
        data = await body(request)
        query = data.get("query")
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query is required")
        ns = request.path_params["ns"]
        mode = str(data.get("searchMode") or "")
        if not mode:
            mode = "memories" if store.get_policy(ns).default_search == "memories" else "hybrid"
        include = data.get("include") or {}
        if mode == "memories":
            found = memory_search(
                store, ns, query,
                limit=int(data.get("limit", 10)), threshold=float(data.get("threshold", 0.3)),
                include_documents=bool(include.get("documents")) if isinstance(include, dict) else False,
                include_candidates=bool(data.get("includeCandidates")),
            )
            return JSONResponse({**found, "namespace": ns})
        if mode == "combined":
            found = combined_search(
                store, ns, query,
                limit=int(data.get("limit", 10)), threshold=float(data.get("threshold", 0.3)),
                include_documents=bool(include.get("documents")) if isinstance(include, dict) else False,
            )
            return JSONResponse({**found, "namespace": ns})
        if mode == "chunks":
            mode = "hybrid"
        result = hybrid_search(
            store,
            ns,
            query,
            limit=int(data.get("limit", 10)),
            threshold=float(data.get("threshold", 0.3)),
            mode=mode,
            metadata_filter=data.get("filter") if isinstance(data.get("filter"), dict) else None,
            include_documents=bool(include.get("documents")) if isinstance(include, dict) else False,
        )
        return JSONResponse({**result, "namespace": ns})

    async def list_documents(request: Request) -> JSONResponse:
        data = await body(request)
        return JSONResponse(store.list_documents(request.path_params["ns"], int(data.get("page", 1)),
                                                 int(data.get("limit", 10))))

    async def list_memories(request: Request) -> JSONResponse:
        # Supermemory pages list endpoints through the query string; accept both for convenience.
        data = await body(request) if await request.body() else {}
        page = int(request.query_params.get("page", data.get("page", 1)))
        limit = int(request.query_params.get("limit", data.get("limit", 10)))
        status = data.get("status", "latest")
        if status not in (None, "latest", "superseded", "candidate", "forgotten"):
            raise ValueError("status must be latest, superseded, candidate, forgotten or null")
        return JSONResponse(store.list_memories(request.path_params["ns"], status, page, limit))

    async def profile(request: Request) -> JSONResponse:
        data = await body(request) if await request.body() else {}
        buckets = data.get("buckets")
        if buckets is not None and (not isinstance(buckets, list) or not all(isinstance(b, str) for b in buckets)):
            raise ValueError("buckets must be a list of strings")
        result = build_profile(store, request.path_params["ns"], buckets,
                               int(data.get("limit", DYNAMIC_LIMIT)))
        ignored = sorted(k for k in data if k not in {"buckets", "limit"})
        if ignored:
            result["ignored"] = ignored  # e.g. Supermemory's `filter`: accepted, not applied
        return JSONResponse(result)

    async def get_memory(request: Request) -> JSONResponse:
        found = store.get_memories([request.path_params["memory_id"]]).get(request.path_params["memory_id"])
        if found is None or found["namespace"] != request.path_params["ns"]:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse(found)

    async def get_policy(request: Request) -> JSONResponse:
        return JSONResponse(store.get_policy(request.path_params["ns"]).as_dict())

    async def put_policy(request: Request) -> JSONResponse:
        data = await body(request)
        overrides = data.get("settings") or {}
        if not isinstance(overrides, dict):
            raise ValueError("settings must be an object")
        return JSONResponse(store.set_policy(request.path_params["ns"], str(data.get("preset", "")), overrides).as_dict())

    async def document_versions(request: Request) -> JSONResponse:
        versions = store.document_versions(request.path_params["ns"], request.path_params["doc_id"])
        if not versions:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse({"documentId": request.path_params["doc_id"], "versions": versions})

    async def extraction_claim(request: Request) -> JSONResponse:
        data = await body(request) if await request.body() else {}
        lease = max(60.0, min(float(data.get("leaseSeconds", DEFAULT_LEASE_SECONDS)), 3600.0))
        return JSONResponse(claim(store, request.path_params["ns"], int(data.get("limit", 5)), lease))

    async def extraction_submit(request: Request) -> JSONResponse:
        data = await body(request)
        return JSONResponse(submit(store, request.path_params["claim_id"], str(data.get("model") or ""),
                                   documents=data.get("documents"), proposals=data.get("proposals")))

    async def extraction_release(request: Request) -> JSONResponse:
        return JSONResponse(release(store, request.path_params["claim_id"]))

    dreaming_state: dict[str, Any] = {"enabled": False}
    if os.getenv("SUPER_CORTEX_DREAMING", "off").lower() == "on":
        dreaming_state.update(_start_dreaming(store))

    return Starlette(routes=[
        Route("/healthz", healthz, methods=["GET"]),
        Route("/namespaces", guard(namespaces), methods=["GET"]),
        Route("/ns/{ns}/document", guard(add_document), methods=["POST"]),
        Route("/ns/{ns}/document", guard(delete_documents), methods=["DELETE"]),
        Route("/ns/{ns}/document/batch", guard(add_batch), methods=["POST"]),
        Route("/ns/{ns}/document/{doc_id}/versions", guard(document_versions), methods=["GET"]),
        Route("/ns/{ns}/policy", guard(get_policy), methods=["GET"]),
        Route("/ns/{ns}/policy", guard(put_policy), methods=["PUT"]),
        Route("/ns/{ns}/document/{doc_id}", guard(get_document), methods=["GET"]),
        Route("/ns/{ns}/search", guard(search), methods=["POST"]),
        Route("/ns/{ns}/list/documents", guard(list_documents), methods=["POST"]),
        Route("/ns/{ns}/list/memories", guard(list_memories), methods=["POST"]),
        Route("/ns/{ns}/memory/{memory_id}", guard(get_memory), methods=["GET"]),
        Route("/ns/{ns}/profile", guard(profile), methods=["POST"]),
        Route("/ns/{ns}/extraction/claim", guard(extraction_claim), methods=["POST"]),
        Route("/extraction/claims/{claim_id}/submit", guard(extraction_submit, claim_scoped=True), methods=["POST"]),
        Route("/extraction/claims/{claim_id}/release", guard(extraction_release, claim_scoped=True), methods=["POST"]),
    ])


def _task_options(data: dict[str, Any]) -> dict[str, str]:
    options: dict[str, str] = {}
    if "taskType" in data:
        options["task_type"] = str(data["taskType"])
    if "dreaming" in data:
        options["dreaming"] = str(data["dreaming"])
    return options


def _start_dreaming(store: EngineStore) -> dict[str, Any]:
    """Background worker: poll the queue every SUPER_CORTEX_DREAM_INTERVAL seconds (default 300)."""
    import threading

    from .dreaming import GeminiExtractor, run_dreaming

    extractor = GeminiExtractor()
    interval = float(os.getenv("SUPER_CORTEX_DREAM_INTERVAL", "300"))
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                run_dreaming(store, extractor, max_requests=int(os.getenv("SUPER_CORTEX_DREAM_MAX_REQUESTS_PER_PASS", "30")),
                             stop=stop)
            except Exception:  # noqa: BLE001 - the worker must not take the API down
                import logging

                logging.getLogger(__name__).exception("dreaming pass failed")
            stop.wait(interval)

    threading.Thread(target=loop, name="supercortex-dreaming", daemon=True).start()
    return {"enabled": True, "model": extractor.model, "interval_s": interval}


def main() -> None:
    import uvicorn

    from .embedder import default_embedder

    path = os.getenv("SUPER_CORTEX_ENGINE_DB", os.path.expanduser("~/.super-cortex/engine.db"))
    store = EngineStore(path, default_embedder())
    host = os.getenv("SUPER_CORTEX_ENGINE_HOST", "127.0.0.1")
    port = int(os.getenv("SUPER_CORTEX_ENGINE_PORT", "6768"))
    uvicorn.run(create_app(store), host=host, port=port)
