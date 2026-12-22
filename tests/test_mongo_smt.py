"""Mongo-backed StateSMT parity with the SQLite implementation.

The tree algorithm must be identical across backends: same roots, same proofs,
same pruning. Proofs produced from Mongo nodes are verified with the existing
offline verifier.
"""

from __future__ import annotations

import hashlib

import mongomock
from pymongo import DeleteOne, UpdateOne

from super_cortex.bitemporal_store import BitemporalLedger
from super_cortex.crypto_v2 import EMPTY_SMT_ROOT_HEX, IncrementalStateSMT
from super_cortex.mongo.schema import ensure_collections
from super_cortex.mongo.smt import MongoSMTNodeStore

NS = "shared"


class BulkCompatCollection:
    """Apply bulk operations one by one and record each batch.

    mongomock's bulk builder predates the pymongo operation objects it is
    handed (it rejects the ``sort`` kwarg), so the test double applies them
    through the regular collection methods while still proving the store
    issues a single bulk write per leaf update.
    """

    def __init__(self, inner) -> None:
        self.inner = inner
        self.batches: list[int] = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def bulk_write(self, operations, **kwargs):
        self.batches.append(len(operations))
        for operation in operations:
            if isinstance(operation, DeleteOne):
                self.inner.delete_one(operation._filter)
            elif isinstance(operation, UpdateOne):
                self.inner.update_one(operation._filter, operation._doc, upsert=operation._upsert)
            else:  # pragma: no cover - the store only emits the two above
                raise TypeError(f"unsupported bulk operation: {type(operation)}")
        return None


def _backends(tmp_path):
    ledger = BitemporalLedger(tmp_path / "v2.db")
    conn = ledger._get_conn()
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    collection = BulkCompatCollection(db["smt_nodes"])
    return conn, db, MongoSMTNodeStore(collection, tenant_id="t1")


def _fact(i: int) -> str:
    return hashlib.sha256(f"fact-{i}".encode()).hexdigest()


def _leaf(i: int) -> dict:
    return {"fact_id": _fact(i), "value": i, "label": f"leaf {i}"}


def _counts(conn, db) -> tuple[int, int]:
    sqlite_count = conn.execute(
        "SELECT COUNT(*) FROM cortex_smt_nodes WHERE namespace = ?", (NS,)
    ).fetchone()[0]
    return sqlite_count, db["smt_nodes"].count_documents({"namespace_id": NS})


def test_empty_root_matches(tmp_path):
    conn, _, mongo_nodes = _backends(tmp_path)
    try:
        assert IncrementalStateSMT.get_root(conn, NS) == EMPTY_SMT_ROOT_HEX
        assert IncrementalStateSMT.get_root_from(mongo_nodes, NS) == EMPTY_SMT_ROOT_HEX
    finally:
        conn.close()


def test_roots_and_proofs_match_sqlite(tmp_path):
    conn, db, mongo_nodes = _backends(tmp_path)
    try:
        root = EMPTY_SMT_ROOT_HEX
        for i in range(24):
            sqlite_root = IncrementalStateSMT.update_leaf(conn, NS, _fact(i), _leaf(i))
            mongo_root = IncrementalStateSMT.update_leaf_from(mongo_nodes, NS, _fact(i), _leaf(i))
            assert mongo_root == sqlite_root
            root = sqlite_root

        sqlite_count, mongo_count = _counts(conn, db)
        assert sqlite_count == mongo_count

        for i in (0, 7, 23):
            sqlite_proof = IncrementalStateSMT.get_inclusion_proof(conn, NS, _fact(i))
            mongo_proof = IncrementalStateSMT.get_inclusion_proof_from(mongo_nodes, NS, _fact(i))
            assert mongo_proof == sqlite_proof
            assert IncrementalStateSMT.verify_inclusion_proof(
                _fact(i), _leaf(i), mongo_proof, root
            )

        # A fresh node store over the same database sees the same tree.
        reopened = MongoSMTNodeStore(db["smt_nodes"], tenant_id="t1")
        assert IncrementalStateSMT.get_root_from(reopened, NS) == root
    finally:
        conn.close()


def test_superseding_and_removing_a_leaf_prunes_like_sqlite(tmp_path):
    conn, db, mongo_nodes = _backends(tmp_path)
    try:
        for i in range(6):
            IncrementalStateSMT.update_leaf(conn, NS, _fact(i), _leaf(i))
            IncrementalStateSMT.update_leaf_from(mongo_nodes, NS, _fact(i), _leaf(i))

        assert IncrementalStateSMT.update_leaf_from(
            mongo_nodes, NS, _fact(2), {"value": "new"}
        ) == IncrementalStateSMT.update_leaf(conn, NS, _fact(2), {"value": "new"})
        assert IncrementalStateSMT.update_leaf_from(
            mongo_nodes, NS, _fact(2), None
        ) == IncrementalStateSMT.update_leaf(conn, NS, _fact(2), None)

        sqlite_count, mongo_count = _counts(conn, db)
        assert sqlite_count == mongo_count
        assert IncrementalStateSMT.get_root_from(
            mongo_nodes, NS
        ) == IncrementalStateSMT.get_root(conn, NS)
    finally:
        conn.close()


def test_one_bulk_write_per_leaf_update(tmp_path):
    _, db, nodes = _backends(tmp_path)
    IncrementalStateSMT.update_leaf_from(nodes, NS, _fact(1), _leaf(1))
    batches = nodes._collection.batches
    assert len(batches) == 1
    assert batches[0] > 1  # the whole root-to-leaf path in that single write


def test_a_second_tenant_has_its_own_tree(tmp_path):
    conn, db, _ = _backends(tmp_path)
    try:
        IncrementalStateSMT.update_leaf(conn, NS, _fact(1), _leaf(1))
        collection = BulkCompatCollection(db["smt_nodes"])
        mine = MongoSMTNodeStore(collection, tenant_id="t1")
        other = MongoSMTNodeStore(collection, tenant_id="t2")
        IncrementalStateSMT.update_leaf_from(mine, NS, _fact(1), _leaf(1))
        assert IncrementalStateSMT.get_root_from(other, NS) == EMPTY_SMT_ROOT_HEX
        assert IncrementalStateSMT.get_root_from(mine, NS) == IncrementalStateSMT.get_root(conn, NS)
    finally:
        conn.close()
