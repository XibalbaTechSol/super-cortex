"""OAuth sign-in must end with a session cookie, not a server error.

Regression: the session exchange and the OAuth callback both called an
undefined `_attach_session_cookie`, so every Google/GitHub sign-in returned
500 and the viewer fell back to the landing page. Auth0 is now the only
identity broker.
"""

from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import SESSION_COOKIE_NAME, create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.managed import ManagedConfig
from xibalba_auth0 import Auth0Verifier


def _client(tmp_path: Path) -> TestClient:
    cfg = SuperCortexConfig(db_path=tmp_path / "provenance.db")
    app = create_app(config=cfg, managed_config=ManagedConfig(home=tmp_path / "managed"))
    return TestClient(app, raise_server_exceptions=False)


def test_auth0_session_exchange_sets_cookie_and_signs_in(tmp_path: Path, monkeypatch) -> None:
    claims = {"email": "ada@example.com", "sub": "auth0|ada-1",
              "user_metadata": {"full_name": "Ada"}, "app_metadata": {"provider": "google"}}
    monkeypatch.setattr(Auth0Verifier, "verify_token", lambda self, token, *, expected_nonce="": claims)
    client = _client(tmp_path)

    r = client.post("/api/managed/auth/auth0/session", json={"access_token": "header.payload.sig"})
    assert r.status_code == 200, r.text
    assert SESSION_COOKIE_NAME in r.cookies
    me = client.get("/api/managed/me?strict_auth=1")
    assert me.status_code == 200 and me.json()["account"]["email"] == "ada@example.com"


def test_oauth_callback_returns_fragment_token_and_cookie(tmp_path: Path, monkeypatch) -> None:
    from urllib.parse import parse_qs, urlparse

    monkeypatch.setenv("SUPER_CORTEX_OAUTH_STATE_SECRET", "test-oauth-state-secret-0123456789abcdef")
    claims = {"email": "jacob.v.universe@gmail.com", "sub": "google-oauth2|jacob-1",
              "email_verified": True, "name": "Jacob"}
    monkeypatch.setattr(
        Auth0Verifier,
        "exchange_code",
        lambda self, code, *, redirect_uri, code_verifier, expected_nonce="": claims,
    )
    client = _client(tmp_path)

    auth = client.get("/api/managed/oauth/google/authorize?json=1&redirect_to=/auth")
    assert auth.status_code == 200, auth.text
    state = auth.json()["state"]

    cb = client.get(
        f"/api/managed/oauth/auth0/callback?code=fake-code&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302, cb.text
    assert SESSION_COOKIE_NAME in cb.cookies
    parsed = urlparse(cb.headers["location"])
    assert parse_qs(parsed.query).get("auth0") == ["complete"]
    frag_token = parse_qs(parsed.fragment).get("token", [""])[0]
    assert frag_token

    # Verify the fragment token works as a Bearer credential with no cookies.
    bearer_client = _client(tmp_path)
    me = bearer_client.get(
        "/api/managed/me?strict_auth=1",
        headers={"Authorization": f"Bearer {frag_token}"},
    )
    assert me.status_code == 200, me.text
    assert me.json()["account"]["email"] == "jacob.v.universe@gmail.com"
