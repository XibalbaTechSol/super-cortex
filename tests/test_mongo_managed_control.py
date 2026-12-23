"""Parity between the SQLite managed control plane and its MongoDB repository.

Every test drives the same scenario through ``ManagedControl`` (SQLite) and
``ControlPlaneRepository`` (mongomock) and compares the observable results.
Tokens and ids are random, so comparisons are normalized: statuses, counts,
stored fields and error types, never the random values themselves.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta, timezone

import mongomock
import pytest

from super_cortex.managed import LimitExceeded, ManagedConfig, ManagedControl
from super_cortex.mongo import ControlPlaneRepository
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from super_cortex.stripe_gateway import StripeGateway

AGENT_DID = "did:integrity:b1a72980e8e45e97c7b92982a89b1963e470b45fa955c9bd245f046e1e32e39a"
TENANT_ID = "tenant_xibalba_core"


class _NoNetworkStripe(StripeGateway):
    """A gateway that fails loudly: these scenarios never touch billing."""

    def request(self, *args, **kwargs):  # noqa: D401 - test double
        raise AssertionError("parity tests must not call Stripe")


@pytest.fixture
def sqlite_control(tmp_path):
    config = ManagedConfig(
        home=tmp_path / "managed",
        public_url="http://localhost:4174",
        require_auth=False,
    )
    return ManagedControl(config, stripe=_NoNetworkStripe(config))


@pytest.fixture
def mongo_control():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return ControlPlaneRepository(db), db


def _mongo_account(repo: ControlPlaneRepository, *, sub: str = "auth0|parity"):
    return repo.upsert_account(
        auth0_sub=sub,
        email="operator@xibalba.dev",
        display_name="Parity Operator",
    )


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# -- sessions -------------------------------------------------------------------------------


def _session_facts(created: dict, authenticated, csrf: bool, after_revoke) -> dict:
    return {
        "has_expiry": bool(created.get("expires_at")),
        "authenticated": authenticated is not None,
        "csrf_present": csrf,
        "after_revoke": after_revoke is None,
    }


def test_session_create_authenticate_revoke_parity(sqlite_control, mongo_control):
    repo, _ = mongo_control

    account, _, _ = sqlite_control.default_operator_context()
    sqlite_session = sqlite_control.create_session(account)
    sqlite_auth = sqlite_control.authenticate_session(sqlite_session["token"])
    sqlite_control.revoke_session(sqlite_session["token"])
    sqlite_after = sqlite_control.authenticate_session(sqlite_session["token"])
    sqlite_facts = _session_facts(
        sqlite_session,
        sqlite_auth,
        bool(sqlite_auth and sqlite_auth[2] == sqlite_session["csrf_token"]),
        sqlite_after,
    )

    mongo_account = _mongo_account(repo)
    raw_token = "parity-raw-token"
    mongo_session = repo.create_session(
        account_id=mongo_account["account_id"],
        raw_token=raw_token,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        csrf_token="parity-csrf",
        tenant_id=TENANT_ID,
    )
    mongo_auth = repo.authenticate_session(raw_token)
    repo.revoke_session(raw_token)
    mongo_after = repo.authenticate_session(raw_token)
    mongo_facts = _session_facts(
        mongo_session,
        mongo_auth,
        bool(mongo_auth and mongo_auth["session"].get("csrf_token") == "parity-csrf"),
        mongo_after,
    )

    assert sqlite_facts == mongo_facts == {
        "has_expiry": True,
        "authenticated": True,
        "csrf_present": True,
        "after_revoke": True,
    }
    # Revoking an unknown/revoked token is a no-op on both sides.
    assert not sqlite_control.revoke_session("never-issued")
    assert repo.revoke_session("never-issued") is False


def test_expired_session_is_rejected_on_both(sqlite_control, mongo_control):
    repo, _ = mongo_control
    account, _, _ = sqlite_control.default_operator_context()
    session = sqlite_control.create_session(account)
    with sqlite_control.db() as conn:
        conn.execute(
            "UPDATE account_sessions SET expires_at=? WHERE token_hash=?",
            ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(), _token_hash(session["token"])),
        )

    mongo_account = _mongo_account(repo)
    raw_token = "expired-parity-token"
    repo.create_session(
        account_id=mongo_account["account_id"],
        raw_token=raw_token,
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )

    assert sqlite_control.authenticate_session(session["token"]) is None
    assert repo.authenticate_session(raw_token) is None


# -- pairing --------------------------------------------------------------------------------


def _pairing_facts(
    pending: dict,
    approved: dict,
    first_poll: dict,
    second_poll: dict,
    expired: dict,
    events: list[dict],
    agent_ids: list[str],
) -> dict:
    return {
        "pending_status": pending["status"],
        "approved_status": approved["status"],
        "token_prefix": approved["token"][:8],
        "poll_status": first_poll["status"],
        "poll_token_matches": first_poll.get("token") == approved["token"],
        "second_poll_status": second_poll["status"],
        "expired_status": expired["status"],
        "events": [(event["event_type"], event["detail"]) for event in events],
        "agent_recorded": AGENT_DID in agent_ids,
    }


def test_pairing_request_lifecycle_parity(sqlite_control, mongo_control):
    repo, _ = mongo_control
    account, tenant, _ = sqlite_control.default_operator_context()
    mongo_account = _mongo_account(repo)
    repo.upsert_tenant(tenant_id=TENANT_ID, name="Parity Tenant")

    def run_sqlite():
        request = sqlite_control.create_pairing_request(
            device_id="workstation-01",
            device_name="Parity Workstation",
            agent_did=AGENT_DID,
            agent_name="agy",
            callback_url="http://127.0.0.1:49152/callback",
        )
        pending = sqlite_control.get_pairing_request(request["user_code"])
        approved = sqlite_control.approve_pairing_request(
            request["user_code"], account=account, tenant=tenant
        )
        first_poll = sqlite_control.poll_pairing_status(request["device_code"])
        second_poll = sqlite_control.poll_pairing_status(request["device_code"])
        expired_request = sqlite_control.create_pairing_request(
            device_id="workstation-01",
            device_name="Parity Workstation",
            agent_did=AGENT_DID,
            ttl_seconds=-1,
        )
        expired = sqlite_control.get_pairing_request(expired_request["user_code"])
        stored = sqlite_control.get_account_by_id(account["id"])
        agent_ids = json.loads(stored["agent_ids_json"])
        return _pairing_facts(
            pending, approved, first_poll, second_poll, expired,
            sqlite_control.list_auth_events(profile_id=tenant["id"]), agent_ids,
        )

    def run_mongo():
        request = repo.create_pairing_request(
            device_id="workstation-01",
            device_name="Parity Workstation",
            agent_did=AGENT_DID,
            agent_name="agy",
            callback_url="http://127.0.0.1:49152/callback",
        )
        pending = repo.get_pairing_request(request["user_code"])
        approved = repo.approve_pairing_request(
            request["user_code"],
            account_id=mongo_account["account_id"],
            tenant_id=TENANT_ID,
        )
        first_poll = repo.poll_pairing_status(request["id"])
        second_poll = repo.poll_pairing_status(request["id"])
        expired_request = repo.create_pairing_request(
            device_id="workstation-01",
            device_name="Parity Workstation",
            agent_did=AGENT_DID,
            ttl_seconds=-1,
        )
        expired = repo.get_pairing_request(expired_request["user_code"])
        stored = repo.account(mongo_account["account_id"])
        return _pairing_facts(
            pending, approved, first_poll, second_poll, expired,
            repo.list_auth_events(profile_id=TENANT_ID), stored.get("agent_ids") or [],
        )

    sqlite_facts = run_sqlite()
    mongo_facts = run_mongo()
    assert sqlite_facts == mongo_facts
    assert sqlite_facts["poll_status"] == "approved"
    assert sqlite_facts["second_poll_status"] == "redeemed"
    assert sqlite_facts["expired_status"] == "expired"
    assert sqlite_facts["agent_recorded"] is True


def test_pairing_rejects_invalid_did_on_both(sqlite_control, mongo_control):
    repo, _ = mongo_control
    for call in (
        lambda: sqlite_control.create_pairing_request(
            device_id="d", device_name="n", agent_did="not-a-did"
        ),
        lambda: repo.create_pairing_request(
            device_id="d", device_name="n", agent_did="not-a-did"
        ),
    ):
        with pytest.raises(ValueError, match="did:integrity"):
            call()


# -- auth events ----------------------------------------------------------------------------


def test_auth_event_listing_is_newest_first_and_limited(sqlite_control, mongo_control):
    repo, _ = mongo_control
    event_types = ["auth.oauth_google_login", "workspace.member_invited", "agent.device_paired"]

    with sqlite_control.db() as conn:
        for event_type in event_types:
            sqlite_control._record_event(conn, "profile_x", "x@example.com", event_type, "detail")
    for event_type in event_types:
        repo.record_auth_event(
            profile_id="profile_x",
            email="x@example.com",
            event_type=event_type,
            detail="detail",
        )

    assert [e["event_type"] for e in sqlite_control.list_auth_events("profile_x")] == [
        e["event_type"] for e in repo.list_auth_events("profile_x")
    ] == list(reversed(event_types))
    assert [e["event_type"] for e in sqlite_control.list_auth_events("profile_x", limit=2)] == [
        e["event_type"] for e in repo.list_auth_events("profile_x", limit=2)
    ] == list(reversed(event_types))[:2]
    # The profile filter excludes other profiles.
    assert sqlite_control.list_auth_events("someone_else") == repo.list_auth_events("someone_else") == []


# -- workspace invitations ------------------------------------------------------------------


def test_workspace_invitation_create_and_accept_parity(sqlite_control, mongo_control):
    repo, _ = mongo_control
    account, tenant, _ = sqlite_control.default_operator_context()
    mongo_account = _mongo_account(repo)
    repo.upsert_tenant(tenant_id=TENANT_ID, name="Parity Tenant")
    repo.upsert_workspace_membership(
        tenant_id=TENANT_ID, account_id=mongo_account["account_id"], role="owner"
    )
    invited_account = "acc_invited_parity"

    sqlite_invite = sqlite_control.invite_workspace_member(
        tenant_id=tenant["id"],
        email="  New.Member@Example.COM ",
        role="member",
        inviter_account_id=account["id"],
    )
    sqlite_accept = sqlite_control.accept_workspace_invitation(
        sqlite_invite["invite_token"], invited_account
    )
    with pytest.raises(ValueError, match="already been accepted"):
        sqlite_control.accept_workspace_invitation(sqlite_invite["invite_token"], invited_account)
    sqlite_role = next(
        m["role"] for m in sqlite_control.list_workspace_members(tenant["id"])
        if m["account_id"] == invited_account
    )
    with pytest.raises(ValueError, match="Invalid workspace role"):
        sqlite_control.invite_workspace_member(
            tenant_id=tenant["id"], email="x@example.com", role="root",
            inviter_account_id=account["id"],
        )

    mongo_invite = repo.create_workspace_invitation(
        tenant_id=TENANT_ID,
        email="  New.Member@Example.COM ",
        role="member",
        invited_by=mongo_account["account_id"],
    )
    assert repo.get_workspace_invitation(mongo_invite["invite_token"]) is not None
    mongo_accept = repo.accept_workspace_invitation(mongo_invite["invite_token"], invited_account)
    with pytest.raises(ValueError, match="already been accepted"):
        repo.accept_workspace_invitation(mongo_invite["invite_token"], invited_account)
    mongo_role = next(
        m["role"] for m in repo.list_workspace_members(TENANT_ID)
        if m["account_id"] == invited_account
    )
    with pytest.raises(ValueError, match="Invalid workspace role"):
        repo.create_workspace_invitation(
            tenant_id=TENANT_ID, email="x@example.com", role="root",
            invited_by=mongo_account["account_id"],
        )

    assert sqlite_invite["email"] == mongo_invite["email"] == "new.member@example.com"
    assert sqlite_invite["role"] == mongo_invite["role"] == "member"
    assert {k: sqlite_accept[k] for k in ("status", "tenant_id", "role", "account_id")} == {
        k: mongo_accept[k] for k in ("status", "tenant_id", "role", "account_id")
    }
    assert sqlite_role == mongo_role == "member"
    # The invitation is listed under both its tenant and its email.
    assert [i["invitation_id"] for i in repo.list_workspace_invitations(tenant_id=TENANT_ID)] == [
        mongo_invite["invitation_id"]
    ]
    assert [i["invitation_id"] for i in repo.list_workspace_invitations(email="new.member@example.com")] == [
        mongo_invite["invitation_id"]
    ]


def test_invitation_requires_owner_or_admin(sqlite_control, mongo_control):
    repo, _ = mongo_control
    account, tenant, _ = sqlite_control.default_operator_context()
    mongo_account = _mongo_account(repo)
    repo.upsert_tenant(tenant_id=TENANT_ID, name="Parity Tenant")
    repo.upsert_workspace_membership(
        tenant_id=TENANT_ID, account_id=mongo_account["account_id"], role="member"
    )
    with pytest.raises(PermissionError):
        sqlite_control.invite_workspace_member(
            tenant_id=tenant["id"], email="x@example.com", role="member",
            inviter_account_id="acc_not_a_member",
        )
    with pytest.raises(PermissionError):
        repo.create_workspace_invitation(
            tenant_id=TENANT_ID, email="x@example.com", role="member",
            invited_by=mongo_account["account_id"],
        )


# -- entitlements and usage -----------------------------------------------------------------


def test_entitlement_matches_for_active_and_expired_plans(sqlite_control, mongo_control):
    repo, _ = mongo_control
    account, tenant, _ = sqlite_control.default_operator_context()
    repo.upsert_tenant(tenant_id=TENANT_ID, name="Parity Tenant", plan="pro", status="active")
    future = int(time.time()) + 86400

    def set_sqlite(period_end: int):
        with sqlite_control.db() as conn:
            conn.execute(
                "UPDATE managed_tenants SET plan='pro', status='active', period_end=?,"
                " cancel_at_period_end=0 WHERE id=?",
                (period_end, tenant["id"]),
            )
        return sqlite_control.tenant(account)

    current = set_sqlite(future)
    repo.update_tenant_plan(
        TENANT_ID, billing_status="active", period_end=future, cancel_at_period_end=False
    )
    assert sqlite_control.entitlement(current) == repo.entitlement(TENANT_ID)

    past = int(time.time()) - 60
    expired = set_sqlite(past)
    repo.update_tenant_plan(TENANT_ID, period_end=past)
    sqlite_entitlement = sqlite_control.entitlement(expired)
    mongo_entitlement = repo.entitlement(TENANT_ID)
    assert sqlite_entitlement == mongo_entitlement
    assert sqlite_entitlement["status"] == "past_due"
    assert sqlite_entitlement["writable"] is False


def test_usage_increment_idempotency_and_limits_match(sqlite_control, mongo_control):
    repo, db = mongo_control
    account, tenant, _ = sqlite_control.default_operator_context()
    repo.upsert_tenant(tenant_id=TENANT_ID, name="Parity Tenant", plan="free")
    repo.update_tenant_plan(TENANT_ID, billing_status="free")

    def sqlite_tenant():
        return sqlite_control.tenant(account)

    assert sqlite_control.usage(sqlite_tenant()) == repo.usage(TENANT_ID)

    for meter in ("writes", "writes", "retrievals"):
        sqlite_control.consume(sqlite_tenant(), meter)
        repo.consume_usage(TENANT_ID, meter)
    assert sqlite_control.usage(sqlite_tenant())["used"] == repo.usage(TENANT_ID)["used"]

    # The same request key with the same fingerprint is a no-op on both sides.
    sqlite_control.consume(sqlite_tenant(), "writes", request_key="req-1", fingerprint="fp-1")
    repo.consume_usage(TENANT_ID, "writes", request_key="req-1", fingerprint="fp-1")
    sqlite_control.consume(sqlite_tenant(), "writes", request_key="req-1", fingerprint="fp-1")
    repo.consume_usage(TENANT_ID, "writes", request_key="req-1", fingerprint="fp-1")
    assert sqlite_control.usage(sqlite_tenant())["used"] == repo.usage(TENANT_ID)["used"]

    # Reusing the key with different input is rejected on both sides.
    with pytest.raises(ValueError, match="Idempotency-Key"):
        sqlite_control.consume(sqlite_tenant(), "writes", request_key="req-1", fingerprint="fp-2")
    with pytest.raises(ValueError, match="Idempotency-Key"):
        repo.consume_usage(TENANT_ID, "writes", request_key="req-1", fingerprint="fp-2")

    # One slot left: the next write succeeds, the one after hits the limit.
    with sqlite_control.db() as conn:
        conn.execute(
            "UPDATE managed_usage SET amount=249 WHERE tenant_id=? AND meter='writes'",
            (tenant["id"],),
        )
    db["managed_usage"].update_one(
        {"tenant_id": TENANT_ID, "meter": "writes"}, {"$set": {"amount": 249}}
    )
    sqlite_control.consume(sqlite_tenant(), "writes")
    repo.consume_usage(TENANT_ID, "writes")
    with pytest.raises(LimitExceeded):
        sqlite_control.consume(sqlite_tenant(), "writes")
    with pytest.raises(LimitExceeded):
        repo.consume_usage(TENANT_ID, "writes")

    # A non-writable subscription blocks writes on both sides.
    with sqlite_control.db() as conn:
        conn.execute("UPDATE managed_tenants SET status='canceled' WHERE id=?", (tenant["id"],))
    repo.update_tenant_plan(TENANT_ID, billing_status="canceled")
    with pytest.raises(PermissionError):
        sqlite_control.consume(sqlite_tenant(), "writes")
    with pytest.raises(PermissionError):
        repo.consume_usage(TENANT_ID, "writes")


def test_account_anchor_round_trip(mongo_control):
    repo, _ = mongo_control
    anchored = repo.ensure_account(
        account_id="acc_anchor",
        email="Anchor@Example.com",
        display_name="Anchor",
        principal_id="tenant_anchor",
        agent_ids=["did:integrity:one"],
    )
    assert anchored["account_id"] == "acc_anchor"
    assert anchored["principal_id"] == "tenant_anchor"
    assert anchored["agent_ids"] == ["did:integrity:one"]
    # Idempotent by account id, and agent ids accumulate rather than duplicate.
    repo.ensure_account(account_id="acc_anchor", display_name="Renamed", agent_ids=["did:integrity:one"])
    stored = repo.account("acc_anchor")
    assert stored["display_name"] == "Renamed"
    assert stored["agent_ids"] == ["did:integrity:one"]
    with pytest.raises(ValueError):
        repo.ensure_account(account_id="  ")
    with pytest.raises(ValueError):
        repo.ensure_account(account_id="acc_anchor", status="unknown")


def test_tenant_lookup_by_owner_and_customer(mongo_control):
    repo, _ = mongo_control
    repo.upsert_tenant(tenant_id="t1", name="One", owner_account_id="acc1")
    repo.set_billing_links("t1", customer_id="cus_1")
    assert repo.tenant_for_account(account_id="acc1")["tenant_id"] == "t1"
    assert repo.tenant_for_account(account_id="nobody", tenant_id="t1")["tenant_id"] == "t1"
    assert repo.tenant_for_account(account_id="nobody", tenant_id="t2") is None
    assert repo.tenant_by_customer_id("cus_1")["tenant_id"] == "t1"
    assert repo.tenant_by_customer_id("") is None


def test_remove_workspace_member_matches_sqlite(sqlite_control, mongo_control):
    repo, _ = mongo_control
    account, tenant, _ = sqlite_control.default_operator_context()
    with sqlite_control.db() as conn:
        conn.execute(
            "INSERT INTO workspace_memberships (id, tenant_id, account_id, role, created_at, updated_at)"
            " VALUES ('mem_target', ?, 'acc_target', 'member', '2026-01-01', '2026-01-01')",
            (tenant["id"],),
        )
    repo.ensure_account(account_id=account["id"], email=account["email"])
    repo.upsert_workspace_membership(
        tenant_id=tenant["id"], account_id=account["id"], role="owner"
    )
    repo.upsert_workspace_membership(
        tenant_id=tenant["id"], account_id="acc_target", role="member"
    )

    sqlite_control.remove_workspace_member(
        tenant_id=tenant["id"], target_account_id="acc_target", actor_account_id=account["id"]
    )
    repo.remove_workspace_member(
        tenant_id=tenant["id"], target_account_id="acc_target", actor_account_id=account["id"]
    )
    assert [m["account_id"] for m in sqlite_control.list_workspace_members(tenant["id"])] == [
        m["account_id"] for m in repo.list_workspace_members(tenant["id"])
    ]
    assert [e["event_type"] for e in sqlite_control.list_auth_events(tenant["id"])] == [
        e["event_type"] for e in repo.list_auth_events(tenant["id"])
    ] == ["workspace.member_removed"]

    # Authorization failures match on both sides.
    for call in (
        lambda: sqlite_control.remove_workspace_member(
            tenant_id=tenant["id"], target_account_id="acc_target", actor_account_id="acc_nobody"
        ),
        lambda: repo.remove_workspace_member(
            tenant_id=tenant["id"], target_account_id="acc_target", actor_account_id="acc_nobody"
        ),
    ):
        with pytest.raises(PermissionError):
            call()


def test_pairing_approval_uses_the_caller_token(mongo_control):
    repo, _ = mongo_control
    account = repo.ensure_account(account_id="acc_pair")
    request = repo.create_pairing_request(
        device_id="d", device_name="n", agent_did=AGENT_DID
    )
    approved = repo.approve_pairing_request(
        request["user_code"],
        account_id=account["account_id"],
        tenant_id="tenant_x",
        issued_token="sc_live_caller_chosen",
    )
    assert approved["token"] == "sc_live_caller_chosen"
    assert repo.get_pairing_request(request["id"], allow_user_code=False)["issued_token"] == "sc_live_caller_chosen"


def test_billing_links_round_trip(mongo_control):
    repo, _ = mongo_control
    repo.upsert_tenant(tenant_id=TENANT_ID, name="Parity Tenant")
    assert repo.billing_links(TENANT_ID) == {
        "tenant_id": TENANT_ID, "customer_id": None, "subscription_id": None
    }
    repo.set_billing_links(TENANT_ID, customer_id="cus_123", subscription_id="sub_123")
    assert repo.billing_links(TENANT_ID) == {
        "tenant_id": TENANT_ID, "customer_id": "cus_123", "subscription_id": "sub_123"
    }
    with pytest.raises(ValueError, match="unknown tenant"):
        repo.billing_links("tenant_missing")


# -- contact inquiries ----------------------------------------------------------------------


def test_contact_inquiry_matches(sqlite_control, mongo_control):
    repo, db = mongo_control
    sqlite_result = sqlite_control.save_contact_inquiry(
        name=" Ada ", email="ADA@Example.com", organization=" Org ", message=" Hello "
    )
    mongo_result = repo.save_contact_inquiry(
        name=" Ada ", email="ADA@Example.com", organization=" Org ", message=" Hello "
    )
    assert sqlite_result["ok"] == mongo_result["ok"] is True
    assert sqlite_result["message"] == mongo_result["message"]
    assert sqlite_result["id"].startswith("inq_") and mongo_result["id"].startswith("inq_")

    with sqlite_control.db() as conn:
        sqlite_row = dict(conn.execute("SELECT * FROM contact_inquiries").fetchone())
    mongo_row = db["contact_inquiries"].find_one({})
    for key in ("name", "email", "organization", "message"):
        assert sqlite_row[key] == mongo_row[key]

    with pytest.raises(ValueError):
        sqlite_control.save_contact_inquiry(name="Ada", email="not-an-email", message="Hi")
    with pytest.raises(ValueError):
        repo.save_contact_inquiry(name="Ada", email="not-an-email", message="Hi")
