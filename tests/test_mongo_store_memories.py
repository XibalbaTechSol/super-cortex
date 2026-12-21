"""Parity of the Mongo store's memories group with the SQLite ledger.

Each test drives both backends with the same records and compares what comes
back, so the port cannot drift from the runtime it replaces.
"""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.models import LifecycleStatus, MemoryRecord
from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

NS = "ns1"
OTHER_NS = "ns2"
STAMP = "2026-01-01T00:00:00+00:00"
HASH = "a" * 64


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx(tenant: str = "t1", *namespaces: str) -> TenantContext:
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset(namespaces or {NS}))


def _sqlite_store(tmp_path) -> ProvenanceStore:
    return ProvenanceStore(tmp_path / "provenance.db")


def _record(**overrides) -> MemoryRecord:
    fields = {
        "id": "m1",
        "text": "The design review moved to Friday.",
        "content_hash": HASH,
        "namespace": NS,
        "created_at": STAMP,
        "updated_at": STAMP,
        "metadata": {"scope": "shared"},
    }
    fields.update(overrides)
    return MemoryRecord(**fields)


def _stores(tmp_path):
    return _sqlite_store(tmp_path), MongoStore(_db(), _ctx())


def test_save_and_get_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    record = _record(source_id="src-1", metadata={"scope": "shared", "tags": ["a"]})
    sqlite_store.save_memory(record)
    mongo_store.save_memory(record)
    assert mongo_store.get_memory("m1") == sqlite_store.get_memory("m1") == record
    assert mongo_store.get_memory("missing") is None


def test_upsert_keeps_immutable_fields_like_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    first = _record(text="one", source_id="src-1", created_at="2026-01-01T00:00:00+00:00")
    for store in (sqlite_store, mongo_store):
        store.save_memory(first)
    second = _record(
        text="two",
        content_hash="b" * 64,
        source_id="src-2",
        created_at="2026-02-02T00:00:00+00:00",
        updated_at="2026-02-02T00:00:00+00:00",
    )
    for store in (sqlite_store, mongo_store):
        store.save_memory(second)
    sqlite_memory = sqlite_store.get_memory("m1")
    mongo_memory = mongo_store.get_memory("m1")
    assert mongo_memory == sqlite_memory
    assert mongo_memory.text == "two"
    assert mongo_memory.content_hash == HASH  # not rewritten
    assert mongo_memory.source_id == "src-1"
    assert mongo_memory.created_at == "2026-01-01T00:00:00+00:00"


def _without_updated_at(record: MemoryRecord) -> dict:
    data = record.model_dump()
    data.pop("updated_at")
    return data


def test_status_and_delete_match(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_memory(_record())
    for store in (sqlite_store, mongo_store):
        assert store.update_memory_status("m1", LifecycleStatus.QUARANTINED) is True
        assert store.update_memory_status("missing", LifecycleStatus.ACTIVE) is False
    assert _without_updated_at(mongo_store.get_memory("m1")) == _without_updated_at(
        sqlite_store.get_memory("m1")
    )
    for store in (sqlite_store, mongo_store):
        assert store.delete_memory("m1") is True
    assert mongo_store.get_memory("m1").lifecycle_status == "forgotten"
    assert _without_updated_at(mongo_store.get_memory("m1")) == _without_updated_at(
        sqlite_store.get_memory("m1")
    )


def test_update_memory_content_matches(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_memory(_record())
    kwargs = {
        "text": "Revised text",
        "epistemic_class": "decision",
        "memory_type": "episodic",
        "status": "superseded",
        "metadata_patch": {"reviewed": True, "scope": "agent:x"},
    }
    sqlite_result = sqlite_store.update_memory_content("m1", **kwargs)
    mongo_result = mongo_store.update_memory_content("m1", **kwargs)
    assert sqlite_result.pop("updated_at") != STAMP
    assert mongo_result.pop("updated_at") != STAMP
    assert mongo_result == sqlite_result
    assert mongo_store.update_memory_content("missing", text="x") is None


def test_record_access_matches(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_memory(_record(epistemic_class="decision"))
    assert mongo_store.record_access("m1") == sqlite_store.record_access("m1")
    sqlite_memory = sqlite_store.get_memory("m1")
    mongo_memory = mongo_store.get_memory("m1")
    assert mongo_memory.metadata["access_count"] == sqlite_memory.metadata["access_count"] == 1
    assert "last_accessed_at" in mongo_memory.metadata
    assert mongo_store.record_access("missing") is None


def _seed(store) -> None:
    records = [
        _record(id="m1", text="alpha shared", created_at="2026-01-01T00:00:01+00:00",
                metadata={"scope": "shared", "tenant_id": "t1"}),
        _record(id="m2", text="beta agent", created_at="2026-01-01T00:00:02+00:00",
                epistemic_class="rule", metadata={"scope": "agent:x", "tenant_id": "t2"}),
        _record(id="m3", text="gamma legacy", created_at="2026-01-01T00:00:03+00:00",
                metadata={}),
        _record(id="m4", text="alpha archived", created_at="2026-01-01T00:00:04+00:00",
                lifecycle_status="archived", metadata={"scope": "shared", "tenant_id": "t1"}),
    ]
    for record in records:
        store.save_memory(record)


@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"scope": "shared"},
        {"scope": "agent:x"},
        {"scope": "all"},
        {"epistemic_class": "rule"},
        {"epistemic_class": "all"},
        {"search_query": "alpha"},
        {"tenant_id": "t1"},
        {"tenant_id": "t1", "include_legacy": True},
        {"limit": 1, "offset": 1},
        {"limit": 0},
    ],
)
def test_list_memories_matches_sqlite(tmp_path, filters):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed(sqlite_store)
    _seed(mongo_store)
    assert mongo_store.list_memories(**filters) == sqlite_store.list_memories(**filters)


def test_count_memories_by_scope_matches(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed(sqlite_store)
    _seed(mongo_store)
    assert mongo_store.count_memories_by_scope() == sqlite_store.count_memories_by_scope()


def test_memories_are_contained_by_the_context(tmp_path):
    db = _db()
    mine = MongoStore(db, _ctx())
    other_namespace = MongoStore(db, _ctx("t1", OTHER_NS))
    other_tenant = MongoStore(db, _ctx("t2"))
    other_namespace.save_memory(_record(id="m2", namespace=OTHER_NS))
    other_tenant.save_memory(_record(id="m3", namespace=NS))

    assert mine.get_memory("m2") is None
    assert mine.get_memory("m3") is None
    assert [m["id"] for m in mine.list_memories()] == []
    assert mine.count_memories_by_scope() == {}
    assert mine.update_memory_status("m2", LifecycleStatus.SUPERSEDED) is False
    with pytest.raises(PermissionError):
        mine.save_memory(_record(id="m4", namespace=OTHER_NS))


def test_unset_namespace_resolves_to_the_store_default(tmp_path):
    db = _db()
    store = MongoStore(db, _ctx(), namespace_id=NS)
    store.save_memory(_record(namespace="xibalba"))  # the model's placeholder default
    assert store.get_memory("m1").namespace == NS
