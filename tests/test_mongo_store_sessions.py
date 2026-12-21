"""Parity of the Mongo store's exchange/session surface with SQLite.

Turn hashes chain over the parent hash, the session id and the content, and
the exchange id is random, so with fixed timestamps both backends must produce
byte-identical chains, Merkle roots and proofs. Views that embed the exchange
id are compared after normalizing it.
"""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

NS = "ns1"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx(tenant: str = "t1", *namespaces: str) -> TenantContext:
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset(namespaces or {NS}))


def _stores(tmp_path):
    return ProvenanceStore(tmp_path / "provenance.db"), MongoStore(_db(), _ctx())


def _seed(store) -> None:
    store.save_exchange(
        "sess-hermes-1",
        "prompt one",
        "response one",
        thinking_text="first thought",
        tool_calls=[{"name": "read_file", "args": {"path": "a.py"}}],
        context_hashes=["c1"],
        created_at="2026-01-01T00:00:01+00:00",
    )
    store.save_exchange(
        "sess-hermes-1",
        "prompt two",
        "response two",
        tool_calls=[
            {"name": "run_command", "args": {"command": "ls"}},
            {"name": "memory_search", "args": {"q": "x"}},
        ],
        created_at="2026-01-01T00:00:02+00:00",
    )
    store.save_exchange(
        "sess-agy-2",
        "prompt three",
        "response three",
        thinking_text="second thought",
        created_at="2026-01-01T00:00:03+00:00",
    )


def _strip_exchange_id(row: dict) -> dict:
    exchange_id = row.get("exchange_id")
    out = {}
    for key, value in row.items():
        if key == "exchange_id":
            continue
        if exchange_id and isinstance(value, str):
            value = value.replace(exchange_id, "<exchange>")
        out[key] = value
    return out


def _strip_action_ids(action: dict) -> dict:
    row = dict(action)
    exchange_id = row.get("exchange_id")
    if exchange_id:
        row["action_id"] = row["action_id"].replace(exchange_id, "<exchange>")
    row.pop("exchange_id", None)
    return row


def test_exchange_hash_chain_and_merkle_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed(sqlite_store)
    _seed(mongo_store)

    for session_id in ("sess-hermes-1", "sess-agy-2", "missing"):
        assert mongo_store.session_merkle_root(session_id) == sqlite_store.session_merkle_root(
            session_id
        )

    sqlite_turns = sqlite_store.get_session_turns("sess-hermes-1")
    mongo_turns = mongo_store.get_session_turns("sess-hermes-1")
    assert [t["turn_hash"] for t in mongo_turns] == [t["turn_hash"] for t in sqlite_turns]
    assert [t["parent_hash"] for t in mongo_turns] == [t["parent_hash"] for t in sqlite_turns]
    assert mongo_turns[0]["parent_hash"] == "0" * 64
    assert [_strip_exchange_id(t) for t in mongo_turns] == [
        _strip_exchange_id(t) for t in sqlite_turns
    ]

    for index in (0, 1):
        mongo_proof = mongo_store.get_session_merkle_proof("sess-hermes-1", index)
        sqlite_proof = sqlite_store.get_session_merkle_proof("sess-hermes-1", index)
        assert mongo_proof.pop("exchange_id") != ""
        sqlite_proof.pop("exchange_id")
        assert mongo_proof == sqlite_proof
        assert mongo_proof["verified"] is True
    assert mongo_store.get_session_merkle_proof("sess-hermes-1", 9) == {
        "verified": False,
        "error": "Invalid turn index or empty session",
    }


def test_action_stream_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed(sqlite_store)
    _seed(mongo_store)

    for filters in ({}, {"session_id": "sess-hermes-1"}, {"scope_id": "agent:hermes"}, {"limit": 3}):
        mongo_actions = [_strip_action_ids(a) for a in mongo_store.get_chronological_actions(**filters)]
        sqlite_actions = [
            _strip_action_ids(a) for a in sqlite_store.get_chronological_actions(**filters)
        ]
        assert mongo_actions == sqlite_actions


def test_session_distribution_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed(sqlite_store)
    _seed(mongo_store)
    assert mongo_store.get_session_distribution() == sqlite_store.get_session_distribution()


def test_rebuild_session_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed(sqlite_store)
    _seed(mongo_store)

    mongo_rebuild = mongo_store.rebuild_session("sess-hermes-1")
    sqlite_rebuild = sqlite_store.rebuild_session("sess-hermes-1")
    mongo_rebuild.pop("timeline")
    sqlite_rebuild.pop("timeline")
    assert mongo_rebuild == sqlite_rebuild
    assert mongo_store.rebuild_session("missing") == sqlite_store.rebuild_session("missing")


def test_exchange_chain_matches_sqlite_when_rebuilt(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed(sqlite_store)
    _seed(mongo_store)
    mongo_timeline = [
        _strip_exchange_id(step) for step in mongo_store.rebuild_session("sess-hermes-1")["timeline"]
    ]
    sqlite_timeline = [
        _strip_exchange_id(step) for step in sqlite_store.rebuild_session("sess-hermes-1")["timeline"]
    ]
    assert mongo_timeline == sqlite_timeline


def test_exchanges_are_contained_by_the_context():
    db = _db()
    mine = MongoStore(db, _ctx())
    other = MongoStore(db, _ctx("t2"))
    other.save_exchange(
        "sess-hermes-1", "p", "r", created_at="2026-01-01T00:00:01+00:00"
    )
    assert mine.get_session_turns("sess-hermes-1") == []
    assert mine.session_merkle_root("sess-hermes-1") == "0" * 64
    assert mine.get_session_distribution() == []
    assert mine.get_chronological_actions() == []
    with pytest.raises(ValueError):
        MongoStore(db, _ctx("t1", NS, "ns2"))
