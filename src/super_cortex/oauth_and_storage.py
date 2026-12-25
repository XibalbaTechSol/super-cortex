"""Google & GitHub OAuth 2.0 PKCE providers."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .secrets_at_rest import (
    SNAPSHOT_KEY_ENV,
    SecretDecryptionError,
    SecretKeyMissing,
    decrypt_bytes,
    encrypt_bytes,
    is_encrypted_text,
    parse_key_material,
    resolve_key,
    write_private_bytes,
)

log = logging.getLogger(__name__)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


def generate_pkce() -> tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, code_challenge) using S256."""
    verifier = _b64url_encode(secrets.token_bytes(32))
    challenge = _b64url_encode(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def sign_oauth_state(
    payload: dict[str, Any],
    secret: str,
    *,
    ttl_seconds: int = 600,
) -> str:
    """Create an HMAC-SHA256 signed OAuth state token with embedded expiration.

    The payload is readable by anyone holding the state (it is signed, not
    encrypted): never put a PKCE verifier or other secret in it. Callers
    store secrets server-side (OAuthFlowStore) and reference them by an
    opaque flow id. A signing secret is required — there is no fallback.
    """
    if not secret:
        raise ValueError("OAuth state signing secret is required")
    now = int(time.time())
    body = {
        **payload,
        "iat": now,
        "exp": now + ttl_seconds,
        "nonce": secrets.token_hex(8),
    }
    encoded_body = _b64url_encode(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    key = secret.encode("utf-8")
    sig = _b64url_encode(hmac.new(key, encoded_body.encode("ascii"), hashlib.sha256).digest())
    return f"{encoded_body}.{sig}"


def verify_oauth_state(token: str, secret: str) -> dict[str, Any]:
    """Verify an HMAC-SHA256 signed OAuth state token and return its decoded payload."""
    if not secret:
        raise ValueError("OAuth state signing secret is required")
    if not token or "." not in token:
        raise ValueError("Invalid OAuth state format")
    encoded_body, sig = token.split(".", 1)
    key = secret.encode("utf-8")
    expected_sig = _b64url_encode(hmac.new(key, encoded_body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected_sig):
        raise ValueError("OAuth state signature verification failed")
    payload = json.loads(_b64url_decode(encoded_body).decode("utf-8"))
    if int(payload.get("exp", 0)) < int(time.time()):
        raise ValueError("OAuth state token has expired")
    return payload


class OAuthFlowStore:
    """Server-side, single-use store for in-flight OAuth flows.

    Holds the PKCE verifier, nonce and validated redirect target keyed by an
    opaque flow id; only the flow id travels in the signed `state`. Entries
    expire (default 10 min), are consumed on first use, and the store is
    size-bounded. In-process only: a multi-instance deployment needs sticky
    sessions or a shared store (documented residual).
    """

    def __init__(self, *, ttl_seconds: int = 600, max_entries: int = 1000) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._flows: dict[str, dict[str, Any]] = {}

    def _prune(self, now: float) -> None:
        expired = [fid for fid, flow in self._flows.items() if flow["expires_at"] <= now]
        for fid in expired:
            self._flows.pop(fid, None)
        while len(self._flows) >= self._max:
            oldest = min(self._flows, key=lambda fid: self._flows[fid]["created_at"])
            self._flows.pop(oldest, None)

    def create(self, flow: dict[str, Any]) -> str:
        now = time.time()
        self._prune(now)
        flow_id = secrets.token_urlsafe(24)
        self._flows[flow_id] = {**flow, "created_at": now, "expires_at": now + self._ttl}
        return flow_id

    def pop(self, flow_id: str) -> dict[str, Any] | None:
        """Consume a flow exactly once; None if unknown/expired/replayed."""
        flow = self._flows.pop(str(flow_id or ""), None)
        if flow is None or flow["expires_at"] <= time.time():
            return None
        return flow

    def peek(self, flow_id: str) -> dict[str, Any] | None:
        flow = self._flows.get(str(flow_id or ""))
        if flow is None or flow["expires_at"] <= time.time():
            return None
        return flow


@dataclass(frozen=True)
class OAuthProfile:
    provider: str
    provider_user_id: str
    email: str
    display_name: str
    avatar_url: str = ""
    email_verified: bool = True


class GoogleOAuthProvider:
    AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

    def __init__(self, client_id: str, client_secret: str, redirect_uri: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def build_authorize_url(
        self, state: str, code_challenge: str | None = None, nonce: str | None = None,
    ) -> str:
        params: dict[str, str] = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "access_type": "online",
            "prompt": "select_account",
        }
        if nonce:
            params["nonce"] = nonce
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return f"{self.AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"

    def exchange_code_for_profile(self, code: str, code_verifier: str | None = None) -> OAuthProfile:
        data: dict[str, str] = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": self.redirect_uri,
        }
        if code_verifier:
            data["code_verifier"] = code_verifier
        req = urllib.request.Request(
            self.TOKEN_URL,
            data=urllib.parse.urlencode(data).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            token_payload = json.loads(resp.read().decode("utf-8"))
        access_token = token_payload.get("access_token")
        if not access_token:
            raise RuntimeError("Google OAuth token exchange returned no access_token")

        info_req = urllib.request.Request(
            self.USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            method="GET",
        )
        with urllib.request.urlopen(info_req, timeout=15) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        email = str(info.get("email") or "").strip().lower()
        if not email:
            raise RuntimeError("Google OAuth userinfo did not return an email address")
        return OAuthProfile(
            provider="google",
            provider_user_id=str(info.get("sub") or email),
            email=email,
            display_name=str(info.get("name") or email.split("@")[0]),
            avatar_url=str(info.get("picture") or ""),
            email_verified=bool(info.get("email_verified", True)),
        )


class GitHubOAuthProvider:
    AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
    TOKEN_URL = "https://github.com/login/oauth/access_token"
    USER_URL = "https://api.github.com/user"
    EMAILS_URL = "https://api.github.com/user/emails"

    def __init__(self, client_id: str, client_secret: str, redirect_uri: str) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def build_authorize_url(self, state: str, code_challenge: str | None = None) -> str:
        params: dict[str, str] = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": "read:user user:email",
            "state": state,
        }
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return f"{self.AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"

    def exchange_code_for_profile(self, code: str, code_verifier: str | None = None) -> OAuthProfile:
        data: dict[str, str] = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "redirect_uri": self.redirect_uri,
        }
        if code_verifier:
            data["code_verifier"] = code_verifier
        req = urllib.request.Request(
            self.TOKEN_URL,
            data=urllib.parse.urlencode(data).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            token_payload = json.loads(resp.read().decode("utf-8"))
        access_token = token_payload.get("access_token")
        if not access_token:
            raise RuntimeError("GitHub OAuth token exchange returned no access_token")

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "Super-Cortex-OAuth/1.0",
        }
        user_req = urllib.request.Request(self.USER_URL, headers=headers, method="GET")
        with urllib.request.urlopen(user_req, timeout=15) as resp:
            user = json.loads(resp.read().decode("utf-8"))

        email = str(user.get("email") or "").strip().lower()
        verified = True
        if not email:
            emails_req = urllib.request.Request(self.EMAILS_URL, headers=headers, method="GET")
            with urllib.request.urlopen(emails_req, timeout=15) as resp:
                emails = json.loads(resp.read().decode("utf-8"))
            primary = next(
                (item for item in emails if item.get("primary") and item.get("verified")),
                next((item for item in emails if item.get("verified")), None),
            )
            if primary:
                email = str(primary.get("email") or "").strip().lower()
                verified = bool(primary.get("verified", True))
        if not email:
            raise RuntimeError("GitHub OAuth account has no verified email address")

        return OAuthProfile(
            provider="github",
            provider_user_id=str(user.get("id") or user.get("login") or email),
            email=email,
            display_name=str(user.get("name") or user.get("login") or email.split("@")[0]),
            avatar_url=str(user.get("avatar_url") or ""),
            email_verified=verified,
        )


SUPPORTED_OAUTH_PROVIDERS = ("google", "github")
