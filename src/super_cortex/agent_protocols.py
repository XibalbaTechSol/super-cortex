"""Hosted agent protocols: Streamable HTTP MCP + A2A for Super-Cortex.

The local stdio MCP server (``server.py``, 44 tools) is a single-operator
surface bound to a process subject. This module is the *hosted* counterpart:
a deliberately small, tenant-scoped tool subset exposed over HTTPS behind the
hosted default-deny auth middleware (tenant API key / managed session /
Auth0 / Supabase JWT), plus a minimal A2A (Agent2Agent) JSON-RPC surface.

Integrity Protocol consumption:
- Callers may present a ``did:integrity:`` agent identity; it is recorded in
  memory metadata and as the actor on the hash-chained provenance event.
- A2A senders may attach a signed envelope
  (``params.metadata.integrity = {did, public_key_multibase, signature_hex,
  timestamp}``); when present it is verified (multibase Ed25519-family
  signature over canonical JSON of the message, DID fingerprint must match
  the key, timestamp freshness +/-300s) and an invalid envelope is rejected.
- Every write (remember / thought / OTel ingest) returns a receipt that is
  hash-chained into the provenance event ledger and Ed25519-signed by the
  server receipt key, so the caller can verify it offline against the
  public key published in the agent card.

Receipt signing key resolution (first match wins):
1. ``SUPER_CORTEX_RECEIPT_SIGNING_KEY`` — 32-byte seed, hex or base64.
2. Derived from ``SUPER_CORTEX_SECRET_KEY`` (domain-separated HMAC).
3. Local mode only: derived from the local secret-key file.
4. Hosted with no key material: ephemeral per-process key, flagged
   ``ephemeral: true`` in the agent card (receipts verify only until
   restart — set one of the env keys for durable receipts).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .crypto_agility import (
    compute_did_fingerprint,
    decode_multibase_pubkey,
    encode_multibase_pubkey,
    verify_multibase_signature,
)
from .models import utc_now_iso
from .redaction_and_otlp import ingest_otlp_traces, redact_secrets
from .secrets_at_rest import SECRET_KEY_ENV, SecretKeyMissing, parse_key_material, resolve_key
from .store import canonical_json, sha256_hex

MCP_PROTOCOL_VERSIONS = ("2025-03-26", "2025-06-18", "2025-11-25")
RECEIPT_DOMAIN = b"super-cortex.receipt.v1\x00"
ENVELOPE_DOMAIN = b"super-cortex.a2a.envelope.v1\x00"
_MAX_BODY_BYTES = 1_048_576
_MAX_TASKS = 512
_READ_SCOPES = {"memory:read", "read:memory", "read:graph", "read:*", "*"}
_WRITE_SCOPES = {"memory:write", "write:memory", "write:*", "*"}


class ToolError(Exception):
    def __init__(self, message: str, code: int = -32602) -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Receipt signing
# ---------------------------------------------------------------------------

class ReceiptSigner:
    """Ed25519 receipt signer; see module docstring for key resolution."""

    def __init__(self, *, hosted: bool, local_key_path: Any = None) -> None:
        from cryptography.hazmat.primitives.asymmetric import ed25519
        from cryptography.hazmat.primitives import serialization

        seed: bytes | None = None
        self.ephemeral = False
        raw = os.getenv("SUPER_CORTEX_RECEIPT_SIGNING_KEY", "").strip()
        if raw:
            seed = parse_key_material(raw, "SUPER_CORTEX_RECEIPT_SIGNING_KEY")
        else:
            try:
                master = resolve_key(SECRET_KEY_ENV, hosted=hosted, local_key_path=local_key_path)
                seed = hmac.new(master, b"super-cortex receipt signing v1", hashlib.sha256).digest()
            except SecretKeyMissing:
                seed = secrets.token_bytes(32)
                self.ephemeral = True
        self._sk = ed25519.Ed25519PrivateKey.from_private_bytes(seed)
        pk = self._sk.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.public_key_multibase = encode_multibase_pubkey(pk, "ed25519")
        self.did = "did:integrity:" + compute_did_fingerprint(pk, "ed25519")

    def sign_receipt(self, receipt: dict[str, Any]) -> dict[str, Any]:
        body = {k: v for k, v in receipt.items() if k != "signature"}
        sig = self._sk.sign(RECEIPT_DOMAIN + canonical_json(body).encode("utf-8"))
        return {
            **body,
            "signature": {
                "alg": "ed25519",
                "signer_did": self.did,
                "public_key_multibase": self.public_key_multibase,
                "signature_hex": sig.hex(),
            },
        }


def verify_receipt(receipt: dict[str, Any]) -> bool:
    """Offline receipt verification against the embedded signer key."""
    if not isinstance(receipt, dict):
        return False
    sig_block = receipt.get("signature")
    if not isinstance(sig_block, dict):
        return False
    body = {k: v for k, v in receipt.items() if k != "signature"}
    return verify_multibase_signature(
        str(sig_block.get("public_key_multibase") or ""),
        RECEIPT_DOMAIN + canonical_json(body).encode("utf-8"),
        str(sig_block.get("signature_hex") or ""),
    )


def verify_envelope(params: dict[str, Any]) -> dict[str, Any] | None:
    """Verify an optional signed A2A envelope; None when unsigned.

    Raises ToolError when an envelope is present but invalid — a sender who
    claims a DID must prove it.
    """
    metadata = params.get("metadata") if isinstance(params.get("metadata"), dict) else {}
    env = metadata.get("integrity") if isinstance(metadata, dict) else None
    if env is None:
        return None
    if not isinstance(env, dict):
        raise ToolError("metadata.integrity must be an object", -32602)
    did = str(env.get("did") or "")
    pubkey = str(env.get("public_key_multibase") or "")
    signature = str(env.get("signature_hex") or "")
    timestamp = env.get("timestamp")
    if not did.startswith("did:integrity:") or not pubkey or not signature:
        raise ToolError("integrity envelope requires did, public_key_multibase, signature_hex", -32602)
    try:
        ts = float(timestamp)
    except (TypeError, ValueError):
        raise ToolError("integrity envelope timestamp must be unix seconds", -32602)
    if abs(time.time() - ts) > 300:
        raise ToolError("integrity envelope timestamp outside +/-300s freshness window", -32602)
    try:
        suite, pk = decode_multibase_pubkey(pubkey)
    except ValueError as exc:
        raise ToolError(f"invalid envelope public key: {exc}", -32602)
    if did != "did:integrity:" + compute_did_fingerprint(pk, suite.suite_id):
        raise ToolError("envelope DID does not match public key fingerprint", -32602)
    signed_params = json.loads(json.dumps(params))
    signed_params.get("metadata", {}).pop("integrity", None)
    message = ENVELOPE_DOMAIN + canonical_json(
        {"params": signed_params, "did": did, "timestamp": timestamp}).encode("utf-8")
    if not verify_multibase_signature(pubkey, message, signature):
        raise ToolError("integrity envelope signature verification failed", -32602)
    return {"did": did, "verified": True, "suite": suite.suite_id}


# ---------------------------------------------------------------------------
# Tool definitions (hosted subset)
# ---------------------------------------------------------------------------

_AGENT_DID = {"type": "string", "description": "Caller did:integrity: identity, recorded on the memory/event."}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "memory_remember",
        "description": "Store a memory in the caller's tenant scope; returns a signed, hash-chained receipt.",
        "inputSchema": {"type": "object", "required": ["text"], "properties": {
            "text": {"type": "string"},
            "epistemic_class": {"type": "string"},
            "namespace": {"type": "string"},
            "scope": {"type": "string"},
            "agent_id": {"type": "string"},
            "agent_did": _AGENT_DID,
            "session_id": {"type": "string"},
            "metadata": {"type": "object"},
        }},
        "annotations": {"readOnlyHint": False},
        "_access": "write",
    },
    {
        "name": "memory_recall",
        "description": "Recall one memory by ID (tenant-checked) or search by query.",
        "inputSchema": {"type": "object", "properties": {
            "memory_id": {"type": "string"},
            "query": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        }},
        "annotations": {"readOnlyHint": True},
        "_access": "read",
    },
    {
        "name": "memory_search",
        "description": "Search the caller's tenant memories by substring query.",
        "inputSchema": {"type": "object", "required": ["query"], "properties": {
            "query": {"type": "string"},
            "scope": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
        }},
        "annotations": {"readOnlyHint": True},
        "_access": "read",
    },
    {
        "name": "thought_record",
        "description": "Record an agent thought/exchange anchored to the provenance ledger; returns a signed receipt.",
        "inputSchema": {"type": "object", "required": ["thought_text"], "properties": {
            "thought_text": {"type": "string"},
            "session_id": {"type": "string"},
            "agent_id": {"type": "string"},
            "agent_did": _AGENT_DID,
            "scope": {"type": "string"},
            "step_phase": {"type": "string"},
        }},
        "annotations": {"readOnlyHint": False},
        "_access": "write",
    },
    {
        "name": "otel_ingest_traces",
        "description": "Ingest an OTLP/JSON traces payload (resourceSpans) as typed memories/spans; returns a signed receipt.",
        "inputSchema": {"type": "object", "required": ["payload"], "properties": {
            "payload": {"type": "object", "description": "OTLP traces JSON with resourceSpans."},
            "agent_did": _AGENT_DID,
        }},
        "annotations": {"readOnlyHint": False},
        "_access": "write",
    },
    {
        "name": "cortex_status",
        "description": "Tenant-scoped status: memory count, chain validity, head hash, receipt signer DID.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
        "_access": "read",
    },
    {
        "name": "receipt_verify",
        "description": "Verify a Super-Cortex signed receipt offline-style against its embedded signer key.",
        "inputSchema": {"type": "object", "required": ["receipt"], "properties": {
            "receipt": {"type": "object"},
        }},
        "annotations": {"readOnlyHint": True},
        "_access": "read",
    },
]
_TOOL_BY_NAME = {t["name"]: t for t in TOOLS}

SKILLS = [
    {"id": "memory", "name": "Tenant memory", "description": "Remember, recall and search tenant-scoped memories with signed receipts.",
     "tags": ["memory", "integrity"], "examples": ["Remember this decision", "Recall memories about Auth0"]},
    {"id": "thought", "name": "Thought recording", "description": "Record agent thoughts/exchanges anchored to the provenance ledger.",
     "tags": ["thought", "provenance"], "examples": ["Record this reasoning trace"]},
    {"id": "otel", "name": "OTel ingest", "description": "Ingest OTLP traces/tool-call spans as typed memories with signed receipts.",
     "tags": ["otel", "traces", "tool-calls"], "examples": ["Ingest this session trace"]},
]


def _public_tool(tool: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in tool.items() if not k.startswith("_")}


def _redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_obj(v) for v in value]
    return value


class AgentProtocolHandlers:
    """MCP + A2A handlers bound to one app's cortex/identity helpers."""

    def __init__(
        self,
        *,
        cortex: Any,
        cfg: Any,
        public_url: str,
        require_auth: bool,
        identity_of: Callable[[Request], dict[str, Any] | None],
        tenant_scope: Callable[[dict[str, Any] | None, str | None], str],
        stamp_tenant: Callable[[dict[str, Any] | None, Any], dict[str, Any]],
        legacy_visible: Callable[[dict[str, Any] | None], bool],
        broadcast: Callable[..., Awaitable[None]],
    ) -> None:
        self.cortex = cortex
        self.cfg = cfg
        self.public_url = (public_url or "").rstrip("/")
        self.require_auth = require_auth
        self.identity_of = identity_of
        self.tenant_scope = tenant_scope
        self.stamp_tenant = stamp_tenant
        self.legacy_visible = legacy_visible
        self.broadcast = broadcast
        self.signer = ReceiptSigner(
            hosted=require_auth,
            local_key_path=cfg.db_path.parent / ".local-secret-key",
        )
        self._tasks: OrderedDict[str, dict[str, Any]] = OrderedDict()

    # -- identity / scope ---------------------------------------------------

    def _check_access(self, identity: dict[str, Any] | None, access: str) -> None:
        if identity and identity.get("auth_type") == "api_key":
            scopes = set(identity.get("scopes") or [])
            allowed = _READ_SCOPES if access == "read" else _WRITE_SCOPES
            if not (scopes & allowed):
                raise ToolError(f"API key scope does not permit {access} operations", -32001)

    @staticmethod
    def _agent_did(args: dict[str, Any]) -> str | None:
        did = args.get("agent_did")
        if did is None:
            return None
        did = str(did).strip()
        if not did.startswith("did:integrity:") or len(did) > 256:
            raise ToolError("agent_did must be a did:integrity: identifier")
        return did

    def _receipt(self, *, kind: str, identity: dict[str, Any] | None,
                 agent_did: str | None, event: Any, result_ref: dict[str, Any]) -> dict[str, Any]:
        receipt = {
            "receipt_id": f"rcpt_{uuid.uuid4().hex[:24]}",
            "kind": kind,
            "tenant_id": (identity or {}).get("tenant_id"),
            "agent_did": agent_did,
            "actor_did": getattr(event, "actor", None),
            "event_id": getattr(event, "event_id", None),
            "event_hash": getattr(event, "event_hash", None),
            "prior_hash": getattr(event, "prior_hash", None),
            "result": result_ref,
            "issued_at": utc_now_iso(),
        }
        return self.signer.sign_receipt(receipt)

    # -- tool implementations -------------------------------------------------

    async def call_tool(self, identity: dict[str, Any] | None, name: str,
                        args: dict[str, Any]) -> dict[str, Any]:
        tool = _TOOL_BY_NAME.get(name)
        if tool is None:
            raise ToolError(f"unknown tool {name!r}", -32602)
        if not isinstance(args, dict):
            raise ToolError("arguments must be an object")
        self._check_access(identity, tool["_access"])
        handler = getattr(self, f"_tool_{name}")
        return await handler(identity, args)

    async def _tool_memory_remember(self, identity, args):
        text = str(args.get("text") or "").strip()
        if not text:
            raise ToolError("text is required")
        agent_did = self._agent_did(args)
        namespace = args.get("namespace")
        if identity and namespace and not str(namespace).startswith(f"tenant:{identity['tenant_id']}:"):
            namespace = f"tenant:{identity['tenant_id']}:{namespace}"
        metadata = self.stamp_tenant(identity, args.get("metadata"))
        if agent_did:
            metadata["agent_did"] = agent_did
        metadata["ingest_protocol"] = metadata.get("ingest_protocol") or "mcp/a2a"
        res = await self.cortex.remember(
            text=text,
            epistemic_class=args.get("epistemic_class"),
            namespace=namespace,
            scope=self.tenant_scope(identity, args.get("scope") or "shared"),
            agent_id=args.get("agent_id"),
            actor=agent_did or self.cfg.actor_did,
            metadata=metadata,
            session_id=args.get("session_id"),
            source_origin="agent-protocol",
        )
        event = self.cortex.store.append_event(
            actor=agent_did or self.cfg.actor_did,
            transition="agent_receipt",
            payload={"kind": "memory_remember", "memory_id": res.get("memory_id"),
                     "content_hash": res.get("content_hash"),
                     "tenant_id": (identity or {}).get("tenant_id"), "agent_did": agent_did},
        )
        receipt = self._receipt(kind="memory_remember", identity=identity, agent_did=agent_did,
                                event=event, result_ref={"memory_id": res.get("memory_id"),
                                                         "content_hash": res.get("content_hash"),
                                                         "event_hash": res.get("event_hash")})
        await self.broadcast("memory_created", res)
        return {**res, "receipt": receipt}

    def _tenant_visible(self, identity, rec: Any) -> bool:
        if not identity:
            return True
        owner = (getattr(rec, "metadata", None) or {}).get("tenant_id")
        return owner == identity["tenant_id"] or (owner is None and self.legacy_visible(identity))

    async def _tool_memory_recall(self, identity, args):
        memory_id = str(args.get("memory_id") or "").strip()
        if memory_id:
            rec = self.cortex.store.get_memory(memory_id)
            if rec is None or not self._tenant_visible(identity, rec):
                raise ToolError(f"Memory '{memory_id}' not found", -32002)
            res = await self.cortex.recall(memory_id)
            return _redact_obj(res or {})
        query = str(args.get("query") or "").strip()
        if not query:
            raise ToolError("memory_id or query is required")
        return await self._tool_memory_search(identity, {**args, "query": query})

    async def _tool_memory_search(self, identity, args):
        query = str(args.get("query") or "").strip()
        if not query:
            raise ToolError("query is required")
        limit = max(1, min(int(args.get("limit") or 10), 100))
        scope = args.get("scope")
        if identity and scope and scope != "all":
            scope = self.tenant_scope(identity, scope)
        mems = self.cortex.list_memories(
            scope=scope, search_query=query, limit=limit,
            tenant_id=identity["tenant_id"] if identity else None,
            include_legacy=self.legacy_visible(identity),
        )
        return {"memories": _redact_obj(mems), "count": len(mems)}

    async def _tool_thought_record(self, identity, args):
        thought = redact_secrets(str(args.get("thought_text") or "").strip())
        if not thought:
            raise ToolError("thought_text is required")
        agent_did = self._agent_did(args)
        agent_id = str(args.get("agent_id") or "agent")
        session_id = str(args.get("session_id") or "session_general")
        if identity and not session_id.startswith(f"tenant:{identity['tenant_id']}:"):
            session_id = f"tenant:{identity['tenant_id']}:{session_id}"
        res = self.cortex.record_exchange(
            session_id=session_id,
            prompt_text=redact_secrets(str(args.get("prompt_context") or "Agent thought")),
            response_text="Thought anchored to cognitive ledger.",
            thinking_text=thought,
            tool_calls=[],
            agent_id=agent_id,
            scope_id=self.tenant_scope(identity, args.get("scope") or f"agent:{agent_id}"),
        )
        event = self.cortex.store.append_event(
            actor=agent_did or self.cfg.actor_did,
            transition="agent_receipt",
            payload={"kind": "thought_record", "exchange_id": res.get("exchange_id"),
                     "turn_hash": res.get("turn_hash"),
                     "tenant_id": (identity or {}).get("tenant_id"), "agent_did": agent_did},
        )
        receipt = self._receipt(kind="thought_record", identity=identity, agent_did=agent_did,
                                event=event, result_ref={"exchange_id": res.get("exchange_id"),
                                                         "turn_hash": res.get("turn_hash"),
                                                         "session_merkle_root": res.get("session_merkle_root")})
        payload = {"status": "recorded", "session_id": session_id, "agent_id": agent_id,
                   "agent_did": agent_did, **{k: res.get(k) for k in
                   ("exchange_id", "turn_hash", "session_merkle_root", "created_at")},
                   "receipt": receipt}
        await self.broadcast("thought_recorded", payload)
        return payload

    async def _tool_otel_ingest_traces(self, identity, args):
        payload = args.get("payload")
        if not isinstance(payload, dict) or "resourceSpans" not in payload:
            raise ToolError("payload must be an OTLP traces object with resourceSpans")
        agent_did = self._agent_did(args)
        tenant_id = (identity or {}).get("tenant_id")
        res = await ingest_otlp_traces(self.cortex, payload, tenant_id=tenant_id)
        event = self.cortex.store.append_event(
            actor=agent_did or self.cfg.actor_did,
            transition="agent_receipt",
            payload={"kind": "otel_ingest_traces",
                     "ingested_spans": res.get("ingested_spans", 0),
                     "memory_ids": res.get("memory_ids") or [],
                     "tenant_id": tenant_id, "agent_did": agent_did},
        )
        receipt = self._receipt(kind="otel_ingest_traces", identity=identity, agent_did=agent_did,
                                event=event, result_ref={"ingested_spans": res.get("ingested_spans", 0),
                                                         "created_edges": res.get("created_edges", 0),
                                                         "memory_ids": res.get("memory_ids") or []})
        if res.get("ingested_spans", 0) > 0:
            await self.broadcast("otlp_telemetry",
                                 {"signal": "traces", "ingested_spans": res.get("ingested_spans", 0),
                                  "memory_ids": res.get("memory_ids") or []},
                                 tenant_id=tenant_id)
        return {**res, "receipt": receipt}

    async def _tool_cortex_status(self, identity, args):
        chain = self.cortex.verify_chain()
        tenant_id = (identity or {}).get("tenant_id")
        with self.cortex.store._get_conn() as conn:
            if identity:
                legacy = " OR json_extract(metadata_json, '$.tenant_id') IS NULL" \
                    if self.legacy_visible(identity) else ""
                count = conn.execute(
                    "SELECT COUNT(*) FROM memories WHERE lifecycle_status = 'active' "
                    f"AND (json_extract(metadata_json, '$.tenant_id') = ?{legacy})",
                    (tenant_id,)).fetchone()[0]
            else:
                count = conn.execute(
                    "SELECT COUNT(*) FROM memories WHERE lifecycle_status = 'active'").fetchone()[0]
        return {"status": "online", "tenant_id": tenant_id, "memories": int(count),
                "chain_valid": chain.get("valid", False), "event_count": chain.get("event_count", 0),
                "head_hash": chain.get("head_hash"), "actor_did": self.cfg.actor_did,
                "receipt_signer_did": self.signer.did}

    async def _tool_receipt_verify(self, identity, args):
        receipt = args.get("receipt")
        if not isinstance(receipt, dict):
            raise ToolError("receipt object is required")
        return {"valid": verify_receipt(receipt),
                "signer_did": (receipt.get("signature") or {}).get("signer_did")}

    # -- MCP (Streamable HTTP, stateless) --------------------------------------

    async def _read_json(self, request: Request) -> Any:
        body = await request.body()
        if len(body) > _MAX_BODY_BYTES:
            raise ToolError("request body too large", -32600)
        try:
            return json.loads(body or b"null")
        except (ValueError, UnicodeDecodeError):
            raise ToolError("parse error: body is not valid JSON", -32700)

    @staticmethod
    def _rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    async def handle_mcp(self, request: Request) -> Response:
        if request.method != "POST":
            return JSONResponse(
                {"jsonrpc": "2.0", "id": None,
                 "error": {"code": -32000, "message": "Method not allowed: stateless server, POST only"}},
                status_code=405, headers={"Allow": "POST"})
        identity = self.identity_of(request)
        try:
            payload = await self._read_json(request)
        except ToolError as exc:
            return JSONResponse(self._rpc_error(None, exc.code, str(exc)), status_code=400)
        messages = payload if isinstance(payload, list) else [payload]
        responses: list[dict[str, Any]] = []
        session_id: str | None = None
        for msg in messages:
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
                responses.append(self._rpc_error(
                    msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request"))
                continue
            method, req_id = str(msg["method"]), msg.get("id")
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if req_id is None:  # notification
                continue
            try:
                if method == "initialize":
                    requested = str(params.get("protocolVersion") or "")
                    version = requested if requested in MCP_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSIONS[-1]
                    session_id = uuid.uuid4().hex
                    result = {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "super-cortex", "version": "1.0.0"},
                        "instructions": "Tenant-scoped memory/thought/OTel tools. "
                                        "Writes return Ed25519-signed, hash-chained receipts.",
                    }
                elif method == "ping":
                    result = {}
                elif method == "tools/list":
                    result = {"tools": [_public_tool(t) for t in TOOLS]}
                elif method == "tools/call":
                    name = str(params.get("name") or "")
                    arguments = params.get("arguments") or {}
                    try:
                        out = await self.call_tool(identity, name, arguments)
                        result = {"content": [{"type": "text", "text": json.dumps(out, default=str)}],
                                  "structuredContent": out, "isError": False}
                    except ToolError as exc:
                        result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
                else:
                    responses.append(self._rpc_error(req_id, -32601, f"method not found: {method}"))
                    continue
                responses.append(self._rpc_result(req_id, result))
            except ToolError as exc:
                responses.append(self._rpc_error(req_id, exc.code, str(exc)))
            except Exception as exc:  # never leak internals
                responses.append(self._rpc_error(req_id, -32603, f"internal error: {type(exc).__name__}"))
        if not responses:
            return Response(status_code=202)
        headers = {"Mcp-Session-Id": session_id} if session_id else {}
        body: Any = responses if isinstance(payload, list) else responses[0]
        return JSONResponse(body, headers=headers)

    # -- A2A --------------------------------------------------------------------

    def agent_card(self) -> dict[str, Any]:
        base = self.public_url
        return {
            "protocolVersion": "0.3.0",
            "name": "Super-Cortex",
            "description": "Provenance-aware tenant memory for agents: remember/recall/search, "
                           "thought recording, and OTel ingest with signed hash-chained receipts.",
            "url": f"{base}/a2a" if base else "/a2a",
            "preferredTransport": "JSONRPC",
            "additionalInterfaces": [
                {"url": f"{base}/mcp" if base else "/mcp", "transport": "MCP"},
            ],
            "provider": {"organization": "Xibalba Solutions LLC",
                         "url": "https://xibalbasolutions.com"},
            "version": "1.0.0",
            "capabilities": {"streaming": False, "pushNotifications": False,
                             "stateTransitionHistory": False},
            "defaultInputModes": ["application/json", "text/plain"],
            "defaultOutputModes": ["application/json"],
            "skills": SKILLS,
            "securitySchemes": {
                "tenantApiKey": {"type": "http", "scheme": "bearer",
                                 "description": "Tenant API key (sc_live_...) as Bearer token."},
                "session": {"type": "http", "scheme": "bearer",
                            "description": "Managed session, Auth0, or Supabase JWT as Bearer token."},
            },
            "security": [{"tenantApiKey": []}, {"session": []}],
            "supportsAuthenticatedExtendedCard": False,
            "integrity": {
                "did": self.signer.did,
                "receipt_signer_public_key_multibase": self.signer.public_key_multibase,
                "receipt_signer_ephemeral": self.signer.ephemeral,
                "signed_envelope": "params.metadata.integrity {did, public_key_multibase, "
                                   "signature_hex, timestamp}; verified when present.",
            },
        }

    async def handle_agent_card(self, request: Request) -> JSONResponse:
        return JSONResponse(self.agent_card())

    def _store_task(self, task: dict[str, Any], tenant_id: str | None) -> None:
        task["_tenant_id"] = tenant_id
        self._tasks[task["id"]] = task
        self._tasks.move_to_end(task["id"])
        while len(self._tasks) > _MAX_TASKS:
            self._tasks.popitem(last=False)

    @staticmethod
    def _public_task(task: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in task.items() if not k.startswith("_")}

    async def handle_a2a(self, request: Request) -> Response:
        if request.method != "POST":
            return JSONResponse(self._rpc_error(None, -32000, "Method not allowed: POST only"),
                                status_code=405, headers={"Allow": "POST"})
        identity = self.identity_of(request)
        try:
            payload = await self._read_json(request)
        except ToolError as exc:
            return JSONResponse(self._rpc_error(None, exc.code, str(exc)), status_code=400)
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return JSONResponse(self._rpc_error(None, -32600, "invalid request"), status_code=400)
        req_id, method = payload.get("id"), str(payload.get("method") or "")
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        try:
            if method == "message/send":
                result = await self._a2a_message_send(identity, params)
            elif method == "tasks/get":
                result = self._a2a_tasks_get(identity, params)
            elif method == "tasks/cancel":
                result = self._a2a_tasks_cancel(identity, params)
            else:
                return JSONResponse(self._rpc_error(req_id, -32601, f"method not found: {method}"))
        except ToolError as exc:
            return JSONResponse(self._rpc_error(req_id, exc.code, str(exc)))
        except Exception as exc:
            return JSONResponse(self._rpc_error(req_id, -32603, f"internal error: {type(exc).__name__}"))
        return JSONResponse(self._rpc_result(req_id, result))

    async def _a2a_message_send(self, identity, params: dict[str, Any]) -> dict[str, Any]:
        envelope = verify_envelope(params)
        message = params.get("message") if isinstance(params.get("message"), dict) else {}
        parts = message.get("parts") if isinstance(message.get("parts"), list) else []
        metadata = params.get("metadata") if isinstance(params.get("metadata"), dict) else {}
        skill = str(metadata.get("skill") or "")
        arguments: dict[str, Any] = {}
        text_parts: list[str] = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            kind = part.get("kind") or part.get("type")
            if kind == "data" and isinstance(part.get("data"), dict):
                data = part["data"]
                skill = skill or str(data.get("skill") or "")
                arguments = data.get("arguments") if isinstance(data.get("arguments"), dict) else data
            elif kind == "text":
                text_parts.append(str(part.get("text") or ""))
        tool_by_skill = {"memory": "memory_remember", "thought": "thought_record",
                         "otel": "otel_ingest_traces"}
        tool_name = tool_by_skill.get(skill, skill)  # skill may name a tool directly
        if tool_name not in _TOOL_BY_NAME:
            if text_parts and not skill:
                tool_name, arguments = "memory_remember", {"text": "\n".join(text_parts)}
            else:
                raise ToolError(f"unknown skill {skill!r}; use memory, thought, otel, or a tool name")
        if text_parts and tool_name == "memory_remember" and not arguments.get("text"):
            arguments = {**arguments, "text": "\n".join(text_parts)}
        if envelope and not arguments.get("agent_did"):
            arguments = {**arguments, "agent_did": envelope["did"]}
        if isinstance(metadata.get("agent_did"), str) and not arguments.get("agent_did"):
            arguments = {**arguments, "agent_did": metadata["agent_did"]}
        arguments = {k: v for k, v in arguments.items() if k != "skill"}

        context_id = str(message.get("contextId") or params.get("contextId") or uuid.uuid4().hex)
        task_id = str(params.get("taskId") or uuid.uuid4().hex)
        now = datetime.now(timezone.utc).isoformat()
        try:
            out = await self.call_tool(identity, tool_name, arguments)
            state, artifact_data = "completed", out
        except ToolError as exc:
            state, artifact_data = "failed", {"error": str(exc)}
        task = {
            "kind": "task",
            "id": task_id,
            "contextId": context_id,
            "status": {"state": state, "timestamp": now},
            "artifacts": [{"artifactId": uuid.uuid4().hex, "name": tool_name,
                           "parts": [{"kind": "data", "data": artifact_data}]}],
            "history": [message] if message else [],
            "metadata": {"skill": skill or tool_name, "tool": tool_name,
                         "envelope_verified": bool(envelope),
                         "agent_did": (envelope or {}).get("did") or arguments.get("agent_did")},
        }
        self._store_task(task, (identity or {}).get("tenant_id"))
        return self._public_task(task)

    def _a2a_tasks_get(self, identity, params: dict[str, Any]) -> dict[str, Any]:
        task = self._tasks.get(str(params.get("id") or ""))
        tenant_id = (identity or {}).get("tenant_id")
        if task is None or (identity and task.get("_tenant_id") != tenant_id):
            raise ToolError("task not found", -32001)
        return self._public_task(task)

    def _a2a_tasks_cancel(self, identity, params: dict[str, Any]) -> dict[str, Any]:
        task = self._tasks.get(str(params.get("id") or ""))
        tenant_id = (identity or {}).get("tenant_id")
        if task is None or (identity and task.get("_tenant_id") != tenant_id):
            raise ToolError("task not found", -32001)
        if task["status"]["state"] not in {"completed", "failed", "canceled"}:
            task["status"] = {"state": "canceled",
                              "timestamp": datetime.now(timezone.utc).isoformat()}
        return self._public_task(task)
