"""Phase 4 tests: CortexGovernanceEngine promotion gates, legal holds, TOMBSTONE auditability, compliance, and CLI."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from super_cortex.cli import app as cli_app
from super_cortex.compliance_and_spotcheck import export_compliance_bundle
from super_cortex.governance import (
    CortexGovernanceEngine,
    LegalHoldViolationError,
    PromotionPolicyError,
)
from super_cortex.mongo.store import MongoStore
from super_cortex.mongo.tenancy import TenantContext
from support_mongo import make_ledger, make_store


def test_promotion_gates_enforce_thresholds_and_human_signoff(tmp_path: Path) -> None:
    ledger = make_ledger()
    gov = CortexGovernanceEngine(ledger)
    ns = "shared"

    # Low salience, zero corroboration -> STAGING->EPISODIC rejected without signoff
    low = ledger.insert_fact(
        namespace=ns,
        subject_id="s:low",
        predicate="p",
        object_id="o:low",
        claim_data={"text": "unverified guess"},
        valid_from=10,
        tx_from=10,
        tier="STAGING",
        salience_score=0.20,
        corroboration_count=0,
    )
    with pytest.raises(PromotionPolicyError):
        gov.promote_claim(ns, low["fact_id"], target_tier="EPISODIC", tx_time=20, human_signoff=False)

    # Human signoff overrides threshold for STAGING -> EPISODIC
    p1 = gov.promote_claim(ns, low["fact_id"], target_tier="EPISODIC", tx_time=21, human_signoff=True)
    assert p1["from_tier"] == "STAGING"
    assert p1["to_tier"] == "EPISODIC"
    assert len(p1["policy_trace_hash"]) == 64

    # High salience fact -> STAGING -> EPISODIC -> SEMANTIC
    high = ledger.insert_fact(
        namespace=ns,
        subject_id="s:high",
        predicate="rule",
        object_id="o:high",
        claim_data={"text": "verified canonical invariant"},
        valid_from=30,
        tx_from=30,
        tier="STAGING",
        salience_score=0.85,
        corroboration_count=2,
    )
    gov.promote_claim(ns, high["fact_id"], target_tier="EPISODIC", tx_time=35)
    p2 = gov.promote_claim(ns, high["fact_id"], target_tier="SEMANTIC", tx_time=40)
    assert p2["to_tier"] == "SEMANTIC"
    assert ledger.get_fact(high["fact_id"])["tier"] == "SEMANTIC"  # type: ignore[index]
    assert ledger.verify_namespace_chain(ns)["valid"] is True


def test_legal_hold_blocks_tombstone_then_erasure_preserves_audit_chain(tmp_path: Path) -> None:
    db_path = tmp_path / "erasure.db"
    ledger = make_ledger()
    gov = CortexGovernanceEngine(ledger)
    ns = "hipaa_vault"

    rec = ledger.insert_fact(
        namespace=ns,
        subject_id="patient:p1",
        predicate="diagnosis",
        object_id="icd:E11",
        claim_data={"text": "sensitive clinical record"},
        valid_from=100,
        tx_from=100,
        tier="EPISODIC",
    )
    fact_id = rec["fact_id"]

    # Place namespace-wide legal hold -> TOMBSTONE MUST fail closed
    ns_hold = gov.place_legal_hold(ns, reason="Litigation preservation order", tx_time=150)
    with pytest.raises(LegalHoldViolationError) as exc_info:
        gov.tombstone_claim(ns, fact_id, tx_time=200, redaction_reason="GDPR Art 17")
    assert ns_hold["hold_id"] in exc_info.value.hold_ids

    # Place fact-scoped hold, release namespace hold -> still blocked by fact-scoped hold
    fact_hold = gov.place_legal_hold(ns, reason="Audit hold", tx_time=210, scope_fact_ids=[fact_id])
    gov.release_legal_hold(ns_hold["hold_id"], tx_time=220)
    with pytest.raises(LegalHoldViolationError):
        gov.tombstone_claim(ns, fact_id, tx_time=230, redaction_reason="GDPR Art 17")

    # Release fact-scoped hold -> TOMBSTONE succeeds
    gov.release_legal_hold(fact_hold["hold_id"], tx_time=240)
    erased = gov.tombstone_claim(ns, fact_id, tx_time=250, redaction_reason="GDPR Art 17 erasure")
    assert erased["status"] == "TOMBSTONED"

    # Verify claim_json & salt_hex are NULL while payload_commitment + chain + SMT remain 100% valid
    row = ledger._db["ledger_facts"].find_one({"fact_id": fact_id}, {"_id": 0})
    assert row["claim_json"] is None
    assert row["salt_hex"] is None
    assert row["status"] == "TOMBSTONED"
    assert row["payload_commitment"] == erased["payload_commitment_preserved"]

    tb = ledger._db["ledger_vector_tombstones"].find_one({"fact_id": fact_id}, {"_id": 0})
    assert tb["purge_all_versions"] in (1, True)

    assert ledger.verify_namespace_chain(ns)["valid"] is True
    verdict = gov.verify_reasoning_step(ns, trajectory_id="traj:1", step_index=0, event_seq=erased["event_seq"])
    assert verdict["verified"] is True
    assert verdict["chain_valid"] is True
    assert verdict["smt_valid"] is True
    assert verdict["payload_commitment_valid"] is True


def test_compliance_bundle_and_cli_verify_replay(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "cli_v2.db"
    ledger = make_ledger()
    store = MongoStore(ledger._db, TenantContext(tenant_id="default", namespace_ids=frozenset({"shared"})), namespace_id="shared")
    gov = CortexGovernanceEngine(ledger)

    rec = ledger.insert_fact(
        namespace="shared",
        subject_id="traj:demo",
        predicate="decision",
        object_id="approved",
        claim_data={"text": "Deterministic replay check"},
        valid_from=10,
        tx_from=10,
        tier="EPISODIC",
    )
    gov.place_legal_hold("shared", reason="SOC2 evidence retention", tx_time=15)

    bundle = export_compliance_bundle(store, ledger=ledger)
    assert "v2_governance" in bundle
    assert len(bundle["v2_governance"]["namespaces"]) == 1
    assert bundle["v2_governance"]["namespaces"][0]["chain_verified"] is True
    assert len(bundle["v2_governance"]["active_legal_holds"]) == 1

    monkeypatch.setattr("super_cortex.storage_backend.mongo_database", lambda: ledger._db)
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "verify-replay",
            "--namespace", "shared",
            "--trajectory", "traj:demo",
            "--step", "0",
            "--seq", str(rec["event_seq"]),
            "--db", str(db_path),
        ],
    )
    assert res.exit_code == 0, res.output
    parsed = json.loads(res.output)
    assert parsed["verified"] is True

    res_holds = runner.invoke(cli_app, ["legal-hold", "list", "--active-only", "--db", str(db_path)])
    assert res_holds.exit_code == 0, res_holds.output
    assert len(json.loads(res_holds.output)) == 1


def test_compliance_bundle_counts_tombstoned_facts(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_v2.db"
    ledger = make_ledger()
    store = MongoStore(ledger._db, TenantContext(tenant_id="default", namespace_ids=frozenset({"shared"})), namespace_id="shared")
    gov = CortexGovernanceEngine(ledger)

    rec = ledger.insert_fact(
        namespace="shared",
        subject_id="traj:demo",
        predicate="decision",
        object_id="approved",
        claim_data={"text": "Erased after retention"},
        valid_from=10,
        tx_from=10,
        tier="EPISODIC",
    )
    gov.tombstone_claim("shared", rec["fact_id"], tx_time=20, redaction_reason="retention")

    bundle = export_compliance_bundle(store, ledger=ledger)
    assert bundle["v2_governance"]["tombstoned_fact_count"] == 1
    assert [ns["namespace"] for ns in bundle["v2_governance"]["namespaces"]] == ["shared"]
    assert bundle["v2_governance"]["namespaces"][0]["chain_verified"] is True
