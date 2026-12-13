"""Hosted CLI tests: parsing, secure defaults, mocked HTTP (no network)."""
import io
import json
import urllib.error

import pytest
from typer.testing import CliRunner

from super_cortex import hosted_cli
from super_cortex.cli import app
from super_cortex.hosted_cli import (
    HostedCortexClient,
    HostedCortexError,
    build_otlp_payload,
    redact_text,
    validate_base_url,
)

runner = CliRunner()


class FakeResponse:
    status = 200

    def __init__(self, payload):
        self._raw = json.dumps(payload).encode()

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def recording_opener(calls, payload=None):
    def opener(request, timeout=None):
        calls.append({
            "url": request.full_url,
            "method": request.get_method(),
            "headers": dict(request.header_items()),
            "body": json.loads(request.data) if request.data else None,
            "timeout": timeout,
        })
        return FakeResponse(payload or {"ok": True})
    return opener


def test_validate_base_url_https_required_except_loopback():
    assert validate_base_url("https://cortex-managed-pilot.onrender.com/") == \
        "https://cortex-managed-pilot.onrender.com"
    assert validate_base_url("http://127.0.0.1:4174") == "http://127.0.0.1:4174"
    assert validate_base_url("http://localhost:4174") == "http://localhost:4174"
    with pytest.raises(HostedCortexError):
        validate_base_url("http://example.com")
    with pytest.raises(HostedCortexError):
        validate_base_url("https://user:pass@example.com")
    with pytest.raises(HostedCortexError):
        validate_base_url("not-a-url")


def test_client_sends_bearer_from_env_and_redacts(monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_API_KEY", "sc_live_testkey123456")
    calls = []
    client = HostedCortexClient(opener=recording_opener(calls, {"memory_id": "mem_1"}))
    result = client.remember("deploy used sc_live_testkey123456 and Bearer abcdefghijklmnop")
    assert result["result"]["memory_id"] == "mem_1"
    call = calls[0]
    assert call["url"] == "https://cortex-managed-pilot.onrender.com/api/remember"
    assert call["headers"]["Authorization"] == "Bearer sc_live_testkey123456"
    assert "sc_live_testkey123456" not in call["body"]["text"]
    assert "abcdefghijklmnop" not in call["body"]["text"]
    assert "[REDACTED" in call["body"]["text"]


def test_client_endpoints(monkeypatch):
    monkeypatch.delenv("SUPER_CORTEX_API_KEY", raising=False)
    calls = []
    client = HostedCortexClient(base_url="http://localhost:9999",
                                opener=recording_opener(calls))
    client.health()
    client.status()
    client.recall("Auth0", limit=5)
    client.thought("decision rationale", session_id="s1")
    client.otel_send(build_otlp_payload({"name": "tool.x", "kind": "tool_call", "tool": "x"}))
    urls = [(c["method"], c["url"]) for c in calls]
    assert urls[0] == ("GET", "http://localhost:9999/healthz")
    assert urls[1] == ("GET", "http://localhost:9999/api/status")
    assert urls[2] == ("GET", "http://localhost:9999/api/memories?q=Auth0&limit=5")
    assert urls[3] == ("POST", "http://localhost:9999/api/thoughts")
    assert urls[4] == ("POST", "http://localhost:9999/v1/traces")
    assert all("Authorization" not in c["headers"] for c in calls)
    span = calls[4]["body"]["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    attrs = {a["key"]: a["value"] for a in span["attributes"]}
    assert attrs["gen_ai.tool.name"] == {"stringValue": "x"}


def test_http_error_is_redacted(monkeypatch):
    def opener(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url, 401, "unauthorized", {},
            io.BytesIO(b'{"error":"bad key sc_live_testkey123456"}'))

    client = HostedCortexClient(opener=opener)
    with pytest.raises(HostedCortexError) as excinfo:
        client.status()
    assert "401" in str(excinfo.value)
    assert "sc_live_testkey123456" not in str(excinfo.value)


def test_redact_text_covers_cortex_keys():
    assert "sc_live_" not in redact_text("key sc_live_abcdefgh12345678 here")


def test_build_otlp_payload_session_and_passthrough():
    payload = build_otlp_payload({"session": "s", "spans": [
        {"name": "a", "kind": "thought_trace"},
        {"name": "b", "kind": "internal", "attributes": {"n": 3}},
    ]})
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert len(spans) == 2
    assert spans[0]["traceId"] == spans[1]["traceId"]
    raw = {"resourceSpans": []}
    assert build_otlp_payload(raw) is raw
    with pytest.raises(HostedCortexError):
        build_otlp_payload({"spans": [{"kind": "internal"}]})


def test_cli_hosted_commands_parse_and_call(monkeypatch):
    calls = []

    def fake_client():
        return HostedCortexClient(base_url="http://localhost:9999",
                                  opener=recording_opener(calls, {"ok": True}))

    monkeypatch.setattr(hosted_cli, "_client", fake_client)
    for argv in (
        ["hosted", "health"],
        ["hosted", "status"],
        ["hosted", "remember", "a fact", "--class", "decision"],
        ["hosted", "recall", "Auth0", "--limit", "3"],
        ["hosted", "search", "Auth0"],
        ["hosted", "thought", "rationale", "--session-id", "s1"],
    ):
        result = runner.invoke(app, argv)
        assert result.exit_code == 0, (argv, result.output)
        assert json.loads(result.output)["result"] == {"ok": True}
    assert len(calls) == 6


def test_cli_otel_send_dry_run_redacts():
    spec = json.dumps({"session": "s", "spans": [
        {"name": "tool.x", "kind": "tool_call", "tool": "x",
         "attributes": {"note": "used sc_live_abcdefgh12345678"}}]})
    result = runner.invoke(app, ["hosted", "otel-send", "--dry-run"], input=spec)
    assert result.exit_code == 0, result.output
    assert "sc_live_abcdefgh12345678" not in result.output
    assert json.loads(result.output)["dry_run"] is True


def test_cli_rejects_plaintext_remote_url(monkeypatch):
    monkeypatch.delenv("SUPER_CORTEX_API_KEY", raising=False)
    result = runner.invoke(app, ["hosted", "--url", "http://example.com", "health"])
    assert result.exit_code == 1
    assert "https" in result.output


def test_cli_help_lists_hosted():
    result = runner.invoke(app, ["hosted", "--help"])
    assert result.exit_code == 0
    for name in ("remember", "recall", "thought", "otel-send", "health", "status"):
        assert name in result.output
