"""LLM egress hardening: tenant-scoped, redacted, minimized graph context;
Gemini key in header (never URL); generic/scrubbed provider errors.

Audit: secure-super-cortex.md findings 1 (P0) and 4 (P1).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

import super_cortex.api as api_module
import super_cortex.inference as inference
from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.inference import (
    assemble_full_graph_context,
    call_llm,
    run_graph_rag_query,
    scrub_error_text,
    test_provider_connection as provider_connection_check,
)
from super_cortex.managed import ManagedConfig
from super_cortex.models import ProviderRecord, ProviderType
from xibalba_auth0 import Auth0Verifier
from super_cortex.mongo.store import MongoStore
from support_mongo import make_store

GEMINI_KEY = "gemini-test-key-0123456789abcdef"
FAKE_SECRETS = [
    "sk-" + "A" * 24,
    "AIza" + "B" * 35,
    "sc_live_" + "C" * 20,
    "alice@example.com",
    "555-123-4567",
    "123-45-6789",
    "ABC12345",  # MRN value
]


def _insert_memory(store, mem_id, text, *, tenant=None, scope="shared",
                   epistemic="fact", created="2026-01-01T00:00:00+00:00"):
    meta = {"scope": scope}
    if tenant:
        meta["tenant_id"] = tenant
    store._db["memories"].insert_one({
        "memory_id": mem_id, "tenant_id": "default", "namespace_id": "ns",
        "source_id": None, "text": text, "epistemic_class": epistemic,
        "memory_type": "semantic", "lifecycle_status": "active",
        "content_hash": f"hash-{mem_id}", "metadata": meta,
        "visibility": "private", "schema_version": 1,
        "created_at": created, "updated_at": created,
    })


def _insert_exchange(store, exchange_id, session_id, scope_id, thinking):
    store._db["exchanges"].insert_one({
        "exchange_id": exchange_id, "session_id": session_id, "seq": 1,
        "prompt_text": "p", "prompt_hash": "h", "response_text": "r", "response_hash": "h",
        "thinking_text": thinking, "tool_calls": [], "context_hashes": [],
        "turn_hash": "t", "parent_hash": "p",
        "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
        "scope_id": scope_id, "agent_id": "agent-a",
        "tenant_id": "default", "namespace_id": "shared", "schema_version": 1,
    })


@pytest.fixture()
def seeded_store(tmp_path: Path) -> MongoStore:
    store = make_store()
    # MRN value only appears labeled (redactor keys off the label).
    secret_text = " ".join(FAKE_SECRETS[:-1])
    _insert_memory(
        store, "mem_aaaaaaaaaaaa",
        f"AlphaWidgets roadmap. Contact {secret_text} MRN: ABC12345",
        tenant="tenant-a", scope="tenant:tenant-a:shared", epistemic="rule",
    )
    _insert_memory(
        store, "mem_aaaaaaaaaaab", "AlphaWidgets private agent note",
        tenant="tenant-a", scope="tenant:tenant-a:agent:x",
        created="2026-01-02T00:00:00+00:00",
    )
    _insert_memory(
        store, "mem_bbbbbbbbbbbb", "BetaSecretThing acquisition plan",
        tenant="tenant-b", scope="tenant:tenant-b:shared",
    )
    _insert_memory(store, "mem_cccccccccccc", "LegacyThing pre-auth note", scope="shared")
    for rel_id, sub, obj, evidence in [
        ("rel_a", "AlphaWidgets", "Alice Liddell", ["mem_aaaaaaaaaaaa"]),
        ("rel_b", "BetaSecretThing", "Bob Builder", ["mem_bbbbbbbbbbbb"]),
        ("rel_x", "UnattributedThing", "MysteryEntity", ["ai_discovery"]),
    ]:
        store._db["relations"].insert_one({
            "relation_id": rel_id, "subject": sub, "predicate": "uses", "object": obj,
            "confidence": 0.9, "evidence_links": evidence,
            "tenant_id": "default", "namespace_id": "shared", "schema_version": 1,
            "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
        })
    for ent_id, label, evidence in [
        ("ent_a", "AlphaWidgets", ["mem_aaaaaaaaaaaa"]),
        ("ent_b", "BetaSecretThing", ["mem_bbbbbbbbbbbb"]),
        ("ent_x", "OrphanEntity", []),
    ]:
        store._db["entities"].insert_one({
            "entity_id": ent_id, "label": label, "aliases": [], "evidence_links": evidence,
            "tenant_id": "default", "namespace_id": "shared", "schema_version": 1,
            "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
        })
    _insert_exchange(store, "ex_a", "tenant:tenant-a:s1", "tenant:tenant-a:shared",
                     "alpha thought alice@example.com")
    _insert_exchange(store, "ex_b", "tenant:tenant-b:s1", "tenant:tenant-b:shared",
                     "beta thought secret")
    _insert_exchange(store, "ex_local", "local-session", "shared", "local thought")
    return store


def _gemini_provider() -> ProviderRecord:
    return ProviderRecord(
        id="gemini", name="Gemini", provider_type=ProviderType.GEMINI.value,
        api_key=GEMINI_KEY,
        base_url="https://generativelanguage.googleapis.com/v1beta",
        default_model="gemini-2.5-flash", is_active=True,
    )


def _mock_transport(monkeypatch, handler):
    # SSRF guard (concurrent work) DNS-validates provider base_url; the
    # sandbox resolver returns non-public answers, so stub that check —
    # these tests assert egress content/headers, not SSRF policy.
    if hasattr(inference, "validate_url"):
        async def _ok(url, **kwargs):
            return None
        monkeypatch.setattr(inference, "validate_url", _ok)
    real = httpx.AsyncClient
    monkeypatch.setattr(
        inference.httpx, "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )


# --- Finding 1: tenant-scoped context ---------------------------------------

def test_cross_tenant_context_exclusion(seeded_store):
    ctx = assemble_full_graph_context(seeded_store, scope="all", tenant_id="tenant-a")
    blob = json.dumps(ctx)
    assert "AlphaWidgets" in blob
    for leaked in ("BetaSecretThing", "Bob Builder", "LegacyThing",
                   "UnattributedThing", "MysteryEntity", "OrphanEntity",
                   "beta thought", "local thought"):
        assert leaked not in blob, leaked
    assert {m["id"] for m in ctx["memories"]} == {"mem_aaaaaaaaaaaa", "mem_aaaaaaaaaaab"}
    assert [r["relation_id"] for r in ctx["relations"]] == ["rel_a"]
    assert "AlphaWidgets" in ctx["entities"]
    assert len(ctx["thoughts"]) == 1


def test_legacy_rows_only_for_legacy_claim_tenant(seeded_store):
    ctx = assemble_full_graph_context(
        seeded_store, scope="all", tenant_id="tenant-a", include_legacy=True)
    assert "LegacyThing" in ctx["formatted_topology"]
    assert "BetaSecretThing" not in ctx["formatted_topology"]


def test_client_scope_only_narrows_within_tenant(seeded_store):
    # Plain scope matches its tenant-prefixed stored form.
    ctx = assemble_full_graph_context(seeded_store, scope="shared", tenant_id="tenant-a")
    assert {m["id"] for m in ctx["memories"]} == {"mem_aaaaaaaaaaaa"}
    # Own prefixed scope narrows to that enclave.
    ctx = assemble_full_graph_context(
        seeded_store, scope="tenant:tenant-a:agent:x", tenant_id="tenant-a")
    assert {m["id"] for m in ctx["memories"]} == {"mem_aaaaaaaaaaab"}
    # Another tenant's scope matches nothing, even though rows exist.
    ctx = assemble_full_graph_context(
        seeded_store, scope="tenant:tenant-b:shared", tenant_id="tenant-a")
    assert ctx["memories"] == [] and ctx["relations"] == [] and ctx["entities"] == []


def test_local_mode_unchanged_unfiltered(seeded_store):
    ctx = assemble_full_graph_context(seeded_store, scope="all")
    for present in ("AlphaWidgets", "BetaSecretThing", "LegacyThing"):
        assert present in ctx["formatted_topology"]
    ctx = assemble_full_graph_context(seeded_store, scope="shared")
    assert {m["id"] for m in ctx["memories"]} == {"mem_cccccccccccc"}


def test_context_minimized_retrieval_relevant_first(seeded_store):
    for i in range(120):
        _insert_memory(
            seeded_store, f"mem_filler{i:06d}", f"filler note {i}",
            tenant="tenant-a", scope="tenant:tenant-a:shared",
            created=f"2026-02-{(i % 28) + 1:02d}T00:00:00+00:00",
        )
    ctx = assemble_full_graph_context(
        seeded_store, scope="all", tenant_id="tenant-a", query="AlphaWidgets roadmap")
    assert len(ctx["memories"]) == inference.MAX_CONTEXT_MEMORIES
    assert ctx["stats"]["truncated"] is True
    assert ctx["stats"]["memories_available"] == 122
    # The (oldest) relevant rule ranks first despite 120 newer fillers.
    assert ctx["memories"][0]["id"] == "mem_aaaaaaaaaaaa"
    assert len(ctx["formatted_topology"]) <= inference.MAX_CONTEXT_TOPOLOGY_CHARS + 64


# --- Finding 1: redaction before egress --------------------------------------

async def test_redaction_in_prompt_and_header_auth(seeded_store, monkeypatch):
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = request.headers
        captured["body"] = request.content.decode()
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "grounded answer"}]}}],
            "usageMetadata": {"totalTokenCount": 7},
        })

    _mock_transport(monkeypatch, handler)
    res = await run_graph_rag_query(
        seeded_store, query="AlphaWidgets contact alice@example.com?",
        scope="all", provider=_gemini_provider(), tenant_id="tenant-a",
    )
    assert res["answer"] == "grounded answer"
    body = captured["body"]
    for secret in FAKE_SECRETS:
        assert secret not in body, secret
    assert "BetaSecretThing" not in body
    assert "[PHI:EMAIL:" in body and "[REDACTED:" in body
    # Finding 4: key in header, never in URL.
    assert captured["headers"]["x-goog-api-key"] == GEMINI_KEY
    assert GEMINI_KEY not in captured["url"] and "key=" not in captured["url"]


async def test_gemini_429_fallback_keeps_header_auth(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, json={"error": "quota"})
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": "ok"}]}}],
            "usageMetadata": {"totalTokenCount": 1},
        })

    _mock_transport(monkeypatch, handler)
    res = await call_llm(prompt="hello", provider=_gemini_provider())
    assert res["text"] == "ok" and res["model"] == "gemini-3.5-flash"
    assert len(calls) == 2
    for request in calls:
        assert request.headers["x-goog-api-key"] == GEMINI_KEY
        assert GEMINI_KEY not in str(request.url) and "key=" not in str(request.url)


# --- Finding 4: error scrubbing ----------------------------------------------

async def test_provider_error_body_never_echoed(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, text=f"bad request for key={GEMINI_KEY} alice@example.com")

    _mock_transport(monkeypatch, handler)
    with pytest.raises(RuntimeError) as excinfo:
        await call_llm(prompt="hello", provider=_gemini_provider())
    assert GEMINI_KEY not in str(excinfo.value)
    assert "alice@example.com" not in str(excinfo.value)
    assert "400" in str(excinfo.value)


async def test_transport_error_never_carries_key_url(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"failed https://generativelanguage.googleapis.com/v1beta/models/x:generateContent?key={GEMINI_KEY}",
            request=request,
        )

    _mock_transport(monkeypatch, handler)
    with pytest.raises(RuntimeError) as excinfo:
        await call_llm(prompt="hello", provider=_gemini_provider())
    assert GEMINI_KEY not in str(excinfo.value)
    assert "key=" not in str(excinfo.value)

    result = await provider_connection_check(_gemini_provider())
    assert result["success"] is False
    assert GEMINI_KEY not in result["error"] and "key=" not in result["error"]


def test_scrub_error_text():
    scrubbed = scrub_error_text(
        f"GET https://x.test/v1?key={GEMINI_KEY}&y=1 Authorization: Bearer "
        + "D" * 24 + " alice@example.com",
        secrets=(GEMINI_KEY,),
    )
    assert GEMINI_KEY not in scrubbed
    assert "alice@example.com" not in scrubbed
    assert "D" * 24 not in scrubbed


# --- API wiring: identity (not client scope) drives tenant -------------------

def _hosted_client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.delenv("RENDER", raising=False)
    # Hosted provider-key storage is fail-closed without the at-rest key.
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(
            home=tmp_path / "managed",
            public_url="https://cortex-managed-pilot.onrender.com",
        ),
    )
    return TestClient(app, raise_server_exceptions=False,
                      base_url="https://cortex-managed-pilot.onrender.com")


def _signin(client: TestClient, monkeypatch, email: str) -> str:
    claims = {"email": email, "sub": f"auth0|{email}", "name": email}
    monkeypatch.setattr(
        Auth0Verifier, "verify_token",
        lambda self, token, *, expected_nonce="": claims,
    )
    resp = client.post("/api/auth/auth0/session", json={"access_token": "header.payload.sig"})
    assert resp.status_code == 200, resp.text
    return client.get("/api/managed/me").json()["tenant_id"]


async def _fake_rag(store, query, scope, provider, **kwargs):
    _fake_rag.kwargs = kwargs
    return {"answer": "ok", "model": "m", "provider": "p"}


def test_api_chat_and_graph_ops_pass_authenticated_tenant(tmp_path, monkeypatch):
    client_a = _hosted_client(tmp_path, monkeypatch)
    tenant_a = _signin(client_a, monkeypatch, "a@example.com")
    client_b = TestClient(client_a.app, raise_server_exceptions=False,
                          base_url="https://cortex-managed-pilot.onrender.com")
    tenant_b = _signin(client_b, monkeypatch, "b@example.com")
    assert tenant_a != tenant_b

    seen = {}

    async def fake_synthesis(store, scope, focus, provider, **kwargs):
        seen["synthesis"] = kwargs
        return {"synthesis": "ok"}

    async def fake_discover(store, scope, provider, **kwargs):
        seen["discover"] = kwargs
        return {"discovered_links": [], "count": 0}

    monkeypatch.setattr(api_module, "run_graph_synthesis", fake_synthesis)
    monkeypatch.setattr(api_module, "run_link_discovery", fake_discover)
    monkeypatch.setattr(api_module, "run_graph_rag_query", _fake_rag)

    # Active provider so /api/chat takes the LLM path.
    resp = client_b.post("/api/providers", json={
        "id": "gemini", "name": "Gemini", "provider_type": "gemini",
        "api_key": GEMINI_KEY, "default_model": "gemini-2.5-flash", "is_active": True,
    })
    assert resp.status_code == 200, resp.text

    # Client tries to aim every surface at tenant A's scope.
    hostile_scope = f"tenant:{tenant_a}:shared"
    assert client_b.post("/api/graph/operations/synthesize",
                         json={"scope": hostile_scope}).status_code == 200
    assert client_b.post("/api/graph/operations/discover-links",
                         json={"scope": hostile_scope}).status_code == 200
    assert client_b.post("/api/graph/operations/query",
                         json={"query": "q", "scope": hostile_scope}).status_code == 200
    assert client_b.post("/api/chat",
                         json={"message": "q", "scope": hostile_scope}).status_code == 200

    for kwargs in (seen["synthesis"], seen["discover"], _fake_rag.kwargs):
        assert kwargs["tenant_id"] == tenant_b
        assert kwargs["include_legacy"] is False


def test_api_graph_error_is_generic_and_log_scrubbed(tmp_path, monkeypatch, caplog):
    client = _hosted_client(tmp_path, monkeypatch)
    _signin(client, monkeypatch, "err@example.com")

    async def boom(store, scope, focus, provider, **kwargs):
        raise RuntimeError(f"upstream https://x.test/?key={GEMINI_KEY} alice@example.com")

    monkeypatch.setattr(api_module, "run_graph_synthesis", boom)
    with caplog.at_level(logging.ERROR):
        resp = client.post("/api/graph/operations/synthesize", json={"scope": "all"})
    assert resp.status_code == 500
    assert resp.json() == {"error": "Graph synthesis failed."}
    assert GEMINI_KEY not in resp.text
    assert GEMINI_KEY not in caplog.text
    assert "alice@example.com" not in caplog.text
