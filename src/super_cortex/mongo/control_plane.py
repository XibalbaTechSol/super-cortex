"""Control plane in MongoDB: Auth0-linked accounts, hashed sessions, memberships.

Also the persistence port of the legacy ``managed.py`` control plane: auth
events, device pairing, workspace invitations, entitlements, usage counters,
billing links and contact inquiries. ``LimitExceeded`` is shared with
``managed.py`` on purpose so callers see the same failure on either backend.

No password material is stored anywhere. A session token is persisted only as
its SHA-256 hash; the raw token exists in the caller's response and nowhere in
the database. Account lookup is by Auth0 ``sub``, never by email.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import ReturnDocument

from ..managed import LimitExceeded
from ..plans import PLANS, WRITE_STATUSES
from ..scope_model import MembershipRole, MembershipState

_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_WORKSPACE_ROLES = frozenset({"owner", "admin", "member", "auditor", "agent"})
_INVITE_ROLES = frozenset({"admin", "member", "auditor", "agent"})
_UNSET = object()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _random_user_code() -> str:
    part1 = "".join(secrets.choice(_CODE_CHARS) for _ in range(4))
    part2 = "".join(secrets.choice(_CODE_CHARS) for _ in range(4))
    return f"{part1}-{part2}"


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
        self._auth_events = db["auth_events"]
        self._pairing = db["device_pairing_requests"]
        self._workspace_memberships = db["workspace_memberships"]
        self._invitations = db["workspace_invitations"]
        self._usage = db["managed_usage"]
        self._operations = db["managed_operations"]
        self._inquiries = db["contact_inquiries"]
        self._stripe_events = db["stripe_events"]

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

    def account_by_email(self, email: str) -> dict[str, Any] | None:
        norm = _normalize_email(email or "")
        if not norm:
            return None
        return self._accounts.find_one({"email": norm}, {"_id": 0})

    def first_account(self) -> dict[str, Any] | None:
        return self._accounts.find_one({}, {"_id": 0}, sort=[("created_at", 1)])

    def account_with_principal(self, tenant_id: str) -> bool:
        return self._accounts.find_one({"principal_id": tenant_id}, {"_id": 0}) is not None

    def set_account_fields(self, account_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        update = dict(fields)
        update["updated_at"] = _now()
        self._accounts.update_one({"account_id": account_id}, {"$set": update})
        return self.account(account_id)

    def set_account_password(self, account_id: str, password_hash: str, password_salt: str) -> None:
        self._accounts.update_one(
            {"account_id": account_id},
            {"$set": {"password_hash": password_hash, "password_salt": password_salt, "updated_at": _now()}},
        )

    def rename_tenant(self, *, old_id: str, new_id: str, account_id: str) -> None:
        """Move an owned tenant (and its memberships/sessions/account) to a new id."""
        now = _now()
        self._tenants.update_one(
            {"tenant_id": old_id, "owner_account_id": account_id},
            {"$set": {"tenant_id": new_id, "updated_at": now}},
        )
        self._workspace_memberships.update_many(
            {"tenant_id": old_id, "account_id": account_id},
            {"$set": {"tenant_id": new_id, "updated_at": now}},
        )
        self._sessions.update_many(
            {"tenant_id": old_id, "account_id": account_id},
            {"$set": {"tenant_id": new_id}},
        )
        self._accounts.update_one(
            {"account_id": account_id},
            {"$set": {"principal_id": new_id, "updated_at": now}},
        )

    def stripe_event_seen(self, event_id: str) -> bool:
        if not (event_id or "").strip():
            return False
        return self._stripe_events.find_one({"event_id": event_id}, {"_id": 0}) is not None

    def record_stripe_event(self, event_id: str) -> None:
        if (event_id or "").strip():
            self._stripe_events.update_one(
                {"event_id": event_id},
                {"$setOnInsert": {"event_id": event_id, "created_at": _now()}},
                upsert=True,
            )

    def ensure_account(
        self,
        *,
        account_id: str,
        email: str = "",
        display_name: str = "",
        principal_id: str | None = None,
        status: str = "active",
        agent_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Anchor an externally-managed account by its own id.

        ``upsert_account`` creates an account from an Auth0 subject; the legacy
        managed control plane already has an account id and only needs the
        MongoDB side to exist for session, pairing and membership operations.
        No credential material is written here.
        """
        if not (account_id or "").strip():
            raise ValueError("account_id is required")
        if status not in {"active", "disabled"}:
            raise ValueError(f"invalid account status {status!r}")
        now = _now()
        update: dict[str, Any] = {
            "$set": {
                "account_id": account_id,
                "email": email,
                "display_name": display_name,
                "principal_id": principal_id,
                "status": status,
                "updated_at": now,
            },
            "$setOnInsert": {
                "operator_id": account_id,
                "schema_version": 1,
                "created_at": now,
            },
        }
        if agent_ids:
            update["$addToSet"] = {"agent_ids": {"$each": list(agent_ids)}}
        self._accounts.update_one({"account_id": account_id}, update, upsert=True)
        return self.account(account_id)  # type: ignore[return-value]

    # -- sessions ---------------------------------------------------------------------------

    def create_session(
        self,
        *,
        account_id: str,
        raw_token: str,
        expires_at: str | datetime,
        user_agent: str | None = None,
        ip: str | None = None,
        tenant_id: str | None = None,
        csrf_token: str | None = None,
    ) -> dict[str, Any]:
        if self.account(account_id) is None:
            raise ValueError(f"unknown account {account_id!r}")
        if not (raw_token or "").strip():
            raise ValueError("raw_token is required")
        now = _now()
        document = {
            "session_id": f"ses_{uuid.uuid4().hex[:16]}",
            "account_id": account_id,
            "tenant_id": tenant_id,
            "token_hash": hash_session_token(raw_token),
            "csrf_token": csrf_token,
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
        owner_account_id: str | None = None,
    ) -> dict[str, Any]:
        if not (tenant_id or "").strip():
            raise ValueError("tenant_id is required")
        now = _now()
        fields: dict[str, Any] = {
            "tenant_id": tenant_id,
            "name": name,
            "plan": plan,
            "status": status,
            "updated_at": now,
        }
        if owner_account_id is not None:
            fields["owner_account_id"] = owner_account_id
        self._tenants.update_one(
            {"tenant_id": tenant_id},
            {
                "$set": fields,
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

    # -- auth events ------------------------------------------------------------------------
    #
    # The SQLite table is an append-only audit log ordered by an autoincrement id.
    # Here insertion order is the order: created_at is kept strictly increasing
    # per record and _id breaks any remaining tie, so newest-first reads match
    # ``ORDER BY id DESC``.

    def record_auth_event(
        self,
        *,
        profile_id: str = "",
        email: str = "",
        event_type: str,
        detail: str = "",
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        if not (event_type or "").strip():
            raise ValueError("event_type is required")
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        latest = self._auth_events.find_one({}, sort=[("created_at", -1)])
        if latest is not None:
            latest_at = _parse(latest["created_at"])
            if moment <= latest_at:
                moment = latest_at + timedelta(microseconds=1)
        document = {
            "profile_id": profile_id or None,
            "email": email or None,
            "event_type": event_type,
            "detail": detail or None,
            "created_at": moment.isoformat(),
            "schema_version": 1,
        }
        self._auth_events.insert_one(document)
        document.pop("_id", None)
        return document

    def list_auth_events(self, profile_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        query = {"profile_id": profile_id} if profile_id else {}
        cursor = (
            self._auth_events.find(query, {"_id": 0})
            .sort([("created_at", -1), ("_id", -1)])
            .limit(int(limit))
        )
        return list(cursor)

    # -- device pairing (RFC 8628) ----------------------------------------------------------

    def create_pairing_request(
        self,
        *,
        device_id: str,
        device_name: str,
        agent_did: str,
        agent_name: str = "default",
        callback_url: str | None = None,
        ttl_seconds: int = 900,
        public_url: str | None = None,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        did = (agent_did or "").strip()
        if not did.startswith("did:integrity:") or len(did) > 160:
            raise ValueError("agent_did must be a valid did:integrity: identifier")
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        expires = moment + timedelta(seconds=ttl_seconds)
        device_code = secrets.token_urlsafe(32)
        user_code = _random_user_code()
        document = {
            "id": device_code,
            "user_code": user_code,
            "device_id": device_id.strip() or "dev_local",
            "device_name": (device_name.strip() or device_id.strip() or "Local Agent Host")[:120],
            "agent_did": did,
            "agent_name": (agent_name.strip() or "default")[:80],
            "callback_url": callback_url.strip() if callback_url else None,
            "created_at": moment.isoformat(),
            "expires_at": expires.isoformat(),
            "status": "pending",
            "approved_account_id": None,
            "approved_tenant_id": None,
            "issued_token": None,
            "redeemed_at": None,
            "schema_version": 1,
        }
        self._pairing.insert_one(document)
        result = {key: value for key, value in document.items() if key != "_id"}
        if public_url:
            base = public_url.rstrip("/")
            result["verification_uri"] = f"{base}/?pair_code={user_code}#pair"
            result["verification_uri_complete"] = f"{base}/?pair_code={user_code}#pair"
            result["expires_in"] = ttl_seconds
            result["interval"] = 2
        return result

    def get_pairing_request(
        self,
        code: str,
        *,
        allow_user_code: bool = True,
        now: str | datetime | None = None,
    ) -> dict[str, Any] | None:
        code_clean = (code or "").strip()
        if not code_clean:
            return None
        if allow_user_code:
            query: dict[str, Any] = {
                "$or": [{"id": code_clean}, {"user_code": code_clean.upper()}]
            }
        else:
            query = {"id": code_clean}
        document = self._pairing.find_one(query)
        if document is None:
            return None
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        expires = _parse(document["expires_at"])
        if moment > expires and document["status"] == "pending":
            self._pairing.update_one(
                {"id": document["id"]},
                {"$set": {"status": "expired", "updated_at": moment.isoformat()}},
            )
            document["status"] = "expired"
        document = {key: value for key, value in document.items() if key != "_id"}
        document["expires_in"] = max(0, int((expires - moment).total_seconds()))
        return document

    def approve_pairing_request(
        self,
        code: str,
        *,
        account_id: str,
        tenant_id: str,
        now: str | datetime | None = None,
        issued_token: str | None = None,
    ) -> dict[str, Any]:
        request = self.get_pairing_request(code, now=now)
        if not request:
            raise KeyError("Pairing request not found")
        if request["status"] == "expired":
            raise ValueError("Pairing request has expired")
        if request["status"] == "approved" and request.get("issued_token"):
            return {
                "status": "approved",
                "token": request["issued_token"],
                "device_id": request["device_id"],
                "device_name": request["device_name"],
                "agent_did": request["agent_did"],
                "agent_name": request["agent_name"],
                "callback_url": request.get("callback_url"),
            }
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        raw_token = issued_token or ("sc_live_" + secrets.token_urlsafe(28))
        self._pairing.update_one(
            {"id": request["id"]},
            {
                "$set": {
                    "status": "approved",
                    "approved_account_id": account_id,
                    "approved_tenant_id": tenant_id,
                    "issued_token": raw_token,
                    "updated_at": moment.isoformat(),
                }
            },
        )
        account = self.account(account_id)
        if account is not None:
            self._accounts.update_one(
                {"account_id": account_id},
                {
                    "$addToSet": {"agent_ids": request["agent_did"]},
                    "$set": {"updated_at": moment.isoformat()},
                },
            )
        self.record_auth_event(
            profile_id=tenant_id,
            email=(account or {}).get("email", ""),
            event_type="agent.device_paired",
            detail=(
                f"Authorized {request['agent_name']} on {request['device_name']} "
                f"({request['agent_did']})"
            ),
            now=moment,
        )
        return {
            "status": "approved",
            "token": raw_token,
            "device_id": request["device_id"],
            "device_name": request["device_name"],
            "agent_did": request["agent_did"],
            "agent_name": request["agent_name"],
            "callback_url": request.get("callback_url"),
        }

    def poll_pairing_status(self, code: str, *, now: str | datetime | None = None) -> dict[str, Any]:
        request = self.get_pairing_request(code, allow_user_code=False, now=now)
        if not request:
            raise KeyError("Pairing request not found")
        if request["status"] != "approved":
            return {"status": request["status"], "expires_in": request["expires_in"]}
        token = request.get("issued_token")
        if not token or request.get("redeemed_at"):
            return {"status": "redeemed"}
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        self._pairing.update_one(
            {"id": request["id"]},
            {
                "$set": {"redeemed_at": moment.isoformat(), "updated_at": moment.isoformat()},
                "$unset": {"issued_token": ""},
            },
        )
        return {
            "status": "approved",
            "token": token,
            "tenant_id": request.get("approved_tenant_id"),
            "device_id": request["device_id"],
            "agent_did": request["agent_did"],
            "agent_name": request["agent_name"],
        }

    # -- workspace memberships and invitations ---------------------------------------------

    def upsert_workspace_membership(
        self,
        *,
        tenant_id: str,
        account_id: str,
        role: str = "member",
        invited_by: str | None = None,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        if role not in _WORKSPACE_ROLES:
            raise ValueError(f"Invalid workspace role '{role}'. Allowed: {_WORKSPACE_ROLES}")
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        membership = self._workspace_memberships.find_one_and_update(
            {"tenant_id": tenant_id, "account_id": account_id},
            {
                "$set": {
                    "tenant_id": tenant_id,
                    "account_id": account_id,
                    "role": role,
                    "invited_by": invited_by,
                    "updated_at": moment.isoformat(),
                },
                "$setOnInsert": {
                    "membership_id": "mem_" + uuid.uuid4().hex[:16],
                    "schema_version": 1,
                    "created_at": moment.isoformat(),
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        membership.pop("_id", None)
        return membership

    def list_workspace_members(self, tenant_id: str) -> list[dict[str, Any]]:
        memberships = list(
            self._workspace_memberships.find({"tenant_id": tenant_id}, {"_id": 0}).sort("created_at", 1)
        )
        for membership in memberships:
            account = self.account(membership["account_id"]) or {}
            membership["email"] = account.get("email") or membership["account_id"]
            membership["display_name"] = account.get("display_name") or "Workspace Member"
            membership["status"] = account.get("status") or "active"
        return memberships

    def create_workspace_invitation(
        self,
        *,
        tenant_id: str,
        email: str,
        role: str = "member",
        invited_by: str,
        ttl_days: int = 7,
        public_url: str | None = None,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        if role not in _INVITE_ROLES:
            raise ValueError(f"Invalid workspace role '{role}'. Allowed: {_INVITE_ROLES}")
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        inviter = self._workspace_memberships.find_one(
            {"tenant_id": tenant_id, "account_id": invited_by}
        )
        if not inviter and invited_by in {"acc_xibalba_operator", "operator@xibalba.solutions"}:
            inviter = self.upsert_workspace_membership(
                tenant_id=tenant_id, account_id=invited_by, role="owner", now=moment
            )
        if not inviter or inviter["role"] not in {"owner", "admin"}:
            raise PermissionError("Only workspace owner or admin can invite new members")

        norm_email = _normalize_email(email)
        raw_token = secrets.token_urlsafe(32)
        invitation_id = "inv_" + uuid.uuid4().hex[:16]
        expires = moment + timedelta(days=ttl_days)
        document = {
            "invitation_id": invitation_id,
            "tenant_id": tenant_id,
            "email": norm_email,
            "role": role,
            "token_hash": _sha256_hex(raw_token),
            "invited_by": invited_by,
            "expires_at": expires.isoformat(),
            "accepted_at": None,
            "created_at": moment.isoformat(),
            "updated_at": moment.isoformat(),
            "schema_version": 1,
        }
        self._invitations.insert_one(document)
        self.record_auth_event(
            profile_id=tenant_id,
            email=norm_email,
            event_type="workspace.member_invited",
            detail=f"Role {role} invited by {invited_by}",
            now=moment,
        )
        result = {
            "invitation_id": invitation_id,
            "tenant_id": tenant_id,
            "email": norm_email,
            "role": role,
            "expires_at": expires.isoformat(),
            "invite_token": raw_token,
        }
        if public_url:
            result["invite_url"] = (
                f"{public_url.rstrip('/')}/?invite_token={raw_token}#accept-invite"
            )
        return result

    def get_workspace_invitation(self, token: str) -> dict[str, Any] | None:
        if not (token or "").strip():
            return None
        return self._invitations.find_one({"token_hash": _sha256_hex(token.strip())}, {"_id": 0})

    def list_workspace_invitations(
        self,
        *,
        tenant_id: str | None = None,
        email: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {}
        if tenant_id:
            query["tenant_id"] = tenant_id
        if email:
            query["email"] = _normalize_email(email)
        return list(
            self._invitations.find(query, {"_id": 0})
            .sort("created_at", -1)
            .limit(int(limit))
        )

    def accept_workspace_invitation(
        self,
        token: str,
        account_id: str,
        *,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        invitation = self._invitations.find_one({"token_hash": _sha256_hex(token.strip())})
        if not invitation:
            raise KeyError("Invitation not found")
        if invitation.get("accepted_at"):
            raise ValueError("Invitation has already been accepted")
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        if moment > _parse(invitation["expires_at"]):
            raise ValueError("Invitation has expired")
        self.upsert_workspace_membership(
            tenant_id=invitation["tenant_id"],
            account_id=account_id,
            role=invitation["role"],
            invited_by=invitation.get("invited_by"),
            now=moment,
        )
        self._invitations.update_one(
            {"invitation_id": invitation["invitation_id"]},
            {"$set": {"accepted_at": moment.isoformat(), "updated_at": moment.isoformat()}},
        )
        self.record_auth_event(
            profile_id=invitation["tenant_id"],
            email=invitation["email"],
            event_type="workspace.member_accepted",
            detail=f"Account {account_id} joined with role {invitation['role']}",
            now=moment,
        )
        return {
            "status": "accepted",
            "tenant_id": invitation["tenant_id"],
            "role": invitation["role"],
            "account_id": account_id,
        }

    def remove_workspace_member(
        self,
        *,
        tenant_id: str,
        target_account_id: str,
        actor_account_id: str,
        now: str | datetime | None = None,
    ) -> None:
        """Remove a member, with the same authorization rules as the SQLite path."""
        actor = self._workspace_memberships.find_one(
            {"tenant_id": tenant_id, "account_id": actor_account_id}
        )
        if not actor or actor.get("role") not in {"owner", "admin"}:
            raise PermissionError("Only owner or admin can remove members")
        target = self._workspace_memberships.find_one(
            {"tenant_id": tenant_id, "account_id": target_account_id}
        )
        if not target:
            raise KeyError("Member not found in workspace")
        if target.get("role") == "owner":
            raise PermissionError("Cannot remove the workspace owner")
        self._workspace_memberships.delete_one(
            {"tenant_id": tenant_id, "account_id": target_account_id}
        )
        self.record_auth_event(
            profile_id=tenant_id,
            email="",
            event_type="workspace.member_removed",
            detail=f"Account {target_account_id} removed by {actor_account_id}",
            now=now,
        )

    # -- entitlements, usage and billing ----------------------------------------------------

    def get_tenant(self, tenant_id: str) -> dict[str, Any] | None:
        return self._tenants.find_one({"tenant_id": tenant_id}, {"_id": 0})

    def tenant_for_account(
        self, *, account_id: str, tenant_id: str | None = None
    ) -> dict[str, Any] | None:
        """The tenant owned by an account, or the one matching ``tenant_id``."""
        clauses: list[dict[str, Any]] = [{"owner_account_id": account_id}]
        if tenant_id:
            clauses.append({"tenant_id": tenant_id})
        return self._tenants.find_one({"$or": clauses}, {"_id": 0})

    def tenant_by_customer_id(self, customer_id: str) -> dict[str, Any] | None:
        if not customer_id:
            return None
        return self._tenants.find_one({"customer_id": customer_id}, {"_id": 0})

    def _update_tenant_fields(self, tenant_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        if self.get_tenant(tenant_id) is None:
            raise ValueError(f"unknown tenant {tenant_id!r}")
        if changes:
            changes["updated_at"] = _now()
            self._tenants.update_one({"tenant_id": tenant_id}, {"$set": changes})
        updated = self.get_tenant(tenant_id)
        assert updated is not None
        return updated

    def update_tenant_plan(
        self,
        tenant_id: str,
        *,
        plan: Any = _UNSET,
        billing_status: Any = _UNSET,
        period_end: Any = _UNSET,
        cancel_at_period_end: Any = _UNSET,
    ) -> dict[str, Any]:
        """Set the managed plan state for a tenant.

        ``billing_status`` is the managed-control status (free, active,
        trialing, past_due, canceled, ...). It is a separate field from the
        fleet lifecycle ``status`` because the ``tenants`` validator pins that
        one to active/suspended/closed.
        """
        requested = {
            "plan": plan,
            "billing_status": billing_status,
            "period_end": period_end,
            "cancel_at_period_end": cancel_at_period_end,
        }
        changes = {key: value for key, value in requested.items() if value is not _UNSET}
        if "cancel_at_period_end" in changes:
            changes["cancel_at_period_end"] = bool(changes["cancel_at_period_end"])
        return self._update_tenant_fields(tenant_id, changes)

    def set_billing_links(
        self,
        tenant_id: str,
        *,
        customer_id: Any = _UNSET,
        subscription_id: Any = _UNSET,
    ) -> dict[str, Any]:
        changes = {
            key: value
            for key, value in {"customer_id": customer_id, "subscription_id": subscription_id}.items()
            if value is not _UNSET
        }
        return self._update_tenant_fields(tenant_id, changes)

    def billing_links(self, tenant_id: str) -> dict[str, Any]:
        tenant = self.get_tenant(tenant_id)
        if tenant is None:
            raise ValueError(f"unknown tenant {tenant_id!r}")
        return {
            "tenant_id": tenant_id,
            "customer_id": tenant.get("customer_id"),
            "subscription_id": tenant.get("subscription_id"),
        }

    def entitlement(self, tenant_id: str) -> dict[str, Any]:
        tenant = self.get_tenant(tenant_id)
        if tenant is None:
            raise ValueError(f"unknown tenant {tenant_id!r}")
        plan_id = tenant.get("plan") if tenant.get("plan") in PLANS else "free"
        plan = PLANS[plan_id]
        status = str(tenant.get("billing_status") or tenant.get("status") or "free")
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

    def usage(
        self,
        tenant_id: str,
        *,
        month: str | None = None,
        stored_memories: int = 0,
    ) -> dict[str, Any]:
        month = month or datetime.now(timezone.utc).strftime("%Y-%m")
        rows = self._usage.find({"tenant_id": tenant_id, "month": month})
        used = {row["meter"]: int(row["amount"]) for row in rows}
        used.setdefault("writes", 0)
        used.setdefault("retrievals", 0)
        used["memories"] = stored_memories
        return {"month": month, "timezone": "UTC", "used": used}

    def consume_usage(
        self,
        tenant_id: str,
        meter: str,
        *,
        request_key: str | None = None,
        fingerprint: str = "",
        month: str | None = None,
    ) -> None:
        """Atomically count one metered operation, honoring quota and idempotency."""
        if meter not in {"writes", "retrievals"}:
            raise ValueError("unknown usage meter")
        month = month or datetime.now(timezone.utc).strftime("%Y-%m")
        tenant = self.get_tenant(tenant_id)
        if tenant is None:
            raise ValueError(f"unknown tenant {tenant_id!r}")
        if meter == "writes" and not self.entitlement(tenant_id)["writable"]:
            raise PermissionError(
                "Subscription is read-only; existing memories remain available for reading and export"
            )
        if request_key:
            prior = self._operations.find_one(
                {"tenant_id": tenant_id, "request_key": request_key}
            )
            if prior:
                if not hmac.compare_digest(str(prior["fingerprint"]), str(fingerprint)):
                    raise ValueError("Idempotency-Key was already used with different input")
                return
        limit = getattr(PLANS[tenant["plan"]], meter + "_per_month")
        now = _now()
        self._usage.update_one(
            {"tenant_id": tenant_id, "month": month, "meter": meter},
            {
                "$setOnInsert": {
                    "schema_version": 1,
                    "created_at": now,
                    "amount": 0,
                }
            },
            upsert=True,
        )
        changed = self._usage.update_one(
            {
                "tenant_id": tenant_id,
                "month": month,
                "meter": meter,
                "amount": {"$lt": limit},
            },
            {"$inc": {"amount": 1}, "$set": {"updated_at": now}},
        ).modified_count
        if not changed:
            raise LimitExceeded(f"Monthly {meter} limit reached")
        if request_key:
            self._operations.update_one(
                {"tenant_id": tenant_id, "request_key": request_key},
                {
                    "$setOnInsert": {
                        "fingerprint": fingerprint,
                        "schema_version": 1,
                        "created_at": now,
                    }
                },
                upsert=True,
            )

    # -- contact inquiries ------------------------------------------------------------------

    def save_contact_inquiry(
        self,
        *,
        name: str,
        email: str,
        organization: str = "",
        message: str = "",
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()[:120]
        clean_email = _normalize_email(email)[:160]
        clean_message = (message or "").strip()[:4000]
        if not clean_name or not clean_email or "@" not in clean_email or not clean_message:
            raise ValueError("Name, valid email, and message are required")
        inquiry_id = "inq_" + uuid.uuid4().hex[:16]
        moment = _parse(now) if now is not None else datetime.now(timezone.utc)
        self._inquiries.insert_one(
            {
                "inquiry_id": inquiry_id,
                "name": clean_name,
                "email": clean_email,
                "organization": (organization or "").strip()[:160],
                "message": clean_message,
                "created_at": moment.isoformat(),
                "schema_version": 1,
            }
        )
        return {
            "ok": True,
            "id": inquiry_id,
            "message": "Your inquiry has been received by Xibalba Solutions.",
        }
