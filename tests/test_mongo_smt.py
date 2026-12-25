"""Mongo-backed StateSMT parity with the SQLite implementation.

The tree algorithm must be identical across backends: same roots, same proofs,
same pruning. Proofs produced from Mongo nodes are verified with the existing
offline verifier.
"""

from __future__ import annotations

import hashlib

import mongomock

from super_cortex.crypto_v2 import EMPTY_SMT_ROOT_HEX, IncrementalStateSMT
from super_cortex.mongo.schema import ensure_collections
from super_cortex.mongo.smt import MongoSMTNodeStore
from support_mongo import BulkCompatCollection

NS = "shared"


def _backends(tmp_path=None):
    # Two independent MongoSMTNodeStore instances (the SQLite SMT oracle is gone).
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    other_db = mongomock.MongoClient()["test"]
    ensure_collections(other_db, with_validators=False)
    collection = BulkCompatCollection(db["smt_nodes"])
    other = MongoSMTNodeStore(BulkCompatCollection(other_db["smt_nodes"]), tenant_id="t1")
    return other, db, MongoSMTNodeStore(collection, tenant_id="t1")


def _fact(i: int) -> str:
    return hashlib.sha256(f"fact-{i}".encode()).hexdigest()


def _leaf(i: int) -> dict:
    return {"fact_id": _fact(i), "value": i, "label": f"leaf {i}"}


def _counts(conn, db) -> tuple[int, int]:
    sqlite_count = len(conn.all_nodes(NS))
    return sqlite_count, db["smt_nodes"].count_documents({"namespace_id": NS})


def test_empty_root_matches(tmp_path):
    conn, _, mongo_nodes = _backends(tmp_path)
    try:
        assert IncrementalStateSMT.get_root_from(conn, NS) == EMPTY_SMT_ROOT_HEX
        assert IncrementalStateSMT.get_root_from(mongo_nodes, NS) == EMPTY_SMT_ROOT_HEX
    finally:
        pass


def test_roots_and_proofs_match_sqlite(tmp_path):
    conn, db, mongo_nodes = _backends(tmp_path)
    try:
        root = EMPTY_SMT_ROOT_HEX
        for i in range(24):
            sqlite_root = IncrementalStateSMT.update_leaf_from(conn, NS, _fact(i), _leaf(i))
            mongo_root = IncrementalStateSMT.update_leaf_from(mongo_nodes, NS, _fact(i), _leaf(i))
            assert mongo_root == sqlite_root
            root = sqlite_root

        sqlite_count, mongo_count = _counts(conn, db)
        assert sqlite_count == mongo_count

        for i in (0, 7, 23):
            sqlite_proof = IncrementalStateSMT.get_inclusion_proof_from(conn, NS, _fact(i))
            mongo_proof = IncrementalStateSMT.get_inclusion_proof_from(mongo_nodes, NS, _fact(i))
            assert mongo_proof == sqlite_proof
            assert IncrementalStateSMT.verify_inclusion_proof(
                _fact(i), _leaf(i), mongo_proof, root
            )

        # A fresh node store over the same database sees the same tree.
        reopened = MongoSMTNodeStore(db["smt_nodes"], tenant_id="t1")
        assert IncrementalStateSMT.get_root_from(reopened, NS) == root
    finally:
        pass


def test_superseding_and_removing_a_leaf_prunes_like_sqlite(tmp_path):
    conn, db, mongo_nodes = _backends(tmp_path)
    try:
        for i in range(6):
            IncrementalStateSMT.update_leaf_from(conn, NS, _fact(i), _leaf(i))
            IncrementalStateSMT.update_leaf_from(mongo_nodes, NS, _fact(i), _leaf(i))

        assert IncrementalStateSMT.update_leaf_from(
            mongo_nodes, NS, _fact(2), {"value": "new"}
        ) == IncrementalStateSMT.update_leaf_from(conn, NS, _fact(2), {"value": "new"})
        assert IncrementalStateSMT.update_leaf_from(
            mongo_nodes, NS, _fact(2), None
        ) == IncrementalStateSMT.update_leaf_from(conn, NS, _fact(2), None)

        sqlite_count, mongo_count = _counts(conn, db)
        assert sqlite_count == mongo_count
        assert IncrementalStateSMT.get_root_from(
            mongo_nodes, NS
        ) == IncrementalStateSMT.get_root_from(conn, NS)
    finally:
        pass


def test_one_bulk_write_per_leaf_update(tmp_path):
    _, db, nodes = _backends(tmp_path)
    IncrementalStateSMT.update_leaf_from(nodes, NS, _fact(1), _leaf(1))
    batches = nodes._collection.batches
    assert len(batches) == 1
    assert batches[0] > 1  # the whole root-to-leaf path in that single write


def test_a_second_tenant_has_its_own_tree(tmp_path):
    conn, db, _ = _backends(tmp_path)
    try:
        IncrementalStateSMT.update_leaf_from(conn, NS, _fact(1), _leaf(1))
        collection = BulkCompatCollection(db["smt_nodes"])
        mine = MongoSMTNodeStore(collection, tenant_id="t1")
        other = MongoSMTNodeStore(collection, tenant_id="t2")
        IncrementalStateSMT.update_leaf_from(mine, NS, _fact(1), _leaf(1))
        assert IncrementalStateSMT.get_root_from(other, NS) == EMPTY_SMT_ROOT_HEX
        assert IncrementalStateSMT.get_root_from(mine, NS) == IncrementalStateSMT.get_root_from(conn, NS)
    finally:
        pass


class _CountingCollection:
    """Counts reads so a test can prove the path is prefetched in one query."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.find_ones = 0
        self.finds = 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def find_one(self, *args, **kwargs):
        self.find_ones += 1
        return self.inner.find_one(*args, **kwargs)

    def find(self, *args, **kwargs):
        self.finds += 1
        return self.inner.find(*args, **kwargs)


def test_path_prefetch_is_one_read_per_leaf_update(tmp_path):
    _, db, _ = _backends(tmp_path)
    collection = _CountingCollection(BulkCompatCollection(db["smt_nodes"]))
    nodes = MongoSMTNodeStore(collection, tenant_id="t1")

    IncrementalStateSMT.update_leaf_from(nodes, NS, _fact(1), _leaf(1))
    assert collection.finds == 1  # the whole path in one query
    assert collection.find_ones == 0

    IncrementalStateSMT.update_leaf_from(nodes, NS, _fact(2), _leaf(2))
    assert collection.finds == 2
    assert collection.find_ones == 0
