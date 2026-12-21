"""Parity of the Mongo-backed store with the SQLite ledger, group by group.

The first group is the provenance event chain: same timestamps, actor,
transition and payload must produce the exact same hashes on both backends, so
a chain migrated from SQLite verifies unchanged.
"""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

STAMP = "2026-01-01T00:00:00+00:00"
PAYLOADS = [{"a": 1}, {"nested": ["x", 2], "ok": True}, {"unicode": "héllo", "n": None}]


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx(*namespaces: str) -> TenantContext:
    return TenantContext(tenant_id="t1", namespace_ids=frozenset(namespaces or {"ns1"}))


def _sqlite_store(tmp_path) -> ProvenanceStore:
    return ProvenanceStore(tmp_path / "provenance.db")


def test_event_chain_matches_the_sqlite_ledger(tmp_path):
    sqlite_store = _sqlite_store(tmp_path)
    mongo_store = MongoStore(_db(), _ctx())
    for i, payload in enumerate(PAYLOADS):
        sqlite_event = sqlite_store.append_event("actor", f"transition-{i}", payload, timestamp=STAMP)
        mongo_event = mongo_store.append_event("actor", f"transition-{i}", payload, timestamp=STAMP)
        assert mongo_event.prior_hash == sqlite_event.prior_hash
        assert mongo_event.event_hash == sqlite_event.event_hash
        assert mongo_event.payload == sqlite_event.payload
    assert mongo_store.verify_chain() == sqlite_store.verify_chain()


def test_verify_chain_reports_corruption_like_sqlite():
    db = _db()
    store = MongoStore(db, _ctx())
    store.append_event("actor", "t", {"a": 1}, timestamp=STAMP)
    store.append_event("actor", "t", {"a": 2}, timestamp=STAMP)
    db["events"].update_one({"seq": 2}, {"$set": {"payload_json": "{}"}})
    result = store.verify_chain()
    assert result["valid"] is False
    assert result["error"] == "Event hash corruption at index 1"


def test_chains_are_isolated_per_namespace():
    db = _db()
    ctx = _ctx("ns1", "ns2")
    store = MongoStore(db, ctx, namespace_id="ns1")
    first = store.append_event("actor", "t", {"a": 1}, timestamp=STAMP)
    assert first.prior_hash == "0" * 64
    other = store.append_event("actor", "t", {"a": 2}, timestamp=STAMP, namespace_id="ns2")
    assert other.prior_hash == "0" * 64  # a different chain, not a continuation
    assert store.verify_chain()["event_count"] == 1
    assert store.verify_chain(namespace_id="ns2")["event_count"] == 1


def test_namespace_scope_is_required_not_guessed():
    db = _db()
    with pytest.raises(ValueError, match="namespace_id is required"):
        MongoStore(db, _ctx("ns1", "ns2"))
    store = MongoStore(db, _ctx(), namespace_id="ns1")
    with pytest.raises(PermissionError):
        store.append_event("actor", "t", {}, timestamp=STAMP, namespace_id="ns2")
    with pytest.raises(PermissionError):
        store.verify_chain(namespace_id="ns2")
