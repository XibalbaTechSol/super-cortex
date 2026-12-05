"""Phase 1 tests: Domain-separated crypto_v2, IncrementalStateSMT, Dual-Plane BitemporalLedger, and V1->V2 migration."""
from __future__ import annotations

import secrets
import sqlite3
from pathlib import Path

from super_cortex.bitemporal_store import BitemporalLedger, init_v2_schema
from super_cortex.crypto_v2 import (
    DOMAIN_EVENT_HDR,
    DOMAIN_PAYLOAD,
    DOMAIN_SMT_LEAF,
    DOMAIN_SMT_NODE,
    EMPTY_SMT_ROOT_HEX,
    IncrementalStateSMT,
    compute_fact_id,
    compute_salted_payload_commitment,
    hash_event_header,
    hash_smt_interior,
    hash_smt_leaf,
)
from super_cortex.migration_v2 import migrate_v1_to_v2
from super_cortex.store import ProvenanceStore


def test_domain_separation_prefixes_prevent_cross_domain_collisions() -> None:
    assert len({DOMAIN_SMT_LEAF, DOMAIN_SMT_NODE, DOMAIN_EVENT_HDR, DOMAIN_PAYLOAD}) == 4

    payload = {"k": "v", "n": 1}
    leaf_h = hash_smt_leaf(payload).hex()
    hdr_h = hash_event_header(payload)
    payload_h = compute_salted_payload_commitment(b"\x00" * 32, payload)
    interior_h = hash_smt_interior(b"\x00" * 32, b"\x00" * 32).hex()

    assert len({leaf_h, hdr_h, payload_h, interior_h}) == 4


def test_incremental_state_smt_insert_update_delete_and_tamper_rejection(tmp_path: Path) -> None:
    db_path = tmp_path / "smt.db"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    init_v2_schema(conn)

    ns = "ns:test"
    assert IncrementalStateSMT.get_root(conn, ns) == EMPTY_SMT_ROOT_HEX

    fact_a = compute_fact_id(ns, "subj:a", "pred:is", "obj:1", 10, 10)
    fact_b = compute_fact_id(ns, "subj:b", "pred:is", "obj:2", 20, 20)
    leaf_a = {"fact_id": fact_a, "status": "ACTIVE", "val": 1}
    leaf_b = {"fact_id": fact_b, "status": "ACTIVE", "val": 2}

    root1 = IncrementalStateSMT.update_leaf(conn, ns, fact_a, leaf_a)
    assert root1 != EMPTY_SMT_ROOT_HEX
    root2 = IncrementalStateSMT.update_leaf(conn, ns, fact_b, leaf_b)
    assert root2 != root1

    # Inclusion proofs for both leaves verify against root2
    proof_a = IncrementalStateSMT.get_inclusion_proof(conn, ns, fact_a)
    proof_b = IncrementalStateSMT.get_inclusion_proof(conn, ns, fact_b)
    assert IncrementalStateSMT.verify_inclusion_proof(fact_a, leaf_a, proof_a, root2)
    assert IncrementalStateSMT.verify_inclusion_proof(fact_b, leaf_b, proof_b, root2)

    # 1-bit tamper on leaf data fails verification
    tampered_a = dict(leaf_a, val=999)
    assert not IncrementalStateSMT.verify_inclusion_proof(fact_a, tampered_a, proof_a, root2)

    # 1-bit tamper on expected root fails verification
    flipped_root = ("0" if root2[0] != "0" else "1") + root2[1:]
    assert not IncrementalStateSMT.verify_inclusion_proof(fact_a, leaf_a, proof_a, flipped_root)

    # Update leaf_a and verify new root
    leaf_a_v2 = dict(leaf_a, status="SUPERSEDED")
    root3 = IncrementalStateSMT.update_leaf(conn, ns, fact_a, leaf_a_v2)
    assert root3 != root2
    proof_a_v2 = IncrementalStateSMT.get_inclusion_proof(conn, ns, fact_a)
    assert IncrementalStateSMT.verify_inclusion_proof(fact_a, leaf_a_v2, proof_a_v2, root3)
    assert not IncrementalStateSMT.verify_inclusion_proof(fact_a, leaf_a, proof_a_v2, root3)

    # Delete both leaves -> root returns to EMPTY_SMT_ROOT_HEX
    root4 = IncrementalStateSMT.update_leaf(conn, ns, fact_a, None)
    assert root4 != EMPTY_SMT_ROOT_HEX
    root5 = IncrementalStateSMT.update_leaf(conn, ns, fact_b, None)
    assert root5 == EMPTY_SMT_ROOT_HEX


def test_dual_plane_invariant_telemetry_never_mutates_crypto_roots(tmp_path: Path) -> None:
    ledger = BitemporalLedger(tmp_path / "dual_plane.db")
    ns = "shared"

    rec = ledger.insert_fact(
        namespace=ns,
        subject_id="agent:agy",
        predicate="uses_suite",
        object_id="hybrid-ed25519-ml-dsa-65",
        claim_data={"text": "AGY supports hybrid PQC"},
        valid_from=100,
        tx_from=100,
        tier="EPISODIC",
        salience_score=0.9,
    )
    fact_id = rec["fact_id"]
    state_before = ledger.get_namespace_state(ns)
    assert state_before is not None

    # Touch operational telemetry 100 times
    for i in range(1, 101):
        ledger.touch_telemetry([fact_id], accessed_at=1000 + i)

    state_after = ledger.get_namespace_state(ns)
    assert state_after is not None
    assert state_after["merkle_state_root"] == state_before["merkle_state_root"]
    assert state_after["chain_head_hash"] == state_before["chain_head_hash"]
    assert state_after["chain_seq"] == state_before["chain_seq"]

    fact = ledger.get_fact(fact_id)
    assert fact is not None
    assert fact["num_recalled"] == 100
    assert fact["last_accessed"] == 1100

    verification = ledger.verify_namespace_chain(ns)
    assert verification["valid"] is True


def test_bitemporal_point_in_time_replay(tmp_path: Path) -> None:
    ledger = BitemporalLedger(tmp_path / "bitemporal.db")
    ns = "clinical"

    # Insert initial truth at valid_from=10, tx_from=10
    f1 = ledger.insert_fact(
        namespace=ns,
        subject_id="patient:1",
        predicate="dosage_mg",
        object_id="10mg",
        claim_data={"dosage": 10},
        valid_from=10,
        tx_from=10,
        tier="EPISODIC",
    )
    # Retroactively supersede at valid_from=20, recorded at tx_time=30
    f2 = ledger.supersede_fact(
        namespace=ns,
        target_fact_id=f1["fact_id"],
        new_claim_data={"dosage": 20},
        object_id="20mg",
        valid_from=20,
        tx_time=30,
    )

    # At (valid_time=15, tx_time=25): before supersession was recorded -> f1 was active
    q_15_25 = ledger.query_truth_gate(ns, valid_time=15, tx_time=25)
    assert [r["fact_id"] for r in q_15_25] == [f1["fact_id"]]

    # At (valid_time=5, tx_time=25): before f1's valid_from -> empty
    q_5_25 = ledger.query_truth_gate(ns, valid_time=5, tx_time=25)
    assert q_5_25 == []

    # At (valid_time=25, tx_time=35): after supersession was recorded -> f2 is active
    q_25_35 = ledger.query_truth_gate(ns, valid_time=25, tx_time=35)
    assert [r["fact_id"] for r in q_25_35] == [f2["fact_id"]]

    assert ledger.verify_namespace_chain(ns)["valid"] is True


def test_v1_to_v2_migration_is_idempotent(tmp_path: Path) -> None:
    from super_cortex.models import EpistemicClass, LifecycleStatus, MemoryRecord, utc_now_iso

    db_path = tmp_path / "provenance.db"
    store = ProvenanceStore(db_path)

    now = utc_now_iso()
    store.save_memory(
        MemoryRecord(
            id="mem_v1_rule",
            text="Xibalba Shield enforces offline OPA policy packs.",
            epistemic_class=EpistemicClass.RULE,
            lifecycle_status=LifecycleStatus.ACTIVE,
            content_hash="a" * 64,
            namespace="shared",
            metadata={"origin": "test"},
            created_at=now,
            updated_at=now,
        )
    )
    store.save_memory(
        MemoryRecord(
            id="mem_v1_thought",
            text="Candidate thought about caching strategy.",
            epistemic_class=EpistemicClass.INFERENCE,
            lifecycle_status=LifecycleStatus.ACTIVE,
            content_hash="b" * 64,
            namespace="agent:agy",
            metadata={"origin": "test"},
            created_at=now,
            updated_at=now,
        )
    )
    store.add_relation(
        subject="Xibalba Shield",
        predicate="enforces",
        object="OPA policy packs",
        confidence=0.95,
    )

    first = migrate_v1_to_v2(store)
    assert first["memories_migrated"] == 2
    assert first["memories_skipped"] == 0
    assert first["relations_migrated"] == 1
    assert first["relations_skipped"] == 0

    ledger = BitemporalLedger(db_path)
    assert ledger.verify_namespace_chain("shared")["valid"] is True
    assert ledger.verify_namespace_chain("agent:agy")["valid"] is True

    # Running migration a second time must be a complete no-op
    second = migrate_v1_to_v2(store)
    assert second["memories_migrated"] == 0
    assert second["memories_skipped"] == 2
    assert second["relations_migrated"] == 0
    assert second["relations_skipped"] == 1
