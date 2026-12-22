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
from super_cortex.ledger_policy import LedgerPolicyError, LegalHoldViolationError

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


def test_supersede_matches(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    sqlite_first = _insert(sqlite_ledger)
    mongo_first = _insert(mongo_ledger)

    sqlite_result = sqlite_ledger.supersede_fact(
        NS, sqlite_first["fact_id"], {"text": "updated"}, valid_from=1500, tx_time=2000
    )
    mongo_result = mongo_ledger.supersede_fact(
        NS, mongo_first["fact_id"], {"text": "updated"}, valid_from=1500, tx_time=2000
    )
    assert mongo_result == sqlite_result

    old = mongo_ledger.get_fact(mongo_first["fact_id"])
    assert old == sqlite_ledger.get_fact(sqlite_first["fact_id"])
    assert old["status"] == "SUPERSEDED"
    assert old["valid_to"] == 1500
    assert old["tx_to"] == 2000
    assert old["superseded_by_id"] == mongo_result["fact_id"]
    assert mongo_ledger.get_fact(mongo_result["fact_id"]) == sqlite_ledger.get_fact(
        sqlite_result["fact_id"]
    )

    with sqlite_ledger._get_conn() as conn:
        sqlite_tombstones = conn.execute(
            "SELECT fact_id, obsolete_up_to_ver, purge_all_versions, recorded_at_tx"
            " FROM cortex_vector_tombstones"
        ).fetchall()
    mongo_tombstones = list(
        mongo_ledger._db["ledger_vector_tombstones"].find({}, {"_id": 0})
    )
    assert [tuple(t) for t in sqlite_tombstones] == [
        (t["fact_id"], t["obsolete_up_to_ver"], t["purge_all_versions"], t["recorded_at_tx"])
        for t in mongo_tombstones
    ]

    assert mongo_ledger.verify_namespace_chain(NS) == sqlite_ledger.verify_namespace_chain(NS)
    assert mongo_ledger.verify_namespace_chain(NS)["valid"] is True


def test_supersede_missing_fact_raises(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    for ledger in (sqlite_ledger, mongo_ledger):
        with pytest.raises(ValueError):
            ledger.supersede_fact(NS, "0" * 64, {}, valid_from=1, tx_time=1)


def test_truth_gate_matches(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    for ledger in (sqlite_ledger, mongo_ledger):
        first = _insert(ledger, object_id="a" * 64, valid_from=1000, tx_from=1000)
        _insert(ledger, object_id="b" * 64, valid_from=1500, tx_from=1500)
        ledger.supersede_fact(NS, first["fact_id"], {"text": "v2"}, valid_from=2000, tx_time=2500)

    for valid_time, tx_time in [(500, 500), (1200, 1200), (2100, 2600), (2100, 1200), (9999, 9999)]:
        assert mongo_ledger.query_truth_gate(
            NS, valid_time=valid_time, tx_time=tx_time
        ) == sqlite_ledger.query_truth_gate(NS, valid_time=valid_time, tx_time=tx_time)

    strict = dict(valid_time=9999, tx_time=9999, include_superseded_as_of_tx=False)
    assert mongo_ledger.query_truth_gate(NS, **strict) == sqlite_ledger.query_truth_gate(NS, **strict)
    assert mongo_ledger.query_truth_gate(NS, valid_time=9999, tx_time=9999, tiers=["EPISODIC"]) == []


def test_touch_telemetry_matches(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    sqlite_fact = _insert(sqlite_ledger)["fact_id"]
    mongo_fact = _insert(mongo_ledger)["fact_id"]

    sqlite_ledger.touch_telemetry([sqlite_fact], accessed_at=5000)
    mongo_ledger.touch_telemetry([mongo_fact], accessed_at=5000)

    mongo_row = mongo_ledger.get_fact(mongo_fact)
    assert mongo_row == sqlite_ledger.get_fact(sqlite_fact)
    assert mongo_row["num_recalled"] == 1
    assert mongo_row["last_accessed"] == 5000

    mongo_ledger.touch_telemetry([], accessed_at=9000)  # no-op
    assert mongo_ledger.get_fact(mongo_fact)["num_recalled"] == 1


def test_legal_holds_match(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    snapshots = []
    for ledger in (sqlite_ledger, mongo_ledger):
        placed = ledger.place_legal_hold(
            NS, reason="litigation", tx_time=100, scope_fact_ids=["b", "a"],
            expires_at_tx=500, hold_id="hold_x",
        )
        ledger.place_legal_hold(NS, reason="second", tx_time=200, hold_id="hold_y")
        ledger.place_legal_hold(NS, reason="expiring", tx_time=250,
                                expires_at_tx=550, hold_id="hold_z")
        released = ledger.release_legal_hold("hold_x", tx_time=300)
        snapshots.append({
            "placed": placed,
            "released": released,
            "all": ledger.list_legal_holds(NS),
            "active_at_400": ledger.list_legal_holds(NS, active_only=True, tx_time=400),
            "active_at_600": ledger.list_legal_holds(NS, active_only=True, tx_time=600),
        })
    assert snapshots[0] == snapshots[1]
    assert [h["hold_id"] for h in snapshots[0]["active_at_400"]] == ["hold_y", "hold_z"]
    assert [h["hold_id"] for h in snapshots[0]["active_at_600"]] == ["hold_y"]

    for ledger in (sqlite_ledger, mongo_ledger):
        with pytest.raises(KeyError):
            ledger.release_legal_hold("missing", tx_time=1)


def test_promotion_matches(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    snapshots = []
    for ledger in (sqlite_ledger, mongo_ledger):
        fact_id = _insert(ledger, tier="STAGING", salience_score=0.9)["fact_id"]
        first = ledger.promote_fact(NS, fact_id, target_tier="EPISODIC", tx_time=2000)
        second = ledger.promote_fact(
            NS, fact_id, target_tier="SEMANTIC", tx_time=3000, human_signoff=True
        )
        snapshots.append({
            "first": first,
            "second": second,
            "fact": ledger.get_fact(fact_id),
            "chain": ledger.verify_namespace_chain(NS),
        })
    assert snapshots[0] == snapshots[1]
    assert snapshots[0]["first"]["to_tier"] == "EPISODIC"
    assert snapshots[0]["second"]["to_tier"] == "SEMANTIC"
    assert snapshots[0]["fact"]["tier"] == "SEMANTIC"
    assert snapshots[0]["chain"]["valid"] is True


def test_promotion_denials_match(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    for ledger in (sqlite_ledger, mongo_ledger):
        fact_id = _insert(ledger, tier="STAGING", salience_score=0.1)["fact_id"]
        with pytest.raises(LedgerPolicyError, match="STAGING->EPISODIC denied"):
            ledger.promote_fact(NS, fact_id, target_tier="EPISODIC", tx_time=2000)
        with pytest.raises(LedgerPolicyError, match="unsupported target_tier"):
            ledger.promote_fact(NS, fact_id, target_tier="SEMANTIC_OLD", tx_time=2000)
        with pytest.raises(KeyError):
            ledger.promote_fact(NS, "0" * 64, target_tier="EPISODIC", tx_time=2000)

    # A non-ACTIVE fact cannot be promoted.
    for ledger in (sqlite_ledger, mongo_ledger):
        fact_id = _insert(ledger, object_id="d" * 64)["fact_id"]
        ledger.supersede_fact(NS, fact_id, {"v": 2}, valid_from=2000, tx_time=2500)
        with pytest.raises(LedgerPolicyError, match="cannot promote non-ACTIVE"):
            ledger.promote_fact(NS, fact_id, target_tier="EPISODIC", tx_time=3000)


def test_working_memory_helpers_match(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    snapshots = []
    for ledger in (sqlite_ledger, mongo_ledger):
        first = _insert(ledger, subject_id="s", predicate="p", object_id="o1", tx_from=1000)
        second = _insert(ledger, subject_id="s", predicate="p", object_id="o2", tx_from=1001)
        _insert(
            ledger, subject_id="s", predicate="p", object_id="o3", tx_from=1002, tier="EPISODIC"
        )

        edge = ledger.find_active_edge(NS, subject_id="s", predicate="p", exclude_object_id="o3")
        ledger.increment_corroboration(first["fact_id"])
        staging = sorted(ledger.list_staging_facts(NS), key=lambda row: row["fact_id"])
        ledger.evict_staging_facts([first["fact_id"]])
        after = sorted(ledger.list_staging_facts(NS), key=lambda row: row["fact_id"])

        snapshots.append(
            {
                "edge": edge,
                "staging": staging,
                "after": after,
                "corroboration": ledger.get_fact(first["fact_id"])["corroboration_count"],
            }
        )

    assert snapshots[0] == snapshots[1]
    assert snapshots[0]["edge"]["fact_id"] == second["fact_id"]
    assert snapshots[0]["corroboration"] == 1
    assert len(snapshots[0]["staging"]) == 2
    assert [row["fact_id"] for row in snapshots[0]["after"]] == [second["fact_id"]]


def test_staging_ring_matches_across_backends(tmp_path):
    from super_cortex.staging_ring import BoundedStagingRing

    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    reports = []
    for ledger in (sqlite_ledger, mongo_ledger):
        for i in range(5):
            _insert(ledger, object_id=f"o{i}", tx_from=1000 + i)
        ring = BoundedStagingRing(ledger, max_items=2, eviction_policy="FIFO")
        report = ring.enforce_capacity(NS)
        reports.append(
            {
                "report": report,
                "remaining": sorted(row["fact_id"] for row in ring.list_staging(NS)),
            }
        )

    assert reports[0] == reports[1]
    assert reports[0]["report"].evicted_count == 3
    assert reports[0]["report"].active_staging_count == 2
    assert len(reports[0]["remaining"]) == 2
def test_tombstone_matches(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    snapshots = []
    for ledger in (sqlite_ledger, mongo_ledger):
        fact_id = _insert(ledger)["fact_id"]
        result = ledger.tombstone_fact(
            NS, fact_id, tx_time=2000, redaction_reason="retention"
        )
        fact = ledger.get_fact(fact_id)
        verification = ledger.verify_reasoning_step(
            NS, trajectory_id="traj", step_index=1, event_seq=result["event_seq"]
        )
        snapshots.append({
            "result": result,
            "fact": fact,
            "verification": verification,
            "chain": ledger.verify_namespace_chain(NS),
        })
    assert snapshots[0] == snapshots[1]
    assert snapshots[0]["result"]["status"] == "TOMBSTONED"
    assert snapshots[0]["fact"]["claim_json"] is None
    assert snapshots[0]["fact"]["salt_hex"] is None
    assert snapshots[0]["fact"]["tx_to"] == 2000
    assert snapshots[0]["verification"]["verified"] is True
    assert snapshots[0]["verification"]["payload_commitment_valid"] is True
    assert snapshots[0]["chain"]["valid"] is True


def test_legal_hold_blocks_tombstone(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    for ledger in (sqlite_ledger, mongo_ledger):
        fact_id = _insert(ledger)["fact_id"]
        hold = ledger.place_legal_hold(
            NS, reason="litigation", tx_time=100, scope_fact_ids=[fact_id]
        )
        with pytest.raises(LegalHoldViolationError):
            ledger.tombstone_fact(NS, fact_id, tx_time=200, redaction_reason="retention")
        assert ledger.get_fact(fact_id)["status"] == "ACTIVE"

        ledger.release_legal_hold(hold["hold_id"], tx_time=150)
        # A hold scoped to another fact does not block this one.
        ledger.place_legal_hold(NS, reason="other", tx_time=160, scope_fact_ids=["other"])
        ledger.tombstone_fact(NS, fact_id, tx_time=300, redaction_reason="retention")
        assert ledger.get_fact(fact_id)["status"] == "TOMBSTONED"


def test_verify_reasoning_step_reports_missing_event(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    for ledger in (sqlite_ledger, mongo_ledger):
        _insert(ledger)
        result = ledger.verify_reasoning_step(
            NS, trajectory_id="traj", step_index=0, event_seq=99
        )
        assert result["verified"] is False
        assert "not found" in result["reason"]


def test_strata_rows_match(tmp_path):
    sqlite_ledger, mongo_ledger = _ledgers(tmp_path)
    snapshots = []
    for ledger in (sqlite_ledger, mongo_ledger):
        _insert(ledger, namespace="shared", object_id="a" * 64, tx_from=1000)
        _insert(
            ledger, namespace="shared", object_id="b" * 64, tx_from=2000, tier="EPISODIC"
        )
        _insert(ledger, namespace="tenant:t1:x", object_id="c" * 64, tx_from=3000)
        _insert(ledger, namespace="other", object_id="d" * 64, tx_from=4000)

        rows = ledger.strata_rows(tenant_id="t1")
        snapshots.append(
            {
                "namespaces": sorted(rows["namespaces"], key=lambda row: row["namespace"]),
                "tier_rows": sorted(
                    (row["tier"], row["status"], row["cnt"]) for row in rows["tier_rows"]
                ),
                "bounds": rows["bounds"],
            }
        )

    assert snapshots[0] == snapshots[1]
    assert [row["namespace"] for row in snapshots[0]["namespaces"]] == ["tenant:t1:x"]
    assert snapshots[0]["tier_rows"] == [("STAGING", "ACTIVE", 1)]
    assert snapshots[0]["bounds"] == {
        "min_v": 1000,
        "max_v": 1000,
        "min_tx": 3000,
        "max_tx": 3000,
    }
