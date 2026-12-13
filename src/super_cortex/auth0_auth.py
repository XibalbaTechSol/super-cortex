"""Auth0 ID/Access-token verification and authorization URL generation for Super-Cortex."""
from __future__ import annotations

import hmac
import json
import logging
import os
from typing import Any
import urllib.parse
import urllib.request

import jwt
from jwt.jwks_client import PyJWKClient

logger = logging.getLogger(__name__)

DEFAULT_AUTH0_DOMAIN = "dev-xibalba-solutions.us.auth0.com"
DEFAULT_AUTH0_CLIENT_ID = "PK3wrtR5kJT9sAXfcQRYaJvsH0KfQw9r"
SUPPORTED_PROVIDERS = ("google", "github", "auth0")


class Auth0Error(RuntimeError):
    """Raised when Auth0 token verification or authorization fails."""


class Auth0Verifier:
    def __init__(
        self,
        domain: str | None = None,
        *,
        client_id: str | None = None,
        audience: str | None = None,
        jwks_client: PyJWKClient | None = None,
    ) -> None:
        raw_domain = domain if domain is not None else os.getenv("AUTH0_DOMAIN", DEFAULT_AUTH0_DOMAIN)
        self.domain = raw_domain.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        self.client_id = (client_id if client_id is not None else os.getenv("AUTH0_CLIENT_ID", DEFAULT_AUTH0_CLIENT_ID)).strip()
        self.audience = (audience if audience is not None else os.getenv("AUTH0_AUDIENCE", "")).strip() or None
        self.configured = bool(self.domain and self.client_id)
        self.issuer = f"https://{self.domain}/" if self.domain else ""
        allowed_audiences = [self.client_id]
        if self.audience and self.audience not in allowed_audiences:
            allowed_audiences.append(self.audience)
        if self.issuer:
            userinfo_aud = f"{self.issuer}userinfo"
            if userinfo_aud not in allowed_audiences:
                allowed_audiences.append(userinfo_aud)
        self.expected_audience = self.client_id or self.audience
        self.expected_audiences = [a for a in allowed_audiences if a]
        self.jwks_url = f"{self.issuer}.well-known/jwks.json" if self.issuer else ""
        self._jwks_client = jwks_client or (PyJWKClient(self.jwks_url, timeout=10) if self.jwks_url else None)

    def get_authorization_url(
        self,
        provider: str = "google",
        redirect_to: str = "",
        nonce: str = "",
        state: str = "",
        code_challenge: str = "",
    ) -> str:
        """Authorization-code + PKCE URL (no implicit tokens in the fragment).

        `redirect_to` is the server callback URI; the caller must have
        validated any post-login redirect separately and stored state/nonce/
        verifier server-side. The callback URI must be in the Auth0
        application's Allowed Callback URLs.
        """
        if not self.configured:
            raise Auth0Error("Auth0 domain and client_id must be configured")
        if not state or not nonce or not code_challenge:
            raise Auth0Error("Auth0 authorization requires state, nonce and PKCE challenge")
        provider_norm = provider.strip().lower()
        params: dict[str, str] = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": redirect_to.strip(),
            "scope": "openid profile email",
            "nonce": nonce,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        if self.audience:
            params["audience"] = self.audience
        if provider_norm == "google":
            params["connection"] = "google-oauth2"
        elif provider_norm == "github":
            params["connection"] = "github"
        return f"https://{self.domain}/authorize?{urllib.parse.urlencode(params)}"

    def exchange_code(
        self,
        code: str,
        *,
        redirect_uri: str,
        code_verifier: str,
        expected_nonce: str = "",
    ) -> dict[str, Any]:
        """Exchange an authorization code at Auth0's token endpoint and
        return verified ID-token claims (nonce checked when expected)."""
        if not self.configured:
            raise Auth0Error("Auth0 is not configured")
        data: dict[str, str] = {
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
        client_secret = os.getenv("AUTH0_CLIENT_SECRET", "").strip()
        if client_secret:
            data["client_secret"] = client_secret
        req = urllib.request.Request(
            f"https://{self.domain}/oauth/token",
            data=urllib.parse.urlencode(data).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read(65536).decode("utf-8"))
        except Exception as exc:
            raise Auth0Error(f"Auth0 code exchange failed: {exc}") from exc
        id_token = str(payload.get("id_token") or "")
        if not id_token:
            raise Auth0Error("Auth0 code exchange returned no id_token")
        claims = self.verify_token(id_token)
        if expected_nonce:
            presented = str(claims.get("nonce") or "")
            if not presented or not hmac.compare_digest(presented, expected_nonce):
                raise Auth0Error("Auth0 ID token nonce mismatch")
        return claims

    def verify_token(self, token: str, *, expected_nonce: str = "") -> dict[str, Any]:
        if not self.configured or self._jwks_client is None:
            raise Auth0Error("Auth0 is not configured")
        cleaned = token.strip()
        if not cleaned:
            raise Auth0Error("Missing access or ID token")
        if len(cleaned) > 16384:
            raise Auth0Error("Auth0 token exceeds maximum allowed size")

        try:
            signing_key = self._jwks_client.get_signing_key_from_jwt(cleaned)
            decode_options: dict[str, Any] = {"require": ["exp", "iat", "sub", "iss"]}
            decode_kwargs: dict[str, Any] = {
                "algorithms": ["RS256"],
                "issuer": self.issuer,
                "options": decode_options,
            }
            if self.expected_audiences:
                decode_options["require"].append("aud")
                decode_kwargs["audience"] = self.expected_audiences
            else:
                decode_options["verify_aud"] = False

            claims = jwt.decode(cleaned, signing_key.key, **decode_kwargs)
            if expected_nonce:
                presented = str(claims.get("nonce") or "")
                if not presented or not hmac.compare_digest(presented, expected_nonce):
                    raise Auth0Error("Auth0 ID token nonce mismatch")
            return claims
        except Exception as exc:
            logger.warning("Auth0 JWT verification failed: %s", exc)
            raise Auth0Error(f"Invalid or expired Auth0 token: {exc}") from exc
