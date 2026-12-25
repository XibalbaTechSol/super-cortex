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
import ssl
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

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


class ManagedControl:
    """Unified user account, agent pairing, and Stripe subscription control plane.

    Persistence is the MongoDB ControlPlaneRepository. Account dicts keep the
    legacy row shape (id/profile_id/agent_ids_json/...) at this boundary so
    existing callers are unchanged; ``_account_view`` translates.
    """

    def __init__(
        self,
        config: ManagedConfig,
        *,
        stripe: StripeGateway | None = None,
        store: Any = None,
        mongo_db: Any = None,
    ) -> None:
        self.config = config
        self.config.home.mkdir(parents=True, exist_ok=True)
        # Retained for call-site compatibility; no SQLite file is created.
        self.db_path = self.config.home / "managed_control.sqlite3"
        self.stripe = stripe or StripeGateway(config)
        self.provenance_store = store
        if mongo_db is None:
            mongo_db = _storage_backend.mongo_database()
        from .mongo.control_plane import ControlPlaneRepository

        self.repo = ControlPlaneRepository(mongo_db)
        self._seed_operator()

    # -- account view translation -------------------------------------------------

    @staticmethod
    def _account_view(document: dict[str, Any] | None) -> dict[str, Any] | None:
        """Shape a MongoDB account document like a legacy accounts row."""
        if not document:
            return None
        return {
            "id": document.get("account_id"),
            "email": document.get("email") or "",
            "display_name": document.get("display_name") or "",
            "password_hash": document.get("password_hash") or "",
            "password_salt": document.get("password_salt") or "",
            "profile_id": document.get("principal_id") or "",
            "status": document.get("status") or "active",
            "role": document.get("role") or "operator",
            "email_verified": document.get("email_verified", 1),
            "approval_status": document.get("approval_status") or "approved",
            "agent_ids_json": json.dumps(document.get("agent_ids") or []),
            "created_at": document.get("created_at"),
            "updated_at": document.get("updated_at"),
        }

    def _account_by_id(self, account_id: str) -> dict[str, Any] | None:
        return self._account_view(self.repo.account(account_id))

    def _seed_operator(self) -> None:
        """Seed the default operator account/tenant for local studio mode."""
        if self.config.require_auth or self.repo.first_account() is not None:
            return
        default_acc_id = "acc_xibalba_operator"
        default_tenant_id = "tenant_xibalba_core"
        # Sign-in is Auth0-only; the local operator row carries an
        # unusable random password so no password login path exists.
        salt, digest = _password_hash(secrets.token_urlsafe(24))
        self.repo.ensure_account(
            account_id=default_acc_id,
            email="operator@xibalba.dev",
            display_name="Xibalba Executive Operator",
            principal_id=default_tenant_id,
            status="active",
            agent_ids=[
                "did:integrity:68fed1331613937555a59398223e8e87520a87dd0305aac4fd7ecdc32a14a861",
                "did:integrity:b1a72980e8e45e97c7b92982a89b1963e470b45fa955c9bd245f046e1e32e39a",
                "did:integrity:f07438ae1fb67f6ab1a21df87fb4771bead162c502c6e98cfa0bbdd7020a7e75",
            ],
        )
        self.repo.set_account_password(default_acc_id, digest, salt)
        self.repo.set_account_fields(
            default_acc_id,
            {"role": "operator", "email_verified": 1, "approval_status": "approved"},
        )
        self.repo.upsert_tenant(
            tenant_id=default_tenant_id,
            name=f"Workspace {default_tenant_id}",
            plan="free",
            status="active",
            owner_account_id=default_acc_id,
        )
        self.repo.update_tenant_plan(default_tenant_id, billing_status="free")
        self.repo.upsert_workspace_membership(
            tenant_id=default_tenant_id,
            account_id=default_acc_id,
            role="owner",
        )

    def _mirror_account(self, account: dict[str, Any] | None) -> None:
        """Anchor an external account dict in MongoDB (idempotent)."""
        if not account:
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
        if account.get("password_hash") and account.get("password_salt"):
            self.repo.set_account_password(
                str(account["id"]),
                str(account["password_hash"]),
                str(account["password_salt"]),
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
        """Create the MongoDB tenant for a tenant view if it is missing."""
        if not tenant:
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

    def _record_event(self, profile_id: str, email: str, event_type: str, detail: str = "") -> None:
        self.repo.record_auth_event(
            profile_id=profile_id, email=email, event_type=event_type, detail=detail
        )

    def list_auth_events(self, profile_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return self.repo.list_auth_events(profile_id, limit)

    # -------------------------------------------------------------------------
    # USER ACCOUNTS & AUTHENTICATION
    # -------------------------------------------------------------------------
    def create_session(self, account: dict[str, Any]) -> dict[str, Any]:
        raw_token = "cxs_" + secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(24)
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=SESSION_TTL_HOURS)).isoformat()
        self._mirror_account(account)
        self.repo.create_session(
            account_id=account["id"],
            raw_token=raw_token,
            expires_at=expires_at,
            csrf_token=csrf_token,
            tenant_id=account["profile_id"],
        )
        return {
            "token": raw_token,
            "csrf_token": csrf_token,
            "expires_at": expires_at,
        }

    def revoke_session(self, raw_token: str) -> None:
        if not raw_token:
            return
        self.repo.revoke_session(raw_token)

    def authenticate_session(self, raw_token: str | None) -> tuple[dict[str, Any], dict[str, Any], str] | None:
        """Validate session cookie or bearer token and return (account, tenant, csrf_token)."""
        if not raw_token:
            return None
        resolved = self.repo.authenticate_session(raw_token.strip())
        if not resolved:
            return None
        account = self._account_by_id(resolved["account"]["account_id"])
        if not account or account.get("status") != "active":
            return None
        tenant = self.tenant(account)
        return account, tenant, str(resolved["session"].get("csrf_token") or "")

    def default_operator_context(self) -> tuple[dict[str, Any], dict[str, Any], str]:
        """Return the seeded default operator account & tenant for local studio zero-friction mode."""
        first = self.repo.first_account()
        if first is None:
            self._seed_operator()
            first = self.repo.first_account()
        account = self._account_view(first)
        if account is None:
            raise RuntimeError("no operator account is seeded")
        tenant = self.tenant(account)
        return account, tenant, "local_studio_csrf"

    def get_account_by_id(self, account_id: str) -> dict[str, Any] | None:
        return self._account_by_id(account_id)

    def update_account_profile(
        self, account_id: str, *, display_name: str | None = None, agent_ids: list[str] | None = None
    ) -> dict[str, Any]:
        account = self._account_by_id(account_id)
        if not account:
            raise KeyError("Account not found")
        new_name = (display_name.strip()[:120] if display_name is not None else account["display_name"]) or account["display_name"]
        if agent_ids is not None:
            for did in agent_ids:
                if not did.startswith("did:integrity:") or len(did) > 160:
                    raise ValueError("Agent IDs must be valid did:integrity: identifiers")
            new_agents = list(agent_ids)
        else:
            try:
                new_agents = json.loads(account.get("agent_ids_json") or "[]")
            except Exception:
                new_agents = []
        self.repo.set_account_fields(
            account_id, {"display_name": new_name, "agent_ids": new_agents}
        )
        updated = self._account_by_id(account_id)
        assert updated is not None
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

    def get_pairing_request(self, code: str, *, allow_user_code: bool = True) -> dict[str, Any] | None:
        code_clean = code.strip()
        if not code_clean:
            return None
        return self.repo.get_pairing_request(code_clean, allow_user_code=allow_user_code)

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

        self._mirror_account(account)
        approved = self.repo.approve_pairing_request(
            code,
            account_id=account["id"],
            tenant_id=tenant["id"],
            issued_token=raw_token,
        )
        return {
            "status": "approved",
            "token": approved["token"],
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
        return self.repo.poll_pairing_status(code)

    # -------------------------------------------------------------------------
    # MULTI-TENANT WORKSPACE SHARING & RBAC
    # -------------------------------------------------------------------------
    def list_workspace_members(self, tenant_id: str) -> list[dict[str, Any]]:
        """Lists all members and their roles within a tenant workspace."""
        members = self.repo.list_workspace_members(tenant_id)
        for member in members:
            member.setdefault("id", member.get("membership_id"))
        return members

    def invite_workspace_member(
        self,
        *,
        tenant_id: str,
        email: str,
        role: str = "member",
        inviter_account_id: str,
    ) -> dict[str, Any]:
        """Creates a workspace member invitation with cryptographic token."""
        _normalize_email(email)
        allowed_roles = {"admin", "member", "auditor", "agent"}
        if role not in allowed_roles:
            raise ValueError(f"Invalid workspace role '{role}'. Allowed: {allowed_roles}")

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

    def accept_workspace_invitation(self, token: str, account_id: str) -> dict[str, Any]:
        """Accepts a workspace invitation and grants membership role."""
        return self.repo.accept_workspace_invitation(token, account_id)

    def remove_workspace_member(self, *, tenant_id: str, target_account_id: str, actor_account_id: str) -> None:
        """Removes a member from the workspace."""
        self.repo.remove_workspace_member(
            tenant_id=tenant_id,
            target_account_id=target_account_id,
            actor_account_id=actor_account_id,
        )

    # -------------------------------------------------------------------------
    # STRIPE SUBSCRIPTION & USAGE CONTROL PLANE
    # -------------------------------------------------------------------------
    def tenant(self, account: dict[str, Any]) -> dict[str, Any]:
        document = self.repo.tenant_for_account(
            account_id=account["id"], tenant_id=account.get("profile_id")
        )
        if document is None:
            tenant_id = account.get("profile_id") or ("t-" + uuid.uuid4().hex)
            self.repo.upsert_tenant(
                tenant_id=tenant_id,
                name=f"Workspace {tenant_id}",
                plan="free",
                status="active",
                owner_account_id=account["id"],
            )
            self.repo.update_tenant_plan(tenant_id, billing_status="free")
            document = self.repo.get_tenant(tenant_id)
        assert document is not None
        return self._managed_tenant_view(document)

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
        stored_memories = 0
        if self.provenance_store is not None:
            try:
                stored_memories = len(self.provenance_store.list_memories(limit=50000))
            except Exception:
                stored_memories = 0
        return self.repo.usage(tenant["id"], stored_memories=stored_memories)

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
        self.repo.consume_usage(
            tenant["id"], meter, request_key=request_key, fingerprint=fingerprint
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

        customer_id = tenant.get("customer_id")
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
            self.repo.set_billing_links(tenant["id"], customer_id=customer_id)

        attempt = uuid.uuid4().hex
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
        return {"url": str(session["url"])}

    def portal(self, account: dict[str, Any]) -> dict[str, Any]:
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
        if self.repo.stripe_event_seen(event["id"]):
            return {"received": True, "duplicate": True}
        customer_id = obj.get("customer")
        document = self.repo.tenant_by_customer_id(customer_id)
        tenant = self._managed_tenant_view(document) if document else None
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
            self.repo.record_stripe_event(event["id"])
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
        self.repo.update_tenant_plan(
            tenant["id"],
            plan=plan_id,
            billing_status=str(sub["status"]),
            period_end=period_end,
            cancel_at_period_end=bool(sub.get("cancel_at_period_end")),
        )
        self.repo.set_billing_links(tenant["id"], subscription_id=sub_id)
        self.repo.record_stripe_event(event["id"])
        return {"received": True}

    def save_contact_inquiry(
        self, *, name: str, email: str, organization: str = "", message: str = ""
    ) -> dict[str, Any]:
        clean_name = name.strip()[:120]
        clean_email = _normalize_email(email)[:160]
        clean_message = message.strip()[:4000]
        if not clean_name or not clean_email or "@" not in clean_email or not clean_message:
            raise ValueError("Name, valid email, and message are required")
        return self.repo.save_contact_inquiry(
            name=name, email=email, organization=organization, message=message
        )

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

    # -------------------------------------------------------------------------
    # OAUTH & PASSWORD AUTHENTICATION
    # -------------------------------------------------------------------------
    def _create_account_with_tenant(
        self,
        *,
        email: str,
        display_name: str,
        password_hash: str,
        password_salt: str,
    ) -> dict[str, Any]:
        """Create account + tenant + owner membership with a fresh unique tenant id."""
        norm_email = _normalize_email(email)
        slug = re.sub(r"[^a-z0-9-]", "-", norm_email.split("@")[0].lower())[:28].strip("-") or "operator"
        base_tenant = f"{slug}-org"
        tenant_id = base_tenant
        suffix = 1
        while (
            self.repo.get_tenant(tenant_id) is not None
            or self.repo.account_with_principal(tenant_id)
        ):
            tenant_id = f"{base_tenant}-{suffix}"
            suffix += 1
        account_id = "acc_" + uuid.uuid4().hex[:20]
        self.repo.ensure_account(
            account_id=account_id,
            email=norm_email,
            display_name=display_name,
            principal_id=tenant_id,
            status="active",
        )
        self.repo.set_account_password(account_id, password_hash, password_salt)
        self.repo.set_account_fields(
            account_id,
            {"role": "operator", "email_verified": 1, "approval_status": "approved"},
        )
        self.repo.upsert_tenant(
            tenant_id=tenant_id,
            name=f"Workspace {tenant_id}",
            plan="free",
            status="active",
            owner_account_id=account_id,
        )
        self.repo.update_tenant_plan(tenant_id, billing_status="free")
        self.repo.upsert_workspace_membership(
            tenant_id=tenant_id,
            account_id=account_id,
            role="owner",
        )
        account = self._account_by_id(account_id)
        assert account is not None
        return account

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

        existing = self.repo.account_by_email(norm_email)
        if existing is not None:
            account = self._account_view(existing)
            assert account is not None
            shield_tenant = os.getenv("SHIELD_TENANT_ID", "").strip()
            old_tid = str(account.get("profile_id") or "")
            slug = re.sub(r"[^a-z0-9-]", "-", norm_email.split("@")[0].lower())[:28].strip("-") or "operator"
            base_tenant = f"{slug}-org"
            if (
                old_tid.startswith("t-")
                and shield_tenant
                and base_tenant == shield_tenant
                and self.repo.get_tenant(base_tenant) is None
                and not self.repo.account_with_principal(base_tenant)
            ):
                self.repo.rename_tenant(
                    old_id=old_tid, new_id=base_tenant, account_id=account["id"]
                )
                account = self._account_by_id(account["id"])
                assert account is not None
            self.repo.set_account_fields(
                account["id"], {"email_verified": 1, "approval_status": "approved"}
            )
            self._record_event(
                account["profile_id"],
                norm_email,
                f"auth.oauth_{provider}_login",
                f"provider_uid={provider_user_id}",
            )
        else:
            salt, digest = _password_hash(secrets.token_urlsafe(24))
            account = self._create_account_with_tenant(
                email=norm_email,
                display_name=clean_name,
                password_hash=digest,
                password_salt=salt,
            )
            self._record_event(
                account["profile_id"],
                norm_email,
                f"auth.oauth_{provider}_signup",
                f"provider_uid={provider_user_id}",
            )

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
        document = self.repo.account_by_email(norm_email)
        if document is None:
            _burn_password_check(password)
            raise failure
        account = self._account_view(document)
        assert account is not None
        if account.get("status") != "active" or not _verify_password(
            password,
            str(account.get("password_hash") or ""),
            str(account.get("password_salt") or ""),
        ):
            raise failure
        self.repo.set_account_fields(account["id"], {})
        self._record_event(account["profile_id"], norm_email, "auth.password_login")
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
        if self.repo.account_by_email(norm_email) is not None:
            # Deliberately the same shape as a rejected credential: never
            # confirm that an address already has an account.
            raise ValueError("unable to create an account with those details")
        salt, digest = _password_hash(password)
        account = self._create_account_with_tenant(
            email=norm_email,
            display_name=clean_name,
            password_hash=digest,
            password_salt=salt,
        )
        self._record_event(account["profile_id"], norm_email, "auth.password_signup")
        session = self.create_session(account)
        return {"account": self._public_account(account), "session": session, "provider": "password"}

    def password_change(
        self, *, account: dict[str, Any], current_password: str, new_password: str
    ) -> None:
        """Rotate the password of the signed-in account after re-verifying the old one."""
        if len(new_password or "") < 10:
            raise ValueError("password must be at least 10 characters")
        current = self._account_by_id(account["id"])
        if not current or not _verify_password(
            current_password, str(current.get("password_hash") or ""), str(current.get("password_salt") or "")
        ):
            raise ValueError("current password is incorrect")
        salt, digest = _password_hash(new_password)
        self.repo.set_account_password(current["id"], digest, salt)
        self._record_event(current["profile_id"], current["email"], "auth.password_change")

    def password_set_for_email(self, *, email: str, new_password: str) -> dict[str, Any]:
        """Operator bootstrap: set a password on an existing account by email."""
        if len(new_password or "") < 10:
            raise ValueError("password must be at least 10 characters")
        norm_email = _normalize_email(email)
        document = self.repo.account_by_email(norm_email)
        if document is None:
            raise ValueError("account not found")
        account = self._account_view(document)
        assert account is not None
        salt, digest = _password_hash(new_password)
        self.repo.set_account_password(account["id"], digest, salt)
        self._record_event(account["profile_id"], norm_email, "auth.password_set_by_operator")
        return self._public_account(account)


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
