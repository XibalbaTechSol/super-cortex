from __future__ import annotations

import pytest

from xibalba_auth0 import Auth0Error, Auth0Verifier


def test_auth0_verifier_builds_google_and_github_urls() -> None:
    verifier = Auth0Verifier("dev-17fzdbemoh2eupfy.us.auth0.com", client_id="client_123")
    assert verifier.configured is True
    assert verifier.issuer == "https://dev-17fzdbemoh2eupfy.us.auth0.com/"

    google_url = verifier.get_authorization_url(
        "google", "https://cortex-managed-pilot.onrender.com/api/managed/oauth/auth0/callback",
        nonce="n1", state="state-1", code_challenge="challenge-1")
    assert "https://dev-17fzdbemoh2eupfy.us.auth0.com/authorize?" in google_url
    assert "connection=google-oauth2" in google_url
    # Authorization-code + PKCE only: no implicit tokens in the fragment.
    assert "response_type=code" in google_url
    assert "token" not in google_url.split("response_type=")[1].split("&")[0]
    assert "code_challenge=challenge-1" in google_url
    assert "code_challenge_method=S256" in google_url
    assert "state=state-1" in google_url
    assert "nonce=n1" in google_url
    assert "client_id=client_123" in google_url

    github_url = verifier.get_authorization_url(
        "github", "https://cortex-managed-pilot.onrender.com/api/managed/oauth/auth0/callback",
        nonce="n2", state="state-2", code_challenge="challenge-2")
    assert "connection=github" in github_url
    assert "response_type=code" in github_url

    # Provider "auth0" pins no connection: Universal Login then offers the
    # hosted email/password database connection (plus any enabled social
    # connections). This is the email sign-in path used by every UI.
    email_url = verifier.get_authorization_url(
        "auth0", "https://cortex-managed-pilot.onrender.com/api/managed/oauth/auth0/callback",
        nonce="n3", state="state-3", code_challenge="challenge-3")
    assert "connection=" not in email_url
    assert "response_type=code" in email_url


def test_auth0_verifier_rejects_empty_token() -> None:
    verifier = Auth0Verifier("dev-17fzdbemoh2eupfy.us.auth0.com", client_id="client_123")
    with pytest.raises(Auth0Error):
        verifier.verify_token("")
