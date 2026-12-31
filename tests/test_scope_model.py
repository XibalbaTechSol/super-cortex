"""Scope, identity and containment rules (unified ontology scope model)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from super_cortex.fleet_model import DidClass
from super_cortex.memory_model import VisibilityScope
from super_cortex.scope_model import (
    ActionClass,
    AgentIdentity,
    AuthorityGrant,
    MemoryShare,
    NamespacePolicy,
    NamespaceScope,
    PublicationRecord,
    ScopeRef,
    authorize_action,
    effective_visibility,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
PAST = NOW - timedelta(days=1)
FUTURE = NOW + timedelta(days=1)
DID = "did:integrity:agent:" + "a" * 26


def identity(**overrides) -> AgentIdentity:
    values = {
        "identity_id": "id1",
        "agent_id": "agent-1",
        "subject_id": "subject-1",
        "did": DID,
        "did_class": DidClass.SUBJECT,
        "key_algorithm": "ed25519",
        "public_key_fingerprint": "f" * 64,
        "valid_from": PAST,
    }
    values.update(overrides)
    return AgentIdentity(**values)


def grant(**overrides) -> AuthorityGrant:
    values = {
        "grant_id": "g1",
        "principal_id": "principal-1",
        "agent_id": "agent-1",
        "tenant_id": "t1",
        "action_class": ActionClass.EXECUTE,
        "valid_from": PAST,
        "valid_until": FUTURE,
    }
    values.update(overrides)
    return AuthorityGrant(**values)


def share(**overrides) -> MemoryShare:
    values = {
        "share_id": "s1",
        "from_tenant_id": "t1",
        "recipient_id": "t2",
        "purpose": "incident review",
        "expires_at": FUTURE,
        "memory_id": "mem1",
    }
    values.update(overrides)
    return MemoryShare(**values)


def policy(scope: NamespaceScope = NamespaceScope.TENANT, **overrides) -> NamespacePolicy:
    values = {
        "namespace_id": "ns1",
        "tenant_id": "t1",
        "scope": scope,
        "bound_agent_id": "agent-1",
        "workspace_id": "ws1",
    }
    values.update(overrides)
    return NamespacePolicy(**values)


def publication(**overrides) -> PublicationRecord:
    values = {
        "publication_id": "p1",
        "memory_id": "mem1",
        "tenant_id": "t1",
        "published_by": "principal-1",
        "published_at": PAST,
    }
    values.update(overrides)
    return PublicationRecord(**values)


def test_scope_chain_is_ordered():
    ref = ScopeRef(organization_id="org1", tenant_id="t1", workspace_id="ws1", namespace_id="ns1")
    assert ref.chain() == ("org1", "t1", "ws1", "ns1")
    with pytest.raises(ValueError):
        ScopeRef(organization_id="", tenant_id="t1")


def test_identity_requires_an_integrity_did():
    with pytest.raises(ValueError):
        identity(did="did:example:123")


def test_identity_window_and_rotation():
    assert identity().is_active(NOW)
    assert not identity(valid_from=FUTURE).is_active(NOW)
    assert not identity(valid_until=PAST).is_active(NOW)
    assert not identity(revoked_at=PAST).is_active(NOW)
    rotated = identity(identity_id="id2", supersedes_identity_id="id1")
    assert rotated.supersedes_identity_id == "id1"


def test_grant_rank_window_and_tenant():
    assert grant().is_active(agent_id="agent-1", tenant_id="t1", action_class=ActionClass.READ, now=NOW)
    assert grant().is_active(agent_id="agent-1", tenant_id="t1", action_class=ActionClass.EXECUTE, now=NOW)
    assert not grant().is_active(agent_id="agent-1", tenant_id="t1", action_class=ActionClass.ESCALATE, now=NOW)
    assert not grant().is_active(agent_id="agent-2", tenant_id="t1", action_class=ActionClass.READ, now=NOW)
    assert not grant().is_active(agent_id="agent-1", tenant_id="t2", action_class=ActionClass.READ, now=NOW)
    assert not grant(revoked_at=PAST).is_active(agent_id="agent-1", tenant_id="t1", action_class=ActionClass.READ, now=NOW)
    assert not grant(valid_until=PAST).is_active(agent_id="agent-1", tenant_id="t1", action_class=ActionClass.READ, now=NOW)


def test_authorize_action_accepts_any_covering_grant():
    grants = [grant(grant_id="g1", action_class=ActionClass.READ), grant(grant_id="g2", action_class=ActionClass.EXECUTE)]
    assert authorize_action(grants, agent_id="agent-1", tenant_id="t1", action_class="execute", now=NOW)
    assert not authorize_action(grants, agent_id="agent-1", tenant_id="t1", action_class="escalate", now=NOW)


def test_grant_expiry_is_mandatory():
    with pytest.raises(ValueError, match="valid_until"):
        grant(valid_until=None)


def test_share_targets_exactly_one_record_or_namespace():
    with pytest.raises(ValueError, match="exactly one"):
        share(memory_id=None)
    with pytest.raises(ValueError, match="exactly one"):
        share(namespace_id="ns1")  # both set
    share(memory_id=None, namespace_id="ns1")


def test_share_requires_purpose_and_expiry():
    with pytest.raises(ValueError, match="purpose"):
        share(purpose="short")
    with pytest.raises(ValueError, match="expires_at"):
        share(expires_at=None)


def test_share_expiry_and_revocation():
    assert share().is_active(recipient_id="t2", now=NOW)
    assert not share().is_active(recipient_id="t3", now=NOW)
    assert not share(expires_at=PAST).is_active(now=NOW)
    assert not share(revoked_at=PAST).is_active(now=NOW)


def test_share_covers_its_target_only():
    assert share().covers(memory_id="mem1", namespace_id="ns1")
    assert not share().covers(memory_id="mem2", namespace_id="ns1")
    assert share(memory_id=None, namespace_id="ns1").covers(memory_id=None, namespace_id="ns1")


def test_private_namespace_is_bound_to_its_agent():
    with pytest.raises(ValueError, match="bound agent"):
        policy(NamespaceScope.AGENT_PRIVATE, bound_agent_id=None)


def test_private_namespace_denies_other_agents_and_tenants():
    rule = policy(NamespaceScope.AGENT_PRIVATE)
    assert effective_visibility(
        policy=rule, asserted=VisibilityScope.PRIVATE,
        requester_agent_id="agent-1", requester_tenant_id="t1", now=NOW,
    ) is VisibilityScope.PRIVATE
    with pytest.raises(PermissionError):
        effective_visibility(
            policy=rule, asserted=VisibilityScope.PRIVATE,
            requester_agent_id="agent-2", requester_tenant_id="t1", now=NOW,
        )
    with pytest.raises(PermissionError):
        effective_visibility(
            policy=rule, asserted=VisibilityScope.PRIVATE,
            requester_agent_id="agent-1", requester_tenant_id="t2", now=NOW,
        )


def test_workspace_namespace_requires_the_workspace():
    rule = policy(NamespaceScope.WORKSPACE)
    assert effective_visibility(
        policy=rule, asserted=VisibilityScope.TENANT,
        requester_agent_id="agent-2", requester_tenant_id="t1",
        requester_workspace_ids=frozenset({"ws1"}), now=NOW,
    ) is VisibilityScope.NAMESPACE
    with pytest.raises(PermissionError):
        effective_visibility(
            policy=rule, asserted=VisibilityScope.NAMESPACE,
            requester_agent_id="agent-2", requester_tenant_id="t1", now=NOW,
        )


def test_tenant_namespace_does_not_cross_tenants():
    rule = policy(NamespaceScope.TENANT)
    assert effective_visibility(
        policy=rule, asserted=VisibilityScope.TENANT,
        requester_agent_id="agent-2", requester_tenant_id="t1", now=NOW,
    ) is VisibilityScope.TENANT
    with pytest.raises(PermissionError):
        effective_visibility(
            policy=rule, asserted=VisibilityScope.TENANT,
            requester_agent_id="agent-2", requester_tenant_id="t2", now=NOW,
        )


def test_cross_tenant_read_requires_an_active_share():
    rule = policy(NamespaceScope.SHARED_EXTERNAL)
    assert effective_visibility(
        policy=rule, asserted=VisibilityScope.SHARED,
        requester_agent_id="agent-2", requester_tenant_id="t2",
        shares=[share()], memory_id="mem1", now=NOW,
    ) is VisibilityScope.SHARED
    with pytest.raises(PermissionError):
        effective_visibility(
            policy=rule, asserted=VisibilityScope.SHARED,
            requester_agent_id="agent-2", requester_tenant_id="t2",
            shares=[share(expires_at=PAST)], memory_id="mem1", now=NOW,
        )


def test_public_requires_a_publication_record():
    rule = policy(NamespaceScope.PUBLIC)
    assert effective_visibility(
        policy=rule, asserted=VisibilityScope.PUBLIC,
        requester_agent_id="agent-2", requester_tenant_id="t2",
        publication=publication(), memory_id="mem1", now=NOW,
    ) is VisibilityScope.PUBLIC
    with pytest.raises(PermissionError):
        effective_visibility(
            policy=rule, asserted=VisibilityScope.PUBLIC,
            requester_agent_id="agent-2", requester_tenant_id="t2", memory_id="mem1", now=NOW,
        )


def test_asserted_visibility_is_a_ceiling_not_a_floor():
    rule = policy(NamespaceScope.TENANT)
    assert effective_visibility(
        policy=rule, asserted=VisibilityScope.PRIVATE,
        requester_agent_id="agent-2", requester_tenant_id="t1", now=NOW,
    ) is VisibilityScope.PRIVATE
    assert effective_visibility(
        policy=rule, asserted=VisibilityScope.PUBLIC,
        requester_agent_id="agent-2", requester_tenant_id="t1", now=NOW,
    ) is VisibilityScope.TENANT
