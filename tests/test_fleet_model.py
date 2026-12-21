"""Fleet projections keep membership, control and account separate."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from super_cortex.fleet_model import (
    Account,
    AssertionSource,
    DeploymentScope,
    DidClass,
    FleetAgent,
    FleetContext,
    FleetMembership,
    LivenessState,
    account_fleet,
    agent_tenants,
    classify_did,
    fleet_invariants,
    operator_fleet,
)

SUBJECT_DID = "did:integrity:agent:" + "a" * 26
KEY_DID = "did:integrity:" + "b" * 64
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)


def agent(agent_id: str = "a1", *, operator: str = "op1", **overrides) -> FleetAgent:
    values = {
        "agent_id": agent_id,
        "did": SUBJECT_DID,
        "display_name": f"agent-{agent_id}",
        "did_class": DidClass.SUBJECT,
        "controlled_by_operator_id": operator,
        "deployment_scope": DeploymentScope.DEDICATED_LOCAL,
    }
    values.update(overrides)
    return FleetAgent(**values)


def membership(agent_id: str = "a1", tenant_id: str = "t1", **overrides) -> FleetMembership:
    values = {
        "agent_id": agent_id,
        "tenant_id": tenant_id,
        "asserted_by": AssertionSource.LOCAL_CONTROL_PLANE,
    }
    values.update(overrides)
    return FleetMembership(**values)


def test_did_forms_are_classified_honestly():
    assert classify_did(SUBJECT_DID) is DidClass.SUBJECT
    assert classify_did(KEY_DID) is DidClass.LEGACY_KEY
    with pytest.raises(ValueError):
        classify_did("did:example:123")


def test_declared_did_class_must_match_the_did_form():
    with pytest.raises(ValueError, match="did_class"):
        agent(did=KEY_DID, did_class=DidClass.SUBJECT)
    FleetAgent(
        agent_id="a1", did=KEY_DID, display_name="legacy", did_class=DidClass.LEGACY_KEY
    )


def test_account_fleet_and_operator_fleet_answer_different_questions():
    agents = [agent("a1", operator="op1"), agent("a2", operator="op2")]
    memberships = [membership("a1", "t1"), membership("a2", "t1")]

    by_account = {a.agent_id for a in account_fleet(agents, memberships, tenant_ids=["t1"])}
    by_operator = {a.agent_id for a in operator_fleet(agents, "op1")}

    assert by_account == {"a1", "a2"}  # both serve the tenant
    assert by_operator == {"a1"}  # only one is controlled by op1
    assert by_account != by_operator


def test_agent_tenants_comes_from_membership():
    memberships = [membership("a1", "t1"), membership("a1", "t2"), membership("a2", "t1")]
    assert agent_tenants(memberships, "a1") == {"t1", "t2"}


def test_membership_requires_an_assertion_source():
    with pytest.raises(ValueError, match="asserted_by"):
        FleetMembership(agent_id="a1", tenant_id="t1", asserted_by="")


def test_duplicate_membership_is_a_defect():
    problems = fleet_invariants([agent()], [membership(), membership()])
    assert any("duplicate membership" in problem for problem in problems)


def test_synthetic_agent_cannot_be_asserted_by_the_oracle():
    problems = fleet_invariants(
        [agent(synthetic=True)],
        [membership(asserted_by=AssertionSource.ORACLE_DIRECTORY)],
    )
    assert any("synthetic agent asserted by the oracle" in problem for problem in problems)


def test_active_liveness_requires_an_observation():
    problems = fleet_invariants([agent()], [membership(liveness_state=LivenessState.ACTIVE)])
    assert any("active without an observation" in problem for problem in problems)
    assert fleet_invariants(
        [agent()],
        [membership(liveness_state=LivenessState.ACTIVE, last_seen_at=NOW)],
    ) == []


def test_membership_for_unknown_agent_is_a_defect():
    problems = fleet_invariants([], [membership("ghost")])
    assert any("unknown agent" in problem for problem in problems)


def test_fleet_context_requires_an_explicit_tenant_set():
    with pytest.raises(ValueError, match="tenant"):
        FleetContext(operator_id="op1", tenant_ids=frozenset())
    ctx = FleetContext(operator_id="op1", tenant_ids=frozenset({"t1"}))
    assert ctx.tenant_filter() == {"tenant_id": {"$in": ["t1"]}}


def test_account_is_not_a_tenant():
    account = Account(account_id="acct1", operator_id="op1", tenant_ids=frozenset({"t1"}))
    assert account.tenant_ids == frozenset({"t1"})
    assert not hasattr(account, "tenant_id")
