"""ManagedControl parity across its SQLite and MongoDB persistence backends.

Every scenario runs twice through the same public API - once with the default
SQLite store and once with ``storage_backend() == "mongo"`` backed by mongomock -
and the normalized results are compared. Random tokens and ids are reduced to
prefixes/booleans, never compared directly.
"""

from __future__ import annotations

import json
import time

import mongomock
import pytest

from super_cortex.managed import ManagedConfig, ManagedControl
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from super_cortex.stripe_gateway import StripeGateway

AGENT_DID = "did:integrity:b1a72980e8e45e97c7b92982a89b1963e470b45fa955c9bd245f046e1e32e39a"


class _NoNetworkStripe(StripeGateway):
    """These scenarios never touch billing."""

    def request(self, *args, **kwargs):  # noqa: D401 - test double
        raise AssertionError("parity scenarios must not call Stripe")


def _mongo_database():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return db


def _controls(tmp_path, monkeypatch):
    """A ManagedControl on each backend, with its mongomock database when mongo."""
    controls = {}

    monkeypatch.setenv("CORTEX_STORAGE_BACKEND", "sqlite")
    sqlite_cfg = ManagedConfig(
        home=tmp_path / "sqlite", public_url="http://localhost:4174", require_auth=False
    )
    controls["sqlite"] = (ManagedControl(sqlite_cfg, stripe=_NoNetworkStripe(sqlite_cfg)), None)

    db = _mongo_database()
    monkeypatch.setattr("super_cortex.storage_backend.mongo_database", lambda: db)
    monkeypatch.setenv("CORTEX_STORAGE_BACKEND", "mongo")
    mongo_cfg = ManagedConfig(
        home=tmp_path / "mongo", public_url="http://localhost:4174", require_auth=False
    )
    controls["mongo"] = (ManagedControl(mongo_cfg, stripe=_NoNetworkStripe(mongo_cfg)), db)
    return controls


def _set_tenant_state(ctrl: ManagedControl, tenant_id: str, **fields) -> None:
    """Apply tenant billing state through whichever store the backend uses."""
    if ctrl.repo is not None:
        plan = fields.pop("plan", None)
        status = fields.pop("status", None)
        ctrl.repo.update_tenant_plan(
            tenant_id,
            **({"plan": plan} if plan is not None else {}),
            **({"billing_status": status} if status is not None else {}),
            **fields,
        )
        return
    assignments = ", ".join(f"{key}=?" for key in fields)
    with ctrl.db() as conn:
        conn.execute(f"UPDATE managed_tenants SET {assignments} WHERE id=?", (*fields.values(), tenant_id))


# -- login and sessions ---------------------------------------------------------------------


def _session_facts(ctrl: ManagedControl) -> dict:
    registered = ctrl.password_register(email="User@Example.org", password="a-long-password")
    login = ctrl.password_login(email="user@example.org", password="a-long-password")
    resolved = ctrl.authenticate_session(login["session"]["token"])
    ctrl.revoke_session(login["session"]["token"])
    after = ctrl.authenticate_session(login["session"]["token"])
    with pytest.raises(ValueError, match="invalid email or password"):
        ctrl.password_login(email="user@example.org", password="wrong-password")
    with pytest.raises(ValueError, match="unable to create an account"):
        ctrl.password_register(email="user@example.org", password="another-long-password")
    return {
        "email": registered["account"]["email"],
        "register_token_prefix": registered["session"]["token"][:4],
        "login_same_account": login["account"]["id"] == registered["account"]["id"],
        "resolved": resolved is not None,
        "resolved_email": resolved[0]["email"] if resolved else None,
        "csrf_matches": bool(resolved and resolved[2] == login["session"]["csrf_token"]),
        "after_revoke": after,
    }


def test_password_login_and_session_lifecycle_parity(tmp_path, monkeypatch):
    controls = _controls(tmp_path, monkeypatch)
    facts = {name: _session_facts(ctrl) for name, (ctrl, _) in controls.items()}
    assert facts["sqlite"] == facts["mongo"] == {
        "email": "user@example.org",
        "register_token_prefix": "cxs_",
        "login_same_account": True,
        "resolved": True,
        "resolved_email": "user@example.org",
        "csrf_matches": True,
        "after_revoke": None,
    }
    # The Mongo run really persisted the session in MongoDB.
    sessions = controls["mongo"][1]["auth_sessions"]
    assert sessions.count_documents({}) == 2  # register + login


def test_default_operator_session_parity(tmp_path, monkeypatch):
    controls = _controls(tmp_path, monkeypatch)
    facts = {}
    for name, (ctrl, _) in controls.items():
        account, tenant, _ = ctrl.default_operator_context()
        session = ctrl.create_session(account)
        resolved = ctrl.authenticate_session(session["token"])
        facts[name] = {
            "account": account["email"],
            "tenant": tenant["id"],
            "resolved_email": resolved[0]["email"] if resolved else None,
            "csrf_matches": bool(resolved and resolved[2] == session["csrf_token"]),
        }
    assert facts["sqlite"] == facts["mongo"]


# -- pairing --------------------------------------------------------------------------------


def _pairing_facts(ctrl: ManagedControl) -> dict:
    account, tenant, _ = ctrl.default_operator_context()
    request = ctrl.create_pairing_request(
        device_id="workstation-01",
        device_name="Parity Workstation",
        agent_did=AGENT_DID,
        agent_name="agy",
        callback_url="http://127.0.0.1:49152/callback",
    )
    pending = ctrl.get_pairing_request(request["user_code"])
    approved = ctrl.approve_pairing_request(request["user_code"], account=account, tenant=tenant)
    first_poll = ctrl.poll_pairing_status(request["device_code"])
    second_poll = ctrl.poll_pairing_status(request["device_code"])
    expired_request = ctrl.create_pairing_request(
        device_id="workstation-01",
        device_name="Parity Workstation",
        agent_did=AGENT_DID,
        ttl_seconds=-1,
    )
    expired = ctrl.get_pairing_request(expired_request["user_code"])
    stored = ctrl.get_account_by_id(account["id"])
    events = ctrl.list_auth_events(profile_id=tenant["id"])
    return {
        "verification_suffix": request["verification_uri"].split("?")[0],
        "pending_status": pending["status"],
        "approved_status": approved["status"],
        "token_prefix": approved["token"][:8],
        "poll_status": first_poll["status"],
        "poll_token_matches": first_poll.get("token") == approved["token"],
        "second_poll_status": second_poll["status"],
        "expired_status": expired["status"],
        "agent_recorded": AGENT_DID in json.loads(stored["agent_ids_json"]),
        "events": [(event["event_type"], event["detail"]) for event in events],
    }


def test_pairing_request_lifecycle_parity(tmp_path, monkeypatch):
    controls = _controls(tmp_path, monkeypatch)
    facts = {name: _pairing_facts(ctrl) for name, (ctrl, _) in controls.items()}
    assert facts["sqlite"] == facts["mongo"]
    assert facts["mongo"]["poll_status"] == "approved"
    assert facts["mongo"]["second_poll_status"] == "redeemed"
    assert facts["mongo"]["expired_status"] == "expired"
    assert facts["mongo"]["agent_recorded"] is True
    assert controls["mongo"][1]["device_pairing_requests"].count_documents({}) == 2


# -- workspace invitations ------------------------------------------------------------------


def _invitation_facts(ctrl: ManagedControl) -> dict:
    account, tenant, _ = ctrl.default_operator_context()
    invite = ctrl.invite_workspace_member(
        tenant_id=tenant["id"],
        email="  New.Member@Example.COM ",
        role="member",
        inviter_account_id=account["id"],
    )
    accepted = ctrl.accept_workspace_invitation(invite["invite_token"], "acc_invited_parity")
    with pytest.raises(ValueError, match="already been accepted"):
        ctrl.accept_workspace_invitation(invite["invite_token"], "acc_invited_parity")
    member = next(
        m for m in ctrl.list_workspace_members(tenant["id"])
        if m["account_id"] == "acc_invited_parity"
    )
    with pytest.raises(ValueError, match="Invalid workspace role"):
        ctrl.invite_workspace_member(
            tenant_id=tenant["id"], email="x@example.com", role="root",
            inviter_account_id=account["id"],
        )
    with pytest.raises(PermissionError):
        ctrl.invite_workspace_member(
            tenant_id=tenant["id"], email="x@example.com", role="member",
            inviter_account_id="acc_not_a_member",
        )
    ctrl.remove_workspace_member(
        tenant_id=tenant["id"],
        target_account_id="acc_invited_parity",
        actor_account_id=account["id"],
    )
    remaining = [m["account_id"] for m in ctrl.list_workspace_members(tenant["id"])]
    return {
        "email": invite["email"],
        "role": invite["role"],
        "invite_suffix": invite["invite_url"].split("?")[0],
        "accepted": {k: accepted[k] for k in ("status", "role", "account_id")},
        "member_role": member["role"],
        "remaining": remaining,
    }


def test_workspace_invitation_accept_parity(tmp_path, monkeypatch):
    controls = _controls(tmp_path, monkeypatch)
    facts = {name: _invitation_facts(ctrl) for name, (ctrl, _) in controls.items()}
    assert facts["sqlite"] == facts["mongo"]
    assert facts["mongo"]["email"] == "new.member@example.com"
    assert facts["mongo"]["member_role"] == "member"
    assert "acc_invited_parity" not in facts["mongo"]["remaining"]
    assert controls["mongo"][1]["workspace_invitations"].count_documents({}) == 1


# -- entitlements and usage -----------------------------------------------------------------


def _entitlement_usage_facts(ctrl: ManagedControl) -> dict:
    account, tenant, _ = ctrl.default_operator_context()
    tenant = ctrl.tenant(account)

    ctrl.consume(tenant, "writes")
    ctrl.consume(tenant, "writes")
    ctrl.consume(tenant, "retrievals")
    ctrl.consume(tenant, "writes", request_key="req-1", fingerprint="fp-1")
    ctrl.consume(tenant, "writes", request_key="req-1", fingerprint="fp-1")
    with pytest.raises(ValueError, match="Idempotency-Key"):
        ctrl.consume(tenant, "writes", request_key="req-1", fingerprint="fp-2")
    free_used = ctrl.usage(ctrl.tenant(account))["used"]
    free_entitlement = ctrl.entitlement(ctrl.tenant(account))

    _set_tenant_state(
        ctrl, tenant["id"], plan="pro", status="active", period_end=int(time.time()) + 86400
    )
    active = ctrl.entitlement(ctrl.tenant(account))
    _set_tenant_state(ctrl, tenant["id"], period_end=int(time.time()) - 60)
    expired = ctrl.entitlement(ctrl.tenant(account))
    return {
        "free_used": {k: free_used[k] for k in ("writes", "retrievals", "memories")},
        "free": free_entitlement,
        "active": active,
        "expired": expired,
    }


def test_entitlement_and_usage_parity(tmp_path, monkeypatch):
    controls = _controls(tmp_path, monkeypatch)
    facts = {name: _entitlement_usage_facts(ctrl) for name, (ctrl, _) in controls.items()}
    assert facts["sqlite"] == facts["mongo"]
    assert facts["mongo"]["free_used"] == {"writes": 3, "retrievals": 1, "memories": 0}
    assert facts["mongo"]["free"]["status"] == "free"
    assert facts["mongo"]["free"]["writable"] is True
    assert facts["mongo"]["expired"]["status"] == "past_due"
    assert facts["mongo"]["expired"]["writable"] is False


# -- contact inquiries ----------------------------------------------------------------------


def _inquiry_facts(ctrl: ManagedControl, db) -> dict:
    result = ctrl.save_contact_inquiry(
        name=" Ada ", email="ADA@Example.com", organization=" Org ", message=" Hello "
    )
    if ctrl.repo is not None:
        row = db["contact_inquiries"].find_one({})
    else:
        with ctrl.db() as conn:
            row = dict(conn.execute("SELECT * FROM contact_inquiries").fetchone())
    with pytest.raises(ValueError):
        ctrl.save_contact_inquiry(name="Ada", email="not-an-email", message="Hi")
    return {
        "ok": result["ok"],
        "message": result["message"],
        "id_prefix": result["id"][:4],
        "row": {key: row[key] for key in ("name", "email", "organization", "message")},
    }


def test_contact_inquiry_parity(tmp_path, monkeypatch):
    controls = _controls(tmp_path, monkeypatch)
    facts = {
        name: _inquiry_facts(ctrl, db) for name, (ctrl, db) in controls.items()
    }
    assert facts["sqlite"] == facts["mongo"]
    assert facts["mongo"]["row"] == {
        "name": "Ada",
        "email": "ada@example.com",
        "organization": "Org",
        "message": "Hello",
    }
    assert controls["mongo"][1]["contact_inquiries"].count_documents({}) == 1
