"""MongoBitemporalLedger parity with the SQLite BitemporalLedger (core slice).

Both implementations derive every hash from the claim salt, so the tests pin
``secrets.token_bytes``: with one fixed salt the fact ids, event hashes,
StateSMT roots and payload commitments must be identical across backends.
"""

from __future__ import annotations

import secrets

import mongomock
import pytest
from pymongo.errors import DuplicateKeyError

from super_cortex.bitemporal_store import BitemporalLedger
from super_cortex.mongo.bitemporal import MongoBitemporalLedger
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from support_mongo import BulkCompatCollection

NS = "shared"
SALT = b"\x07" * 32


@pytest.fixture(autouse=True)
def _fixed_salt(monkeypatch):
    # Both implementations call secrets.token_bytes for the claim salt, so a
    # fixed salt makes every derived hash comparable across backends.
    monkeypatch.setattr(secrets, "token_bytes", lambda n=32: SALT[:n])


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


def _ledgers(tmp_path):
    return BitemporalLedger(tmp_path / "v2.db"), _Ledger(_db(), tenant_id="t1")


def _insert(ledger, **overrides):
    arguments = {
        "namespace": NS,
        "subject_id": "memory:m1",
        "predicate": "epistemic:fact",
        "object_id": "c" * 64,
        "claim_data": {"text": "hello", "n": 1},
        "valid_from": 1000,
        "tx_from": 1000,
    }
    arguments.update(overrides)
    return ledger.insert_fact(**arguments)


def test_namespace_lifecycle_matches(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    assert mongo_ledger.get_namespace_state(NS) is None
    sqlite_state = sqlite_ledger.ensure_namespace(NS, tx_time=5)
    mongo_state = mongo_ledger.ensure_namespace(NS, tx_time=5)
    assert mongo_state == sqlite_state
    assert mongo_ledger.get_namespace_state(NS) == sqlite_ledger.get_namespace_state(NS)
    # Idempotent: the second call returns the stored state.
    assert mongo_ledger.ensure_namespace(NS, tx_time=99) == sqlite_ledger.ensure_namespace(NS, tx_time=99)


def test_insert_fact_matches(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    sqlite_result = _insert(sqlite_ledger)
    mongo_result = _insert(mongo_ledger)
    assert mongo_result == sqlite_result

    assert mongo_ledger.get_fact(mongo_result["fact_id"]) == sqlite_ledger.get_fact(
        sqlite_result["fact_id"]
    )
    assert mongo_ledger.get_fact("0" * 64) is None
    assert mongo_ledger.get_namespace_state(NS) == sqlite_ledger.get_namespace_state(NS)
    assert mongo_ledger.verify_namespace_chain(NS) == sqlite_ledger.verify_namespace_chain(NS)
    assert mongo_ledger.verify_namespace_chain(NS)["valid"] is True


def test_two_inserts_extend_the_chain(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    for ledger in (sqlite_ledger, mongo_ledger):
        _insert(ledger, object_id="a" * 64)
        _insert(ledger, object_id="b" * 64, valid_from=2000, tx_from=2000)
    mongo_verification = mongo_ledger.verify_namespace_chain(NS)
    assert mongo_verification == sqlite_ledger.verify_namespace_chain(NS)
    assert mongo_verification["event_count"] == 2
    assert mongo_ledger.get_namespace_state(NS)["chain_seq"] == 2


def test_tier_and_salience_are_carried(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    sqlite_result = _insert(sqlite_ledger, tier="EPISODIC", salience_score=0.9)
    mongo_result = _insert(mongo_ledger, tier="EPISODIC", salience_score=0.9)
    assert mongo_result == sqlite_result
    assert mongo_result["tier"] == "EPISODIC"
    fact = mongo_ledger.get_fact(mongo_result["fact_id"])
    assert fact["tier"] == "EPISODIC"
    assert fact["salience_score"] == 0.9


def test_duplicate_fact_is_rejected(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    _insert(sqlite_ledger)
    _insert(mongo_ledger)
    with pytest.raises(Exception):  # sqlite3.IntegrityError
        _insert(sqlite_ledger)
    with pytest.raises(DuplicateKeyError):
        _insert(mongo_ledger)


def test_tampering_with_the_event_chain_is_detected(tmp_path):
    _, mongo_ledger = _ledgers(tmp_path)
    _insert(mongo_ledger)
    assert mongo_ledger.verify_namespace_chain(NS)["valid"] is True
    mongo_ledger._events.update_one(
        {"tenant_id": "t1", "seq": 1}, {"$set": {"purpose_tag": "tampered"}}
    )
    verification = mongo_ledger.verify_namespace_chain(NS)
    assert verification["valid"] is False
    assert "Event hash mismatch" in verification["error"]


def test_the_ledger_is_contained_by_tenant():
    db = _db()
    mine = _Ledger(db, tenant_id="t1")
    other = _Ledger(db, tenant_id="t2")
    other_result = _insert(other)
    assert mine.get_fact(other_result["fact_id"]) is None
    assert mine.get_namespace_state(NS) is None
    assert mine.verify_namespace_chain(NS)["valid"] is False
