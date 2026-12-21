"""Parity of the Mongo store's entity/relation graph with the SQLite ledger.

Ids and timestamps are generated per backend, so the tests compare the
semantic shape of each row: labels, merged aliases, edge endpoints, confidence
and evidence. They also pin the invariants SQLite gets from UNIQUE and
foreign-key-free containment.
"""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

NS = "ns1"
OTHER_NS = "ns2"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx(tenant: str = "t1", *namespaces: str) -> TenantContext:
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset(namespaces or {NS}))


def _stores(tmp_path):
    return ProvenanceStore(tmp_path / "provenance.db"), MongoStore(_db(), _ctx())


def _entity_shape(record):
    return {
        "label": record.label,
        "aliases": record.aliases,
        "evidence_links": record.evidence_links,
    }


def _relation_shapes(rows):
    return sorted(
        (
            row["subject"],
            row["predicate"],
            row["object"],
            row["confidence"],
            tuple(row["evidence_links"]),
        )
        for row in rows
    )


def test_add_entity_creates_then_merges_like_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        first = store.add_entity("Acme", ["ACME Corp"], ["doc:1"])
        second = store.add_entity("Acme", ["Acme Inc"], ["doc:2"])
        assert second.entity_id == first.entity_id  # the label is the key
        assert second.created_at == first.created_at
        assert second.aliases == ["ACME Corp", "Acme Inc"]
        assert second.evidence_links == ["doc:1", "doc:2"]

    sqlite_first = sqlite_store.add_entity("Acme")
    mongo_first = mongo_store.add_entity("Acme")
    assert _entity_shape(mongo_first) == _entity_shape(sqlite_first)


def test_relations_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    edges = [
        ("alice", "knows", "bob", 0.9, ["doc:1"]),
        ("bob", "works_at", "acme", 1.0, []),
        ("alice", "works_at", "acme", 0.8, ["doc:2", "doc:3"]),
    ]
    for store in (sqlite_store, mongo_store):
        for subject, predicate, obj, confidence, evidence in edges:
            store.add_relation(subject, predicate, obj, confidence, evidence)

    assert _relation_shapes(mongo_store.list_relations()) == _relation_shapes(
        sqlite_store.list_relations()
    )
    for filters in (
        {"subject": "alice"},
        {"predicate": "works_at"},
        {"object": "acme"},
        {"subject": "alice", "predicate": "knows"},
        {"limit": 1},
        {"limit": 0},
    ):
        assert _relation_shapes(mongo_store.list_relations(**filters)) == _relation_shapes(
            sqlite_store.list_relations(**filters)
        )

    assert _relation_shapes(mongo_store.get_neighbors("alice")) == _relation_shapes(
        sqlite_store.get_neighbors("alice")
    )
    assert _relation_shapes(mongo_store.get_neighbors("acme")) == _relation_shapes(
        sqlite_store.get_neighbors("acme")
    )

    relation_id = mongo_store.list_relations(subject="bob")[0]["relation_id"]
    sqlite_id = sqlite_store.list_relations(subject="bob")[0]["relation_id"]
    assert mongo_store.delete_relation(relation_id) is True
    assert sqlite_store.delete_relation(sqlite_id) is True
    assert mongo_store.delete_relation(relation_id) is False
    assert _relation_shapes(mongo_store.list_relations()) == _relation_shapes(
        sqlite_store.list_relations()
    )


def test_graph_is_isolated_per_tenant_and_namespace():
    db = _db()
    mine = MongoStore(db, _ctx())
    other_tenant = MongoStore(db, _ctx("t2"))
    other_namespace = MongoStore(db, _ctx("t1", OTHER_NS))

    relation = other_tenant.add_relation("x", "y", "z")
    entity = other_tenant.add_entity("Hidden")

    assert mine.list_relations() == []
    assert mine.get_neighbors("x") == []
    assert mine.delete_relation(relation.relation_id) is False
    assert mine.add_entity("Hidden").entity_id != entity.entity_id

    # Writes land in the writer's default namespace; a reader scoped elsewhere
    # does not see them unless that namespace is in its context.
    other_namespace.add_relation("p", "q", "r")
    assert mine.get_neighbors("p") == []
    assert len(other_namespace.get_neighbors("p")) == 1


def test_entity_label_is_merged_across_stores_in_the_same_scope():
    db = _db()
    first = MongoStore(db, _ctx())
    second = MongoStore(db, _ctx())
    a = first.add_entity("Acme", ["A"], ["doc:1"])
    b = second.add_entity("Acme", ["B"], ["doc:2"])
    assert a.entity_id == b.entity_id
    assert b.aliases == ["A", "B"]
    assert b.evidence_links == ["doc:1", "doc:2"]


def test_relation_requires_an_explicit_namespace_to_write():
    db = _db()
    with pytest.raises(ValueError, match="namespace_id is required"):
        MongoStore(db, _ctx("t1", NS, OTHER_NS))
