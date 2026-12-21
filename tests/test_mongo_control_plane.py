"""Control plane: Auth0-linked accounts, hashed sessions, tenant memberships."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import mongomock
import pytest

from super_cortex.mongo import ControlPlaneRepository
from super_cortex.mongo.control_plane import hash_session_token
from super_cortex.mongo.schema import ensure_collections, ensure_indexes

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


@pytest.fixture
def repo():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return ControlPlaneRepository(db), db


def test_upsert_account_is_idempotent_by_subject(repo):
    repository, _ = repo
    first = repository.upsert_account(auth0_sub="auth0|abc", email="a@example.com", display_name="A")
    second = repository.upsert_account(auth0_sub="auth0|abc", email="b@example.com", display_name="A2")
    assert first["account_id"] == second["account_id"]
    assert second["email"] == "b@example.com"
    assert repository.account_by_subject("auth0|abc")["account_id"] == first["account_id"]


def test_unknown_subject_has_no_account(repo):
    repository, _ = repo
    assert repository.account_by_subject("auth0|missing") is None
    with pytest.raises(ValueError):
        repository.upsert_account(auth0_sub="  ")


def test_session_token_is_only_stored_hashed(repo):
    repository, db = repo
    account = repository.upsert_account(auth0_sub="auth0|abc")
    repository.create_session(
        account_id=account["account_id"], raw_token="raw-secret-token", expires_at=NOW + timedelta(hours=1)
    )
    stored = db.auth_sessions.find_one({})
    assert stored["token_hash"] == hash_session_token("raw-secret-token")
    assert "raw-secret-token" not in stored.values()
    assert stored["token_hash"] != "raw-secret-token"


def test_authenticate_a_valid_session(repo):
    repository, _ = repo
    account = repository.upsert_account(auth0_sub="auth0|abc")
    repository.create_session(
        account_id=account["account_id"], raw_token="tok", expires_at=NOW + timedelta(hours=1)
    )
    result = repository.authenticate_session("tok", now=NOW)
    assert result is not None
    assert result["account"]["account_id"] == account["account_id"]
    assert "token_hash" not in result["session"]
    assert repository.sessions_for(account["account_id"])[0]["last_used_at"] is not None


def test_expired_and_revoked_sessions_are_rejected(repo):
    repository, _ = repo
    account = repository.upsert_account(auth0_sub="auth0|abc")
    repository.create_session(
        account_id=account["account_id"], raw_token="expired", expires_at=NOW - timedelta(minutes=1)
    )
    assert repository.authenticate_session("expired", now=NOW) is None

    repository.create_session(
        account_id=account["account_id"], raw_token="revoked", expires_at=NOW + timedelta(hours=1)
    )
    assert repository.revoke_session("revoked") is True
    assert repository.authenticate_session("revoked", now=NOW) is None
    assert repository.revoke_session("revoked") is False


def test_unknown_or_blank_token_is_rejected(repo):
    repository, _ = repo
    assert repository.authenticate_session("nope", now=NOW) is None
    assert repository.authenticate_session("", now=NOW) is None


def test_create_session_requires_a_known_account(repo):
    repository, _ = repo
    with pytest.raises(ValueError, match="unknown account"):
        repository.create_session(
            account_id="acct_missing", raw_token="tok", expires_at=NOW + timedelta(hours=1)
        )


def test_memberships_are_account_scoped(repo):
    repository, _ = repo
    a = repository.upsert_account(auth0_sub="auth0|a")
    b = repository.upsert_account(auth0_sub="auth0|b")
    repository.upsert_tenant(tenant_id="t1", name="Tenant One")
    repository.upsert_membership(account_id=a["account_id"], tenant_id="t1", role="operator")

    assert [m["tenant_id"] for m in repository.memberships_for(a["account_id"])] == ["t1"]
    assert repository.memberships_for(b["account_id"]) == []
    assert [t["tenant_id"] for t in repository.tenants_for(a["account_id"])] == ["t1"]


def test_membership_requires_known_account_and_tenant(repo):
    repository, _ = repo
    account = repository.upsert_account(auth0_sub="auth0|a")
    repository.upsert_tenant(tenant_id="t1", name="Tenant One")
    with pytest.raises(ValueError, match="unknown tenant"):
        repository.upsert_membership(account_id=account["account_id"], tenant_id="t2", role="reader")
    with pytest.raises(ValueError, match="unknown account"):
        repository.upsert_membership(account_id="acct_missing", tenant_id="t1", role="reader")


def test_membership_role_and_state_are_validated(repo):
    repository, _ = repo
    account = repository.upsert_account(auth0_sub="auth0|a")
    repository.upsert_tenant(tenant_id="t1", name="Tenant One")
    with pytest.raises(ValueError):
        repository.upsert_membership(account_id=account["account_id"], tenant_id="t1", role="root")
    row = repository.upsert_membership(
        account_id=account["account_id"], tenant_id="t1", role="reader", state="suspended"
    )
    assert row["role"] == "reader" and row["state"] == "suspended"


def test_tenant_upsert_is_idempotent(repo):
    repository, _ = repo
    first = repository.upsert_tenant(tenant_id="t1", name="One")
    second = repository.upsert_tenant(tenant_id="t1", name="One Renamed")
    assert first["tenant_id"] == second["tenant_id"]
    assert second["name"] == "One Renamed"
