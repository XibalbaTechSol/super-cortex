"""Containment is resolved from namespace policy and evidence, not asserted."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import mongomock
import pytest

from super_cortex.fleet_model import DidClass
from super_cortex.memory_model import VisibilityScope
from super_cortex.mongo import ScopeRepository, TenantContext
from super_cortex.mongo.schema import ensure_collections, ensure_indexes

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
PAST = NOW - timedelta(days=1)
FUTURE = NOW + timedelta(days=1)
NOW_ISO = NOW.isoformat()
DID = "did:integrity:agent:" + "a" * 26
MEMORY = "mem1"
NS = "ns1"


@pytest.fixture
def db():
    database = mongomock.MongoClient()["test"]
    ensure_collections(database, with_validators=False)
    ensure_indexes(database)
    return database


@pytest.fixture
def repo(db):
    return ScopeRepository(db)


def ctx(*, agent: str = "agent-1", tenant: str = "t1", workspaces: tuple[str, ...] = ()) -> TenantContext:
    return TenantContext(
        tenant_id=tenant,
        namespace_ids=frozenset({NS}),
        agent_id=agent,
        workspace_ids=frozenset(workspaces),
    )


def seed_namespace(
    db,
    *,
    scope: str = "tenant",
    bound_agent: str | None = "agent-1",
    workspace: str | None = None,
    tenant: str = "t1",
) -> None:
    db.namespaces.insert_one(
        {
            "namespace_id": NS,
            "tenant_id": tenant,
            "name": "agent memory",
            "scope_type": "shared",
            "scope": scope,
            "bound_agent_id": bound_agent,
            "workspace_id": workspace,
            "schema_version": 1,
            "created_at": NOW_ISO,
        }
    )


def seed_share(db, *, recipient: str = "t2", expires_at: datetime = FUTURE) -> None:
    db.memory_shares.insert_one(
        {
            "shared_memory_id": MEMORY,
            "recipient_id": recipient,
            "recipient_kind": "tenant",
            "granted_by_id": "principal-1",
            "purpose": "incident review",
            "expires_at": expires_at.isoformat(),
            "from_tenant_id": "t1",
            "tenant_id": "t1",
            "schema_version": 1,
            "created_at": NOW_ISO,
        }
    )


def seed_publication(db) -> None:
    db.publication_records.insert_one(
        {
            "publication_id": "p1",
            "memory_id": MEMORY,
            "tenant_id": "t1",
            "published_by": "principal-1",
            "published_at": PAST.isoformat(),
            "revoked_at": None,
            "schema_version": 1,
            "created_at": NOW_ISO,
        }
    )


def seed_grant(db, *, action: str = "execute", valid_until: datetime = FUTURE, revoked_at=None) -> None:
    db.authority_grants.insert_one(
        {
            "grant_id": "g1",
            "principal_id": "principal-1",
            "agent_id": "agent-1",
            "tenant_id": "t1",
            "action_class": action,
            "valid_from": PAST.isoformat(),
            "valid_until": valid_until.isoformat(),
            "revoked_at": revoked_at.isoformat() if revoked_at else None,
            "schema_version": 1,
            "created_at": NOW_ISO,
        }
    )


def test_private_namespace_is_bound_to_one_agent(db, repo):
    seed_namespace(db, scope="agent_private", bound_agent="agent-1")
    assert repo.can_read(
        ctx(), memory_id=MEMORY, namespace_id=NS, asserted=VisibilityScope.PRIVATE, now=NOW
    ) is VisibilityScope.PRIVATE
    with pytest.raises(PermissionError):
        repo.can_read(
            ctx(agent="agent-2"), memory_id=MEMORY, namespace_id=NS,
            asserted=VisibilityScope.PRIVATE, now=NOW,
        )


def test_workspace_namespace_needs_the_workspace(db, repo):
    seed_namespace(db, scope="workspace", workspace="ws1")
    assert repo.can_read(
        ctx(workspaces=("ws1",)), memory_id=MEMORY, namespace_id=NS,
        asserted=VisibilityScope.NAMESPACE, now=NOW,
    ) is VisibilityScope.NAMESPACE
    with pytest.raises(PermissionError):
        repo.can_read(
            ctx(), memory_id=MEMORY, namespace_id=NS,
            asserted=VisibilityScope.NAMESPACE, now=NOW,
        )


def test_tenant_namespace_does_not_cross_tenants(db, repo):
    seed_namespace(db, scope="tenant")
    with pytest.raises(PermissionError):
        repo.can_read(
            ctx(tenant="t2"), memory_id=MEMORY, namespace_id=NS,
            asserted=VisibilityScope.TENANT, now=NOW,
        )


def test_shared_namespace_reads_with_an_active_share(db, repo):
    seed_namespace(db, scope="shared_external")
    seed_share(db, recipient="t2")
    assert repo.can_read(
        ctx(tenant="t2", agent="agent-2"), memory_id=MEMORY, namespace_id=NS,
        asserted=VisibilityScope.SHARED, now=NOW,
    ) is VisibilityScope.SHARED


def test_shared_namespace_rejects_an_expired_share(db, repo):
    seed_namespace(db, scope="shared_external")
    seed_share(db, recipient="t2", expires_at=PAST)
    with pytest.raises(PermissionError):
        repo.can_read(
            ctx(tenant="t2", agent="agent-2"), memory_id=MEMORY, namespace_id=NS,
            asserted=VisibilityScope.SHARED, now=NOW,
        )


def test_public_namespace_requires_a_publication(db, repo):
    seed_namespace(db, scope="public")
    with pytest.raises(PermissionError):
        repo.can_read(
            ctx(tenant="t2", agent="agent-2"), memory_id=MEMORY, namespace_id=NS,
            asserted=VisibilityScope.PUBLIC, now=NOW,
        )
    seed_publication(db)
    assert repo.can_read(
        ctx(tenant="t2", agent="agent-2"), memory_id=MEMORY, namespace_id=NS,
        asserted=VisibilityScope.PUBLIC, now=NOW,
    ) is VisibilityScope.PUBLIC


def test_asserted_visibility_cannot_exceed_namespace_scope(db, repo):
    seed_namespace(db, scope="tenant")
    assert repo.can_read(
        ctx(), memory_id=MEMORY, namespace_id=NS,
        asserted=VisibilityScope.PUBLIC, now=NOW,
    ) is VisibilityScope.TENANT
    assert repo.can_read(
        ctx(), memory_id=MEMORY, namespace_id=NS,
        asserted=VisibilityScope.PRIVATE, now=NOW,
    ) is VisibilityScope.PRIVATE


def test_can_read_refuses_a_namespace_outside_the_context(db, repo):
    seed_namespace(db)
    with pytest.raises(PermissionError):
        repo.can_read(ctx(), memory_id=MEMORY, namespace_id="other", asserted=VisibilityScope.TENANT, now=NOW)


def test_can_act_uses_rank_window_and_tenant(db, repo):
    seed_grant(db, action="execute")
    assert repo.can_act(agent_id="agent-1", tenant_id="t1", action_class="draft", now=NOW)
    assert repo.can_act(agent_id="agent-1", tenant_id="t1", action_class="execute", now=NOW)
    assert not repo.can_act(agent_id="agent-1", tenant_id="t1", action_class="escalate", now=NOW)
    assert not repo.can_act(agent_id="agent-1", tenant_id="t2", action_class="read", now=NOW)


def test_can_act_rejects_expired_and_revoked_grants(db, repo):
    seed_grant(db, valid_until=PAST)
    assert not repo.can_act(agent_id="agent-1", tenant_id="t1", action_class="read", now=NOW)
    db.authority_grants.delete_many({})
    seed_grant(db, revoked_at=PAST)
    assert not repo.can_act(agent_id="agent-1", tenant_id="t1", action_class="read", now=NOW)


def test_active_identity_is_the_newest_unrevoked(db, repo):
    from super_cortex.scope_model import AgentIdentity

    def add(identity_id: str, *, valid_from: datetime, revoked_at=None) -> None:
        db.agent_identities.insert_one(
            {
                "identity_id": identity_id,
                "agent_id": "agent-1",
                "subject_id": "subject-1",
                "did": DID,
                "did_class": DidClass.SUBJECT.value,
                "key_algorithm": "ed25519",
                "public_key_fingerprint": "f" * 64,
                "valid_from": valid_from.isoformat(),
                "valid_until": None,
                "revoked_at": revoked_at.isoformat() if revoked_at else None,
                "supersedes_identity_id": None,
                "schema_version": 1,
                "created_at": NOW_ISO,
            }
        )

    add("old", valid_from=PAST - timedelta(days=1))
    add("new", valid_from=PAST, revoked_at=PAST + timedelta(hours=1))
    assert repo.active_identity("agent-1", now=NOW).identity_id == "old"
    add("newest", valid_from=PAST + timedelta(hours=2))
    assert repo.active_identity("agent-1", now=NOW).identity_id == "newest"


def test_append_identity_is_insert_only(db, repo):
    from super_cortex.scope_model import AgentIdentity

    def identity(identity_id: str) -> AgentIdentity:
        return AgentIdentity(
            identity_id=identity_id,
            agent_id="agent-1",
            subject_id="subject-1",
            did=DID,
            did_class=DidClass.SUBJECT,
            key_algorithm="ed25519",
            public_key_fingerprint="f" * 64,
            valid_from=PAST,
        )

    repo.append_identity(identity("id1"))
    repo.append_identity(identity("id2"))
    assert db.agent_identities.count_documents({"agent_id": "agent-1"}) == 2
