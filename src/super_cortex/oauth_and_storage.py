"""Google & GitHub OAuth 2.0 PKCE providers and Render/MongoDB GridFS snapshot sync."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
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


class SnapshotObjectStore:
    """Minimal durable object store for encrypted SQLite snapshots."""

    backend_name = "none"

    def put(self, object_key: str, data: bytes, content_type: str) -> None:  # pragma: no cover
        raise NotImplementedError

    def get(self, object_key: str) -> bytes | None:  # pragma: no cover
        raise NotImplementedError


class LocalDirObjectStore(SnapshotObjectStore):
    """Filesystem snapshot store (local dev and single-disk deployments)."""

    backend_name = "local_snapshot_dir"

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def put(self, object_key: str, data: bytes, content_type: str) -> None:
        write_private_bytes(self.directory / object_key, data)

    def get(self, object_key: str) -> bytes | None:
        target = self.directory / object_key
        return target.read_bytes() if target.exists() else None


class MongoGridFSObjectStore(SnapshotObjectStore):
    """MongoDB Atlas GridFS snapshot store (durable hosted persistence)."""

    backend_name = "mongodb_gridfs"

    def __init__(
        self,
        *,
        uri: str | None = None,
        db_name: str | None = None,
        bucket: str | None = None,
        client: Any = None,
    ) -> None:
        import gridfs
        from pymongo import MongoClient

        resolved_uri = uri or os.getenv("MONGODB_URI", "")
        if not resolved_uri:
            raise ValueError("MONGODB_URI is required for MongoDB snapshot storage")
        self._client = client or MongoClient(
            resolved_uri,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            appname="super-cortex-snapshots",
        )
        self._db = self._client[
            db_name or os.getenv("MONGODB_DB_NAME") or "super_cortex"
        ]
        self._fs = gridfs.GridFS(
            self._db,
            collection=bucket or os.getenv("SUPER_CORTEX_SNAPSHOT_BUCKET", "snapshots"),
        )

    def put(self, object_key: str, data: bytes, content_type: str) -> None:
        for existing in self._fs.find({"filename": object_key}):
            self._fs.delete(existing._id)
        self._fs.put(data, filename=object_key, content_type=content_type)

    def get(self, object_key: str) -> bytes | None:
        latest = self._fs.find_one({"filename": object_key}, sort=[("uploadDate", -1)])
        if latest is None:
            return None
        return latest.read()


class SnapshotSync:
    """Encrypted SQLite snapshot sync (MongoDB GridFS or local directory).

    P0#3: the DB is encrypted client-side with AES-256-GCM
    (``SUPER_CORTEX_SNAPSHOT_KEY``; fail-closed in hosted mode, local-dev
    key-file fallback otherwise) before it leaves the process. A manifest
    (sizes + SHA-256 of plaintext and ciphertext) is HMAC-SHA256 signed
    with a key derived from the snapshot key and verified *before* restore
    touches the live DB; tampered/missing manifest or ciphertext is
    rejected. Legacy plaintext snapshots (no manifest) are rejected by
    design: take a fresh backup after setting the key.
    """

    MANIFEST_SUFFIX = ".manifest.json"

    def __init__(
        self,
        *,
        object_store: SnapshotObjectStore | None = None,
        snapshot_dir: Path | None = None,
        encryption_key: bytes | str | None = None,
        hosted: bool | None = None,
    ) -> None:
        default_snap_dir = os.getenv("SUPER_CORTEX_SNAPSHOT_DIR")
        resolved_dir = Path(default_snap_dir) if default_snap_dir else snapshot_dir
        if object_store is not None:
            self._object_store = object_store
        elif resolved_dir is not None:
            self._object_store = LocalDirObjectStore(resolved_dir)
        elif os.getenv("MONGODB_URI"):
            self._object_store = MongoGridFSObjectStore()
        else:
            self._object_store = None
        self.snapshot_dir = resolved_dir
        self._encryption_key = encryption_key
        self._hosted = hosted

    @property
    def enabled(self) -> bool:
        return self._object_store is not None

    def _key(self, db_path: Path) -> bytes:
        if isinstance(self._encryption_key, bytes):
            if len(self._encryption_key) != 32:
                raise SecretKeyMissing("snapshot encryption key must be 32 bytes")
            return self._encryption_key
        if isinstance(self._encryption_key, str) and self._encryption_key.strip():
            return parse_key_material(self._encryption_key, SNAPSHOT_KEY_ENV)
        return resolve_key(
            SNAPSHOT_KEY_ENV,
            hosted=self._hosted,
            local_key_path=Path(db_path).parent / ".local-secret-key",
        )

    @staticmethod
    def _validate_snapshot_key(snapshot_key: str) -> str:
        key = (snapshot_key or "").strip()
        if not key or key.startswith("/") or ".." in Path(key).parts:
            raise ValueError("invalid snapshot_key")
        return key

    @staticmethod
    def _manifest_hmac(key: bytes, manifest: dict[str, Any]) -> str:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF

        signing_key = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None,
            info=b"super-cortex:snapshot-manifest-hmac",
        ).derive(key)
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hmac.new(signing_key, canonical, hashlib.sha256).hexdigest()

    def create_clean_sqlite_snapshot(self, source_db: Path) -> bytes:
        """Consistent SQLite snapshot bytes with plaintext provider keys scrubbed.

        Provider keys are encrypted at rest by ProvenanceStore, so an
        encrypted value is preserved (restore keeps working). Any legacy
        plaintext ``providers.api_key`` is blanked in the snapshot copy so a
        pre-migration DB can never leak keys into storage; the operator
        re-enters such a key after restore.
        """
        if not source_db.exists():
            return b""
        # Write the working copy beside the source DB when possible: that
        # filesystem is known writable and sized for the database, while a
        # container's /tmp can be small, full, or on a different mount -- the
        # observed failure was sqlite3 "disk I/O error" while backing up
        # managed_control.sqlite3 on an ephemeral Render instance.
        tmp_parent: str | None = None
        try:
            if source_db.parent.is_dir() and os.access(source_db.parent, os.W_OK):
                tmp_parent = str(source_db.parent)
        except OSError:
            tmp_parent = None
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                with tempfile.TemporaryDirectory(prefix="super_cortex_snap_", dir=tmp_parent) as tmp:
                    dest = Path(tmp) / source_db.name
                    src_conn = sqlite3.connect(str(source_db), timeout=30.0)
                    dst_conn = sqlite3.connect(str(dest), timeout=30.0)
                    try:
                        src_conn.backup(dst_conn)
                    finally:
                        dst_conn.close()
                        src_conn.close()
                    conn = sqlite3.connect(str(dest), timeout=30.0)
                    try:
                        tables = {r[0] for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'")}
                        if "providers" in tables:
                            rows = conn.execute("SELECT id, api_key FROM providers").fetchall()
                            for provider_id, api_key in rows:
                                if api_key and not is_encrypted_text(str(api_key)):
                                    conn.execute(
                                        "UPDATE providers SET api_key='' WHERE id=?", (provider_id,))
                            conn.commit()
                    finally:
                        conn.close()
                    return dest.read_bytes()
            except sqlite3.OperationalError as exc:
                # A live WAL DB under concurrent writes can transiently fail the
                # backup with SQLITE_IOERR/BUSY; one retry on a fresh connection
                # is cheap and the next autobackup tick would otherwise be 60s away.
                last_error = exc
                if attempt == 0:
                    time.sleep(0.5)
                    continue
                raise
        if last_error is not None:  # pragma: no cover - loop always returns or raises
            raise last_error
        return b""

    def _put_object(self, object_key: str, data: bytes, content_type: str) -> None:
        if self._object_store is None:
            raise RuntimeError("no snapshot object store configured")
        self._object_store.put(object_key, data, content_type)

    def _get_object(self, object_key: str) -> bytes | None:
        if self._object_store is None:
            return None
        try:
            return self._object_store.get(object_key)
        except Exception as exc:
            log.warning("Could not fetch snapshot object %s: %s", object_key, exc)
            return None

    def backup_database(self, db_path: Path, snapshot_key: str = "provenance.db") -> dict[str, Any]:
        """Encrypt and back up the DB plus its signed manifest (manifest last)."""
        snapshot_key = self._validate_snapshot_key(snapshot_key)
        if not self.enabled:
            return {"backed_up": False, "reason": "no_snapshot_backend_configured", "bytes": 0}
        # Resolve the key first: hosted without SUPER_CORTEX_SNAPSHOT_KEY
        # fails closed before any bytes are produced or uploaded.
        key = self._key(db_path)
        raw_bytes = self.create_clean_sqlite_snapshot(db_path)
        if not raw_bytes:
            return {"backed_up": False, "reason": "source_db_missing", "bytes": 0}
        ciphertext = encrypt_bytes(raw_bytes, key, aad=f"snapshot:{snapshot_key}")
        manifest: dict[str, Any] = {
            "version": 1,
            "snapshot_key": snapshot_key,
            "algorithm": "AES-256-GCM",
            "created_at": int(time.time()),
            "plaintext_bytes": len(raw_bytes),
            "plaintext_sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "ciphertext_bytes": len(ciphertext),
            "ciphertext_sha256": hashlib.sha256(ciphertext).hexdigest(),
        }
        manifest["hmac_sha256"] = self._manifest_hmac(key, manifest)
        manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")

        self._put_object(snapshot_key, ciphertext, "application/octet-stream")
        self._put_object(
            f"{snapshot_key}{self.MANIFEST_SUFFIX}", manifest_bytes, "application/json")
        backend = self._object_store.backend_name if self._object_store else "none"

        return {
            "backed_up": True,
            "backend": backend,
            "snapshot_key": snapshot_key,
            "encrypted": True,
            "bytes": len(raw_bytes),
            "ciphertext_bytes": len(ciphertext),
            "sha256": manifest["plaintext_sha256"],
            "ciphertext_sha256": manifest["ciphertext_sha256"],
        }

    def restore_database(self, db_path: Path, snapshot_key: str = "provenance.db") -> dict[str, Any]:
        """Verify manifest + ciphertext, decrypt, and only then replace the DB.

        Any verification failure returns restored=False and leaves the live
        DB untouched.
        """
        snapshot_key = self._validate_snapshot_key(snapshot_key)
        if not self.enabled:
            return {"restored": False, "backend": "none", "bytes": 0,
                    "reason": "no_snapshot_backend_configured"}
        key = self._key(db_path)  # hosted fail-closed before fetching anything

        backend = self._object_store.backend_name if self._object_store else "none"
        manifest_bytes = self._get_object(f"{snapshot_key}{self.MANIFEST_SUFFIX}")
        ciphertext = self._get_object(snapshot_key)

        def _reject(reason: str) -> dict[str, Any]:
            log.warning("Snapshot restore rejected for %s: %s", snapshot_key, reason)
            return {"restored": False, "backend": backend, "snapshot_key": snapshot_key,
                    "bytes": 0, "reason": reason}

        if not manifest_bytes:
            return _reject("snapshot_manifest_missing")
        if not ciphertext:
            return _reject("snapshot_ciphertext_missing")
        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except Exception:
            return _reject("snapshot_manifest_malformed")
        if not isinstance(manifest, dict):
            return _reject("snapshot_manifest_malformed")
        signature = str(manifest.pop("hmac_sha256", ""))
        if not signature or not hmac.compare_digest(signature, self._manifest_hmac(key, manifest)):
            return _reject("snapshot_manifest_signature_invalid")
        if manifest.get("snapshot_key") != snapshot_key or manifest.get("algorithm") != "AES-256-GCM":
            return _reject("snapshot_manifest_mismatch")
        if len(ciphertext) != manifest.get("ciphertext_bytes") or \
                hashlib.sha256(ciphertext).hexdigest() != manifest.get("ciphertext_sha256"):
            return _reject("snapshot_ciphertext_hash_mismatch")
        try:
            raw_bytes = decrypt_bytes(ciphertext, key, aad=f"snapshot:{snapshot_key}")
        except SecretDecryptionError:
            return _reject("snapshot_decryption_failed")
        if len(raw_bytes) != manifest.get("plaintext_bytes") or \
                hashlib.sha256(raw_bytes).hexdigest() != manifest.get("plaintext_sha256"):
            return _reject("snapshot_plaintext_hash_mismatch")
        if not raw_bytes.startswith(b"SQLite format 3\x00"):
            return _reject("snapshot_not_sqlite")

        # All verification passed; only now replace the live DB (0600) and
        # drop stale WAL/SHM sidecars so they cannot replay over it.
        write_private_bytes(Path(db_path), raw_bytes)
        for suffix in ("-wal", "-shm"):
            Path(f"{db_path}{suffix}").unlink(missing_ok=True)
        return {
            "restored": True,
            "backend": backend,
            "snapshot_key": snapshot_key,
            "encrypted": True,
            "bytes": len(raw_bytes),
            "sha256": manifest["plaintext_sha256"],
        }
