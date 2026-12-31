"""P1#6/#7/#8: OTLP full redaction + caps, tenant-scoped SSE/WS broadcast,
OAuth hardening (redirect validation, state/nonce/PKCE server-side, code flow,
no session token in response bodies, connector state+PKCE)."""
from __future__ import annotations

import asyncio
import base64
import gzip
import json
import queue
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from super_cortex import redaction_and_otlp as otlp
from super_cortex.api import SESSION_COOKIE_NAME, _enqueue_bounded, create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.managed import ManagedConfig
from super_cortex.oauth_and_storage import (
    OAuthFlowStore,
    sign_oauth_state,
    verify_oauth_state,
)
from xibalba_auth0 import Auth0Error, Auth0Verifier

SECRET = "sk-proj-" + "A1b2C3d4" * 3
EMAIL = "patient.jane@example.com"
SSN = "123-45-6789"


class _FakeCortex:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.store = None

    async def remember(self, **kwargs):
        self.calls.append(kwargs)
        return {"memory_id": f"mem_{len(self.calls)}"}


def _trace_payload() -> dict:
    return {"resourceSpans": [{
        "resource": {"attributes": [
            {"key": "service.name", "value": {"stringValue": f"svc-{EMAIL}"}},
            {"key": "cortex.scope", "value": {"stringValue": "shared"}},
        ]},
        "scopeSpans": [{"spans": [{
            "traceId": "a" * 32, "spanId": "b" * 16,
            "name": f"tool.call {SSN}",
            "status": {"code": 2, "message": f"failed for {EMAIL} key {SECRET}"},
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": "lookup"}},
                {"key": "http.url", "value": {"stringValue": f"https://x.test/p?token=opaque123&u={EMAIL}"}},
                {"key": "api_key", "value": {"stringValue": "opaque-not-patterned"}},
                {"key": "patient.name", "value": {"stringValue": "Jane Doe"}},
                {"key": "note", "value": {"stringValue": f"ssn {SSN} mail {EMAIL} {SECRET}"}},
            ],
        }]}],
    }]}


def test_otlp_traces_fully_redacted_before_persistence():
    cortex = _FakeCortex()
    res = asyncio.run(otlp.ingest_otlp_traces(cortex, _trace_payload(), tenant_id="t-1"))
    assert res["ingested_spans"] == 1
    blob = json.dumps({"calls": cortex.calls, "events": res["events"]}, default=str)
    for raw in (SECRET, EMAIL, SSN, "opaque-not-patterned", "Jane Doe", "opaque123"):
        assert raw not in blob, raw
    meta = cortex.calls[0]["metadata"]
    assert meta["attributes"]["api_key"] == "[REDACTED:SENSITIVE_ATTRIBUTE]"
    assert meta["attributes"]["patient.name"] == "[REDACTED:SENSITIVE_ATTRIBUTE]"
    assert "[PHI:" in blob or "[REDACTED:" in blob


def test_otlp_logs_fully_redacted_before_persistence():
    cortex = _FakeCortex()
    payload = {"resourceLogs": [{
        "resource": {"attributes": [
            {"key": "service.name", "value": {"stringValue": f"logger-{EMAIL}"}}]},
        "scopeLogs": [{"logRecords": [{
            "severityText": "ERROR",
            "body": {"stringValue": f"patient {EMAIL} ssn {SSN} key {SECRET}"},
            "attributes": [{"key": "password", "value": {"stringValue": "hunter2-opaque"}}],
        }]}],
    }]}
    res = asyncio.run(otlp.ingest_otlp_logs(cortex, payload, tenant_id="t-1"))
    assert res["ingested_logs"] == 1
    blob = json.dumps({"calls": cortex.calls, "events": res["events"]}, default=str)
    for raw in (SECRET, EMAIL, SSN, "hunter2-opaque"):
        assert raw not in blob, raw


def test_otlp_caps(monkeypatch):
    # Span count cap enforced before any persistence.
    cortex = _FakeCortex()
    many = {"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [
        {"spans": [{"name": f"s{i}"} for i in range(otlp.OTLP_MAX_SPANS_PER_REQUEST + 1)]}]}]}
    with pytest.raises(otlp.OtlpPayloadTooLarge):
        asyncio.run(otlp.ingest_otlp_traces(cortex, many))
    assert cortex.calls == []

    # Compressed-size cap.
    monkeypatch.setattr(otlp, "OTLP_MAX_COMPRESSED_BYTES", 64)
    with pytest.raises(otlp.OtlpPayloadTooLarge):
        otlp.decode_otlp_payload(b"x" * 65, content_type="application/json")
    monkeypatch.setattr(otlp, "OTLP_MAX_COMPRESSED_BYTES", 2 * 1024 * 1024)

    # Decompressed-size cap (gzip bomb never fully expands).
    monkeypatch.setattr(otlp, "OTLP_MAX_DECOMPRESSED_BYTES", 1024)
    bomb = gzip.compress(b'{"resourceSpans": []}' + b" " * 100_000)
    with pytest.raises(otlp.OtlpPayloadTooLarge):
        otlp.decode_otlp_payload(bomb, content_type="application/json",
                                 content_encoding="gzip")
    monkeypatch.undo()

    # Attribute count/size caps.
    cortex = _FakeCortex()
    attrs = [{"key": f"k{i}", "value": {"stringValue": "v" * 9000}} for i in range(200)]
    payload = {"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [
        {"spans": [{"name": "s", "attributes": attrs}]}]}]}
    asyncio.run(otlp.ingest_otlp_traces(cortex, payload))
    stored = cortex.calls[0]["metadata"]["attributes"]
    assert len(stored) <= otlp.OTLP_MAX_ATTRIBUTES
    assert all(len(str(v)) <= otlp.OTLP_MAX_ATTRIBUTE_VALUE_CHARS for v in stored.values())


def _local_client(tmp_path: Path, **managed_kwargs) -> TestClient:
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(home=tmp_path / "managed", **managed_kwargs),
    )
    return TestClient(app, raise_server_exceptions=False)


def _hosted_client(tmp_path: Path, monkeypatch) -> TestClient:
    monkeypatch.delenv("RENDER", raising=False)
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(
            home=tmp_path / "managed",
            public_url="https://cortex-managed-pilot.onrender.com",
        ),
    )
    return TestClient(app, raise_server_exceptions=False,
                      base_url="https://cortex-managed-pilot.onrender.com")


def _signin(client: TestClient, monkeypatch, email: str) -> None:
    claims = {"email": email, "sub": f"auth0|{email}", "name": email}
    monkeypatch.setattr(
        Auth0Verifier, "verify_token",
        lambda self, token, *, expected_nonce="": claims,
    )
    resp = client.post("/api/auth/auth0/session", json={"access_token": "header.payload.sig"})
    assert resp.status_code == 200, resp.text


def test_otlp_http_oversize_413(tmp_path, monkeypatch):
    monkeypatch.setattr(otlp, "OTLP_MAX_COMPRESSED_BYTES", 128)
    client = _local_client(tmp_path)
    resp = client.post("/v1/traces", content=b"x" * 500,
                       headers={"Content-Type": "application/json"})
    assert resp.status_code == 413, resp.text


def test_bounded_queue_drop_oldest():
    async def run():
        q: asyncio.Queue = asyncio.Queue(maxsize=3)
        for i in range(10):
            _enqueue_bounded(q, str(i))
        return [q.get_nowait() for _ in range(q.qsize())]
    assert asyncio.run(run()) == ["7", "8", "9"]


class _SseReader:
    """Collect SSE lines from a streaming response on a background thread."""

    def __init__(self, client: TestClient, path: str):
        self.lines: queue.Queue[str] = queue.Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(client, path), daemon=True)
        self._thread.start()

    def _run(self, client: TestClient, path: str) -> None:
        try:
            with client.stream("GET", path) as resp:
                for line in resp.iter_lines():
                    self.lines.put(line)
                    if self._stop.is_set():
                        return
        except Exception:
            pass

    def wait_for(self, needle: str, timeout: float = 10.0) -> bool:
        seen: list[str] = []
        try:
            while True:
                line = self.lines.get(timeout=timeout)
                seen.append(line)
                if needle in line:
                    self._seen = seen
                    return True
        except queue.Empty:
            self._seen = seen
            return False

    def drain(self, timeout: float = 1.0) -> list[str]:
        out = list(getattr(self, "_seen", []))
        try:
            while True:
                out.append(self.lines.get(timeout=timeout))
        except queue.Empty:
            return out

    def close(self) -> None:
        self._stop.set()


def test_sse_broadcast_tenant_scoped(tmp_path, monkeypatch):
    client_a = _hosted_client(tmp_path, monkeypatch)
    _signin(client_a, monkeypatch, "a@example.com")
    client_b = TestClient(client_a.app, raise_server_exceptions=False,
                          base_url="https://cortex-managed-pilot.onrender.com")
    _signin(client_b, monkeypatch, "b@example.com")

    reader_a = _SseReader(client_a, "/api/events/live")
    reader_b = _SseReader(client_b, "/api/events/live")
    try:
        assert reader_a.wait_for("connected")
        assert reader_b.wait_for("connected")
        # B's event must not reach A; A's event must reach A only.
        assert client_b.post("/api/graph/beacon", json={
            "agent_id": "b", "query": "tenant-b-secret-query"}).status_code == 200
        assert client_a.post("/api/graph/beacon", json={
            "agent_id": "a", "query": "tenant-a-query"}).status_code == 200
        assert reader_a.wait_for("tenant-a-query")
        assert reader_b.wait_for("tenant-b-secret-query")
        a_lines = "\n".join(reader_a.drain())
        b_lines = "\n".join(reader_b.drain())
        assert "tenant-b-secret-query" not in a_lines
        assert "tenant-a-query" not in b_lines
    finally:
        reader_a.close()
        reader_b.close()


def test_ws_origin_check_and_tenant_snapshot(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    _signin(client, monkeypatch, "ws@example.com")
    cookie = f"{SESSION_COOKIE_NAME}={client.cookies.get(SESSION_COOKIE_NAME)}"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
                "/ws/v2/deltas",
                headers={"origin": "https://evil.example.com", "cookie": cookie}) as ws:
            ws.receive_text()
    with client.websocket_connect(
            "/ws/v2/deltas",
            headers={"origin": "https://cortex-managed-pilot.onrender.com",
                     "cookie": cookie}) as ws:
        snapshot = json.loads(ws.receive_text())
        assert snapshot["type"] == "STRATA_SNAPSHOT"
        assert snapshot["payload"]["tenant_scoped"] is True
        assert snapshot["payload"]["namespaces"] == []
        ws.send_text("ping")
        assert json.loads(ws.receive_text())["type"] == "PONG"


def test_local_ws_unchanged_without_origin(tmp_path):
    client = _local_client(tmp_path)
    with client.websocket_connect("/ws/v2/deltas") as ws:
        snapshot = json.loads(ws.receive_text())
        assert snapshot["payload"]["tenant_scoped"] is False


def _decode_state_payload(state: str) -> dict:
    body = state.split(".", 1)[0]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def test_oauth_authorize_code_flow_and_redirect_validation(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPER_CORTEX_OAUTH_STATE_SECRET", raising=False)
    client = _local_client(tmp_path)
    resp = client.get("/api/managed/oauth/google/authorize",
                      params={"json": "1", "redirect_to": "https://evil.example.com/steal"})
    assert resp.status_code == 400, resp.text
    resp = client.get("/api/managed/oauth/google/authorize",
                      params={"json": "1", "redirect_to": "//evil.example.com/steal"})
    assert resp.status_code == 400, resp.text

    resp = client.get("/api/managed/oauth/google/authorize",
                      params={"json": "1", "redirect_to": "/#console"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    url = urlparse(data["authorization_url"])
    params = parse_qs(url.query)
    assert params["response_type"] == ["code"]  # Auth0 code flow, not implicit
    assert params["code_challenge_method"] == ["S256"]
    assert params["state"] and params["nonce"]
    assert url.path.endswith("/authorize")
    assert params["redirect_uri"][0].endswith("/api/managed/oauth/auth0/callback")
    # State carries no verifier/nonce.
    payload = _decode_state_payload(data["state"])
    assert "pkce_verifier" not in payload
    assert params["nonce"][0] not in data["state"]


def test_oauth_hosted_requires_state_secret(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPER_CORTEX_OAUTH_STATE_SECRET", raising=False)
    monkeypatch.delenv("CORTEX_OAUTH_STATE_SECRET", raising=False)
    client = _hosted_client(tmp_path, monkeypatch)
    resp = client.get("/api/managed/oauth/google/authorize", params={"json": "1"})
    assert resp.status_code == 503, resp.text
    # End-user body must not disclose deployment configuration; the env-var
    # name belongs in server logs / operator docs only.
    assert "SUPER_CORTEX_OAUTH_STATE_SECRET" not in resp.text
    assert "temporarily unavailable" in resp.json()["error"]
    monkeypatch.setenv("SUPER_CORTEX_OAUTH_STATE_SECRET", "x" * 40)
    resp = client.get("/api/managed/oauth/google/authorize", params={"json": "1"})
    assert resp.status_code == 200, resp.text


def test_oauth_state_signing_requires_secret():
    with pytest.raises(ValueError):
        sign_oauth_state({"provider": "google"}, "")
    with pytest.raises(ValueError):
        verify_oauth_state("a.b", "")


def test_oauth_flow_store_single_use():
    store = OAuthFlowStore(ttl_seconds=60)
    flow_id = store.create({"purpose": "login_auth0", "pkce_verifier": "v"})
    assert store.pop(flow_id)["pkce_verifier"] == "v"
    assert store.pop(flow_id) is None  # replay


def test_oauth_authorize_mode_direct_no_longer_bypasses_auth0(tmp_path, monkeypatch):
    """The direct OAuth broker is gone: mode=direct/broker=supabase are ignored."""
    monkeypatch.setenv("SUPER_CORTEX_OAUTH_STATE_SECRET", "x" * 40)
    client = _local_client(tmp_path)
    resp = client.get("/api/managed/oauth/google/authorize",
                      params={"json": "1", "mode": "direct", "broker": "supabase"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["broker"] == "auth0"
    assert urlparse(body["authorization_url"]).path.endswith("/authorize")


def test_oauth_authorize_auth0_path_offers_email_login(tmp_path, monkeypatch):
    """The email button hits /auth/auth0/authorize (no {provider} path param).

    That route must resolve to provider "auth0" — Universal Login with no
    connection pinned, which is what offers Auth0's hosted email/password
    database login. It previously defaulted to Google, silently turning the
    email path into a Google sign-in. Social paths stay connection-pinned.
    """
    monkeypatch.setenv("SUPER_CORTEX_OAUTH_STATE_SECRET", "x" * 40)
    client = _local_client(tmp_path)

    resp = client.get("/api/managed/auth/auth0/authorize", params={"json": "1"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["provider"] == "auth0"
    assert body["broker"] == "auth0"
    params = parse_qs(urlparse(body["authorization_url"]).query)
    assert "connection" not in params

    resp = client.get("/api/managed/oauth/email/authorize", params={"json": "1"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["provider"] == "auth0"
    params = parse_qs(urlparse(resp.json()["authorization_url"]).query)
    assert "connection" not in params

    resp = client.get("/api/managed/oauth/google/authorize", params={"json": "1"})
    assert resp.status_code == 200, resp.text
    params = parse_qs(urlparse(resp.json()["authorization_url"]).query)
    assert params["connection"] == ["google-oauth2"]


def test_session_exchange_body_has_no_token(tmp_path, monkeypatch):
    claims = {"email": "ada@example.com", "sub": "auth0|ada-1",
              "user_metadata": {"full_name": "Ada"}, "app_metadata": {"provider": "google"}}
    monkeypatch.setattr(
        Auth0Verifier, "verify_token",
        lambda self, token, *, expected_nonce="": claims,
    )
    client = _local_client(tmp_path)
    resp = client.post("/api/managed/auth/auth0/session",
                       json={"access_token": "header.payload.sig"})
    assert resp.status_code == 200, resp.text
    assert SESSION_COOKIE_NAME in resp.cookies
    assert "access_token" not in resp.json()


def test_auth0_session_verification_failure_is_401(tmp_path, monkeypatch):
    def reject(self, token, *, expected_nonce=""):
        raise Auth0Error("bad token")

    monkeypatch.setattr(Auth0Verifier, "verify_token", reject)
    client = _local_client(tmp_path)
    resp = client.post("/api/managed/auth/auth0/session",
                       json={"access_token": "header.payload.sig"})
    assert resp.status_code == 401
    assert resp.json()["error"] == "Auth0 token verification failed"


def test_connector_oauth_state_and_pkce(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "gid-connector")
    monkeypatch.setenv("GITHUB_CLIENT_ID", "ghid-connector")
    client = _local_client(tmp_path)

    resp = client.get("/api/connectors/github/oauth-url")
    assert resp.status_code == 200, resp.text
    params = parse_qs(urlparse(resp.json()["auth_url"]).query)
    assert params["state"] and params["code_challenge"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["redirect_uri"][0].endswith("/api/connectors/github/oauth-callback")

    resp = client.get("/api/connectors/google-workspace/oauth-url")
    assert resp.status_code == 200, resp.text
    params = parse_qs(urlparse(resp.json()["auth_url"]).query)
    assert params["state"] and params["code_challenge"]

    # Exchange without state is rejected before any token call.
    resp = client.post("/api/connectors/github/oauth-exchange", json={"code": "x"})
    assert resp.status_code == 400
    resp = client.post("/api/connectors/google-workspace/oauth-exchange", json={"code": "x"})
    assert resp.status_code == 400
    # Cross-origin redirect_uri rejected.
    resp = client.get("/api/connectors/github/oauth-url",
                      params={"redirect_uri": "https://evil.example.com/cb"})
    assert resp.status_code == 400


def test_viewer_signin_has_no_prefilled_or_quick_fill_login():
    """Production sign-in UI must not ship prefilled credentials, quick-fill
    chips, or a one-click local-operator login."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    auth_ui = (root / "cortex-ui" / "src" / "components" / "AuthGate.tsx").read_text(
        encoding="utf-8", errors="ignore")
    for forbidden in ("quickFillAuth", "connectLocalOperatorQuick",
                      "auth-quick-fill-chips", "Quick fill:", "local-connect"):
        assert forbidden not in auth_ui
