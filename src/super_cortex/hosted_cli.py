"""Scriptable CLI for the hosted Super-Cortex instance.

Exposed as ``super-cortex hosted <command>`` (see cli.py). Talks REST/OTLP
to the managed deployment; the local stdio MCP server is ``super-cortex run``.

Configuration (environment only for the credential — never argv, so the key
cannot land in shell history, process listings, or logs):

- ``SUPER_CORTEX_URL``     base URL (default https://cortex-managed-pilot.onrender.com)
- ``SUPER_CORTEX_API_KEY`` tenant API key, sent as ``Authorization: Bearer``

Secure defaults: HTTPS is required except for localhost/loopback (local
studio), redirects are refused (an Authorization header must never be
forwarded to a redirect target), TLS verification is always on, and memory /
thought / span text is secret-redacted client-side before it leaves the
machine (the server redacts again on ingest). All output is JSON so the
commands compose in scripts; errors go to stderr with a non-zero exit.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

import typer

from .redaction_and_otlp import redact_secrets

DEFAULT_URL = "https://cortex-managed-pilot.onrender.com"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

# redact_secrets covers common provider keys; add Cortex tenant keys and
# bare bearer tokens, which can appear in pasted logs/spans.
_EXTRA_REDACTIONS = [
    (re.compile(r"\bsc_(?:live|test)_[A-Za-z0-9_\-]{8,}\b"), "[REDACTED:CORTEX_API_KEY]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{12,}"), "Bearer [REDACTED:BEARER_TOKEN]"),
]


def redact_text(text: str) -> str:
    scrubbed = redact_secrets(text or "")
    for pattern, replacement in _EXTRA_REDACTIONS:
        scrubbed = pattern.sub(replacement, scrubbed)
    return scrubbed


def redact_value(value: Any) -> Any:
    """Recursively redact every string in a JSON-shaped payload."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v) for v in value]
    return value


class HostedCortexError(RuntimeError):
    pass


def validate_base_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise HostedCortexError(f"invalid SUPER_CORTEX_URL: {url!r}")
    if parsed.username or parsed.password:
        raise HostedCortexError("SUPER_CORTEX_URL must not embed credentials")
    if parsed.scheme == "http" and parsed.hostname not in _LOOPBACK_HOSTS:
        raise HostedCortexError(
            "refusing plaintext http:// to a non-localhost host; use https:// "
            "(http is allowed only for localhost/127.0.0.1/::1)"
        )
    return url.rstrip("/")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        raise HostedCortexError("redirect refused: credentials are never forwarded")


class HostedCortexClient:
    """Minimal hosted REST/OTLP client. ``opener`` is injectable for tests."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 60.0,
        opener: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.base_url = validate_base_url(base_url or os.environ.get("SUPER_CORTEX_URL") or DEFAULT_URL)
        # Env-only by design; the constructor arg exists for tests/library use.
        self._api_key = api_key if api_key is not None else os.environ.get("SUPER_CORTEX_API_KEY")
        self.timeout = timeout
        self._opener = opener or urllib.request.build_opener(_NoRedirect()).open

    def request(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json", "User-Agent": "super-cortex-cli"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with self._opener(request, timeout=self.timeout) as response:
                raw = response.read() or b"{}"
                status = getattr(response, "status", 200)
        except urllib.error.HTTPError as error:
            detail = redact_text(error.read().decode(errors="replace")[:500])
            raise HostedCortexError(f"HTTP {error.code} on {method} {path}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise HostedCortexError(f"{method} {path} did not complete: {error}") from None
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": redact_text(raw.decode(errors="replace")[:500])}
        return {"http_status": status, "result": payload}

    # -- operations -------------------------------------------------------
    def health(self) -> dict:
        return self.request("GET", "/healthz")

    def status(self) -> dict:
        return self.request("GET", "/api/status")

    def remember(self, text: str, *, epistemic_class: str = "fact", namespace: Optional[str] = None,
                 scope: str = "shared", agent_id: Optional[str] = None,
                 metadata: Optional[dict] = None) -> dict:
        body: dict[str, Any] = {
            "text": redact_text(text),
            "epistemic_class": epistemic_class,
            "scope": scope,
            "metadata": redact_value(metadata or {"source": "super-cortex-cli"}),
        }
        if namespace:
            body["namespace"] = namespace
        if agent_id:
            body["agent_id"] = agent_id
        return self.request("POST", "/api/remember", body)

    def recall(self, query: str, *, limit: int = 10, scope: Optional[str] = None) -> dict:
        params: dict[str, Any] = {"q": query, "limit": max(1, min(limit, 500))}
        if scope:
            params["scope"] = scope
        return self.request("GET", "/api/memories?" + urllib.parse.urlencode(params))

    def thought(self, text: str, *, session_id: str = "cli-session", step_phase: str = "reflection",
                agent_id: Optional[str] = None, scope: str = "shared") -> dict:
        body: dict[str, Any] = {
            "thought_text": redact_text(text),
            "session_id": session_id,
            "step_phase": step_phase,
            "scope": scope,
            "prompt_context": "super-cortex hosted CLI",
        }
        if agent_id:
            body["agent_id"] = agent_id
        return self.request("POST", "/api/thoughts", body)

    def otel_send(self, payload: dict) -> dict:
        return self.request("POST", "/v1/traces", redact_value(payload))


def build_otlp_payload(spec: dict) -> dict:
    """Accept a full OTLP payload, a {session, spans:[...]} file, or one span.

    Span spec: {name, kind: tool_call|thought_trace|internal, tool,
    attributes, start_offset_s, duration_s}. Roles match Super-Cortex
    ingest: tool_call sets gen_ai.tool.name, thought_trace sets
    openinference.span.kind=LLM.
    """
    if "resourceSpans" in spec:
        return spec
    spans_spec = spec.get("spans") if isinstance(spec.get("spans"), list) else [spec]
    session = str(spec.get("session") or "cli-session")
    now_ns = time.time_ns()

    def _id(seed: str, length: int) -> str:
        return hashlib.sha256(seed.encode()).hexdigest()[:length]

    def _attrs(mapping: dict) -> list:
        out = []
        for key, value in mapping.items():
            if isinstance(value, bool):
                out.append({"key": key, "value": {"boolValue": value}})
            elif isinstance(value, int):
                out.append({"key": key, "value": {"intValue": str(value)}})
            elif isinstance(value, float):
                out.append({"key": key, "value": {"doubleValue": value}})
            else:
                out.append({"key": key, "value": {"stringValue": str(value)}})
        return out

    trace_id = _id(session + str(now_ns), 32)
    spans = []
    for index, item in enumerate(spans_spec):
        if not isinstance(item, dict) or not item.get("name"):
            raise HostedCortexError("each span needs a 'name'")
        attrs = dict(item.get("attributes") or {})
        kind = item.get("kind", "internal")
        if kind == "tool_call":
            attrs["gen_ai.tool.name"] = item.get("tool", item["name"])
            attrs["gen_ai.operation.name"] = "execute_tool"
        elif kind == "thought_trace":
            attrs["openinference.span.kind"] = "LLM"
        start = now_ns + int(float(item.get("start_offset_s", 0)) * 1e9)
        end = start + int(float(item.get("duration_s", 1)) * 1e9)
        spans.append({
            "traceId": trace_id,
            "spanId": _id(f"{session}:{index}:{item['name']}:{now_ns}", 16),
            "name": str(item["name"]),
            "kind": 1,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": _attrs(attrs),
            "status": {"code": 1},
        })
    return {"resourceSpans": [{
        "resource": {"attributes": _attrs({"service.name": "super-cortex-cli",
                                           "cortex.session": session})},
        "scopeSpans": [{"scope": {"name": "super-cortex-cli"}, "spans": spans}],
    }]}


# ---------------------------------------------------------------------------
# Typer surface: super-cortex hosted ...
# ---------------------------------------------------------------------------
hosted_app = typer.Typer(
    help="Hosted Super-Cortex (Render/Supabase) over REST/OTLP. "
         "Env: SUPER_CORTEX_URL, SUPER_CORTEX_API_KEY (bearer, env-only)."
)
_state: dict[str, Any] = {}


@hosted_app.callback()
def _hosted_callback(
    url: Optional[str] = typer.Option(None, "--url", help="Base URL (default: $SUPER_CORTEX_URL or hosted pilot)"),
    timeout: float = typer.Option(60.0, "--timeout", help="HTTP timeout seconds"),
) -> None:
    _state["url"] = url
    _state["timeout"] = timeout


def _client() -> HostedCortexClient:
    return HostedCortexClient(base_url=_state.get("url"), timeout=_state.get("timeout", 60.0))


def _emit(result: dict) -> None:
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


def _run(fn: Callable[[], dict]) -> None:
    try:
        _emit(fn())
    except HostedCortexError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(code=1) from None


def _read_text(text: Optional[str], text_file: Optional[Path]) -> str:
    if text_file is not None:
        content = sys.stdin.read() if str(text_file) == "-" else text_file.read_text(encoding="utf-8")
    elif text == "-":
        content = sys.stdin.read()
    elif text:
        content = text
    else:
        typer.echo("error: provide TEXT, --text-file FILE, or '-' for stdin", err=True)
        raise typer.Exit(code=2)
    if not content.strip():
        typer.echo("error: text is empty", err=True)
        raise typer.Exit(code=2)
    return content.strip()


@hosted_app.command()
def health() -> None:
    """GET /healthz on the hosted instance."""
    _run(lambda: _client().health())


@hosted_app.command()
def status() -> None:
    """GET /api/status on the hosted instance."""
    _run(lambda: _client().status())


@hosted_app.command()
def remember(
    text: Optional[str] = typer.Argument(None, help="Memory text ('-' reads stdin)"),
    text_file: Optional[Path] = typer.Option(None, "--text-file", help="Read memory text from file"),
    epistemic_class: str = typer.Option("fact", "--class", "-c", help="Epistemic class"),
    namespace: Optional[str] = typer.Option(None, "--namespace", "-n"),
    scope: str = typer.Option("shared", "--scope", "-s"),
    agent_id: Optional[str] = typer.Option(None, "--agent-id"),
) -> None:
    """Save a memory to hosted Super-Cortex (redacted client-side first)."""
    content = _read_text(text, text_file)
    _run(lambda: _client().remember(content, epistemic_class=epistemic_class,
                                    namespace=namespace, scope=scope, agent_id=agent_id))


@hosted_app.command()
def recall(
    query: str = typer.Argument(..., help="Substring search query (short terms work best)"),
    limit: int = typer.Option(10, "--limit", "-l"),
    scope: Optional[str] = typer.Option(None, "--scope", "-s"),
) -> None:
    """Search hosted memories."""
    _run(lambda: _client().recall(query, limit=limit, scope=scope))


@hosted_app.command()
def search(
    query: str = typer.Argument(..., help="Substring search query"),
    limit: int = typer.Option(10, "--limit", "-l"),
    scope: Optional[str] = typer.Option(None, "--scope", "-s"),
) -> None:
    """Alias for recall."""
    _run(lambda: _client().recall(query, limit=limit, scope=scope))


@hosted_app.command()
def thought(
    text: Optional[str] = typer.Argument(None, help="Thought text ('-' reads stdin)"),
    text_file: Optional[Path] = typer.Option(None, "--text-file"),
    session_id: str = typer.Option("cli-session", "--session-id"),
    step_phase: str = typer.Option("reflection", "--step-phase"),
    agent_id: Optional[str] = typer.Option(None, "--agent-id"),
    scope: str = typer.Option("shared", "--scope", "-s"),
) -> None:
    """Record a thought/decision rationale in a hosted session."""
    content = _read_text(text, text_file)
    _run(lambda: _client().thought(content, session_id=session_id, step_phase=step_phase,
                                   agent_id=agent_id, scope=scope))


@hosted_app.command("otel-send")
def otel_send(
    file: Optional[Path] = typer.Option(None, "--file", "-f",
                                         help="Span/trace JSON file ('-' or omitted: stdin)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the redacted OTLP payload, send nothing"),
) -> None:
    """Send spans/traces/tool calls to hosted Super-Cortex over OTLP/HTTP.

    Input: a full OTLP {"resourceSpans": [...]} payload, a
    {"session": ..., "spans": [{name, kind, tool, attributes}]} file, or a
    single span object. Attributes are redacted before sending.
    """
    raw = sys.stdin.read() if file is None or str(file) == "-" else file.read_text(encoding="utf-8")
    try:
        spec = json.loads(raw)
        if not isinstance(spec, dict):
            raise ValueError("top level must be a JSON object")
        payload = redact_value(build_otlp_payload(spec))
    except (json.JSONDecodeError, ValueError, HostedCortexError) as error:
        typer.echo(f"error: invalid span/trace JSON: {error}", err=True)
        raise typer.Exit(code=2) from None
    if dry_run:
        _emit({"dry_run": True, "payload": payload})
        return
    _run(lambda: _client().otel_send(payload))
