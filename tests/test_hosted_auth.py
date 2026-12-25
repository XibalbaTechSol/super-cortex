"""Hosted default-deny auth: memory/thought/OTel/API routes require a tenant identity.

Local studio mode (require_auth=False) must keep zero-friction behavior.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.managed import ManagedConfig
from xibalba_auth0 import Auth0Verifier

PROTECTED = [
    ("GET", "/api/status"),
    ("GET", "/api/memories"),
    ("POST", "/api/memories"),
    ("POST", "/api/remember"),
    ("POST", "/api/thoughts"),
    ("POST", "/v1/traces"),
    ("POST", "/v1/logs"),
    ("POST", "/api/otel/ingest"),
    ("GET", "/api/graph"),
    ("GET", "/api/tenants"),
    ("POST", "/api/tenants/keys"),
    ("POST", "/api/purge"),
    ("GET", "/api/mcp-config"),
    ("DELETE", "/api/memories/mem_whatever"),
]

OTLP_TRACE = {
    "resourceSpans": [{
        "resource": {"attributes": [
            {"key": "service.name", "value": {"stringValue": "muse"}},
            {"key": "cortex.scope", "value": {"stringValue": "shared"}},
        ]},
        "scopeSpans": [{"spans": [{
            "traceId": "a" * 32, "spanId": "b" * 16,
            "name": "tool_call.github_push",
            "attributes": [{"key": "gen_ai.operation.name", "value": {"stringValue": "tool_call"}}],
        }]}],
    }]
}


def _hosted_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **env: str) -> TestClient:
    monkeypatch.delenv("RENDER", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(
            home=tmp_path / "managed",
            public_url="https://cortex-managed-pilot.onrender.com",
        ),
    )
    return TestClient(app, raise_server_exceptions=False, base_url="https://cortex-managed-pilot.onrender.com")


def _signin(client: TestClient, monkeypatch: pytest.MonkeyPatch, email: str) -> dict:
    """Sign in through the Auth0-only session endpoint with a stubbed verifier."""
    claims = {"email": email, "sub": f"auth0|{email}", "name": email}
    monkeypatch.setattr(
        Auth0Verifier, "verify_token",
        lambda self, token, *, expected_nonce="": claims,
    )
    resp = client.post("/api/auth/auth0/session", json={"access_token": "header.payload.sig"})
    assert resp.status_code == 200, resp.text
    me = client.get("/api/managed/me")
    assert me.json()["authenticated"] is True
    return me.json()


def test_hosted_unauthenticated_401_on_protected_routes(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/plans").status_code == 200
    for method, path in PROTECTED:
        resp = client.request(method, path, json={})
        assert resp.status_code in {401, 403}, (method, path, resp.status_code, resp.text)
    # Bogus credentials are also rejected, never default-operator.
    resp = client.get("/api/memories", headers={"Authorization": "Bearer sc_live_not_a_real_key"})
    assert resp.status_code == 401
    resp = client.get("/api/managed/me")
    assert resp.json()["authenticated"] is False


def test_hosted_session_and_api_key_happy_path(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    me = _signin(client, monkeypatch, "jacob@example.com")
    tenant_id = me["tenant_id"]

    # Session cookie: write + read own memory; client-supplied tenant ignored.
    resp = client.post("/api/remember", json={
        "text": "Jacob decision alpha hosted auth", "namespace": "muse", "scope": "shared",
        "metadata": {"tenant_id": "tenant_someone_else"},
    })
    assert resp.status_code == 200, resp.text
    # Tenant prefix is metadata-scope isolation only; the store namespace
    # itself stays plain (regression: tenant-prefixed namespaces were
    # rejected by the Mongo store scope check on real deployments).
    assert resp.json()["namespace"] == "muse"
    assert resp.json()["scope"] == f"tenant:{tenant_id}:shared"
    mems = client.get("/api/memories", params={"q": "alpha hosted"}).json()["memories"]
    assert len(mems) == 1

    # Mint a scoped tenant API key via the session, then use it as Bearer.
    key_resp = client.post("/api/managed/keys", json={
        "label": "muse", "scopes": ["memory:read", "memory:write"],
    })
    assert key_resp.status_code == 200, key_resp.text
    raw_key = key_resp.json()["raw_key"]
    assert raw_key.startswith("sc_live_")

    anon = TestClient(client.app, raise_server_exceptions=False, base_url="https://cortex-managed-pilot.onrender.com")
    headers = {"Authorization": f"Bearer {raw_key}"}
    resp = anon.post("/api/remember", json={"text": "muse memory via api key beta"}, headers=headers)
    assert resp.status_code == 200, resp.text
    mems = anon.get("/api/memories", params={"q": "beta"}, headers=headers).json()["memories"]
    assert len(mems) == 1
    # OTel ingest with the same key.
    resp = anon.post("/v1/traces", json=OTLP_TRACE, headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["ingested_spans"] == 1
    # API keys cannot administer the tenant.
    assert anon.post("/api/tenants/keys", json={}, headers=headers).status_code == 403
    assert anon.post("/api/purge", json={}, headers=headers).status_code == 403
    # Read-only key cannot write.
    ro = client.post("/api/managed/keys", json={"label": "ro", "scopes": ["memory:read"]}).json()["raw_key"]
    assert anon.post("/api/remember", json={"text": "nope"},
                     headers={"Authorization": f"Bearer {ro}"}).status_code == 403


def test_hosted_cross_tenant_isolation(tmp_path, monkeypatch):
    client_a = _hosted_client(tmp_path, monkeypatch)
    me_a = _signin(client_a, monkeypatch, "a@example.com")
    client_a.post("/api/remember", json={"text": "tenant A secret gamma", "scope": "shared"})
    thought = client_a.post("/api/thoughts", json={"thought_text": "A thought", "session_id": "s1"})
    assert thought.status_code == 200, thought.text
    assert thought.json()["session_id"].startswith(f"tenant:{me_a['tenant_id']}:")

    client_b = TestClient(client_a.app, raise_server_exceptions=False, base_url="https://cortex-managed-pilot.onrender.com")
    _signin(client_b, monkeypatch, "b@example.com")
    mems = client_b.get("/api/memories", params={"q": "gamma"}).json()["memories"]
    assert mems == []
    mems = client_b.get("/api/memories", params={"scope": "shared"}).json()["memories"]
    assert all("gamma" not in m["text"] for m in mems)
    # B cannot mint keys for A, list A's keys, or read A's usage.
    assert client_b.post(f"/api/tenants/{me_a['tenant_id']}/keys", json={}).status_code == 403
    assert client_b.get(f"/api/tenants/{me_a['tenant_id']}/usage").status_code == 403
    tenants = client_b.get("/api/tenants").json()["tenants"]
    assert all(t["id"] != me_a["tenant_id"] for t in tenants)


def test_hosted_otlp_requires_auth_and_rate_limits(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch, SUPER_CORTEX_INGEST_RATE_LIMIT_RPM="2")
    assert client.post("/v1/traces", json=OTLP_TRACE).status_code == 401
    assert client.post("/v1/logs", json={"resourceLogs": []}).status_code == 401
    assert client.post("/api/otel/ingest", json=OTLP_TRACE).status_code == 401
    _signin(client, monkeypatch, "otel@example.com")
    assert client.post("/v1/traces", json=OTLP_TRACE).status_code == 200
    assert client.post("/v1/traces", json=OTLP_TRACE).status_code == 200
    assert client.post("/v1/traces", json=OTLP_TRACE).status_code == 429


def test_local_mode_preserves_zero_friction(tmp_path, monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("SUPER_CORTEX_REQUIRE_AUTH", raising=False)
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(home=tmp_path / "managed", public_url="http://localhost:4174"),
    )
    client = TestClient(app, raise_server_exceptions=False, base_url="https://cortex-managed-pilot.onrender.com")
    assert client.post("/api/remember", json={"text": "local memory delta"}).status_code == 200
    assert client.get("/api/memories", params={"q": "delta"}).status_code == 200
    assert client.post("/v1/traces", json=OTLP_TRACE).status_code == 200
    # Password auth is gone: no signup, login, or local-operator session mint.
    for path in ("/api/managed/signup", "/api/managed/login", "/api/managed/local-connect"):
        assert client.post(path, json={}).status_code in {404, 405}
