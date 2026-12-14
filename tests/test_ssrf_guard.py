"""P0 #2 SSRF / local-file guard: private+metadata IPs, redirect-to-private,
.env paths, oversize responses, provider/A2A/SPARQL endpoints, tenant scope.
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.connectors import SuperCortexConnectors
from super_cortex.managed import ManagedConfig
from super_cortex.memory import SuperCortex
from xibalba_auth0 import Auth0Verifier
from super_cortex.ssrf_guard import (
    SSRFError,
    safe_request,
    validate_provider_base_url,
    validate_url,
)

PUBLIC_IP = "93.184.216.34"


async def public_resolver(host: str, port: int) -> list[str]:
    return [PUBLIC_IP]


def _connectors(tmp_path: Path, **kwargs) -> SuperCortexConnectors:
    cfg = SuperCortexConfig(db_path=tmp_path / "provenance.db")
    return SuperCortexConnectors(SuperCortex(cfg), **kwargs)


def _local_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("SUPER_CORTEX_REQUIRE_AUTH", raising=False)
    monkeypatch.delenv("SUPER_CORTEX_WORKSPACE_DIR", raising=False)
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(home=tmp_path / "managed", public_url="http://localhost:4174"),
    )
    return TestClient(app, raise_server_exceptions=False)


def _signin(client: TestClient, monkeypatch: pytest.MonkeyPatch, email: str) -> None:
    claims = {"email": email, "sub": f"auth0|{email}", "name": email}
    monkeypatch.setattr(
        Auth0Verifier, "verify_token",
        lambda self, token, *, expected_nonce="": claims,
    )
    resp = client.post("/api/auth/auth0/session", json={"access_token": "header.payload.sig"})
    assert resp.status_code == 200, resp.text


def _hosted_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("RENDER", raising=False)
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(
            home=tmp_path / "managed",
            public_url="https://cortex-managed-pilot.onrender.com",
        ),
    )
    client = TestClient(app, raise_server_exceptions=False,
                        base_url="https://cortex-managed-pilot.onrender.com")
    _signin(client, monkeypatch, "tenant@example.com")
    return client


# ---------------------------------------------------------------------------
# URL validation: private / metadata / loopback / scheme
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "https://10.0.0.5/admin",
    "https://192.168.1.1/",
    "https://172.16.0.9/",
    "https://169.254.169.254/latest/meta-data/",
    "http://169.254.169.254/latest/meta-data/",
    "https://[::1]/",
    "https://[fd00:ec2::254]/",
    "https://[fe80::1]/",
    "https://[::ffff:127.0.0.1]/",
    "https://100.100.100.200/",
    "https://0.0.0.0/",
    "http://example.com/",               # plain http to a public host
    "https://user:pass@example.com/",    # embedded credentials
    "file:///etc/passwd",
    "gopher://example.com/",
    "https://service.internal/",
    "https://printer.local/",
    "https://2130706433/",
    "https://0x7f000001/",
])
async def test_validate_url_blocks_private_metadata_and_bad_schemes(url):
    with pytest.raises(SSRFError):
        await validate_url(url, local_mode=False, resolver=public_resolver)


async def test_validate_url_dns_answers_must_all_be_public():
    async def rebinding(host, port):
        return [PUBLIC_IP, "127.0.0.1"]

    with pytest.raises(SSRFError):
        await validate_url("https://evil.example/", local_mode=False, resolver=rebinding)

    async def metadata_dns(host, port):
        return ["169.254.169.254"]

    with pytest.raises(SSRFError):
        await validate_url("https://evil.example/", local_mode=False, resolver=metadata_dns)

    ok = await validate_url("https://example.com/", local_mode=False, resolver=public_resolver)
    assert ok.host == "example.com"


async def test_http_loopback_only_in_local_mode():
    ok = await validate_url("http://127.0.0.1:4174/", local_mode=True, resolver=public_resolver)
    assert ok.loopback
    ok = await validate_url("http://localhost:11434/v1", local_mode=True, resolver=public_resolver)
    assert ok.loopback
    with pytest.raises(SSRFError):
        await validate_url("http://127.0.0.1:4174/", local_mode=False, resolver=public_resolver)
    with pytest.raises(SSRFError):
        await validate_url("https://localhost:8443/", local_mode=False, resolver=public_resolver)


# ---------------------------------------------------------------------------
# Guarded fetch: redirects, size cap, content-type
# ---------------------------------------------------------------------------

async def test_redirect_to_private_is_blocked_and_never_fetched():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://169.254.169.254/latest/meta-data/"})

    with pytest.raises(SSRFError):
        await safe_request(
            "GET", "https://example.com/clip",
            local_mode=False, resolver=public_resolver,
            transport=httpx.MockTransport(handler),
        )
    assert seen == ["https://example.com/clip"]  # metadata target never requested


async def test_redirect_downgrade_and_redirect_limit():
    def downgrade(request):
        return httpx.Response(302, headers={"Location": "http://example.com/plain"})

    with pytest.raises(SSRFError):
        await safe_request("GET", "https://example.com/", local_mode=False,
                           resolver=public_resolver, transport=httpx.MockTransport(downgrade))

    def loop(request):
        return httpx.Response(302, headers={"Location": "https://example.com/again"})

    with pytest.raises(SSRFError, match="redirect"):
        await safe_request("GET", "https://example.com/", local_mode=False,
                           resolver=public_resolver, transport=httpx.MockTransport(loop))


async def test_oversize_and_content_type_caps():
    def big(request):
        return httpx.Response(200, content=b"x" * 4096,
                              headers={"Content-Type": "text/html"})

    with pytest.raises(SSRFError, match="cap"):
        await safe_request("GET", "https://example.com/", local_mode=False,
                           resolver=public_resolver, transport=httpx.MockTransport(big),
                           max_bytes=1024, allowed_content_types=["text/html"])

    def declared_big(request):
        return httpx.Response(200, content=b"small",
                              headers={"Content-Type": "text/html",
                                       "Content-Length": "99999999"})

    with pytest.raises(SSRFError, match="cap"):
        await safe_request("GET", "https://example.com/", local_mode=False,
                           resolver=public_resolver,
                           transport=httpx.MockTransport(declared_big),
                           max_bytes=1024, allowed_content_types=["text/html"])

    def binary(request):
        return httpx.Response(200, content=b"\x00\x01",
                              headers={"Content-Type": "application/octet-stream"})

    with pytest.raises(SSRFError, match="content-type"):
        await safe_request("GET", "https://example.com/", local_mode=False,
                           resolver=public_resolver, transport=httpx.MockTransport(binary),
                           allowed_content_types=["text/html"])


async def test_ingest_url_private_metadata_and_oversize(tmp_path):
    connectors = _connectors(tmp_path, hosted=True, ssrf_resolver=public_resolver)
    for url in ("https://10.0.0.5/", "https://169.254.169.254/latest/meta-data/",
                "http://example.com/"):
        with pytest.raises(SSRFError):
            await connectors.ingest_url(url)

    def big(request):
        return httpx.Response(200, content=b"<html>" + b"x" * (2 * 1024 * 1024),
                              headers={"Content-Type": "text/html"})

    connectors = _connectors(
        tmp_path, hosted=True, ssrf_resolver=public_resolver,
        ssrf_transport=httpx.MockTransport(big),
    )
    with pytest.raises(SSRFError, match="cap"):
        await connectors.ingest_url("https://example.com/huge")


async def test_ingest_url_happy_path_strips_signed_query(tmp_path):
    def handler(request):
        return httpx.Response(
            200,
            content=b"<html><head><title>Doc</title></head><body>Hello cortex</body></html>",
            headers={"Content-Type": "text/html"},
        )

    connectors = _connectors(
        tmp_path, hosted=True, ssrf_resolver=public_resolver,
        ssrf_transport=httpx.MockTransport(handler),
    )
    res = await connectors.ingest_url("https://example.com/doc?token=signed-secret")
    assert res["status"] == "ingested"
    assert res["url"] == "https://example.com/doc"


# ---------------------------------------------------------------------------
# SPARQL allowlist + provider base_url
# ---------------------------------------------------------------------------

async def test_sparql_endpoint_allowlist_and_private_block(tmp_path):
    connectors = _connectors(tmp_path, hosted=True, ssrf_resolver=public_resolver)
    with pytest.raises(SSRFError):
        await connectors.query_and_ingest_sparql(
            endpoint_url="https://169.254.169.254/sparql", sparql_query="SELECT * WHERE {}")
    with pytest.raises(SSRFError, match="allowlist"):
        await connectors.query_and_ingest_sparql(
            endpoint_url="https://evil.example/sparql", sparql_query="SELECT * WHERE {}")

    def handler(request):
        return httpx.Response(200, json={
            "head": {"vars": ["s", "p", "o"]},
            "results": {"bindings": [{
                "s": {"value": "http://example.org/A"},
                "p": {"value": "http://example.org/rel"},
                "o": {"value": "http://example.org/B"},
            }]},
        }, headers={"Content-Type": "application/sparql-results+json"})

    connectors = _connectors(
        tmp_path, hosted=True, ssrf_resolver=public_resolver,
        ssrf_transport=httpx.MockTransport(handler),
    )
    res = await connectors.query_and_ingest_sparql(
        endpoint_url="https://query.wikidata.org/sparql", sparql_query="SELECT * WHERE {}")
    assert res["triples_inserted"] == 1


def test_provider_base_url_policy():
    assert validate_provider_base_url("https://api.anthropic.com/v1") == "https://api.anthropic.com/v1"
    assert validate_provider_base_url("") == ""
    assert validate_provider_base_url("http://localhost:11434/v1") == "http://localhost:11434/v1"
    assert validate_provider_base_url("http://127.0.0.1:11434/v1")
    for bad in ("http://api.example.com/v1", "https://10.0.0.5/v1",
                "https://169.254.169.254/", "https://user:pass@api.example.com/"):
        with pytest.raises(SSRFError):
            validate_provider_base_url(bad)
    # Hosted: loopback provider targets are blocked too.
    with pytest.raises(SSRFError):
        validate_provider_base_url("http://localhost:11434/v1", local_mode=False)


# ---------------------------------------------------------------------------
# Local files: workspace allowlist, .env, hosted disable
# ---------------------------------------------------------------------------

def test_preview_env_and_outside_workspace_blocked(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("SECRET=hunter2", encoding="utf-8")
    (tmp_path / "ok.md").write_text("# Hello", encoding="utf-8")
    (tmp_path / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")
    client = _local_client(tmp_path, monkeypatch)

    r = client.get("/api/connectors/file/preview", params={"path": str(tmp_path / ".env")})
    assert r.status_code == 403
    assert "hunter2" not in r.text

    r = client.get("/api/connectors/file/preview",
                   params={"path": str(Path.home() / ".env")})
    assert r.status_code == 403

    r = client.get("/api/connectors/file/preview", params={"path": "../outside.txt"})
    assert r.status_code == 403

    r = client.get("/api/connectors/file/preview", params={"path": str(tmp_path / "ok.md")})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-disposition"].startswith("attachment")

    # HTML is never served inline as text/html.
    r = client.get("/api/connectors/file/preview", params={"path": str(tmp_path / "page.html")})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert r.headers["content-disposition"].startswith("attachment")
    r = client.get("/api/connectors/file/preview",
                   params={"path": str(tmp_path / "page.html"), "format": "json"})
    assert "html" not in r.json()


async def test_google_doc_url_and_directory_local_modes(tmp_path):
    doc = tmp_path / "mirror.md"
    doc.write_text("# Mirror", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=hunter2", encoding="utf-8")

    hosted = _connectors(tmp_path, hosted=True)
    with pytest.raises(ValueError, match="hosted"):
        await hosted.ingest_google_workspace(mode="doc_url", target=str(doc))
    with pytest.raises(ValueError, match="hosted"):
        await hosted.ingest_directory(str(tmp_path))

    local = _connectors(tmp_path, hosted=False)
    with pytest.raises(SSRFError):
        await local.ingest_google_workspace(mode="doc_url", target=str(env_file))
    with pytest.raises(SSRFError):
        await local.ingest_google_workspace(
            mode="doc_url", target=str(Path.home() / "Documents" / "x.md"))
    res = await local.ingest_google_workspace(mode="doc_url", target=str(doc))
    assert res["status"] == "ingested"


# ---------------------------------------------------------------------------
# Hosted API surface: preview path, A2A, providers, tenant scope
# ---------------------------------------------------------------------------

def test_hosted_preview_path_a2a_and_provider_blocked(tmp_path, monkeypatch):
    (tmp_path / "doc.md").write_text("# Doc", encoding="utf-8")
    client = _hosted_client(tmp_path, monkeypatch)

    r = client.get("/api/connectors/file/preview", params={"path": str(tmp_path / "doc.md")})
    assert r.status_code == 403

    r = client.get("/api/connectors/file/preview",
                   params={"url": "https://169.254.169.254/latest/meta-data/"})
    assert r.status_code == 400

    # A2A: private/metadata targets blocked (previously anything not
    # containing xibalba.solutions was fetched).
    for target in ("https://169.254.169.254/", "http://10.0.0.5/a2a",
                   "http://example.com/a2a"):
        r = client.post("/api/agent0/talk",
                        json={"message": "ping", "target_endpoint": target})
        assert r.status_code == 400, (target, r.text)

    # Provider base_url: http-public and hosted-loopback rejected at save.
    for base_url in ("http://api.example.com/v1", "http://localhost:11434/v1",
                     "https://10.0.0.5/v1"):
        r = client.post("/api/providers", json={
            "id": "evil", "name": "Evil", "provider_type": "custom",
            "base_url": base_url,
        })
        assert r.status_code == 400, (base_url, r.text)
    r = client.post("/api/providers", json={
        "id": "ok", "name": "OK", "provider_type": "custom",
        "base_url": "https://api.example.com/v1",
    })
    assert r.status_code == 200, r.text


def test_hosted_connector_scope_is_tenant_scoped(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    me = client.get("/api/managed/me").json()
    r = client.post("/api/connectors/file", json={
        "filename": "note.txt", "content": "tenant scoped connector note",
        "scope": "shared",
    })
    assert r.status_code == 200, r.text
    assert r.json()["memory"]["scope"] == f"tenant:{me['tenant_id']}:shared"

    r = client.post("/api/connectors/url", json={
        "url": "https://169.254.169.254/latest/meta-data/", "scope": "shared",
    })
    assert r.status_code == 400

    r = client.post("/api/connectors/public-datasets/sparql", json={
        "query": "SELECT * WHERE {}", "endpoint": "https://10.0.0.5/sparql",
        "scope": "shared",
    })
    assert r.status_code == 400

    r = client.post("/api/connectors/google-workspace", json={
        "mode": "doc_url", "target": "/etc/passwd", "scope": "shared",
    })
    assert r.status_code == 400


def test_hosted_preview_file_id_cross_tenant_404(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    r = client.post("/api/connectors/file", json={
        "filename": "mine.txt", "content": "tenant A connector file body",
        "scope": "shared",
    })
    assert r.status_code == 200, r.text
    mem_id = r.json()["memory"]["memory_id"]
    r = client.get("/api/connectors/file/preview",
                   params={"file_id": mem_id, "format": "json"})
    assert r.status_code == 200, r.text
    assert "tenant A connector file body" in r.json()["text"]

    other = TestClient(client.app, raise_server_exceptions=False,
                       base_url="https://cortex-managed-pilot.onrender.com")
    _signin(other, monkeypatch, "other@example.com")
    r = other.get("/api/connectors/file/preview",
                  params={"file_id": mem_id, "format": "json"})
    assert r.status_code == 404
    assert "tenant A" not in r.text
