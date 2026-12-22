"""The V1 -> V2 migration runs on either backend and produces the same result."""

from __future__ import annotations

import mongomock

from super_cortex.bitemporal_store import BitemporalLedger
from super_cortex.migration_v2 import migrate_v1_to_v2
from super_cortex.models import EpistemicClass, LifecycleStatus, MemoryRecord
from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.bitemporal import MongoBitemporalLedger
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from super_cortex.store import ProvenanceStore
from support_mongo import BulkCompatCollection

STAMP = "2026-01-01T00:00:00+00:00"


class _Ledger(MongoBitemporalLedger):
    """The ledger with a mongomock-compatible SMT collection (bulk ops)."""

    def __init__(self, db, **kwargs):
        super().__init__(db, **kwargs)
        self._smt = BulkCompatCollection(self._smt)


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return db


def _record(
    memory_id: str, *, namespace: str, epistemic_class: EpistemicClass, content_hash: str
) -> MemoryRecord:
    return MemoryRecord(
        id=memory_id,
        text=f"{memory_id} text",
        epistemic_class=epistemic_class,
        lifecycle_status=LifecycleStatus.ACTIVE,
        content_hash=content_hash,
        namespace=namespace,
        metadata={"origin": "test"},
        created_at=STAMP,
        updated_at=STAMP,
    )


def _seed(store) -> None:
    store.save_memory(
        _record(
            "mem_rule",
            namespace="shared",
            epistemic_class=EpistemicClass.RULE,
            content_hash="a" * 64,
        )
    )
    store.save_memory(
        _record(
            "mem_inference",
            namespace="agent:agy",
            epistemic_class=EpistemicClass.INFERENCE,
            content_hash="b" * 64,
        )
    )
    store.add_relation(
        subject="Xibalba Shield",
        predicate="enforces",
        object="OPA policy packs",
        confidence=0.95,
    )


def test_migration_matches_across_backends(tmp_path):
    db = _db()
    sqlite_store = ProvenanceStore(tmp_path / "provenance.db")
    mongo_store = MongoStore(
        db,
        TenantContext(
            tenant_id="t1",
            namespace_ids=frozenset({"shared", "agent:agy"}),
        ),
        namespace_id="shared",
    )
    _seed(sqlite_store)
    _seed(mongo_store)

    sqlite_ledger = BitemporalLedger(tmp_path / "provenance.db")
    mongo_ledger = _Ledger(db, tenant_id="t1")

    sqlite_result = migrate_v1_to_v2(sqlite_store, sqlite_ledger)
    mongo_result = migrate_v1_to_v2(mongo_store, mongo_ledger)

    assert mongo_result == sqlite_result
    assert mongo_result == {
        "memories_migrated": 2,
        "memories_skipped": 0,
        "relations_migrated": 1,
        "relations_skipped": 0,
        "namespaces": ["agent:agy", "shared"],
    }
    assert mongo_ledger.verify_namespace_chain("shared")["valid"] is True
    assert mongo_ledger.verify_namespace_chain("agent:agy")["valid"] is True

    # Idempotent: a second run skips everything and leaves the chains intact.
    second = migrate_v1_to_v2(mongo_store, mongo_ledger)
    assert second["memories_migrated"] == 0
    assert second["memories_skipped"] == 2
    assert second["relations_migrated"] == 0
    assert second["relations_skipped"] == 1
    assert mongo_ledger.verify_namespace_chain("shared")["valid"] is True


def test_migration_crosses_backends(tmp_path):
    """v1 rows in SQLite migrate into a MongoDB v2 ledger."""
    sqlite_store = ProvenanceStore(tmp_path / "provenance.db")
    _seed(sqlite_store)
    mongo_ledger = _Ledger(_db(), tenant_id="t1")

    result = migrate_v1_to_v2(sqlite_store, mongo_ledger)

    assert result["memories_migrated"] == 2
    assert result["relations_migrated"] == 1
    assert mongo_ledger.verify_namespace_chain("shared")["valid"] is True
