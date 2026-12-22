"""Parity of the MongoDB tiered vector index with the SQLite one."""

from __future__ import annotations

import mongomock

from super_cortex.mongo.bitemporal import MongoBitemporalLedger
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from super_cortex.mongo.vector_index import MongoTieredVectorIndex
from super_cortex.tiered_vector import TieredVectorIndex
from support_mongo import BulkCompatCollection

NS = "shared"
OTHER_NS = "other"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return db


def _indexes(tmp_path):
    return (
        TieredVectorIndex(tmp_path / "v2.db", tail_capacity=2),
        MongoTieredVectorIndex(_db(), tenant_id="t1", tail_capacity=2),
    )


def _tombstones(index) -> dict[str, tuple[int, int]]:
    if isinstance(index, MongoTieredVectorIndex):
        return index._load_tombstones(NS)
    with index._get_conn() as conn:
        return index._load_tombstones(conn, NS)


def test_tail_segments_and_search_match(tmp_path):
    snapshots = []
    for index in _indexes(tmp_path):
        sealed = [
            index.upsert_vector(NS, "f1", [1.0, 0.0]),
            index.upsert_vector(NS, "f2", [0.0, 1.0]),
            index.upsert_vector(NS, "f3", [0.7, 0.7]),
            index.upsert_vector(NS, "f1", [0.9, 0.1], vector_version=2),
        ]
        snapshots.append(
            {
                "sealed": [segment is not None for segment in sealed],
                "search": index.search(NS, [1.0, 0.0], top_k=5),
                "candidates": index.search(NS, [1.0, 0.0], candidate_fact_ids={"f2", "f3"}),
                "empty_candidates": index.search(NS, [1.0, 0.0], candidate_fact_ids=set()),
                "other_namespace": index.search(OTHER_NS, [1.0, 0.0]),
            }
        )
    assert snapshots[0] == snapshots[1]
    assert snapshots[0]["sealed"] == [False, True, False, True]
    assert [fact_id for fact_id, _ in snapshots[0]["search"]][0] == "f1"
    assert snapshots[0]["empty_candidates"] == []
    assert snapshots[0]["other_namespace"] == []


def test_tombstones_filter_versions_and_stay_monotonic(tmp_path):
    snapshots = []
    for index in _indexes(tmp_path):
        index.upsert_vector(NS, "f1", [1.0, 0.0], vector_version=1)
        index.upsert_vector(NS, "f1", [0.8, 0.2], vector_version=2)
        index.upsert_vector(NS, "f2", [0.0, 1.0])
        index.record_supersede_tombstone(NS, "f1", 1, tx_time=10)
        # A lower value must not move the watermark backwards.
        index.record_supersede_tombstone(NS, "f1", 0, tx_time=5)
        index.record_purge_tombstone(NS, "f2", tx_time=20)
        snapshots.append(
            {
                "tombstones": _tombstones(index),
                "search": index.search(NS, [1.0, 0.0], top_k=5),
            }
        )
    assert snapshots[0] == snapshots[1]
    assert snapshots[0]["tombstones"] == {"f1": (1, 0), "f2": (0, 1)}
    assert [fact_id for fact_id, _ in snapshots[0]["search"]] == ["f1"]


def test_compaction_matches(tmp_path):
    snapshots = []
    for index in _indexes(tmp_path):
        for version in (1, 2, 3):
            index.upsert_vector(NS, "f1", [float(version), 0.0], vector_version=version)
        index.upsert_vector(NS, "f2", [0.0, 1.0])
        index.upsert_vector(NS, "f3", [0.5, 0.5])
        index.record_supersede_tombstone(NS, "f2", 1, tx_time=10)
        index.record_purge_tombstone(NS, "f3", tx_time=20)
        index.seal_tail(NS)
        report = index.compact_segments(NS)
        snapshots.append(
            {
                "kept": report["kept"],
                "dropped": report["dropped"],
                "search": index.search(NS, [1.0, 0.0], top_k=5),
            }
        )
    assert snapshots[0] == snapshots[1]
    # f1 keeps only its newest version, f2 and f3 are tombstoned.
    assert snapshots[0]["kept"] == 1
    assert snapshots[0]["dropped"] == 4


def test_ledger_tombstone_hides_the_vector():
    """The index reads the tombstone collection the bitemporal ledger writes."""
    db = _db()
    ledger = MongoBitemporalLedger(db, tenant_id="t1")
    ledger._smt = BulkCompatCollection(ledger._smt)
    fact = ledger.insert_fact(
        namespace=NS,
        subject_id="memory:m1",
        predicate="epistemic:fact",
        object_id="c" * 64,
        claim_data={"text": "hello"},
        valid_from=1000,
        tx_from=1000,
    )
    index = MongoTieredVectorIndex(db, tenant_id="t1")
    index.upsert_vector(NS, fact["fact_id"], [1.0, 0.0])
    assert [fact_id for fact_id, _ in index.search(NS, [1.0, 0.0])] == [fact["fact_id"]]

    ledger.tombstone_fact(NS, fact["fact_id"], tx_time=2000, redaction_reason="retention")

    assert index.search(NS, [1.0, 0.0]) == []
