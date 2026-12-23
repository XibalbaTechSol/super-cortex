"""User management, zero-trust agent device pairing, and Stripe subscription control plane for Super-Cortex."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from . import storage_backend as _storage_backend
from .plans import PLANS, WRITE_STATUSES
from .stripe_gateway import BillingUnavailable, StripeGateway

log = logging.getLogger(__name__)

SESSION_TTL_HOURS = 24 * 14
SESSION_COOKIE_NAME = "cortex_managed_session"
_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_PLACEHOLDER_WORDS = ("dummy", "replace", "placeholder")


class LimitExceeded(RuntimeError):
    """Raised when a workspace exceeds its monthly plan quota."""


@dataclass(frozen=True)
class ManagedConfig:
    home: Path
    public_url: str = "http://localhost:4174"
    stripe_secret_key: str = field(default="", repr=False)
    stripe_webhook_secret: str = field(default="", repr=False)
    pro_price_id: str = ""
    team_price_id: str = ""
    stripe_live: bool = False
    # Hosted/default-deny mode. None = derive: required when the public URL is
    # a non-localhost https URL or running on Render. Local studio/stdio
    # installs keep zero-friction operator context.
    require_auth: bool | None = None
    # Tenant that may claim pre-auth legacy memories (no tenant_id stamp).
    legacy_tenant_id: str = ""
    stripe_api_version: str = "2025-06-30.basil"

    def __post_init__(self) -> None:
        object.__setattr__(self, "home", Path(self.home).expanduser().resolve())
        if self.require_auth is None:
            from urllib.parse import urlparse
            host = (urlparse(self.public_url).hostname or "").lower()
            hosted = self.public_url.startswith("https://") and host not in {"localhost", "127.0.0.1", "::1"}
            object.__setattr__(self, "require_auth", bool(hosted or os.getenv("RENDER")))

    @property
    def billing_ready(self) -> bool:
        key_prefix = "sk_live_" if self.stripe_live else "sk_test_"
        lowered_secret = self.stripe_secret_key.lower()
        return bool(
            self.stripe_secret_key.startswith(key_prefix)
            and not any(w in lowered_secret for w in _PLACEHOLDER_WORDS)
            and self.stripe_webhook_secret.startswith("whsec_")
            and not any(w in self.stripe_webhook_secret.lower() for w in _PLACEHOLDER_WORDS)
            and self.pro_price_id.startswith("price_")
            and self.team_price_id.startswith("price_")
        )

    @classmethod
    def from_env(cls, default_home: Path | None = None) -> ManagedConfig:
        home_raw = (
            os.getenv("CORTEX_MANAGED_HOME")
            or os.getenv("SUPER_CORTEX_HOME")
            or str(default_home or (Path.home() / ".super-cortex"))
        )
        stripe_live_raw = os.getenv("CORTEX_STRIPE_LIVE", "false").lower()
        return cls(
            home=Path(home_raw),
            public_url=os.getenv("CORTEX_MANAGED_PUBLIC_URL", "http://localhost:4174"),
            stripe_secret_key=os.getenv("STRIPE_SECRET_KEY", ""),
            stripe_webhook_secret=os.getenv("STRIPE_WEBHOOK_SECRET", ""),
            pro_price_id=os.getenv("STRIPE_PRO_MONTHLY_PRICE_ID", ""),
            team_price_id=os.getenv("STRIPE_TEAM_MONTHLY_PRICE_ID", ""),
            stripe_live=stripe_live_raw in {"1", "true", "yes"},
            require_auth=(
                (os.getenv("SUPER_CORTEX_REQUIRE_AUTH") or os.getenv("CORTEX_MANAGED_REQUIRE_AUTH")).lower()
                in {"1", "true", "yes"}
                if (os.getenv("SUPER_CORTEX_REQUIRE_AUTH") or os.getenv("CORTEX_MANAGED_REQUIRE_AUTH"))
                else None
            ),
            legacy_tenant_id=os.getenv("CORTEX_LEGACY_TENANT_ID", ""),
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _password_hash(password: str, salt: bytes | None = None) -> tuple[str, str]:
    if len(password) < 10:
        raise ValueError("password must be at least 10 characters")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    return base64.urlsafe_b64encode(salt).decode("ascii"), base64.urlsafe_b64encode(digest).decode("ascii")


def _random_user_code() -> str:
    part1 = "".join(secrets.choice(_CODE_CHARS) for _ in range(4))
    part2 = "".join(secrets.choice(_CODE_CHARS) for _ in range(4))
    return f"{part1}-{part2}"


_MANAGED_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    role TEXT NOT NULL DEFAULT 'operator',
    email_verified INTEGER NOT NULL DEFAULT 1,
    approval_status TEXT NOT NULL DEFAULT 'approved',
    agent_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_managed_accounts_email ON accounts(email);

CREATE TABLE IF NOT EXISTS account_sessions (
    token_hash TEXT PRIMARY KEY,
    csrf_token TEXT NOT NULL,
    account_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    scopes_json TEXT NOT NULL DEFAULT '["memory:read","memory:write","operator:admin"]',
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_account_sessions_account ON account_sessions(account_id);

CREATE TABLE IF NOT EXISTS managed_tenants (
    id TEXT PRIMARY KEY,
    owner_account_id TEXT NOT NULL UNIQUE,
    plan TEXT NOT NULL DEFAULT 'free',
    status TEXT NOT NULL DEFAULT 'free',
    customer_id TEXT UNIQUE,
    subscription_id TEXT,
    period_end INTEGER,
    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS managed_usage (
    tenant_id TEXT NOT NULL,
    month TEXT NOT NULL,
    meter TEXT NOT NULL,
    amount INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(tenant_id, month, meter)
);

CREATE TABLE IF NOT EXISTS managed_operations (
    tenant_id TEXT NOT NULL,
    request_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    PRIMARY KEY(tenant_id, request_key)
);

CREATE TABLE IF NOT EXISTS stripe_events (
    id TEXT PRIMARY KEY,
    processed_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS checkout_requests (
    tenant_id TEXT PRIMARY KEY,
    plan TEXT NOT NULL,
    attempt TEXT NOT NULL,
    checkout_id TEXT,
    url TEXT
);

CREATE TABLE IF NOT EXISTS email_verifications (
    token_hash TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id TEXT,
    email TEXT,
    event_type TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS device_pairing_requests (
    id TEXT PRIMARY KEY,
    user_code TEXT NOT NULL UNIQUE,
    device_id TEXT NOT NULL,
    device_name TEXT NOT NULL,
    agent_did TEXT NOT NULL,
    agent_name TEXT NOT NULL,
    callback_url TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    approved_account_id TEXT,
    approved_tenant_id TEXT,
    issued_token TEXT,
    redeemed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_pairing_user_code ON device_pairing_requests(user_code);

CREATE TABLE IF NOT EXISTS contact_inquiries (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    organization TEXT,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspace_memberships (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member', -- owner, admin, member, auditor, agent
    invited_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(tenant_id, account_id)
);
CREATE INDEX IF NOT EXISTS idx_memberships_tenant ON workspace_memberships(tenant_id);
CREATE INDEX IF NOT EXISTS idx_memberships_account ON workspace_memberships(account_id);

CREATE TABLE IF NOT EXISTS workspace_invitations (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    email TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    token_hash TEXT NOT NULL UNIQUE,
    invited_by TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    accepted_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_invitations_tenant ON workspace_invitations(tenant_id);
CREATE INDEX IF NOT EXISTS idx_invitations_email ON workspace_invitations(email);
"""


class ManagedControl:
    """Unified user account, agent pairing, and Stripe subscription control plane."""

    def __init__(self, config: ManagedConfig, *, stripe: StripeGateway | None = None, store: Any = None) -> None:
        self.config = config
        self.config.home.mkdir(parents=True, exist_ok=True)
        self.db_path = self.config.home / "managed_control.sqlite3"
        self.stripe = stripe or StripeGateway(config)
        self.provenance_store = store
        # When MongoDB is configured, the control plane's persistence (sessions,
        # auth events, pairing, invitations, usage, billing links, inquiries)
        # lives in the ControlPlaneRepository instead of SQLite. The repository
        # is intentionally unscoped: there is no request context here. SQLite
        # remains the working store for account credentials and the tenant
        # registry, mirrored into MongoDB as those rows are used.
        self.repo: Any = None
        if _storage_backend.storage_backend() == "mongo":
            from .mongo.control_plane import ControlPlaneRepository

            self.repo = ControlPlaneRepository(_storage_backend.mongo_database())
        self._init_db()

    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self.db() as conn:
            conn.executescript(_MANAGED_SCHEMA)
            # Seed a default operator account if none exist so local studio has immediate operator context
            row = conn.execute("SELECT COUNT(*) AS c FROM accounts").fetchone()
            if row and row["c"] == 0 and not self.config.require_auth:
                default_acc_id = "acc_xibalba_operator"
                default_tenant_id = "tenant_xibalba_core"
                # Sign-in is Auth0-only; the local operator row carries an
                # unusable random password so no password login path exists.
                salt, digest = _password_hash(secrets.token_urlsafe(24))
                now = _now_iso()
                conn.execute(
                    """INSERT INTO accounts (
                        id, email, display_name, password_hash, password_salt,
                        profile_id, status, role, email_verified, approval_status,
                        agent_ids_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'active', 'operator', 1, 'approved', ?, ?, ?)""",
                    (
                        default_acc_id,
                        "operator@xibalba.dev",
                        "Xibalba Executive Operator",
                        digest,
                        salt,
                        default_tenant_id,
                        json.dumps([
                            "did:integrity:68fed1331613937555a59398223e8e87520a87dd0305aac4fd7ecdc32a14a861",
                            "did:integrity:b1a72980e8e45e97c7b92982a89b1963e470b45fa955c9bd245f046e1e32e39a",
                            "did:integrity:f07438ae1fb67f6ab1a21df87fb4771bead162c502c6e98cfa0bbdd7020a7e75",
                        ]),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """INSERT OR IGNORE INTO managed_tenants (
                        id, owner_account_id, plan, status, created_at
                    ) VALUES (?, ?, 'free', 'free', ?)""",
                    (default_tenant_id, default_acc_id, int(time.time())),
                )
                conn.execute(
                    """INSERT OR IGNORE INTO workspace_memberships (
                        id, tenant_id, account_id, role, invited_by, created_at, updated_at
                    ) VALUES (?, ?, ?, 'owner', NULL, ?, ?)""",
                    ("mem_default_owner", default_tenant_id, default_acc_id, now, now),
                )

    # -- MongoDB cutover helpers --------------------------------------------------------------
    # The repository is only present when storage_backend() == "mongo". Each
    # helper is a no-op on the SQLite path so the default behavior is byte-for-
    # byte the legacy code.
    def _sqlite_account(self, account_id: str) -> dict[str, Any] | None:
        with self.db() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
            return dict(row) if row else None

    def _mirror_account(self, account: dict[str, Any] | None) -> None:
        """Keep the MongoDB account anchor in step with the SQLite account row."""
        if self.repo is None or not account:
            return
        try:
            agent_ids = json.loads(account.get("agent_ids_json") or "[]")
        except Exception:
            agent_ids = []
        self.repo.ensure_account(
            account_id=str(account["id"]),
            email=account.get("email") or "",
            display_name=account.get("display_name") or "",
            principal_id=account.get("profile_id"),
            status="active" if (account.get("status") or "active") == "active" else "disabled",
            agent_ids=agent_ids,
        )

    @staticmethod
    def _managed_tenant_view(document: dict[str, Any]) -> dict[str, Any]:
        """Shape a MongoDB tenant document like a ``managed_tenants`` row."""
        return {
            "id": document.get("tenant_id"),
            "owner_account_id": document.get("owner_account_id"),
            "plan": document.get("plan") or "free",
            "status": document.get("billing_status") or document.get("status") or "free",
            "customer_id": document.get("customer_id"),
            "subscription_id": document.get("subscription_id"),
            "period_end": document.get("period_end"),
            "cancel_at_period_end": int(bool(document.get("cancel_at_period_end"))),
            "created_at": document.get("created_at_epoch", 0),
        }

    def _mirror_tenant(self, tenant: dict[str, Any]) -> None:
        """Create the MongoDB tenant for a SQLite tenant if it is missing."""
        if self.repo is None or not tenant:
            return
        tenant_id = str(tenant["id"])
        if self.repo.get_tenant(tenant_id) is not None:
            return
        plan = tenant.get("plan") if tenant.get("plan") in PLANS else "free"
        self.repo.upsert_tenant(
            tenant_id=tenant_id,
            name=f"Workspace {tenant_id}",
            plan=plan,
            status="active",
            owner_account_id=tenant.get("owner_account_id"),
        )
        self.repo.update_tenant_plan(
            tenant_id,
            billing_status=str(tenant.get("status") or "free"),
            period_end=tenant.get("period_end"),
            cancel_at_period_end=bool(tenant.get("cancel_at_period_end")),
        )
        self.repo.set_billing_links(
            tenant_id,
            customer_id=tenant.get("customer_id"),
            subscription_id=tenant.get("subscription_id"),
        )

    def _mirror_workspace_memberships(self, tenant_id: str) -> None:
        """Copy a tenant's SQLite memberships into MongoDB before Mongo-side checks."""
        if self.repo is None:
            return
        with self.db() as conn:
            rows = conn.execute(
                "SELECT * FROM workspace_memberships WHERE tenant_id=?", (tenant_id,)
            ).fetchall()
        for row in rows:
            member = dict(row)
            self.repo.upsert_workspace_membership(
                tenant_id=tenant_id,
                account_id=member["account_id"],
                role=member["role"],
                invited_by=member.get("invited_by"),
                now=member.get("created_at") or None,
            )

    def _record_event(self, conn: sqlite3.Connection, profile_id: str, email: str, event_type: str, detail: str = "") -> None:
        if self.repo is not None:
            self.repo.record_auth_event(
                profile_id=profile_id, email=email, event_type=event_type, detail=detail
            )
            return
        conn.execute(
            "INSERT INTO auth_events (profile_id, email, event_type, detail, created_at) VALUES (?, ?, ?, ?, ?)",
            (profile_id, email, event_type, detail, _now_iso()),
        )

    def list_auth_events(self, profile_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if self.repo is not None:
            return self.repo.list_auth_events(profile_id, limit)
        with self.db() as conn:
            if profile_id:
                rows = conn.execute(
                    "SELECT * FROM auth_events WHERE profile_id=? ORDER BY id DESC LIMIT ?",
                    (profile_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM auth_events ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    # -------------------------------------------------------------------------
    # USER ACCOUNTS & AUTHENTICATION
    # -------------------------------------------------------------------------
    def create_session(self, account: dict[str, Any]) -> dict[str, Any]:
        raw_token = "cxs_" + secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(24)
        token_hash = _sha256_hex(raw_token)
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)).isoformat()
        if self.repo is not None:
            self._mirror_account(account)
            self.repo.create_session(
                account_id=account["id"],
                raw_token=raw_token,
                expires_at=expires_at,
                csrf_token=csrf_token,
                tenant_id=account["profile_id"],
            )
        else:
            with self.db() as conn:
                conn.execute(
                    """INSERT INTO account_sessions (
                        token_hash, csrf_token, account_id, tenant_id, expires_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    (token_hash, csrf_token, account["id"], account["profile_id"], expires_at, _now_iso()),
                )
        return {
            "token": raw_token,
            "csrf_token": csrf_token,
            "expires_at": expires_at,
        }

    def revoke_session(self, raw_token: str) -> None:
        if not raw_token:
            return
        token_hash = _sha256_hex(raw_token)
        if self.repo is not None:
            self.repo.revoke_session(raw_token)
            return
        with self.db() as conn:
            conn.execute(
                "UPDATE account_sessions SET revoked_at=? WHERE token_hash=?",
                (_now_iso(), token_hash),
            )

    def authenticate_session(self, raw_token: str | None) -> tuple[dict[str, Any], dict[str, Any], str] | None:
        """Validate session cookie or bearer token and return (account, tenant, csrf_token)."""
        if not raw_token:
            return None
        if self.repo is not None:
            resolved = self.repo.authenticate_session(raw_token.strip())
            if not resolved:
                return None
            account = self._sqlite_account(resolved["account"]["account_id"])
            if not account or account.get("status") != "active":
                return None
            tenant = self.tenant(account)
            return account, tenant, str(resolved["session"].get("csrf_token") or "")
        token_hash = _sha256_hex(raw_token.strip())
        with self.db() as conn:
            sess = conn.execute(
                "SELECT * FROM account_sessions WHERE token_hash=? AND revoked_at IS NULL",
                (token_hash,),
            ).fetchone()
            if not sess:
                return None
            expires_at = datetime.fromisoformat(sess["expires_at"])
            if datetime.now(timezone.utc) >= expires_at:
                return None
            acc = conn.execute("SELECT * FROM accounts WHERE id=?", (sess["account_id"],)).fetchone()
            if not acc or acc["status"] != "active":
                return None
            account = dict(acc)
            tenant = self._get_or_create_tenant_in_db(conn, account)
            return account, tenant, str(sess["csrf_token"])

    def default_operator_context(self) -> tuple[dict[str, Any], dict[str, Any], str]:
        """Return the seeded default operator account & tenant for local studio zero-friction mode."""
        with self.db() as conn:
            acc = conn.execute("SELECT * FROM accounts ORDER BY created_at ASC LIMIT 1").fetchone()
            account = dict(acc)
            if self.repo is None:
                tenant = self._get_or_create_tenant_in_db(conn, account)
                return account, tenant, "local_studio_csrf"
        tenant = self.tenant(account)
        return account, tenant, "local_studio_csrf"

    def get_account_by_id(self, account_id: str) -> dict[str, Any] | None:
        with self.db() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
            return dict(row) if row else None

    def update_account_profile(
        self, account_id: str, *, display_name: str | None = None, agent_ids: list[str] | None = None
    ) -> dict[str, Any]:
        with self.db() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
            if not row:
                raise KeyError("Account not found")
            acc = dict(row)
            new_name = (display_name.strip()[:120] if display_name is not None else acc["display_name"]) or acc["display_name"]
            if agent_ids is not None:
                for did in agent_ids:
                    if not did.startswith("did:integrity:") or len(did) > 160:
                        raise ValueError("Agent IDs must be valid did:integrity: identifiers")
                new_agents = json.dumps(agent_ids)
            else:
                new_agents = acc["agent_ids_json"]
            conn.execute(
                "UPDATE accounts SET display_name=?, agent_ids_json=?, updated_at=? WHERE id=?",
                (new_name, new_agents, _now_iso(), account_id),
            )
            updated = dict(conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone())
        self._mirror_account(updated)
        return self._public_account(updated)

    @staticmethod
    def _public_account(account: dict[str, Any]) -> dict[str, Any]:
        try:
            agents = json.loads(account.get("agent_ids_json") or "[]")
        except Exception:
            agents = []
        return {
            "id": account["id"],
            "email": account["email"],
            "display_name": account["display_name"],
            "profile_id": account["profile_id"],
            "role": account.get("role", "operator"),
            "status": account.get("status", "active"),
            "email_verified": bool(account.get("email_verified", 1)),
            "approval_status": account.get("approval_status", "approved"),
            "agent_ids": agents,
            "created_at": account.get("created_at"),
        }

    def configured_oauth_providers(self) -> list[dict[str, str]]:
        return [
            {"id": "google", "name": "Google", "broker": "auth0"},
            {"id": "github", "name": "GitHub", "broker": "auth0"},
        ]

    # -------------------------------------------------------------------------
    # ZERO-TRUST AGENT AUTH & RFC 8628 DEVICE PAIRING
    # -------------------------------------------------------------------------
    def create_pairing_request(
        self,
        *,
        device_id: str,
        device_name: str,
        agent_did: str,
        agent_name: str = "default",
        callback_url: str | None = None,
        ttl_seconds: int = 900,
    ) -> dict[str, Any]:
        if not agent_did.startswith("did:integrity:") or len(agent_did) > 160:
            raise ValueError("agent_did must be a valid did:integrity: identifier")
        device_code = secrets.token_urlsafe(32)
        user_code = _random_user_code()
        now_epoch = int(time.time())
        expires_epoch = now_epoch + ttl_seconds
        now_iso = _now_iso()
        expires_iso = datetime.fromtimestamp(expires_epoch, timezone.utc).isoformat()

        if self.repo is not None:
            stored = self.repo.create_pairing_request(
                device_id=device_id,
                device_name=device_name,
                agent_did=agent_did,
                agent_name=agent_name,
                callback_url=callback_url,
                ttl_seconds=ttl_seconds,
                public_url=self.config.public_url,
            )
            return {
                "device_code": stored["id"],
                "user_code": stored["user_code"],
                "verification_uri": stored["verification_uri"],
                "verification_uri_complete": stored["verification_uri_complete"],
                "expires_in": stored["expires_in"],
                "interval": stored["interval"],
            }
        with self.db() as conn:
            conn.execute(
                """INSERT INTO device_pairing_requests (
                    id, user_code, device_id, device_name, agent_did, agent_name,
                    callback_url, created_at, expires_at, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
                (
                    device_code,
                    user_code,
                    device_id.strip() or "dev_local",
                    (device_name.strip() or device_id.strip() or "Local Agent Host")[:120],
                    agent_did.strip(),
                    (agent_name.strip() or "default")[:80],
                    callback_url.strip() if callback_url else None,
                    now_iso,
                    expires_iso,
                ),
            )
        base = self.config.public_url.rstrip("/")
        return {
            "device_code": device_code,
            "user_code": user_code,
            "verification_uri": f"{base}/?pair_code={user_code}#pair",
            "verification_uri_complete": f"{base}/?pair_code={user_code}#pair",
            "expires_in": ttl_seconds,
            "interval": 2,
        }

    def get_pairing_request(self, code: str, *, allow_user_code: bool = True) -> dict[str, Any] | None:
        code_clean = code.strip()
        if not code_clean:
            return None
        if self.repo is not None:
            return self.repo.get_pairing_request(code_clean, allow_user_code=allow_user_code)
        with self.db() as conn:
            if allow_user_code:
                row = conn.execute(
                    "SELECT * FROM device_pairing_requests WHERE id=? OR user_code=?",
                    (code_clean, code_clean.upper()),
                ).fetchone()
            else:
                # Token redemption requires the secret device_code, never the
                # short human user_code shown for approval.
                row = conn.execute(
                    "SELECT * FROM device_pairing_requests WHERE id=?",
                    (code_clean,),
                ).fetchone()
            if not row:
                return None
            data = dict(row)
            expires_at = datetime.fromisoformat(data["expires_at"])
            if datetime.now(timezone.utc) > expires_at and data["status"] == "pending":
                conn.execute("UPDATE device_pairing_requests SET status='expired' WHERE id=?", (data["id"],))
                data["status"] = "expired"
            data["expires_in"] = max(0, int((expires_at - datetime.now(timezone.utc)).total_seconds()))
            return data

    def approve_pairing_request(self, code: str, *, account: dict[str, Any], tenant: dict[str, Any]) -> dict[str, Any]:
        req = self.get_pairing_request(code)
        if not req:
            raise KeyError("Pairing request not found")
        if req["status"] == "expired":
            raise ValueError("Pairing request has expired")
        if req["status"] == "approved" and req.get("issued_token"):
            return {
                "status": "approved",
                "token": req["issued_token"],
                "device_id": req["device_id"],
                "device_name": req["device_name"],
                "agent_did": req["agent_did"],
                "agent_name": req["agent_name"],
                "callback_url": req.get("callback_url"),
            }

        raw_token = "sc_live_" + secrets.token_urlsafe(28)
        label = f"{req['agent_name']}@{req['device_name']} ({req['agent_did'][:26]}...)"
        # Pairing is an identity ingest: one canonical DID, one display name,
        # one tenant. Reject with a shape message instead of storing a row
        # that no fleet projection can resolve.
        from .identity_ontology import validate_agent_registration

        agent_identity = validate_agent_registration(
            {
                "did": req["agent_did"],
                "display_name": f"{req['agent_name']} ({req['device_name']})",
                "tenant_id": tenant["id"],
            }
        )
        if self.provenance_store is not None:
            try:
                from .models import TenantPlan, TenantRecord
                if not self.provenance_store.get_tenant(tenant["id"]):
                    self.provenance_store.save_tenant(
                        TenantRecord(
                            id=tenant["id"],
                            name=f"{account['display_name']} Workspace",
                            plan=tenant.get("plan", TenantPlan.STARTER.value),
                        )
                    )
                _, raw_token = self.provenance_store.create_tenant_key(
                    tenant_id=tenant["id"],
                    label=label,
                    scopes=["memory:read", "memory:write", "read:graph", "write:memory", "exec:deterministic"],
                    rate_limit_rpm=180,
                )
                self.provenance_store.register_agent(
                    agent_id=req["agent_name"],
                    name=agent_identity["display_name"],
                    default_scope_id=f"agent:{req['agent_name']}",
                    client_type="paired_device",
                    did=agent_identity["did"],
                    tenant_id=agent_identity["tenant_id"],
                )
            except Exception as exc:
                log.warning("Could not register paired agent in ProvenanceStore: %s", exc)

        if self.repo is not None:
            self._mirror_account(account)
            approved = self.repo.approve_pairing_request(
                code,
                account_id=account["id"],
                tenant_id=tenant["id"],
                issued_token=raw_token,
            )
            raw_token = approved["token"]
            # Keep the SQLite account row in step: get_account_by_id still reads
            # it, so the paired agent must be recorded there too.
            with self.db() as conn:
                row = conn.execute(
                    "SELECT agent_ids_json FROM accounts WHERE id=?", (account["id"],)
                ).fetchone()
                try:
                    agent_ids = json.loads((row or {})["agent_ids_json"] if row else "[]")
                except Exception:
                    agent_ids = []
                if req["agent_did"] not in agent_ids:
                    agent_ids.append(req["agent_did"])
                    conn.execute(
                        "UPDATE accounts SET agent_ids_json=?, updated_at=? WHERE id=?",
                        (json.dumps(agent_ids), _now_iso(), account["id"]),
                    )
        else:
            with self.db() as conn:
                conn.execute(
                    """UPDATE device_pairing_requests
                       SET status='approved', approved_account_id=?, approved_tenant_id=?, issued_token=?
                       WHERE id=?""",
                    (account["id"], tenant["id"], raw_token, req["id"]),
                )
                # Attach agent_did to account's agent_ids_json if not already present
                try:
                    agent_ids = json.loads(account.get("agent_ids_json") or "[]")
                except Exception:
                    agent_ids = []
                if req["agent_did"] not in agent_ids:
                    agent_ids.append(req["agent_did"])
                    conn.execute(
                        "UPDATE accounts SET agent_ids_json=?, updated_at=? WHERE id=?",
                        (json.dumps(agent_ids), _now_iso(), account["id"]),
                    )
                self._record_event(
                    conn,
                    tenant["id"],
                    account["email"],
                    "agent.device_paired",
                    f"Authorized {req['agent_name']} on {req['device_name']} ({req['agent_did']})",
                )

        return {
            "status": "approved",
            "token": raw_token,
            "device_id": req["device_id"],
            "device_name": req["device_name"],
            "agent_did": req["agent_did"],
            "agent_name": req["agent_name"],
            "callback_url": req.get("callback_url"),
        }

    def poll_pairing_status(self, code: str) -> dict[str, Any]:
        req = self.get_pairing_request(code, allow_user_code=False)
        if not req:
            raise KeyError("Pairing request not found")
        if req["status"] != "approved":
            return {"status": req["status"], "expires_in": req["expires_in"]}
        token = req.get("issued_token")
        if not token or req.get("redeemed_at"):
            return {"status": "redeemed"}
        if self.repo is not None:
            return self.repo.poll_pairing_status(code)
        with self.db() as conn:
            conn.execute(
                "UPDATE device_pairing_requests SET redeemed_at=?, issued_token=NULL WHERE id=?",
                (_now_iso(), req["id"]),
            )
        return {
            "status": "approved",
            "token": token,
            "tenant_id": req.get("approved_tenant_id"),
            "device_id": req["device_id"],
            "agent_did": req["agent_did"],
            "agent_name": req["agent_name"],
        }

    # -------------------------------------------------------------------------
    # MULTI-TENANT WORKSPACE SHARING & RBAC
    # -------------------------------------------------------------------------
    def list_workspace_members(self, tenant_id: str) -> list[dict[str, Any]]:
        """Lists all members and their roles within a tenant workspace."""
        if self.repo is not None:
            members = self.repo.list_workspace_members(tenant_id)
            for member in members:
                member.setdefault("id", member.get("membership_id"))
            return members
        with self.db() as conn:
            rows = conn.execute(
                """SELECT m.id, m.tenant_id, m.account_id, m.role, m.created_at,
                          COALESCE(a.email, m.account_id) AS email,
                          COALESCE(a.display_name, 'Workspace Member') AS display_name,
                          COALESCE(a.status, 'active') AS status
                   FROM workspace_memberships m
                   LEFT JOIN accounts a ON m.account_id = a.id
                   WHERE m.tenant_id = ?
                   ORDER BY m.created_at ASC""",
                (tenant_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def invite_workspace_member(
        self,
        *,
        tenant_id: str,
        email: str,
        role: str = "member",
        inviter_account_id: str,
    ) -> dict[str, Any]:
        """Creates a workspace member invitation with cryptographic token."""
        norm_email = _normalize_email(email)
        allowed_roles = {"admin", "member", "auditor", "agent"}
        if role not in allowed_roles:
            raise ValueError(f"Invalid workspace role '{role}'. Allowed: {allowed_roles}")

        if self.repo is not None:
            self._mirror_workspace_memberships(tenant_id)
            if self.repo.get_tenant(tenant_id) is None:
                self._mirror_tenant(
                    {
                        "id": tenant_id,
                        "plan": "free",
                        "status": "free",
                        "owner_account_id": inviter_account_id,
                    }
                )
            return self.repo.create_workspace_invitation(
                tenant_id=tenant_id,
                email=email,
                role=role,
                invited_by=inviter_account_id,
                public_url=self.config.public_url,
            )

        raw_token = secrets.token_urlsafe(32)
        token_hash = _sha256_hex(raw_token)
        now_iso = _now_iso()
        expires_iso = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
        invitation_id = "inv_" + uuid.uuid4().hex[:16]

        with self.db() as conn:
            # Verify inviter is owner or admin (auto-seed default operator if table uninitialized)
            inviter_mem = conn.execute(
                "SELECT role FROM workspace_memberships WHERE tenant_id=? AND account_id=?",
                (tenant_id, inviter_account_id),
            ).fetchone()
            if not inviter_mem and inviter_account_id in {"acc_xibalba_operator", "operator@xibalba.solutions"}:
                conn.execute(
                    """INSERT OR IGNORE INTO workspace_memberships (
                        id, tenant_id, account_id, role, created_at, updated_at
                    ) VALUES (?, ?, ?, 'owner', ?, ?)""",
                    ("mem_default_owner", tenant_id, inviter_account_id, now_iso, now_iso),
                )
                conn.commit()
                inviter_mem = {"role": "owner"}
            if not inviter_mem or inviter_mem["role"] not in {"owner", "admin"}:
                raise PermissionError("Only workspace owner or admin can invite new members")

            conn.execute(
                """INSERT INTO workspace_invitations (
                    id, tenant_id, email, role, token_hash, invited_by, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (invitation_id, tenant_id, norm_email, role, token_hash, inviter_account_id, expires_iso, now_iso),
            )
            self._record_event(
                conn, tenant_id, norm_email, "workspace.member_invited",
                f"Role {role} invited by {inviter_account_id}",
            )

        invite_link = f"{self.config.public_url.rstrip('/')}/?invite_token={raw_token}#accept-invite"
        return {
            "invitation_id": invitation_id,
            "tenant_id": tenant_id,
            "email": norm_email,
            "role": role,
            "expires_at": expires_iso,
            "invite_token": raw_token,
            "invite_url": invite_link,
        }

    def accept_workspace_invitation(self, token: str, account_id: str) -> dict[str, Any]:
        """Accepts a workspace invitation and grants membership role."""
        if self.repo is not None:
            accepted = self.repo.accept_workspace_invitation(token, account_id)
            # Mirror the new membership back into the SQLite registry so the
            # two stores agree on who belongs to the workspace.
            now_iso = _now_iso()
            with self.db() as conn:
                conn.execute(
                    """INSERT INTO workspace_memberships (
                        id, tenant_id, account_id, role, invited_by, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(tenant_id, account_id) DO UPDATE SET
                        role=excluded.role, updated_at=excluded.updated_at""",
                    (
                        "mem_" + uuid.uuid4().hex[:16],
                        accepted["tenant_id"],
                        account_id,
                        accepted["role"],
                        None,
                        now_iso,
                        now_iso,
                    ),
                )
            return accepted
        token_hash = _sha256_hex(token.strip())
        now_iso = _now_iso()

        with self.db() as conn:
            row = conn.execute(
                "SELECT * FROM workspace_invitations WHERE token_hash=?",
                (token_hash,),
            ).fetchone()
            if not row:
                raise KeyError("Invitation not found")
            inv = dict(row)
            if inv.get("accepted_at"):
                raise ValueError("Invitation has already been accepted")
            if datetime.now(timezone.utc) > datetime.fromisoformat(inv["expires_at"]):
                raise ValueError("Invitation has expired")

            membership_id = "mem_" + uuid.uuid4().hex[:16]
            conn.execute(
                """INSERT INTO workspace_memberships (
                    id, tenant_id, account_id, role, invited_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tenant_id, account_id) DO UPDATE SET role=excluded.role, updated_at=excluded.updated_at""",
                (membership_id, inv["tenant_id"], account_id, inv["role"], inv["invited_by"], now_iso, now_iso),
            )
            conn.execute(
                "UPDATE workspace_invitations SET accepted_at=? WHERE id=?",
                (now_iso, inv["id"]),
            )
            self._record_event(
                conn, inv["tenant_id"], inv["email"], "workspace.member_accepted",
                f"Account {account_id} joined with role {inv['role']}",
            )

        return {
            "status": "accepted",
            "tenant_id": inv["tenant_id"],
            "role": inv["role"],
            "account_id": account_id,
        }

    def remove_workspace_member(self, *, tenant_id: str, target_account_id: str, actor_account_id: str) -> None:
        """Removes a member from the workspace."""
        if self.repo is not None:
            self.repo.remove_workspace_member(
                tenant_id=tenant_id,
                target_account_id=target_account_id,
                actor_account_id=actor_account_id,
            )
            with self.db() as conn:
                conn.execute(
                    "DELETE FROM workspace_memberships WHERE tenant_id=? AND account_id=?",
                    (tenant_id, target_account_id),
                )
            return
        with self.db() as conn:
            actor_mem = conn.execute(
                "SELECT role FROM workspace_memberships WHERE tenant_id=? AND account_id=?",
                (tenant_id, actor_account_id),
            ).fetchone()
            if not actor_mem or actor_mem["role"] not in {"owner", "admin"}:
                raise PermissionError("Only owner or admin can remove members")

            target_mem = conn.execute(
                "SELECT role FROM workspace_memberships WHERE tenant_id=? AND account_id=?",
                (tenant_id, target_account_id),
            ).fetchone()
            if not target_mem:
                raise KeyError("Member not found in workspace")
            if target_mem["role"] == "owner":
                raise PermissionError("Cannot remove the workspace owner")

            conn.execute(
                "DELETE FROM workspace_memberships WHERE tenant_id=? AND account_id=?",
                (tenant_id, target_account_id),
            )
            self._record_event(
                conn, tenant_id, "", "workspace.member_removed",
                f"Account {target_account_id} removed by {actor_account_id}",
            )

    # -------------------------------------------------------------------------
    # STRIPE SUBSCRIPTION & USAGE CONTROL PLANE
    # -------------------------------------------------------------------------
    def _get_or_create_tenant_in_db(self, conn: sqlite3.Connection, account: dict[str, Any]) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM managed_tenants WHERE owner_account_id=? OR id=?",
            (account["id"], account["profile_id"]),
        ).fetchone()
        if row:
            return dict(row)
        tenant_id = account["profile_id"] or ("t-" + uuid.uuid4().hex)
        conn.execute(
            "INSERT INTO managed_tenants (id, owner_account_id, plan, status, created_at) VALUES (?, ?, 'free', 'free', ?)",
            (tenant_id, account["id"], int(time.time())),
        )
        return dict(conn.execute("SELECT * FROM managed_tenants WHERE id=?", (tenant_id,)).fetchone())

    def tenant(self, account: dict[str, Any]) -> dict[str, Any]:
        if self.repo is not None:
            document = self.repo.tenant_for_account(
                account_id=account["id"], tenant_id=account.get("profile_id")
            )
            if document is None:
                with self.db() as conn:
                    tenant = self._get_or_create_tenant_in_db(conn, account)
                self._mirror_tenant(tenant)
                document = self.repo.get_tenant(tenant["id"])
            return self._managed_tenant_view(document)
        with self.db() as conn:
            return self._get_or_create_tenant_in_db(conn, account)

    def entitlement(self, tenant: dict[str, Any]) -> dict[str, Any]:
        plan_id = tenant.get("plan") if tenant.get("plan") in PLANS else "free"
        plan = PLANS[plan_id]
        status = str(tenant.get("status") or "free")
        period_end = tenant.get("period_end")
        expired_paid = (
            plan_id != "free"
            and isinstance(period_end, int)
            and period_end < int(time.time())
            and status not in {"free"}
        )
        writable = status in WRITE_STATUSES and not expired_paid
        return {
            "plan": plan.public(),
            "status": "past_due" if expired_paid and status == "active" else status,
            "period_end": period_end,
            "cancel_at_period_end": bool(tenant.get("cancel_at_period_end")),
            "writable": writable,
        }

    def usage(self, tenant: dict[str, Any]) -> dict[str, Any]:
        if self.repo is not None:
            stored_memories = 0
            if self.provenance_store is not None:
                try:
                    stored_memories = len(self.provenance_store.list_memories(limit=50000))
                except Exception:
                    stored_memories = 0
            return self.repo.usage(tenant["id"], stored_memories=stored_memories)
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        with self.db() as conn:
            rows = conn.execute(
                "SELECT meter, amount FROM managed_usage WHERE tenant_id=? AND month=?",
                (tenant["id"], month),
            ).fetchall()
        used = {row["meter"]: int(row["amount"]) for row in rows}
        # Include live stored memory count from ProvenanceStore if available
        stored_memories = 0
        if self.provenance_store is not None:
            try:
                stored_memories = len(self.provenance_store.list_memories(limit=50000))
            except Exception:
                stored_memories = 0
        used.setdefault("writes", 0)
        used.setdefault("retrievals", 0)
        used["memories"] = stored_memories
        return {"month": month, "timezone": "UTC", "used": used}

    def consume(
        self,
        tenant: dict[str, Any],
        meter: str,
        *,
        request_key: str | None = None,
        fingerprint: str = "",
    ) -> None:
        if meter not in {"writes", "retrievals"}:
            raise ValueError("unknown usage meter")
        if self.repo is not None:
            self._mirror_tenant(tenant)
            self.repo.consume_usage(
                tenant["id"], meter, request_key=request_key, fingerprint=fingerprint
            )
            return
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        with self.db() as conn:
            current = dict(
                conn.execute("SELECT * FROM managed_tenants WHERE id=?", (tenant["id"],)).fetchone()
            )
            if meter == "writes" and not self.entitlement(current)["writable"]:
                raise PermissionError(
                    "Subscription is read-only; existing memories remain available for reading and export"
                )
            if request_key:
                prior = conn.execute(
                    "SELECT fingerprint FROM managed_operations WHERE tenant_id=? AND request_key=?",
                    (tenant["id"], request_key),
                ).fetchone()
                if prior:
                    if not hmac.compare_digest(prior["fingerprint"], fingerprint):
                        raise ValueError("Idempotency-Key was already used with different input")
                    return
            limit = getattr(PLANS[current["plan"]], meter + "_per_month")
            conn.execute(
                "INSERT OR IGNORE INTO managed_usage VALUES (?, ?, ?, 0)",
                (tenant["id"], month, meter),
            )
            changed = conn.execute(
                "UPDATE managed_usage SET amount=amount+1 WHERE tenant_id=? AND month=? AND meter=? AND amount<?",
                (tenant["id"], month, meter, limit),
            ).rowcount
            if not changed:
                raise LimitExceeded(f"Monthly {meter} limit reached")
            if request_key:
                conn.execute(
                    "INSERT INTO managed_operations VALUES (?, ?, ?)",
                    (tenant["id"], request_key, fingerprint),
                )

    def validate_price(self, price: dict[str, Any], plan_id: str) -> None:
        expected_id = self.config.pro_price_id if plan_id == "pro" else self.config.team_price_id
        if (
            price.get("id") != expected_id
            or price.get("currency") != "usd"
            or price.get("unit_amount") != PLANS[plan_id].monthly_cents
            or price.get("recurring", {}).get("interval") != "month"
            or price.get("recurring", {}).get("interval_count") != 1
        ):
            raise ValueError("Stripe price does not match the approved Super-Cortex catalog")

    def checkout(self, account: dict[str, Any], plan_id: str) -> dict[str, str]:
        if plan_id not in {"pro", "team"}:
            raise ValueError("Choose a paid plan: pro or team")
        price_id = self.config.pro_price_id if plan_id == "pro" else self.config.team_price_id
        if not price_id:
            raise BillingUnavailable("Stripe billing is not configured")
        self.validate_price(self.stripe.request("GET", "/prices/" + price_id), plan_id)

        tenant = self.tenant(account)
        if tenant.get("subscription_id") and tenant.get("status") not in {"canceled", "incomplete_expired"}:
            raise ValueError("Manage the existing subscription through the billing portal")

        attempt = uuid.uuid4().hex
        with self.db() as conn:
            conn.execute(
                """INSERT INTO checkout_requests (tenant_id, plan, attempt, checkout_id, url)
                   VALUES (?, ?, ?, NULL, NULL)
                   ON CONFLICT(tenant_id) DO UPDATE SET plan=excluded.plan, attempt=excluded.attempt,
                   checkout_id=NULL, url=NULL""",
                (tenant["id"], plan_id, attempt),
            )
            row = (
                tenant
                if self.repo is not None
                else dict(conn.execute("SELECT * FROM managed_tenants WHERE id=?", (tenant["id"],)).fetchone())
            )

        customer_id = row.get("customer_id")
        if not customer_id:
            customer = self.stripe.request(
                "POST",
                "/customers",
                data={
                    "email": account["email"],
                    "name": account["display_name"],
                    "metadata[tenant_id]": tenant["id"],
                    "metadata[account_id]": account["id"],
                },
                idempotency_key="cortex-customer:" + tenant["id"],
            )
            customer_id = str(customer["id"])
            if self.repo is not None:
                self.repo.set_billing_links(tenant["id"], customer_id=customer_id)
            else:
                with self.db() as conn:
                    conn.execute(
                        "UPDATE managed_tenants SET customer_id=? WHERE id=?",
                        (customer_id, tenant["id"]),
                    )

        base_url = self.config.public_url.rstrip("/")
        data = {
            "mode": "subscription",
            "customer": customer_id,
            "client_reference_id": tenant["id"],
            "line_items[0][price]": price_id,
            "line_items[0][quantity]": 1,
            "subscription_data[metadata][tenant_id]": tenant["id"],
            "success_url": f"{base_url}/?billing=success#billing",
            "cancel_url": f"{base_url}/?billing=canceled#billing",
        }
        session = self.stripe.request(
            "POST",
            "/checkout/sessions",
            data=data,
            idempotency_key="cortex-checkout:" + attempt,
        )
        with self.db() as conn:
            conn.execute(
                "UPDATE checkout_requests SET checkout_id=?, url=? WHERE tenant_id=?",
                (session["id"], session["url"], tenant["id"]),
            )
        return {"url": str(session["url"])}

    def portal(self, account: dict[str, Any]) -> dict[str, str]:
        tenant = self.tenant(account)
        if not tenant.get("customer_id"):
            raise ValueError("This workspace has no Stripe billing account yet")
        base_url = self.config.public_url.rstrip("/")
        result = self.stripe.request(
            "POST",
            "/billing_portal/sessions",
            data={"customer": tenant["customer_id"], "return_url": f"{base_url}/#billing"},
        )
        return {"url": str(result["url"])}

    def apply_event(self, event: dict[str, Any]) -> dict[str, Any]:
        if event.get("type") not in {
            "checkout.session.completed",
            "customer.subscription.created",
            "customer.subscription.updated",
            "customer.subscription.deleted",
        }:
            return {"received": True, "ignored": True}
        obj = event["data"]["object"]
        with self.db() as conn:
            if conn.execute("SELECT 1 FROM stripe_events WHERE id=?", (event["id"],)).fetchone():
                return {"received": True, "duplicate": True}
            customer_id = obj.get("customer")
            if self.repo is not None:
                document = self.repo.tenant_by_customer_id(customer_id)
                tenant = self._managed_tenant_view(document) if document else None
            else:
                tenant = conn.execute(
                    "SELECT * FROM managed_tenants WHERE customer_id=?", (customer_id,)
                ).fetchone()
            if tenant is None:
                return {"received": True, "ignored": True}
            sub_id = obj.get("subscription") if event["type"] == "checkout.session.completed" else obj.get("id")
            if not isinstance(sub_id, str) or not sub_id.startswith("sub_"):
                raise ValueError("Missing subscription reference")
            sub = self.stripe.request("GET", "/subscriptions/" + sub_id)
            if sub.get("customer") != customer_id:
                raise ValueError("Subscription customer does not match the workspace")
            if (
                tenant["subscription_id"]
                and tenant["subscription_id"] != sub_id
                and (
                    tenant["status"] not in {"canceled", "incomplete_expired"}
                    or sub.get("status") not in {"active", "trialing"}
                )
            ):
                conn.execute("INSERT INTO stripe_events VALUES (?, ?)", (event["id"], int(time.time())))
                return {"received": True, "ignored": True}
            items = sub.get("items", {}).get("data", [])
            if len(items) != 1 or items[0].get("quantity") != 1:
                raise ValueError("Subscription must contain exactly one Super-Cortex plan")
            price = items[0].get("price", {})
            plan_id = {
                self.config.pro_price_id: "pro",
                self.config.team_price_id: "team",
            }.get(price.get("id"))
            if (
                not plan_id
                or price.get("currency") != "usd"
                or price.get("unit_amount") != PLANS[plan_id].monthly_cents
                or price.get("recurring", {}).get("interval") != "month"
                or price.get("recurring", {}).get("interval_count") != 1
            ):
                raise ValueError("Subscription price does not match the configured Super-Cortex catalog")
            period_end = items[0].get("current_period_end", sub.get("current_period_end"))
            if not isinstance(period_end, int):
                raise ValueError("Subscription period is missing")
            if self.repo is not None:
                self.repo.update_tenant_plan(
                    tenant["id"],
                    plan=plan_id,
                    billing_status=str(sub["status"]),
                    period_end=period_end,
                    cancel_at_period_end=bool(sub.get("cancel_at_period_end")),
                )
                self.repo.set_billing_links(tenant["id"], subscription_id=sub_id)
            else:
                conn.execute(
                    """UPDATE managed_tenants
                       SET plan=?, status=?, subscription_id=?, period_end=?, cancel_at_period_end=?
                       WHERE id=?""",
                    (
                        plan_id,
                        str(sub["status"]),
                        sub_id,
                        period_end,
                        int(bool(sub.get("cancel_at_period_end"))),
                        tenant["id"],
                    ),
                )
            conn.execute("INSERT INTO stripe_events VALUES (?, ?)", (event["id"], int(time.time())))
        return {"received": True}

    def save_contact_inquiry(
        self, *, name: str, email: str, organization: str = "", message: str = ""
    ) -> dict[str, Any]:
        clean_name = name.strip()[:120]
        clean_email = _normalize_email(email)[:160]
        clean_message = message.strip()[:4000]
        if not clean_name or not clean_email or "@" not in clean_email or not clean_message:
            raise ValueError("Name, valid email, and message are required")
        if self.repo is not None:
            return self.repo.save_contact_inquiry(
                name=name, email=email, organization=organization, message=message
            )
        inquiry_id = "inq_" + uuid.uuid4().hex[:16]
        with self.db() as conn:
            conn.execute(
                "INSERT INTO contact_inquiries (id, name, email, organization, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (inquiry_id, clean_name, clean_email, organization.strip()[:160], clean_message, _now_iso()),
            )
        return {"ok": True, "id": inquiry_id, "message": "Your inquiry has been received by Xibalba Solutions."}

    @staticmethod
    def send_contact_email(
        *, name: str, email: str, organization: str = "", message: str = ""
    ) -> bool:
        """Relay a landing contact inquiry to the shared inbox.

        Preferred path is Resend HTTPS (RESEND_API_KEY): Render free-plan
        services have no outbound SMTP egress (Errno 101 verified live).
        Falls back to Gmail SMTP (CORTEX_SMTP_* env, the shared mailbox).
        Returns False (without raising) when unconfigured or delivery
        fails; the inquiry is already persisted either way.
        """
        inbox = os.environ.get("CONTACT_INBOX", "jacob@xibalbasolutions.com").strip()
        api_key = os.environ.get("RESEND_API_KEY", "").strip()
        if api_key:
            payload = {
                "from": os.environ.get("RESEND_FROM") or os.environ.get("CORTEX_EMAIL_FROM") or "onboarding@resend.dev",
                "to": [inbox],
                "subject": f"Cortex contact inquiry from {name}",
                "text": f"Name: {name}\nEmail: {email}\nOrganization: {organization or '-'}\n\n{message}\n",
                "reply_to": email,
            }
            req = urllib.request.Request(
                "https://api.resend.com/emails",
                data=json.dumps(payload).encode(),
                method="POST",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "xibalba-contact-relay/1.0",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    resp.read()
                return True
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:200]
                log.warning("contact email delivery failed (Resend HTTP %s): %s", exc.code, detail)
                return False
            except (OSError, urllib.error.URLError) as exc:
                log.warning("contact email delivery failed (Resend): %s", exc)
                return False
        host = os.environ.get("CORTEX_SMTP_HOST", "").strip()
        username = os.environ.get("CORTEX_SMTP_USERNAME", "").strip()
        password = os.environ.get("CORTEX_SMTP_PASSWORD", "")
        sender = os.environ.get("CORTEX_SMTP_FROM", username).strip()
        if not host or not username or not password or not sender:
            return False
        try:
            port = int(os.environ.get("CORTEX_SMTP_PORT", "587"))
        except ValueError:
            return False
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = os.environ.get("CONTACT_INBOX", "jacob@xibalbasolutions.com").strip()
        msg["Reply-To"] = email
        msg["Subject"] = f"Cortex contact inquiry from {name}"
        msg.set_content(
            f"Name: {name}\nEmail: {email}\nOrganization: {organization or '-'}\n\n{message}\n"
        )
        try:
            context = ssl.create_default_context()
            with smtplib.SMTP(host, port, timeout=15) as client:
                client.ehlo()
                client.starttls(context=context)
                client.ehlo()
                client.login(username, password)
                client.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            log.warning("contact email delivery failed: %s", exc)
            return False
        return True

    def oauth_login_or_register(
        self,
        *,
        provider: str,
        provider_user_id: str,
        email: str,
        display_name: str = "",
    ) -> dict[str, Any]:
        """Find or create a managed account from a verified OAuth identity (Google / GitHub) and open a session."""
        norm_email = _normalize_email(email)
        if not norm_email or "@" not in norm_email:
            raise ValueError("OAuth provider did not supply a valid email address")
        clean_name = (display_name or norm_email.split("@")[0]).strip()[:120]

        with self.db() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE email=?", (norm_email,)).fetchone()
            slug = re.sub(r"[^a-z0-9-]", "-", norm_email.split("@")[0].lower())[:28].strip("-") or "operator"
            base_tenant = f"{slug}-org"
            if row:
                account = dict(row)
                shield_tenant = os.getenv("SHIELD_TENANT_ID", "").strip()
                old_tid = str(account.get("profile_id") or "")
                if (
                    old_tid.startswith("t-")
                    and shield_tenant
                    and base_tenant == shield_tenant
                    and not conn.execute("SELECT 1 FROM managed_tenants WHERE id=?", (base_tenant,)).fetchone()
                    and not conn.execute("SELECT 1 FROM accounts WHERE profile_id=?", (base_tenant,)).fetchone()
                ):
                    conn.execute(
                        "UPDATE accounts SET profile_id=? WHERE id=?",
                        (base_tenant, account["id"]),
                    )
                    conn.execute(
                        "UPDATE managed_tenants SET id=? WHERE id=? AND owner_account_id=?",
                        (base_tenant, old_tid, account["id"]),
                    )
                    conn.execute(
                        "UPDATE workspace_memberships SET tenant_id=? WHERE tenant_id=? AND account_id=?",
                        (base_tenant, old_tid, account["id"]),
                    )
                    conn.execute(
                        "UPDATE account_sessions SET tenant_id=? WHERE tenant_id=? AND account_id=?",
                        (base_tenant, old_tid, account["id"]),
                    )
                    account["profile_id"] = base_tenant
                conn.execute(
                    "UPDATE accounts SET email_verified=1, approval_status='approved', updated_at=? WHERE id=?",
                    (_now_iso(), account["id"]),
                )
                self._record_event(
                    conn,
                    account["profile_id"],
                    norm_email,
                    f"auth.oauth_{provider}_login",
                    f"provider_uid={provider_user_id}",
                )
            else:
                account_id = "acc_" + uuid.uuid4().hex[:20]
                tenant_id = base_tenant
                suffix = 1
                while (
                    conn.execute("SELECT 1 FROM managed_tenants WHERE id=?", (tenant_id,)).fetchone()
                    or conn.execute("SELECT 1 FROM accounts WHERE profile_id=?", (tenant_id,)).fetchone()
                ):
                    tenant_id = f"{base_tenant}-{suffix}"
                    suffix += 1
                salt, digest = _password_hash(secrets.token_urlsafe(24))
                now_iso = _now_iso()
                conn.execute(
                    """INSERT INTO accounts (
                        id, email, display_name, password_hash, password_salt,
                        profile_id, status, role, email_verified, approval_status,
                        agent_ids_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'active', 'operator', 1, 'approved', '[]', ?, ?)""",
                    (
                        account_id,
                        norm_email,
                        clean_name,
                        digest,
                        salt,
                        tenant_id,
                        now_iso,
                        now_iso,
                    ),
                )
                conn.execute(
                    """INSERT INTO managed_tenants (
                        id, owner_account_id, plan, status, created_at
                    ) VALUES (?, ?, 'free', 'free', ?)""",
                    (tenant_id, account_id, int(time.time())),
                )
                conn.execute(
                    """INSERT INTO workspace_memberships (
                        id, tenant_id, account_id, role, invited_by, created_at, updated_at
                    ) VALUES (?, ?, ?, 'owner', NULL, ?, ?)""",
                    ("mem_" + uuid.uuid4().hex[:16], tenant_id, account_id, now_iso, now_iso),
                )
                self._record_event(
                    conn,
                    tenant_id,
                    norm_email,
                    f"auth.oauth_{provider}_signup",
                    f"provider_uid={provider_user_id}",
                )
                account = dict(conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone())

        session = self.create_session(account)
        return {"account": self._public_account(account), "session": session, "provider": provider}


    # -------------------------------------------------------------------------
    # EMAIL / PASSWORD AUTHENTICATION
    # -------------------------------------------------------------------------
    def password_login(self, *, email: str, password: str) -> dict[str, Any]:
        """Open a session for a verified email/password credential.

        Unknown email, inactive account and wrong password fail with the same
        error and comparable scrypt cost, so the endpoint cannot be used to
        enumerate accounts.
        """
        norm_email = _normalize_email(email)
        failure = ValueError("invalid email or password")
        with self.db() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE email=?", (norm_email,)).fetchone()
            if not row:
                _burn_password_check(password)
                raise failure
            account = dict(row)
            if account.get("status") != "active" or not _verify_password(
                password,
                str(account.get("password_hash") or ""),
                str(account.get("password_salt") or ""),
            ):
                raise failure
            conn.execute("UPDATE accounts SET updated_at=? WHERE id=?", (_now_iso(), account["id"]))
            self._record_event(conn, account["profile_id"], norm_email, "auth.password_login")
        session = self.create_session(account)
        return {"account": self._public_account(account), "session": session, "provider": "password"}

    def password_register(
        self, *, email: str, password: str, display_name: str = ""
    ) -> dict[str, Any]:
        """Create a password account (and its tenant) and open a session."""
        norm_email = _normalize_email(email)
        if not norm_email or "@" not in norm_email or len(norm_email) > 254:
            raise ValueError("a valid email address is required")
        if len(password or "") < 10:
            raise ValueError("password must be at least 10 characters")
        clean_name = (display_name or norm_email.split("@")[0]).strip()[:120]
        with self.db() as conn:
            if conn.execute("SELECT 1 FROM accounts WHERE email=?", (norm_email,)).fetchone():
                # Deliberately the same shape as a rejected credential: never
                # confirm that an address already has an account.
                raise ValueError("unable to create an account with those details")
            account_id = "acc_" + uuid.uuid4().hex[:20]
            slug = re.sub(r"[^a-z0-9-]", "-", norm_email.split("@")[0].lower())[:28].strip("-") or "operator"
            tenant_id = f"{slug}-org"
            suffix = 1
            while (
                conn.execute("SELECT 1 FROM managed_tenants WHERE id=?", (tenant_id,)).fetchone()
                or conn.execute("SELECT 1 FROM accounts WHERE profile_id=?", (tenant_id,)).fetchone()
            ):
                tenant_id = f"{slug}-org-{suffix}"
                suffix += 1
            salt, digest = _password_hash(password)
            now_iso = _now_iso()
            conn.execute(
                """INSERT INTO accounts (
                    id, email, display_name, password_hash, password_salt,
                    profile_id, status, role, email_verified, approval_status,
                    agent_ids_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', 'operator', 1, 'approved', '[]', ?, ?)""",
                (account_id, norm_email, clean_name, digest, salt, tenant_id, now_iso, now_iso),
            )
            conn.execute(
                "INSERT INTO managed_tenants (id, owner_account_id, plan, status, created_at) VALUES (?, ?, 'free', 'free', ?)",
                (tenant_id, account_id, int(time.time())),
            )
            conn.execute(
                """INSERT INTO workspace_memberships (
                    id, tenant_id, account_id, role, invited_by, created_at, updated_at
                ) VALUES (?, ?, ?, 'owner', NULL, ?, ?)""",
                ("mem_" + uuid.uuid4().hex[:16], tenant_id, account_id, now_iso, now_iso),
            )
            self._record_event(conn, tenant_id, norm_email, "auth.password_signup")
            account = dict(conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone())
        session = self.create_session(account)
        return {"account": self._public_account(account), "session": session, "provider": "password"}

    def password_change(
        self, *, account: dict[str, Any], current_password: str, new_password: str
    ) -> None:
        """Rotate the password of the signed-in account after re-verifying the old one."""
        if len(new_password or "") < 10:
            raise ValueError("password must be at least 10 characters")
        with self.db() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id=?", (account["id"],)).fetchone()
            if not row or not _verify_password(
                current_password, str(row["password_hash"]), str(row["password_salt"])
            ):
                raise ValueError("current password is incorrect")
            salt, digest = _password_hash(new_password)
            conn.execute(
                "UPDATE accounts SET password_hash=?, password_salt=?, updated_at=? WHERE id=?",
                (digest, salt, _now_iso(), account["id"]),
            )
            self._record_event(conn, row["profile_id"], row["email"], "auth.password_change")

    def password_set_for_email(self, *, email: str, new_password: str) -> dict[str, Any]:
        """Operator bootstrap: set a password on an existing account by email."""
        if len(new_password or "") < 10:
            raise ValueError("password must be at least 10 characters")
        norm_email = _normalize_email(email)
        with self.db() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE email=?", (norm_email,)).fetchone()
            if not row:
                raise ValueError("account not found")
            salt, digest = _password_hash(new_password)
            conn.execute(
                "UPDATE accounts SET password_hash=?, password_salt=?, updated_at=? WHERE id=?",
                (digest, salt, _now_iso(), row["id"]),
            )
            self._record_event(conn, row["profile_id"], norm_email, "auth.password_set_by_operator")
            return self._public_account(dict(row))


def _verify_password(password: str, stored_hash: str, stored_salt: str) -> bool:
    """Constant-time scrypt check against a stored hash/salt pair."""
    if not password or not stored_hash or not stored_salt:
        return False
    try:
        salt = base64.urlsafe_b64decode(stored_salt.encode("ascii"))
        expected = base64.urlsafe_b64decode(stored_hash.encode("ascii"))
        digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    except Exception:
        return False
    return hmac.compare_digest(digest, expected)


def _burn_password_check(password: str) -> None:
    """Spend the same scrypt cost when no account matches, to avoid a timing oracle."""
    try:
        hashlib.scrypt((password or "x").encode("utf-8"), salt=b"\0" * 16, n=16384, r=8, p=1)
    except Exception:
        pass
