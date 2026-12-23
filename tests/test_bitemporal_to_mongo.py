"""Verbatim v2 ledger copy: the MongoDB chains must verify exactly like SQLite."""

from __future__ import annotations

import secrets

import mongomock
import pytest

from super_cortex.bitemporal_store import BitemporalLedger
from super_cortex.bitemporal_to_mongo import (
    migrate_v2_ledger_to_mongo,
    verify_migrated_ledger,
)
from super_cortex.mongo.bitemporal import MongoBitemporalLedger
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from support_mongo import BulkCompatCollection

SALT = b"\x07" * 32


@pytest.fixture(autouse=True)
def _fixed_salt(monkeypatch):
    monkeypatch.setattr(secrets, "token_bytes", lambda n=32: SALT[:n])


class _Ledger(MongoBitemporalLedger):
    def __init__(self, db, **kwargs):
        super().__init__(db, **kwargs)
        self._smt = BulkCompatCollection(self._smt)


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return db


def _target() -> _Ledger:
    ledger = _Ledger(_db(), tenant_id="t1")
    # mongomock's bulk builder rejects the pymongo operation objects.
    for name in ("_namespaces", "_events", "_facts", "_telemetry", "_vector_tombstones", "_legal_holds"):
        setattr(ledger, name, BulkCompatCollection(getattr(ledger, name)))
    return ledger


def _seed(sqlite_ledger: BitemporalLedger) -> None:
    for index, namespace in enumerate(("shared", "shared", "agent:agy")):
        fact = sqlite_ledger.insert_fact(
            namespace=namespace,
            subject_id=f"memory:m{index}",
            predicate="epistemic:fact",
            object_id=f"{index:064x}",
            claim_data={"text": f"memory {index}", "n": index},
            valid_from=1000 + index,
            tx_from=1000 + index,
            tier="STAGING" if index == 0 else "EPISODIC",
        )
        if index == 1:
            sqlite_ledger.place_legal_hold(
                namespace, reason="litigation", tx_time=1500, scope_fact_ids=[fact["fact_id"]]
            )


def test_copy_preserves_chains_and_rows(tmp_path):
    db_path = tmp_path / "v2.db"
    source = BitemporalLedger(db_path)
    _seed(source)
    target = _target()

    summary = migrate_v2_ledger_to_mongo(db_path, target)
    assert summary["namespaces"] == 2
    assert summary["events"] == 3
    assert summary["facts"] == 3
    assert summary["telemetry"] == 3
    assert summary["smt_nodes"] > 0
    assert summary["legal_holds"] == 1

    verification = verify_migrated_ledger(target)
    assert verification == {"shared": {"valid": True, "error": None}, "agent:agy": {"valid": True, "error": None}}

    for namespace in ("shared", "agent:agy"):
        assert target.get_namespace_state(namespace) == source.get_namespace_state(namespace)
    for row in source._get_conn().execute("SELECT fact_id FROM cortex_facts"):
        assert target.get_fact(row["fact_id"]) == source.get_fact(row["fact_id"])
    assert target.list_legal_holds("shared") == source.list_legal_holds("shared")

    # Idempotent: a second copy changes no counts.
    migrate_v2_ledger_to_mongo(db_path, target)
    assert target._facts.count_documents({}) == 3
    assert target._events.count_documents({}) == 3
    assert target._smt.inner.count_documents({}) == summary["smt_nodes"]
