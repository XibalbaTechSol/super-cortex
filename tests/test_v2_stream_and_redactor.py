"""Phase 2 tests: DeterministicPiiPhiRedactor, BoundedStagingRing (LRU/LFU/FIFO), and AsyncCortexStreamHook."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from super_cortex.bitemporal_store import BitemporalLedger
from super_cortex.pii_redactor import DeterministicPiiPhiRedactor
from super_cortex.staging_ring import BoundedStagingRing
from super_cortex.stream_hook import AsyncCortexStreamHook


def test_deterministic_phi_correlation_within_and_across_namespaces() -> None:
    redactor = DeterministicPiiPhiRedactor(master_salt=b"xibalba-test-salt-32-bytes-00001")

    r1 = redactor.scrub("Step 1: Patient MRN: AB123456 arrived with email alice@clinic.org.", namespace="clinic_a")
    r2 = redactor.scrub("Step 7: Follow-up for MRN#AB123456 via alice@clinic.org.", namespace="clinic_a")
    r3 = redactor.scrub("Step 1: Patient MRN: AB123456 in another clinic.", namespace="clinic_b")

    assert "AB123456" not in r1.scrubbed_text
    assert "alice@clinic.org" not in r1.scrubbed_text
    assert r1.categories.get("MRN") == 1
    assert r1.categories.get("EMAIL") == 1

    # Same MRN in same namespace -> identical pseudonym
    mrn_tag_a = redactor.pseudonymize("MRN", "AB123456", namespace="clinic_a")
    mrn_tag_b = redactor.pseudonymize("MRN", "AB123456", namespace="clinic_b")
    assert mrn_tag_a in r1.scrubbed_text
    assert mrn_tag_a in r2.scrubbed_text
    assert mrn_tag_a != mrn_tag_b
    assert mrn_tag_b in r3.scrubbed_text


@pytest.mark.asyncio
async def test_claude_sse_and_gemini_stream_zero_phi_persistence(tmp_path: Path) -> None:
    db_path = tmp_path / "stream_phi.db"
    ledger = BitemporalLedger(db_path)
    redactor = DeterministicPiiPhiRedactor(master_salt=b"zero-phi-salt")
    ring = BoundedStagingRing(ledger, max_items=16, eviction_policy="LRU")
    hook = AsyncCortexStreamHook(ledger, redactor, ring)

    raw_ssn = "123-45-6789"
    raw_mrn = "ZX987654"
    raw_email = "patient.doe@hospital.org"
    raw_phone = "414-555-0199"
    raw_api_key = "sk-ant-api03-1234567890abcdef1234567890"

    claude_frames = [
        "event: message_start",
        "data: {malformed json frame",
        "data: " + json.dumps({"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": ""}}),
        "data: " + json.dumps({
            "type": "content_block_delta",
            "delta": {
                "type": "thinking_delta",
                "thinking": f"Reviewing MRN: {raw_mrn} SSN {raw_ssn} contact {raw_email} phone {raw_phone} key {raw_api_key}.",
            },
        }),
        "data: [DONE]",
    ]

    claude_summary = await hook.ingest_claude_sse(
        claude_frames,
        namespace="hipaa_test",
        trajectory_id="traj_claude_1",
        valid_time=1000,
        tx_time=1000,
    )
    assert claude_summary.chunks_ingested == 1
    assert claude_summary.total_redactions >= 5

    gemini_chunks = [
        {"candidates": [{"content": {"parts": [{"text": "Visible answer, not a thought."}]}}]},
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": f"Re-checking MRN#{raw_mrn} at 742 Evergreen Terrace St."},
                        ]
                    }
                }
            ]
        },
        "not-json-at-all",
    ]

    gemini_summary = await hook.ingest_gemini_stream(
        gemini_chunks,
        namespace="hipaa_test",
        trajectory_id="traj_gemini_1",
        valid_time=2000,
        tx_time=2000,
    )
    assert gemini_summary.chunks_ingested == 1

    # Assert ZERO raw PHI or API keys exist anywhere in SQLite cortex_facts or cortex_event_log
    conn = sqlite3.connect(str(db_path))
    dump_text = "\n".join(conn.iterdump())
    for secret_val in (raw_ssn, raw_mrn, raw_email, raw_phone, raw_api_key):
        assert secret_val not in dump_text

    # Assert deterministic cross-provider MRN correlation pseudonym is present in both facts
    expected_mrn_tag = redactor.pseudonymize("MRN", raw_mrn, namespace="hipaa_test")
    f_claude = ledger.get_fact(claude_summary.facts_inserted[0])
    f_gemini = ledger.get_fact(gemini_summary.facts_inserted[0])
    assert f_claude is not None and expected_mrn_tag in f_claude["claim_json"]
    assert f_gemini is not None and expected_mrn_tag in f_gemini["claim_json"]
    assert ledger.verify_namespace_chain("hipaa_test")["valid"] is True


@pytest.mark.parametrize("policy", ("LRU", "LFU", "FIFO"))
def test_bounded_staging_ring_eviction_policies_and_tier_immunity(tmp_path: Path, policy: str) -> None:
    ledger = BitemporalLedger(tmp_path / f"ring_{policy}.db")
    ns = "working_mem"

    # Insert 1 EPISODIC and 1 SEMANTIC fact — these must NEVER be evicted
    ep = ledger.insert_fact(
        namespace=ns, subject_id="s:ep", predicate="p", object_id="o:ep",
        claim_data={"k": "episodic"}, valid_from=1, tx_from=1, tier="EPISODIC",
    )
    sem = ledger.insert_fact(
        namespace=ns, subject_id="s:sem", predicate="p", object_id="o:sem",
        claim_data={"k": "semantic"}, valid_from=2, tx_from=2, tier="SEMANTIC",
    )

    # Insert 3 STAGING facts with distinct time_added (10, 20, 30)
    st1 = ledger.insert_fact(
        namespace=ns, subject_id="s:1", predicate="p", object_id="o:1",
        claim_data={"k": "s1"}, valid_from=10, tx_from=10, tier="STAGING",
    )
    st2 = ledger.insert_fact(
        namespace=ns, subject_id="s:2", predicate="p", object_id="o:2",
        claim_data={"k": "s2"}, valid_from=20, tx_from=20, tier="STAGING",
    )
    st3 = ledger.insert_fact(
        namespace=ns, subject_id="s:3", predicate="p", object_id="o:3",
        claim_data={"k": "s3"}, valid_from=30, tx_from=30, tier="STAGING",
    )

    # Touch st1 twice at t=500 (so st1 is newest-accessed & highest-frequency, while oldest time_added)
    ledger.touch_telemetry([st1["fact_id"]], accessed_at=400)
    ledger.touch_telemetry([st1["fact_id"]], accessed_at=500)
    # Touch st2 once at t=300 (so st3 has num_recalled=0 and last_accessed=None -> time_added=30)
    ledger.touch_telemetry([st2["fact_id"]], accessed_at=300)

    ring = BoundedStagingRing(ledger, max_items=2, eviction_policy=policy)  # type: ignore[arg-type]
    report = ring.enforce_capacity(ns)

    assert report.evicted_count == 1
    assert report.active_staging_count == 2
    assert report.policy_used == policy
    assert len(report.policy_trace_hash) == 64

    if policy == "FIFO":
        # st1 has lowest time_added (10)
        assert report.evicted_fact_ids == [st1["fact_id"]]
    elif policy == "LRU":
        # st3 has COALESCE(last_accessed, time_added) = 30 < 300 < 500
        assert report.evicted_fact_ids == [st3["fact_id"]]
    elif policy == "LFU":
        # st3 has num_recalled = 0 < 1 < 2
        assert report.evicted_fact_ids == [st3["fact_id"]]

    # EPISODIC & SEMANTIC are untouched, and cryptographic chain remains 100% valid
    assert ledger.get_fact(ep["fact_id"])["tier"] == "EPISODIC"  # type: ignore[index]
    assert ledger.get_fact(sem["fact_id"])["tier"] == "SEMANTIC"  # type: ignore[index]
    assert ledger.verify_namespace_chain(ns)["valid"] is True
