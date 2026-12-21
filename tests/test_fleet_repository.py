"""Fleet repository reads are explicitly scoped, never collection-wide."""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.fleet_model import (
    Account,
    AssertionSource,
    DidClass,
    FleetAgent,
    FleetContext,
    FleetMembership,
    Operator,
)
from super_cortex.mongo import FleetRepository
from super_cortex.mongo.schema import ensure_collections, ensure_indexes

SUBJECT_DID = "did:integrity:agent:" + "a" * 26
OTHER_DID = "did:integrity:agent:" + "b" * 26


@pytest.fixture
def repo():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return FleetRepository(db)


def seed(repo) -> None:
    repo.upsert_operator(Operator(operator_id="op1", display_name="Jacob"))
    repo.upsert_operator(Operator(operator_id="op2", display_name="Someone else"))
    repo.upsert_account(Account(account_id="acct1", operator_id="op1", tenant_ids=frozenset({"t1"})))
    repo.upsert_account(Account(account_id="acct2", operator_id="op2", tenant_ids=frozenset({"t1"})))
    repo.upsert_agent(
        FleetAgent(
            agent_id="a1",
            did=SUBJECT_DID,
            display_name="Hermes",
            did_class=DidClass.SUBJECT,
            controlled_by_operator_id="op1",
        )
    )
    repo.upsert_agent(
        FleetAgent(
            agent_id="a2",
            did=OTHER_DID,
            display_name="Shield cloud",
            did_class=DidClass.SUBJECT,
            controlled_by_operator_id="op2",
        )
    )
    repo.upsert_membership(FleetMembership(
        agent_id="a1", tenant_id="t1", asserted_by=AssertionSource.LOCAL_CONTROL_PLANE
    ))
    repo.upsert_membership(FleetMembership(
        agent_id="a2", tenant_id="t1", asserted_by=AssertionSource.ORACLE_DIRECTORY
    ))


def ctx() -> FleetContext:
    return FleetContext(operator_id="op1", tenant_ids=frozenset({"t1"}))


def test_tenant_fleet_requires_the_tenant_in_scope(repo):
    seed(repo)
    assert len(repo.tenant_fleet(ctx(), "t1")) == 2
    with pytest.raises(PermissionError):
        repo.tenant_fleet(ctx(), "t2")


def test_operator_fleet_is_control_only(repo):
    seed(repo)
    assert [row["agent_id"] for row in repo.operator_fleet(ctx())] == ["a1"]


def test_account_fleet_requires_the_account_to_belong_to_the_operator(repo):
    seed(repo)
    with pytest.raises(PermissionError):
        repo.account_fleet(ctx(), "acct2")
    assert {row["agent_id"] for row in repo.account_fleet(ctx(), "acct1")} == {"a1", "a2"}


def test_account_fleet_intersects_with_context_tenants(repo):
    seed(repo)
    narrow = FleetContext(operator_id="op1", tenant_ids=frozenset({"t9"}))
    assert repo.account_fleet(narrow, "acct1") == []


def test_upserts_are_idempotent(repo):
    seed(repo)
    seed(repo)
    assert repo._memberships.count_documents({}) == 2
    assert repo._agents.count_documents({}) == 2
