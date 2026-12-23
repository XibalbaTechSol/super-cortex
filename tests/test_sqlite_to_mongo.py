"""The v1 data-plane copy into MongoDB preserves what both stores read."""

from __future__ import annotations

import mongomock

from super_cortex.models import (
    AgentRecord,
    EpistemicClass,
    LifecycleStatus,
    MemoryRecord,
    ScopeRecord,
)
from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from super_cortex.sqlite_to_mongo import migrate_sqlite_to_mongo
from super_cortex.store import ProvenanceStore
from support_mongo import BulkCompatCollection

NS_SHARED = "shared"
NS_AGENT = "agent:agy"
STAMP = "2026-01-01T00:00:00+00:00"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return db


def _ctx() -> TenantContext:
    return TenantContext(
        tenant_id="default", namespace_ids=frozenset({NS_SHARED, NS_AGENT})
    )


def _target() -> MongoStore:
    store = MongoStore(_db(), _ctx(), namespace_id=NS_SHARED)
    # mongomock's bulk builder rejects the pymongo operation objects.
    for name in ("_memories", "_relations", "_entities", "_scopes", "_agents"):
        setattr(store, name, BulkCompatCollection(getattr(store, name)))
    return store


def _seed(tmp_path) -> ProvenanceStore:
    store = ProvenanceStore(tmp_path / "provenance.db")
    for index, namespace in enumerate((NS_SHARED, NS_SHARED, NS_AGENT)):
        store.save_memory(
            MemoryRecord(
                id=f"m{index}",
                text=f"memory {index}",
                epistemic_class=EpistemicClass.FACT,
                lifecycle_status=LifecycleStatus.ACTIVE,
                content_hash=f"{index:064x}",
                namespace=namespace,
                metadata={"scope": "shared", "n": index},
                created_at=STAMP,
                updated_at=STAMP,
            )
        )
    store.add_relation("a", "relates", "b", confidence=0.7, evidence_links=["m0"])
    store.add_entity("a", aliases=["A"], evidence_links=["m0"])
    store.save_scope(
        ScopeRecord(
            scope_id=NS_SHARED,
            name="Shared",
            scope_type="shared",
            description="shared scope",
            created_at=STAMP,
        )
    )
    store.save_agent(
        AgentRecord(
            agent_id="agy",
            name="Agy",
            default_scope_id=NS_AGENT,
            client_type="cli",
            status="active",
            created_at=STAMP,
        )
    )
    return store


def test_copy_matches_both_stores(tmp_path):
    source = _seed(tmp_path)
    target = _target()

    expected_scopes = len(source.list_scopes())
    expected_agents = len(source.list_agents())
    summary = migrate_sqlite_to_mongo(source.db_path, target)
    assert summary == {
        "memories": 3,
        "relations": 1,
        "entities": 1,
        "scopes": expected_scopes,
        "agents": expected_agents,
    }

    for memory_id in ("m0", "m1", "m2"):
        assert target.get_memory(memory_id).model_dump() == source.get_memory(memory_id).model_dump()

    assert target.list_relations() == source.list_relations()

    source_entities = {
        row["label"]: sorted(row["evidence_links"]) for row in source.iter_entity_rows()
    }
    target_entities = {
        row["label"]: sorted(row["evidence_links"]) for row in target.iter_entity_rows()
    }
    assert target_entities == source_entities
    assert target._entities.find_one({"label": "a"})["aliases"] == ["A"]

    assert {s.scope_id: s.model_dump() for s in target.list_scopes()} == {
        s.scope_id: s.model_dump() for s in source.list_scopes()
    }
    assert sorted((a.agent_id, a.name, a.status) for a in target.list_agents()) == sorted(
        (a.agent_id, a.name, a.status) for a in source.list_agents()
    )


def test_copy_is_idempotent(tmp_path):
    source = _seed(tmp_path)
    target = _target()

    migrate_sqlite_to_mongo(source.db_path, target)
    migrate_sqlite_to_mongo(source.db_path, target)

    assert target._memories.count_documents({}) == 3
    assert target._relations.count_documents({}) == 1
    assert target._entities.count_documents({}) == 1
    assert target._scopes.count_documents({}) == len(source.list_scopes())
    assert target._agents.count_documents({}) == len(source.list_agents())
