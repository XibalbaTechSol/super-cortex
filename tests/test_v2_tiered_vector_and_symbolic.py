"""Phase 3 tests: TieredVectorIndex churn safety, Truth-Before-Popularity, and cortex-policy reproducibility."""
from __future__ import annotations

import random
from pathlib import Path

from super_cortex.bitemporal_store import BitemporalLedger
from super_cortex.symbolic_retrieval import CortexPolicySelector, SymbolicMemoryEngine
from super_cortex.tiered_vector import TieredVectorIndex


def test_immediate_read_after_write_visibility_zero_sealing(tmp_path: Path) -> None:
    db_path = tmp_path / "raw_tail.db"
    vec_idx = TieredVectorIndex(db_path, tail_capacity=64)
    vec_idx.upsert_vector("shared", "fact_001", [1.0, 0.0, 0.0, 0.0], vector_version=1, auto_seal=False)

    hits = vec_idx.search("shared", [1.0, 0.0, 0.0, 0.0], candidate_fact_ids={"fact_001"}, top_k=5)
    assert len(hits) == 1
    assert hits[0][0] == "fact_001"
    assert abs(hits[0][1] - 1.0) < 1e-6


def test_anti_leakage_churn_stress_zero_stale_hits(tmp_path: Path) -> None:
    db_path = tmp_path / "churn.db"
    vec_idx = TieredVectorIndex(db_path, tail_capacity=10)
    rng = random.Random(42)
    ns = "stress"

    total_facts = 40
    superseded_ids: set[str] = set()
    tombstoned_ids: set[str] = set()
    live_ids: set[str] = set()

    # Insert 40 facts across 4 sealed segments (tail_capacity=10)
    for i in range(total_facts):
        fid = f"fact_{i:03d}"
        vec = [rng.uniform(-1.0, 1.0) for _ in range(8)]
        vec_idx.upsert_vector(ns, fid, vec, vector_version=1)

    # Supersede 50% (20 facts): old version=1 tombstoned, new version=2 inserted
    for i in range(0, 20):
        fid = f"fact_{i:03d}"
        superseded_ids.add(fid)
        vec_idx.record_supersede_tombstone(ns, fid, obsolete_up_to_ver=1, tx_time=100 + i)
        # Insert replacement fact with distinct id so old fid has zero live versions
        rep_id = f"fact_{i:03d}_v2"
        live_ids.add(rep_id)
        vec_idx.upsert_vector(ns, rep_id, [rng.uniform(-1.0, 1.0) for _ in range(8)], vector_version=2)

    # Tombstone 25% (10 facts: 20..29) completely
    for i in range(20, 30):
        fid = f"fact_{i:03d}"
        tombstoned_ids.add(fid)
        vec_idx.record_purge_tombstone(ns, fid, tx_time=200 + i)

    for i in range(30, 40):
        live_ids.add(f"fact_{i:03d}")

    vec_idx.seal_tail(ns)

    # Run 500 randomized queries directly against TieredVectorIndex (without candidate filter)
    # and assert 0.0% stale/superseded/tombstoned hits leak through!
    forbidden = superseded_ids | tombstoned_ids
    for _ in range(500):
        q = [rng.uniform(-1.0, 1.0) for _ in range(8)]
        hits = vec_idx.search(ns, q, candidate_fact_ids=None, top_k=15)
        for fid, _ in hits:
            assert fid not in forbidden, f"Stale/tombstoned vector leaked: {fid}"
            assert fid in live_ids

    # Compaction physically drops all 30 tombstoned vectors and preserves all 30 live vectors
    compact = vec_idx.compact_segments(ns)
    assert compact["kept"] == 30
    assert compact["dropped"] == 30


def test_truth_before_popularity_excludes_superseded_high_mfu_fact(tmp_path: Path) -> None:
    db_path = tmp_path / "truth_first.db"
    ledger = BitemporalLedger(db_path)
    vec_idx = TieredVectorIndex(db_path, tail_capacity=32)
    engine = SymbolicMemoryEngine(ledger, vec_idx)
    ns = "governance"

    # Insert fact A and boost its num_recalled to 9999
    f_old = ledger.insert_fact(
        namespace=ns,
        subject_id="system:pid",
        predicate="kp",
        object_id="1.00",
        claim_data={"text": "PID proportional gain Kp is 1.00"},
        valid_from=10,
        tx_from=10,
        tier="EPISODIC",
    )
    vec_idx.upsert_vector(ns, f_old["fact_id"], [1.0, 0.0, 0.0], vector_version=1)
    with ledger._get_conn() as conn:
        conn.execute(
            "UPDATE cortex_fact_telemetry SET num_recalled = 9999 WHERE fact_id = ?",
            (f_old["fact_id"],),
        )
        conn.commit()

    # Supersede with fact B (num_recalled = 1)
    f_new = ledger.supersede_fact(
        namespace=ns,
        target_fact_id=f_old["fact_id"],
        new_claim_data={"text": "PID proportional gain Kp is 1.85"},
        object_id="1.85",
        valid_from=20,
        tx_time=20,
    )
    vec_idx.record_supersede_tombstone(ns, f_old["fact_id"], obsolete_up_to_ver=1, tx_time=20)
    vec_idx.upsert_vector(ns, f_new["fact_id"], [0.95, 0.05, 0.0], vector_version=1)
    ledger.touch_telemetry([f_new["fact_id"]], accessed_at=25)

    state_before = ledger.get_namespace_state(ns)

    # Query with MFU and alpha=0.9 — superseded fact MUST NOT appear despite 9999 recalls
    out = engine.query_truth(
        ns,
        valid_time=30,
        tx_time=30,
        query_vector=[1.0, 0.0, 0.0],
        heuristic="MFU",
        heuristic_weight=0.9,
        top_k=5,
    )
    returned_ids = [r["fact_id"] for r in out["results"]]
    assert returned_ids == [f_new["fact_id"]]
    assert f_old["fact_id"] not in returned_ids

    # Dual-plane invariant: retrieval updated telemetry but left crypto roots identical
    state_after = ledger.get_namespace_state(ns)
    assert state_after["merkle_state_root"] == state_before["merkle_state_root"]  # type: ignore[index]
    assert state_after["chain_head_hash"] == state_before["chain_head_hash"]  # type: ignore[index]
    assert ledger.verify_namespace_chain(ns)["valid"] is True


def test_deterministic_tie_breaking_and_policy_trace_hash() -> None:
    selector = CortexPolicySelector()
    d1 = selector.select_heuristic({"query_text": "What is the canonical security rule?"}, {"count": 5})
    d2 = selector.select_heuristic({"query_text": "What is the canonical security rule?"}, {"count": 5})
    assert d1.heuristic == "MFU"
    assert d1.policy_trace_hash == d2.policy_trace_hash
    assert len(d1.policy_trace_hash) == 64

    d_recent = selector.select_heuristic({"query_text": "What changed most recently?"}, {"count": 5})
    assert d_recent.heuristic == "MRA"

    d_session = selector.select_heuristic({"query_text": "Continue previous working session"}, {"count": 5})
    assert d_session.heuristic == "MRU"
