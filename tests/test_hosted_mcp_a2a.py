"""Hosted MCP (Streamable HTTP) + A2A endpoints behind hosted auth."""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from super_cortex.agent_protocols import ENVELOPE_DOMAIN, verify_receipt
from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.crypto_agility import generate_test_keypair, sign_with_suite
from super_cortex.managed import ManagedConfig
from super_cortex.mongo.provenance import canonical_json
from xibalba_auth0 import Auth0Verifier

BASE = "https://cortex-managed-pilot.onrender.com"
AGENT_DID = "did:integrity:muse-jacob"
OTLP_TRACE = {
    "resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "muse"}}]},
        "scopeSpans": [{"spans": [{
            "traceId": "c" * 32, "spanId": "d" * 16, "name": "tool_call.github_push",
            "attributes": [{"key": "gen_ai.operation.name", "value": {"stringValue": "tool_call"}}],
        }]}],
    }]
}


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("RENDER", raising=False)
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(home=tmp_path / "managed", public_url=BASE),
    )
    return TestClient(app, raise_server_exceptions=False, base_url=BASE)


def _signin_and_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, email: str,
    scopes=("memory:read", "memory:write"),
) -> tuple[dict, dict]:
    claims = {"email": email, "sub": f"auth0|{email}", "name": email}
    monkeypatch.setattr(
        Auth0Verifier, "verify_token",
        lambda self, token, *, expected_nonce="": claims,
    )
    resp = client.post("/api/auth/auth0/session", json={"access_token": "header.payload.sig"})
    assert resp.status_code == 200, resp.text
    me = client.get("/api/managed/me").json()
    raw = client.post("/api/managed/keys", json={"label": "agent", "scopes": list(scopes)}).json()["raw_key"]
    return me, {"Authorization": f"Bearer {raw}"}


def _anon(client: TestClient) -> TestClient:
    return TestClient(client.app, raise_server_exceptions=False, base_url=BASE)


def _mcp(client: TestClient, headers: dict, method: str, params: dict | None = None, req_id=1):
    return client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})


def _call(client, headers, name, arguments):
    resp = _mcp(client, headers, "tools/call", {"name": name, "arguments": arguments})
    assert resp.status_code == 200, resp.text
    return resp.json()["result"]


def test_mcp_a2a_unauthenticated_401_and_card_public(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    assert _mcp(client, {}, "initialize", {"protocolVersion": "2025-06-18"}).status_code == 401
    assert client.post("/a2a", json={"jsonrpc": "2.0", "id": 1, "method": "message/send",
                                      "params": {}}).status_code == 401
    assert client.get("/mcp").status_code == 401
    card = client.get("/.well-known/agent-card.json")
    assert card.status_code == 200, card.text
    body = card.json()
    assert body["name"] == "Super-Cortex"
    assert body["url"].endswith("/a2a")
    assert {s["id"] for s in body["skills"]} == {"memory", "thought", "otel"}
    assert body["integrity"]["did"].startswith("did:integrity:")
    import re
    assert not re.search(r"sc_live_[A-Za-z0-9_-]{16,}", card.text)


def test_mcp_initialize_list_remember_recall_receipt(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    me, headers = _signin_and_key(client, monkeypatch, "mcp@example.com")
    anon = _anon(client)

    init = _mcp(anon, headers, "initialize", {"protocolVersion": "2025-06-18",
                                               "capabilities": {}, "clientInfo": {"name": "muse"}})
    assert init.status_code == 200, init.text
    assert init.json()["result"]["protocolVersion"] == "2025-06-18"
    assert init.headers.get("mcp-session-id")
    # Notification -> 202, no body.
    note = anon.post("/mcp", headers=headers,
                     json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert note.status_code == 202

    tools = _mcp(anon, headers, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"memory_remember", "memory_recall", "memory_search", "thought_record",
            "otel_ingest_traces", "cortex_status", "receipt_verify"} <= names
    assert all("_access" not in t for t in tools)

    out = _call(anon, headers, "memory_remember", {
        "text": "Muse decision epsilon via hosted MCP", "agent_id": "muse",
        "agent_did": AGENT_DID, "namespace": "muse", "scope": "shared"})
    assert out["isError"] is False
    data = out["structuredContent"]
    # Tenant prefix is metadata-scope isolation only; store namespace stays plain.
    assert data["namespace"] == "muse"
    receipt = data["receipt"]
    assert receipt["agent_did"] == AGENT_DID
    assert receipt["tenant_id"] == me["tenant_id"]
    assert receipt["event_hash"] and receipt["prior_hash"]
    assert verify_receipt(receipt) is True
    tampered = {**receipt, "tenant_id": "tenant_other"}
    assert verify_receipt(tampered) is False
    verified = _call(anon, headers, "receipt_verify", {"receipt": receipt})
    assert verified["structuredContent"]["valid"] is True

    recalled = _call(anon, headers, "memory_recall", {"memory_id": data["memory_id"]})
    assert "epsilon" in recalled["structuredContent"]["text"]
    assert recalled["structuredContent"]["metadata"]["agent_did"] == AGENT_DID
    searched = _call(anon, headers, "memory_search", {"query": "epsilon"})
    assert searched["structuredContent"]["count"] == 1

    thought = _call(anon, headers, "thought_record", {
        "thought_text": "reasoning about epsilon", "session_id": "muse-1",
        "agent_id": "muse", "agent_did": AGENT_DID})
    assert thought["structuredContent"]["receipt"]["kind"] == "thought_record"
    assert verify_receipt(thought["structuredContent"]["receipt"]) is True

    otel = _call(anon, headers, "otel_ingest_traces",
                 {"payload": OTLP_TRACE, "agent_did": AGENT_DID})
    assert otel["structuredContent"]["ingested_spans"] == 1
    assert verify_receipt(otel["structuredContent"]["receipt"]) is True

    status = _call(anon, headers, "cortex_status", {})
    assert status["structuredContent"]["chain_valid"] is True
    assert status["structuredContent"]["memories"] >= 2


def test_a2a_message_send_tasks_get_and_signed_envelope(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    me, headers = _signin_and_key(client, monkeypatch, "a2a@example.com")
    anon = _anon(client)

    sk, pubkey, did = generate_test_keypair("ed25519")
    params = {
        "message": {"role": "user", "messageId": "msg-1", "contextId": "ctx-1",
                    "parts": [{"kind": "data", "data": {
                        "skill": "memory",
                        "arguments": {"text": "A2A memory zeta", "agent_id": "muse"}}}]},
        "metadata": {"skill": "memory"},
    }
    ts = time.time()
    signed = ENVELOPE_DOMAIN + canonical_json(
        {"params": params, "did": did, "timestamp": ts}).encode()
    params["metadata"]["integrity"] = {
        "did": did, "public_key_multibase": pubkey,
        "signature_hex": sign_with_suite(sk, signed).hex(), "timestamp": ts}
    resp = anon.post("/a2a", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "message/send", "params": params})
    assert resp.status_code == 200, resp.text
    task = resp.json()["result"]
    assert task["status"]["state"] == "completed"
    assert task["metadata"]["envelope_verified"] is True
    assert task["metadata"]["agent_did"] == did
    artifact = task["artifacts"][0]["parts"][0]["data"]
    assert artifact["receipt"]["agent_did"] == did
    assert verify_receipt(artifact["receipt"]) is True

    got = anon.post("/a2a", headers=headers, json={
        "jsonrpc": "2.0", "id": 2, "method": "tasks/get", "params": {"id": task["id"]}})
    assert got.json()["result"]["id"] == task["id"]

    # Forged envelope (valid shape, wrong signature) is rejected.
    bad = {**params, "metadata": {"skill": "memory", "integrity": {
        **params["metadata"]["integrity"], "signature_hex": "00" * 64}}}
    resp = anon.post("/a2a", headers=headers, json={
        "jsonrpc": "2.0", "id": 3, "method": "message/send", "params": bad})
    assert "error" in resp.json()


def test_cross_tenant_denial_and_readonly_key(tmp_path, monkeypatch):
    client_a = _client(tmp_path, monkeypatch)
    me_a, headers_a = _signin_and_key(client_a, monkeypatch, "a2@example.com")
    anon = _anon(client_a)
    out = _call(anon, headers_a, "memory_remember",
                {"text": "tenant A eta secret", "agent_did": AGENT_DID})
    memory_id = out["structuredContent"]["memory_id"]
    task_resp = anon.post("/a2a", headers=headers_a, json={
        "jsonrpc": "2.0", "id": 1, "method": "message/send",
        "params": {"message": {"role": "user", "parts": [{"kind": "text", "text": "A task eta"}]}}})
    task_id = task_resp.json()["result"]["id"]

    client_b = _anon(client_a)
    _me_b, headers_b = _signin_and_key(client_b, monkeypatch, "b2@example.com")
    recalled = _call(anon, headers_b, "memory_recall", {"memory_id": memory_id})
    assert recalled["isError"] is True
    searched = _call(anon, headers_b, "memory_search", {"query": "eta secret"})
    assert searched["structuredContent"]["count"] == 0
    got = anon.post("/a2a", headers=headers_b, json={
        "jsonrpc": "2.0", "id": 2, "method": "tasks/get", "params": {"id": task_id}})
    assert "error" in got.json()

    # Read-only key: tools/list + search work, remember is scope-denied.
    _me_ro, headers_ro = _signin_and_key(_anon(client_a), monkeypatch, "ro@example.com",
                                         scopes=("memory:read",))
    assert _mcp(anon, headers_ro, "tools/list").status_code == 200
    denied = _call(anon, headers_ro, "memory_remember", {"text": "should not persist theta"})
    assert denied["isError"] is True
