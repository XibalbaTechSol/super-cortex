"""Shared SSRF / local-file guard for caller-chosen URLs and paths (P0 #2).

Policy
------
* Public fetches are **https-only**. Plain http is allowed only to a loopback
  host and only in local (non-hosted) mode, for local dev servers.
* Every hostname is resolved (all A/AAAA answers) and *every* answer must be
  a globally routable address. Private, loopback, link-local (incl. the
  169.254.169.254 cloud-metadata address), CGNAT, multicast, reserved and
  unspecified addresses are blocked, IPv4 and IPv6 alike, including
  IPv4-mapped / 6to4 / Teredo embeddings. A mixed answer (one public, one
  private) is blocked outright.
* Redirects are followed manually (max 3) and each hop is re-validated with
  the same rules, so a public URL cannot redirect into a private target or
  downgrade https -> http. Authorization/Cookie headers are stripped on
  cross-host redirects.
* Responses are streamed with a hard byte cap (checked against
  Content-Length up front and while reading), explicit timeouts, and an
  optional content-type allowlist.
* Provider ``base_url`` values must be https (public) or loopback
  (http/https, e.g. local Ollama); literal private IPs and embedded
  credentials are rejected. Callers that send an API key additionally run
  the async DNS check before the request (see ``inference.call_llm``).
* Local files may only be read from the configured workspace directory
  (``SUPER_CORTEX_WORKSPACE_DIR``; callers pass their db directory as the
  default), never dotfiles or secret-bearing names/extensions. In hosted
  mode local-path reads are disabled entirely by the callers.

Residual: DNS is validated immediately before connecting, but httpx then
resolves again, so a fast-flipping rebinding record has a small TOCTOU
window. Pinning the validated IP (with SNI/Host preserved) is the known
follow-up; the check still blocks every static private/metadata target and
every redirect into one.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json as _json
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import urljoin, urlparse

import httpx

MAX_REDIRECTS = 3
DEFAULT_TIMEOUT = 15.0
DEFAULT_MAX_BYTES = 2 * 1024 * 1024

# Hostname suffixes that never name a public https service.
_INTERNAL_SUFFIXES = (".local", ".internal", ".intranet", ".lan", ".home", ".corp")
_LOOPBACK_NAMES = {"localhost"}

Resolver = Callable[[str, int], Awaitable[list[str]]]


class SSRFError(ValueError):
    """Raised when a caller-chosen URL/path violates the SSRF policy."""


def hosted_mode_from_env() -> bool:
    """Mirror ManagedConfig.require_auth derivation for non-api callers."""
    raw = os.getenv("SUPER_CORTEX_REQUIRE_AUTH") or os.getenv("CORTEX_MANAGED_REQUIRE_AUTH")
    if raw:
        return raw.lower() in {"1", "true", "yes"}
    if os.getenv("RENDER"):
        return True
    public = os.getenv("CORTEX_MANAGED_PUBLIC_URL", "")
    host = (urlparse(public).hostname or "").lower()
    return public.startswith("https://") and host not in {"localhost", "127.0.0.1", "::1"}


def configured_workspace_dir(default: Path | str | None = None) -> Path:
    raw = os.getenv("SUPER_CORTEX_WORKSPACE_DIR") or os.getenv("CORTEX_WORKSPACE_DIR") or ""
    if raw.strip():
        return Path(raw.strip()).expanduser().resolve()
    if default is not None:
        return Path(default).expanduser().resolve()
    return (Path.home() / ".super-cortex").resolve()


# ---------------------------------------------------------------------------
# IP / host classification
# ---------------------------------------------------------------------------

def _embedded_ipv4(ip: ipaddress.IPv4Address | ipaddress.IPv6Address):
    """Unwrap IPv4 embedded in IPv6 (mapped / 6to4 / Teredo), else None."""
    if isinstance(ip, ipaddress.IPv6Address):
        for attr in ("ipv4_mapped", "sixtofour", "teredo"):
            embedded = getattr(ip, attr, None)
            if embedded is not None:
                # teredo returns (server, client); both must be checked by caller
                return embedded
    return None


def ip_is_blocked(ip_text: str) -> bool:
    """True unless the address is globally routable unicast."""
    try:
        ip = ipaddress.ip_address(ip_text.strip().strip("[]"))
    except ValueError:
        return True
    embedded = _embedded_ipv4(ip)
    if embedded is not None:
        parts = embedded if isinstance(embedded, tuple) else (embedded,)
        if any(ip_is_blocked(str(p)) for p in parts):
            return True
        # A mapped/6to4 wrapper around a public v4 is still not a normal
        # public endpoint for our purposes; block the wrapper form too.
        return True
    return not ip.is_global


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip().strip("[]"))
    except ValueError:
        return None


def is_loopback_host(host: str) -> bool:
    host = (host or "").strip().lower().rstrip(".")
    if host in _LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    ip = _literal_ip(host)
    if ip is None:
        return False
    embedded = _embedded_ipv4(ip)
    if embedded is not None:
        parts = embedded if isinstance(embedded, tuple) else (embedded,)
        return all(p.is_loopback for p in parts)
    return ip.is_loopback


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ValidatedUrl:
    url: str
    scheme: str
    host: str
    port: int
    loopback: bool


def validate_url_syntax(
    url: str,
    *,
    local_mode: bool,
    allow_http_loopback: bool = True,
) -> ValidatedUrl:
    """Scheme/host checks that need no DNS. Raises SSRFError."""
    raw = (url or "").strip()
    if not raw or any(c in raw for c in " \t\r\n\x00"):
        raise SSRFError("URL is required and must not contain whitespace")
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise SSRFError(f"URL scheme '{scheme or '(none)'}' is not allowed; use https")
    if parsed.username or parsed.password:
        raise SSRFError("URLs with embedded credentials are not allowed")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFError("URL must include a host")
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise SSRFError("URL port is invalid") from exc
    loopback = is_loopback_host(host)
    if loopback:
        if not local_mode:
            raise SSRFError("Loopback targets are not allowed in hosted mode")
        if scheme == "http" and not allow_http_loopback:
            raise SSRFError("Plain http is not allowed for this target")
        return ValidatedUrl(raw, scheme, host, port, True)
    if scheme != "https":
        raise SSRFError("Plain http to a public host is not allowed; use https")
    if host.endswith(_INTERNAL_SUFFIXES) or host.endswith(".localhost"):
        raise SSRFError(f"Internal hostname '{host}' is not allowed")
    ip = _literal_ip(host)
    if ip is not None and ip_is_blocked(host):
        raise SSRFError(f"Target IP {host} is not a public address")
    if ip is None and re.fullmatch(r"(0x[0-9a-f]+|[0-9]+(\.[0-9]+)*)", host):
        # inet_aton numeric forms (2130706433, 0x7f000001, 0177.0.0.1)
        # that ipaddress rejects but resolvers/connectors may honour.
        raise SSRFError(f"Numeric host form '{host}' is not allowed")
    return ValidatedUrl(raw, scheme, host, port, False)


async def _default_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    return sorted({str(info[4][0]) for info in infos})


async def validate_url(
    url: str,
    *,
    local_mode: bool,
    resolver: Resolver | None = None,
    allow_http_loopback: bool = True,
) -> ValidatedUrl:
    """Syntax + DNS: every resolved address must be public (or loopback
    in local mode). Raises SSRFError."""
    checked = validate_url_syntax(url, local_mode=local_mode, allow_http_loopback=allow_http_loopback)
    if checked.loopback:
        return checked
    if _literal_ip(checked.host) is not None:
        return checked  # already classified in syntax check
    resolve = resolver or _default_resolver
    try:
        addresses = await resolve(checked.host, checked.port)
    except SSRFError:
        raise
    except Exception as exc:
        raise SSRFError(f"Could not resolve host '{checked.host}'") from exc
    if not addresses:
        raise SSRFError(f"Could not resolve host '{checked.host}'")
    for addr in addresses:
        if ip_is_blocked(addr):
            raise SSRFError(
                f"Host '{checked.host}' resolves to non-public address {addr}; blocked"
            )
    return checked


def host_allowlisted(host: str, allowlist: Iterable[str] | None) -> bool:
    """Exact host or ``*.suffix`` entries; ``*`` allows any (operator opt-in)."""
    if allowlist is None:
        return True
    host = host.strip().lower().rstrip(".")
    for entry in allowlist:
        e = str(entry).strip().lower().rstrip(".")
        if not e:
            continue
        if e == "*" or e == host:
            return True
        if e.startswith("*.") and host.endswith(e[1:]) and host != e[2:]:
            return True
    return False


def allowlist_from_env(var: str, default: Iterable[str] | None = None) -> list[str] | None:
    raw = os.getenv(var, "").strip()
    if not raw:
        return list(default) if default is not None else None
    return [h.strip() for h in raw.split(",") if h.strip()]


def validate_provider_base_url(base_url: str, *, local_mode: bool = True) -> str:
    """Provider endpoints: https public, or loopback http/https (Ollama,
    local mode only — a hosted tenant must not point a provider, and its
    stored API key, at the server's loopback services).

    Empty is allowed (provider default applies). DNS is re-checked at call
    time before any API key is sent; literal private IPs fail here.
    """
    raw = (base_url or "").strip()
    if not raw:
        return ""
    validate_url_syntax(raw, local_mode=local_mode)
    return raw.rstrip("/")


# ---------------------------------------------------------------------------
# Guarded fetch
# ---------------------------------------------------------------------------

@dataclass
class GuardedResponse:
    status_code: int
    headers: dict[str, str]
    content: bytes
    url: str
    _encoding: str = field(default="utf-8", repr=False)

    @property
    def text(self) -> str:
        return self.content.decode(self._encoding or "utf-8", errors="replace")

    def json(self) -> Any:
        return _json.loads(self.text)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise SSRFError(f"Upstream returned HTTP {self.status_code} for {self.url}")


def _content_type_allowed(content_type: str, allowed: Iterable[str] | None) -> bool:
    if allowed is None:
        return True
    mime = (content_type or "").split(";")[0].strip().lower()
    if not mime:
        return False
    for entry in allowed:
        e = entry.strip().lower()
        if e.endswith("/*"):
            if mime.startswith(e[:-1]):
                return True
        elif mime == e:
            return True
    return False


async def safe_request(
    method: str,
    url: str,
    *,
    local_mode: bool,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    content: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
    allowed_content_types: Iterable[str] | None = None,
    max_redirects: int = MAX_REDIRECTS,
    allowed_hosts: Iterable[str] | None = None,
    resolver: Resolver | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> GuardedResponse:
    """Fetch a caller-chosen URL under the SSRF policy.

    Redirects (<= max_redirects) are re-validated hop by hop. The response
    body is capped at ``max_bytes``; exceeding it raises SSRFError instead
    of truncating silently.
    """
    allowed_types = list(allowed_content_types) if allowed_content_types is not None else None
    current_url = (url or "").strip()
    current_method = method.upper()
    current_headers = dict(headers or {})
    body_json = json_body
    body_content = content

    async with httpx.AsyncClient(
        follow_redirects=False,
        # Never route a validated target through an env-configured proxy:
        # the proxy would resolve/connect elsewhere, bypassing the checks.
        trust_env=False,
        timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
        transport=transport,
    ) as client:
        for hop in range(max_redirects + 1):
            checked = await validate_url(current_url, local_mode=local_mode, resolver=resolver)
            if not host_allowlisted(checked.host, allowed_hosts):
                raise SSRFError(f"Host '{checked.host}' is not on the allowlist for this endpoint")
            request_kwargs: dict[str, Any] = {"headers": current_headers}
            if params and hop == 0:
                request_kwargs["params"] = params
            if body_json is not None:
                request_kwargs["json"] = body_json
            elif body_content is not None:
                request_kwargs["content"] = body_content
            async with client.stream(current_method, current_url, **request_kwargs) as resp:
                if resp.status_code in {301, 302, 303, 307, 308}:
                    location = resp.headers.get("location", "").strip()
                    if not location:
                        raise SSRFError(f"Upstream redirect ({resp.status_code}) without a Location")
                    if hop >= max_redirects:
                        raise SSRFError(f"Too many redirects (max {max_redirects})")
                    next_url = urljoin(current_url, location)
                    # Re-validate before following: no redirect to private,
                    # loopback (hosted), internal, or http-downgraded targets.
                    next_checked = await validate_url(next_url, local_mode=local_mode, resolver=resolver)
                    if not host_allowlisted(next_checked.host, allowed_hosts):
                        raise SSRFError(
                            f"Redirect to host '{next_checked.host}' is not on the allowlist"
                        )
                    if next_checked.host != checked.host:
                        current_headers = {
                            k: v for k, v in current_headers.items()
                            if k.lower() not in {"authorization", "cookie", "x-api-key"}
                        }
                    if resp.status_code == 303 or (
                        resp.status_code in {301, 302} and current_method == "POST"
                    ):
                        current_method = "GET"
                        body_json = None
                        body_content = None
                    current_url = next_url
                    continue

                content_type = resp.headers.get("content-type", "")
                if not _content_type_allowed(content_type, allowed_types):
                    raise SSRFError(
                        f"Upstream content-type '{content_type or '(missing)'}' is not allowed here"
                    )
                declared = resp.headers.get("content-length", "").strip()
                if declared.isdigit() and int(declared) > max_bytes:
                    raise SSRFError(
                        f"Upstream response is {declared} bytes, over the {max_bytes}-byte cap"
                    )
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise SSRFError(f"Upstream response exceeded the {max_bytes}-byte cap")
                    chunks.append(chunk)
                return GuardedResponse(
                    status_code=resp.status_code,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    content=b"".join(chunks),
                    url=current_url,
                    _encoding=resp.encoding or "utf-8",
                )
    raise SSRFError(f"Too many redirects (max {max_redirects})")  # pragma: no cover


# ---------------------------------------------------------------------------
# Local-file policy
# ---------------------------------------------------------------------------

_SECRET_SUFFIXES = {
    ".env", ".pem", ".key", ".p12", ".pfx", ".keystore", ".jks",
    ".kdbx", ".sqlite", ".sqlite3", ".db", ".db-wal", ".db-shm",
}
_SECRET_NAMES = {
    ".env", "credentials", "credentials.json", "id_rsa", "id_ed25519",
    "id_ecdsa", "id_dsa", ".netrc", ".npmrc", ".pypirc", "secrets.json",
    "connectors_state.json", "provenance.db",
}
_SECRET_NAME_PARTS = ("secret", "credential", "private_key", "api_key", "access_token")


def is_secret_path(path: Path | str) -> bool:
    """Dotfiles (any component), secret names/extensions, key material."""
    p = Path(path)
    for part in p.parts:
        if part.startswith(".") and part not in {".", ".."}:
            return True
    name = p.name.lower()
    if name in _SECRET_NAMES or name.startswith(".env"):
        return True
    if p.suffix.lower() in _SECRET_SUFFIXES:
        return True
    if any(part in name for part in _SECRET_NAME_PARTS):
        return True
    return False


def resolve_workspace_file(
    raw_path: str,
    *,
    workspace_dir: Path | str,
    must_exist: bool = True,
) -> Path:
    """Resolve a caller-supplied path strictly inside the workspace dir.

    Relative paths are taken relative to the workspace. Symlinks are
    resolved before the containment check. Raises SSRFError on escape,
    dotfiles, or secret-bearing names.
    """
    raw = (raw_path or "").strip()
    if raw.startswith("file://"):
        raw = raw[len("file://"):]
    if not raw:
        raise SSRFError("path is required")
    workspace = Path(workspace_dir).expanduser().resolve()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = workspace / candidate
    resolved = candidate.resolve()
    if resolved != workspace and workspace not in resolved.parents:
        raise SSRFError("Path is outside the configured workspace directory")
    if is_secret_path(resolved.relative_to(workspace) if resolved != workspace else resolved.name):
        raise SSRFError("Dotfiles and secret-bearing files cannot be read through this endpoint")
    if must_exist and not resolved.is_file():
        raise SSRFError("File not found in the configured workspace directory")
    return resolved


def read_workspace_file(
    raw_path: str,
    *,
    workspace_dir: Path | str,
    max_bytes: int = 10 * 1024 * 1024,
) -> tuple[bytes, Path]:
    resolved = resolve_workspace_file(raw_path, workspace_dir=workspace_dir)
    size = resolved.stat().st_size
    if size > max_bytes:
        raise SSRFError(f"File is {size} bytes, over the {max_bytes}-byte preview cap")
    return resolved.read_bytes(), resolved
