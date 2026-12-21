"""Control plane in MongoDB: Auth0-linked accounts, hashed sessions, memberships.

No password material is stored anywhere. A session token is persisted only as
its SHA-256 hash; the raw token exists in the caller's response and nowhere in
the database. Account lookup is by Auth0 ``sub``, never by email.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from typing import Any

from pymongo import ReturnDocument

from ..scope_model import MembershipRole, MembershipState


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse(value: str | datetime) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(
        str(value).strip().replace("Z", "+00:00")
    )
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()


class ControlPlaneRepository:
    def __init__(self, db: Any) -> None:
        self._accounts = db["accounts"]
        self._identities = db["auth_identities"]
        self._sessions = db["auth_sessions"]
        self._tenants = db["tenants"]
        self._memberships = db["account_memberships"]

    # -- accounts ---------------------------------------------------------------------------

    def upsert_account(
        self,
        *,
        auth0_sub: str,
        email: str = "",
        display_name: str = "",
        principal_id: str | None = None,
    ) -> dict[str, Any]:
        subject = (auth0_sub or "").strip()
        if not subject:
            raise ValueError("auth0_sub is required")
        now = _now()
        identity = self._identities.find_one_and_update(
            {"auth0_sub": subject},
            {
                "$set": {"auth0_sub": subject, "email": email or None, "issuer": "auth0", "updated_at": now},
                "$setOnInsert": {
                    "account_id": f"acct_{uuid.uuid4().hex[:16]}",
                    "schema_version": 1,
                    "created_at": now,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        account_id = identity["account_id"]
        self._accounts.update_one(
            {"account_id": account_id},
            {
                "$set": {
                    "account_id": account_id,
                    "email": email,
                    "display_name": display_name,
                    "principal_id": principal_id,
                    "status": "active",
                    "updated_at": now,
                },
                "$setOnInsert": {"schema_version": 1, "created_at": now},
            },
            upsert=True,
        )
        return self.account(account_id)

    def account(self, account_id: str) -> dict[str, Any] | None:
        return self._accounts.find_one({"account_id": account_id}, {"_id": 0})

    def account_by_subject(self, auth0_sub: str) -> dict[str, Any] | None:
        identity = self._identities.find_one({"auth0_sub": (auth0_sub or "").strip()})
        return self.account(identity["account_id"]) if identity else None

    # -- sessions ---------------------------------------------------------------------------

    def create_session(
        self,
        *,
        account_id: str,
        raw_token: str,
        expires_at: str | datetime,
        user_agent: str | None = None,
        ip: str | None = None,
    ) -> dict[str, Any]:
        if self.account(account_id) is None:
            raise ValueError(f"unknown account {account_id!r}")
        if not (raw_token or "").strip():
            raise ValueError("raw_token is required")
        now = _now()
        document = {
            "session_id": f"ses_{uuid.uuid4().hex[:16]}",
            "account_id": account_id,
            "token_hash": hash_session_token(raw_token),
            "expires_at": _parse(expires_at).isoformat(),
            "revoked_at": None,
            "last_used_at": None,
            "user_agent": user_agent,
            "ip": ip,
            "schema_version": 1,
            "created_at": now,
        }
        self._sessions.insert_one(document)
        return {key: value for key, value in document.items() if key not in {"_id", "token_hash"}}

    def authenticate_session(
        self, raw_token: str, now: str | datetime | None = None
    ) -> dict[str, Any] | None:
        if not (raw_token or "").strip():
            return None
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        session = self._sessions.find_one(
            {"token_hash": hash_session_token(raw_token), "revoked_at": None}
        )
        if session is None or _parse(session["expires_at"]) <= moment:
            return None
        account = self.account(session["account_id"])
        if account is None:
            return None
        self._sessions.update_one(
            {"_id": session["_id"]}, {"$set": {"last_used_at": moment.isoformat()}}
        )
        return {
            "session": {key: value for key, value in session.items() if key not in {"_id", "token_hash"}},
            "account": account,
        }

    def revoke_session(self, raw_token: str) -> bool:
        result = self._sessions.update_one(
            {"token_hash": hash_session_token(raw_token), "revoked_at": None},
            {"$set": {"revoked_at": _now()}},
        )
        return bool(result.modified_count)

    def sessions_for(self, account_id: str) -> list[dict[str, Any]]:
        """Session metadata without the token hash."""
        return list(
            self._sessions.find({"account_id": account_id}, {"_id": 0, "token_hash": 0}).sort(
                "created_at", -1
            )
        )

    # -- tenants and memberships ------------------------------------------------------------

    def upsert_tenant(
        self,
        *,
        tenant_id: str,
        name: str,
        plan: str = "starter",
        status: str = "active",
    ) -> dict[str, Any]:
        if not (tenant_id or "").strip():
            raise ValueError("tenant_id is required")
        now = _now()
        self._tenants.update_one(
            {"tenant_id": tenant_id},
            {
                "$set": {"tenant_id": tenant_id, "name": name, "plan": plan, "status": status,
                         "updated_at": now},
                "$setOnInsert": {"schema_version": 1, "created_at": now},
            },
            upsert=True,
        )
        return self._tenants.find_one({"tenant_id": tenant_id}, {"_id": 0})

    def upsert_membership(
        self,
        *,
        account_id: str,
        tenant_id: str,
        role: MembershipRole | str,
        state: MembershipState | str = MembershipState.ACTIVE,
    ) -> dict[str, Any]:
        if self.account(account_id) is None:
            raise ValueError(f"unknown account {account_id!r}")
        if self._tenants.find_one({"tenant_id": tenant_id}) is None:
            raise ValueError(f"unknown tenant {tenant_id!r}")
        now = _now()
        membership = self._memberships.find_one_and_update(
            {"account_id": account_id, "tenant_id": tenant_id},
            {
                "$set": {
                    "account_id": account_id,
                    "tenant_id": tenant_id,
                    "role": MembershipRole(role).value,
                    "state": MembershipState(state).value,
                    "updated_at": now,
                },
                "$setOnInsert": {"schema_version": 1, "created_at": now},
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        membership.pop("_id", None)
        return membership

    def memberships_for(self, account_id: str) -> list[dict[str, Any]]:
        return list(
            self._memberships.find({"account_id": account_id}, {"_id": 0}).sort("created_at", 1)
        )

    def tenants_for(self, account_id: str) -> list[dict[str, Any]]:
        tenant_ids = [m["tenant_id"] for m in self.memberships_for(account_id)]
        return list(self._tenants.find({"tenant_id": {"$in": tenant_ids}}, {"_id": 0}))
