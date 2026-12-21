"""Tenancy is structural: no repository method can be called without a scope."""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.mongo import MemoryRepository, TenantContext
from super_cortex.mongo.schema import ensure_collections, ensure_indexes

TENANT = "tenant-a"
NS = "agent:hermes"
OTHER_NS = "agent:claude"
HASH = "a" * 64


def context(*, tenant: str = TENANT, namespaces: tuple[str, ...] = (NS,)) -> TenantContext:
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset(namespaces))


def record(**overrides):
    document = {
        "memory_id": "m1",
        "namespace_id": NS,
        "memory_type": "semantic",
        "epistemic_class": "fact",
        "lifecycle_status": "active",
        "visibility": "private",
        "content_hash": HASH,
        "text": "The design review moved to Friday.",
    }
    document.update(overrides)
    return document


@pytest.fixture
def repo():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return MemoryRepository(db)


def test_context_requires_a_namespace():
    with pytest.raises(ValueError, match="namespace"):
        TenantContext(tenant_id=TENANT, namespace_ids=frozenset())
    with pytest.raises(ValueError, match="tenant_id"):
        TenantContext(tenant_id="  ", namespace_ids=frozenset({NS}))


def test_query_filter_rejects_tenancy_override():
    ctx = context()
    with pytest.raises(ValueError, match="tenancy fields"):
        ctx.query_filter({"tenant_id": "tenant-b"})
    with pytest.raises(ValueError, match="tenancy fields"):
        ctx.query_filter({"namespace_id": OTHER_NS})


def test_save_stamps_tenancy_and_round_trips(repo):
    ctx = context()
    assert repo.save(ctx, record()) == "m1"
    stored = repo.get(ctx, "m1")
    assert stored is not None
    assert stored["tenant_id"] == TENANT
    assert stored["namespace_id"] == NS
    assert "_id" not in stored  # projected out


def test_save_rejects_a_foreign_namespace(repo):
    with pytest.raises(PermissionError):
        repo.save(context(), record(namespace_id=OTHER_NS))


def test_save_rejects_a_conflicting_tenant(repo):
    with pytest.raises(PermissionError):
        repo.save(context(), record(tenant_id="tenant-b"))


def test_reads_never_cross_a_tenant_boundary(repo):
    repo.save(context(), record())
    assert repo.get(context(tenant="tenant-b"), "m1") is None
    assert repo.count(context(tenant="tenant-b")) == 0
    assert repo.list(context(tenant="tenant-b")) == []


def test_list_is_limited_to_context_namespaces(repo):
    repo.save(context(namespaces=(NS, OTHER_NS)), record(memory_id="m1"))
    repo.save(context(namespaces=(NS, OTHER_NS)), record(memory_id="m2", namespace_id=OTHER_NS))
    visible = repo.list(context(namespaces=(NS,)))
    assert [item["memory_id"] for item in visible] == ["m1"]


def test_lifecycle_update_is_scoped(repo):
    repo.save(context(), record())
    assert repo.set_lifecycle(context(tenant="tenant-b"), "m1", "forgotten") is False
    assert repo.get(context(), "m1")["lifecycle_status"] == "active"
    assert repo.set_lifecycle(context(), "m1", "superseded") is True
    assert repo.get(context(), "m1")["lifecycle_status"] == "superseded"


def test_add_source_requires_the_memory_in_scope(repo):
    repo.save(context(), record())
    repo.add_source(context(), memory_id="m1", doc_id="d1", doc_version=1, quote="Friday")
    with pytest.raises(PermissionError):
        repo.add_source(context(tenant="tenant-b"), memory_id="m1", doc_id="d1", doc_version=1, quote="Friday")
