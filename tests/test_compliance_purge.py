"""The retention hard purge behaves identically on both storage backends."""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.compliance_and_spotcheck import PURGED_SENTINEL, hard_purge_memories
from super_cortex.models import MemoryRecord
from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

NS = "ns1"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx() -> TenantContext:
    return TenantContext(tenant_id="t1", namespace_ids=frozenset({NS}))


def _stores(tmp_path):
    return ProvenanceStore(tmp_path / "provenance.db", hosted=False), MongoStore(
        _db(), _ctx()
    )


def _memory(mid: str, scope: str = "shared") -> MemoryRecord:
    return MemoryRecord(
        id=mid,
        source_id="src:test",
        text=f"secret {mid}",
        content_hash="c" * 64,
        namespace=NS,
        metadata={"scope": scope, "para": {"category": "area"}},
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )


def _seed(store) -> None:
    store.save_memory(_memory("m1", scope="agent:hermes"))
    store.save_memory(_memory("m2"))


def test_purge_by_scope_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        _seed(store)

    results = [
        hard_purge_memories(store, scope="agent:hermes", actor="tester")
        for store in (sqlite_store, mongo_store)
    ]
    for result in results:
        assert result["ok"] is True
        assert result["purged_count"] == 1
        assert result["purged_memory_ids"] == ["m1"]
        assert result["preserved_commitments_count"] == 1
        assert result["raw_content_recoverable"] is False

    for store in (sqlite_store, mongo_store):
        purged = store.get_memory("m1")
        assert purged.text == PURGED_SENTINEL
        assert purged.lifecycle_status == "forgotten"
        assert purged.content_hash == "c" * 64  # commitment preserved
        assert purged.metadata["purged_by"] == "tester"
        assert "purged_at" in purged.metadata
        assert purged.metadata["para"] == {"category": "area"}  # other keys kept
        untouched = store.get_memory("m2")
        assert untouched.text == "secret m2"
        assert untouched.lifecycle_status == "active"
        assert store.verify_chain()["valid"] is True


def test_purge_by_memory_id_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        _seed(store)
    for store in (sqlite_store, mongo_store):
        result = hard_purge_memories(store, memory_id="m2", actor="retention")
        assert result["purged_memory_ids"] == ["m2"]
        assert store.get_memory("m2").lifecycle_status == "forgotten"
        assert store.get_memory("m1").lifecycle_status == "active"


def test_purge_requires_a_target(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        with pytest.raises(ValueError):
            hard_purge_memories(store)
