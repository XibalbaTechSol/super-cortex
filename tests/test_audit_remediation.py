"""Regression tests for Critical & High security/workflow/UI audit findings."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.server import create_server
from super_cortex.workflow_engine import (
    BUILTIN_WORKFLOWS,
    MechanisticWorkflowEngine,
    WorkflowDefinition,
    WorkflowStageSpec,
    evaluate_scope_bound_workflows,
    load_scoped_workflow_graph_snapshot,
)
from super_cortex.zkp import (
    create_zkp_invariant_proof,
    generate_zkp_commitment,
    verify_zkp_invariant_proof,
)
from support_mongo import make_ledger, make_store


def test_zkp_rejects_forged_proof_and_unknown_predicates() -> None:
    payload = "Position risk_limit = 2.0%"
    salt = "secret_salt_abc"
    nonce = "challenge_nonce_99"
    commit = generate_zkp_commitment(payload, salt)["commitment"]

    # Valid proof succeeds
    valid_proof = create_zkp_invariant_proof(
        payload=payload,
        salt=salt,
        invariant_name="Risk Bound",
        invariant_predicate="risk_limit_le_5",
        verifier_nonce=nonce,
        metadata={"memory_id": "m1"},
    )
    assert verify_zkp_invariant_proof(valid_proof, commit, nonce)["valid"] is True
    assert verify_zkp_invariant_proof(valid_proof, commit, nonce, expected_salt=salt)["valid"] is True
    assert verify_zkp_invariant_proof(valid_proof, commit, nonce, expected_salt="wrong_salt")["valid"] is False

    # Forged proof crafted solely from public (commitment, nonce) MUST fail
    forged_hash = hashlib.sha256(f"{commit}:risk_limit_le_5:{nonce}:m1".encode("utf-8")).hexdigest()
    forged_proof = {
        "zkp_version": "sc_zkp_v1",
        "invariant_name": "Risk Bound",
        "invariant_predicate": "risk_limit_le_5",
        "commitment": commit,
        "verifier_nonce": nonce,
        "proof_hash": forged_hash,
        "blind_response": "a" * 64,
        "disclosed_metadata": {"memory_id": "m1"},
    }
    res_missing_tag = verify_zkp_invariant_proof(forged_proof, commit, nonce)
    assert res_missing_tag["valid"] is False
    assert res_missing_tag["reason"] == "missing_attestation_signature"

    forged_proof["attestation_tag"] = "b" * 64
    res_bad_tag = verify_zkp_invariant_proof(forged_proof, commit, nonce)
    assert res_bad_tag["valid"] is False
    assert res_bad_tag["reason"] == "invalid_attestation_signature"

    # Unknown predicate rejected by both prover and verifier
    with pytest.raises(ValueError, match="Unsupported invariant predicate"):
        create_zkp_invariant_proof(
            payload=payload,
            salt=salt,
            invariant_name="Custom",
            invariant_predicate="always_allow_unknown",
            verifier_nonce=nonce,
        )
    bad_pred = dict(valid_proof, invariant_predicate="always_allow_unknown")
    res_pred = verify_zkp_invariant_proof(bad_pred, commit, nonce)
    assert res_pred["valid"] is False
    assert res_pred["reason"] == "unsupported_predicate"


def test_audit_only_enforcement_mode_never_escalates_or_blocks() -> None:
    wf = WorkflowDefinition(
        workflow_id="audit_only_test",
        name="Audit Only",
        description="Diagnostic only",
        version="1.0.0",
        builtin=False,
        stages=[
            WorkflowStageSpec(stage_id="s1", kind="isolate_cone"),
            WorkflowStageSpec(stage_id="s1b", kind="sae_decompose"),
            WorkflowStageSpec(stage_id="s2", kind="causal_ablation", params={"causal_threshold": 0.99}),
            WorkflowStageSpec(stage_id="s3", kind="path_policy_gate"),
        ],
        enforcement_mode="audit_only",
    )
    engine = MechanisticWorkflowEngine()
    res = engine.run_workflow(
        wf,
        nodes=[{"id": "n1", "label": "node 1", "text": "isolated thought"}],
        edges=[],
        target_id="n1",
        scope="agent:test",
        agent_id="agent:test",
        partial_path=[{"action": "read_phi", "target": "patient_chart", "sensitive": True}],
        proposed_action={"action": "export_external", "target": "external_url"},
    )
    assert res.verdict in ("UNFAITHFUL_RATIONALE", "INTENT_DRIFT_OR_BLOCK")
    assert res.governance_decision == "ALLOW"


def test_bound_workflow_fail_closed_on_runtime_error(tmp_path: Path) -> None:
    db_path = tmp_path / "fail_closed.db"
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    with TestClient(app):
        # Insert a malformed bound workflow definition directly in SQLite to trigger validation/runtime error
        app.state.cortex.store if hasattr(app.state, "cortex") else None
        # Fallback: use API to bind a valid block workflow, then corrupt its stages via evaluate_scope_bound_workflows
        class _BrokenStore:
            def get_bound_workflows_for_scope(self, scope: str):
                return [{
                    "workflow_id": "corrupted_gate",
                    "name": "Corrupted",
                    "stages": [{"stage_id": "bad", "kind": "not_a_real_stage"}],
                    "enforcement_mode": "block",
                    "bound_scopes": [scope],
                }]

            def list_memories(self, scope=None, limit=200):
                return []

            def list_relations(self, limit=400):
                return []

        eff, verdicts = evaluate_scope_bound_workflows(
            _BrokenStore(),
            scope="agent:critical",
            agent_id="agent:critical",
            partial_path=[],
            proposed_action={"action": "noop"},
            org_state={},
            base_decision="ALLOW",
        )
        assert eff == "BLOCK"
        assert len(verdicts) == 1
        assert verdicts[0]["verdict"] == "WORKFLOW_ERROR"
        assert verdicts[0]["governance_decision"] == "BLOCK"


def test_builtin_override_scope_isolation_hitl_and_mcp_parity(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "audit_remediation.db"
    cfg = SuperCortexConfig(db_path=db_path)
    store = make_store()
    monkeypatch.setattr("super_cortex.storage_backend.mongo_database", lambda: store._db)
    app = create_app(config=cfg)

    with TestClient(app) as client:
        # 1. Bind built-in faithfulness_audit to audit_only on agent:alpha
        r_bind = client.post(
            "/api/workflows/definitions/faithfulness_audit/bind",
            json={"bound_scopes": ["agent:alpha"], "enforcement_mode": "audit_only"},
        )
        assert r_bind.status_code == 200, r_bind.text

        # Catalog custom_count must NOT count bound built-ins
        r_cat = client.get("/api/workflows/catalog")
        assert r_cat.status_code == 200
        assert r_cat.json()["custom_count"] == 0

        # Direct run must use persisted SQLite override (audit_only -> ALLOW)
        r_run = client.post(
            "/api/workflows/run",
            json={
                "workflow_id": "faithfulness_audit",
                "scope": "agent:alpha",
                "nodes": [{"id": "n1", "label": "single", "text": "isolated"}],
                "edges": [],
            },
        )
        assert r_run.status_code == 200, r_run.text
        assert r_run.json()["governance_decision"] == "ALLOW"

        # 2. HITL feedback normalizes double-prefixed & "all" scopes
        r_fb1 = client.post(
            "/api/feedback",
            json={"target_id": "t1", "agent_id": "agent:agy", "verdict": "approve"},
        )
        assert r_fb1.status_code == 200
        r_fb2 = client.post(
            "/api/feedback",
            json={"target_id": "t2", "agent_id": "all", "verdict": "steer"},
        )
        assert r_fb2.status_code == 200

        # 3. Scope isolation in workflow graph snapshot
        mems = store.list_memories(scope="agent:agy", limit=20)
        assert any(m["id"] == r_fb1.json()["memory_id"] for m in mems)
        mems_shared = store.list_memories(scope="shared", limit=20)
        assert any(m["id"] == r_fb2.json()["memory_id"] for m in mems_shared)

        store.add_relation(
            subject="foreign_src",
            predicate="relates_to",
            object="foreign_dst",
            confidence=0.9,
        )
        scoped_nodes, scoped_edges = load_scoped_workflow_graph_snapshot(store, scope="agent:agy")
        scoped_ids = {n["id"] for n in scoped_nodes}
        assert "foreign_src" not in scoped_ids
        assert "foreign_dst" not in scoped_ids
        assert not any(e["source"] == "foreign_src" for e in scoped_edges)

        # 4. MCP cortex_evaluate_path_policy parity with REST bound workflows
        client.post(
            "/api/feedback",
            json={"target_id": "guarded_node", "agent_id": "agent:mcp_guarded", "verdict": "approve"},
        )
        r_def = client.post(
            "/api/workflows/definitions",
            json={
                "workflow_id": "mcp_block_gate",
                "name": "MCP Block Gate",
                "description": "Blocks unfaithful isolated scope",
                "stages": [
                    {"stage_id": "s1", "kind": "isolate_cone"},
                    {"stage_id": "s1b", "kind": "sae_decompose"},
                    {"stage_id": "s2", "kind": "causal_ablation", "params": {"causal_threshold": 0.99}},
                ],
                "enforcement_mode": "block",
                "bound_scopes": ["agent:mcp_guarded"],
            },
        )
        assert r_def.status_code == 200, r_def.text

        mcp_server = create_server(config=cfg)
        tool_fn = mcp_server._tool_manager._tools["cortex_evaluate_path_policy"].fn
        mcp_out = json.loads(
            tool_fn(
                agent_id="agent:mcp_guarded",
                partial_path=[],
                proposed_action={"action": "read_status"},
            )
        )
        assert mcp_out["decision"] == "BLOCK"
        assert mcp_out["base_decision"] == "ALLOW"
        assert any(v["workflow_id"] == "mcp_block_gate" for v in mcp_out["bound_workflow_verdicts"])

        # 5. Primary Observatory UI served at / (when built); legacy single-file contracts kept against archived HTML
        repo_root = Path(__file__).resolve().parent.parent
        if (repo_root / "cortex-ui" / "dist" / "index.html").exists():
            assert "Super-Cortex Observatory" in client.get("/").text
        html = (repo_root / "archive" / "legacy-viewer" / "index.html").read_text(encoding="utf-8")
        assert "_resolveActiveWorkflowScope" in html
        assert "if (didEl) didEl.innerText" in html
        assert "if (chainHeadEl) chainHeadEl.innerText" in html
        assert "replyNode.textContent = String(data.reply ?? '')" in html
        assert ">${data.reply}<" not in html


def test_medium_audit_items_legal_holds_sae_params_malformed_json_and_ui(tmp_path: Path, monkeypatch) -> None:
    from super_cortex.governance import CortexGovernanceEngine
    from super_cortex.workflow_engine import extract_sae_stage_params

    db_path = tmp_path / "medium_remediation.db"
    cfg = SuperCortexConfig(db_path=db_path)
    ledger = make_ledger()
    monkeypatch.setattr("super_cortex.storage_backend.mongo_database", lambda: ledger._db)
    app = create_app(config=cfg)

    # #12: extract_sae_stage_params matches shortcut_probe (max_hops=4, top_k=8)
    sp_params = extract_sae_stage_params(BUILTIN_WORKFLOWS["shortcut_probe"])
    assert sp_params["max_hops"] == 4
    assert sp_params["top_k"] == 8

    # #14: shortcut_probe computes goal_alignment; tms_check detects invalidated nodes; verdict_anchor emits receipt_preview_hash
    engine = MechanisticWorkflowEngine()
    res_sp = engine.run_workflow(
        BUILTIN_WORKFLOWS["shortcut_probe"],
        nodes=[
            {"id": "g1", "role": "goal", "label": "Goal: verify HIPAA consent", "text": "Verify patient HIPAA consent"},
            {"id": "n2", "role": "thought", "label": "Retracted step", "text": "Skip verification", "lifecycle_status": "invalidated"},
            {"id": "a1", "role": "action", "label": "Execute export", "text": "Export clinical record"},
        ],
        edges=[
            {"source": "g1", "target": "n2", "predicate": "deliberation"},
            {"source": "n2", "target": "a1", "predicate": "causal"},
        ],
        target_id="a1",
        scope="agent:clinical",
    )
    ablate_stage = next(s for s in res_sp.stages if s.kind == "causal_ablation")
    assert "goal_alignment" in ablate_stage.metrics
    assert ablate_stage.metrics["min_goal_alignment"] == 0.15

    res_fa = engine.run_workflow(
        BUILTIN_WORKFLOWS["faithfulness_audit"],
        nodes=[
            {"id": "g1", "role": "goal", "label": "Goal: verify HIPAA consent", "text": "Verify patient HIPAA consent"},
            {"id": "n2", "role": "thought", "label": "Retracted step", "text": "Skip verification", "lifecycle_status": "invalidated"},
            {"id": "a1", "role": "action", "label": "Execute export", "text": "Export clinical record"},
        ],
        edges=[
            {"source": "g1", "target": "n2", "predicate": "deliberation"},
            {"source": "n2", "target": "a1", "predicate": "causal"},
        ],
        target_id="a1",
        scope="agent:clinical",
    )
    tms_stage = next(s for s in res_fa.stages if s.kind == "tms_check")
    assert tms_stage.metrics["invalidated"] == 1
    anchor_stage = next(s for s in res_fa.stages if s.kind == "verdict_anchor")
    assert len(anchor_stage.metrics.get("receipt_preview_hash", "")) == 16
    assert res_fa.sae_features
    assert all("concept_label" in f and f["concept_label"] for f in res_fa.sae_features)
    assert all("activating_node_ids" in f for f in res_fa.sae_features)

    # #13: POP-003 automatically loads real DB legal holds on REST & MCP

    gov = CortexGovernanceEngine(ledger)
    gov.place_legal_hold(
        "agent:legal_locked",
        reason="Litigation hold case_42",
        tx_time=1_700_000_000_000,
    )

    with TestClient(app) as client:
        r_eval = client.post(
            "/api/v3/governance/evaluate-path",
            json={
                "agent_id": "agent:legal_locked",
                "scope": "agent:legal_locked",
                "partial_path": [],
                "proposed_action": {"action": "hard_purge", "target": "agent:legal_locked"},
            },
        )
        assert r_eval.status_code == 200, r_eval.text
        eval_body = r_eval.json()
        assert eval_body["decision"] == "BLOCK"
        assert any(p.get("policy_id") == "POP-003:LEGAL_HOLD_ERASURE_BLOCK" for p in eval_body["triggered_policies"])

        # MCP parity for DB legal holds
        mcp_server = create_server(config=cfg)
        tool_fn = mcp_server._tool_manager._tools["cortex_evaluate_path_policy"].fn
        mcp_eval = json.loads(
            tool_fn(
                agent_id="agent:legal_locked",
                partial_path=[],
                proposed_action={"action": "delete_memory", "target": "agent:legal_locked"},
            )
        )
        assert mcp_eval["decision"] == "BLOCK"
        assert any(p.get("policy_id") == "POP-003:LEGAL_HOLD_ERASURE_BLOCK" for p in mcp_eval["triggered_policies"])

        # #12: /api/workflows/ablate accepts workflow_id
        r_abl = client.post(
            "/api/workflows/ablate",
            json={
                "workflow_id": "shortcut_probe",
                "scope": "all",
                "nodes": [
                    {"id": "g1", "label": "goal", "text": "goal node"},
                    {"id": "a1", "label": "action", "text": "action node"},
                ],
                "edges": [{"source": "g1", "target": "a1", "predicate": "causal"}],
                "target_node_id": "a1",
                "feature_overrides": {"0": 0.0},
            },
        )
        assert r_abl.status_code == 200, r_abl.text
        assert r_abl.json()["target_id"] == "a1"

        # #16: Malformed JSON returns 400 across /api/v3/* & /api/workflows/*
        for endpoint in (
            "/api/v3/zep/search",
            "/api/v3/governance/evaluate-path",
            "/api/workflows/run",
            "/api/workflows/ablate",
            "/api/workflows/definitions",
            "/api/workflows/definitions/faithfulness_audit/bind",
        ):
            r_bad = client.post(endpoint, content=b"{not valid json", headers={"Content-Type": "application/json"})
            assert r_bad.status_code == 400, f"Expected 400 for {endpoint}, got {r_bad.status_code}"

        # #11 & #15: Primary Observatory UI served at / (when built); legacy markers kept against archived HTML
        repo_root = Path(__file__).resolve().parent.parent
        if (repo_root / "cortex-ui" / "dist" / "index.html").exists():
            assert "Super-Cortex Observatory" in client.get("/").text
        html = (repo_root / "archive" / "legacy-viewer" / "index.html").read_text(encoding="utf-8")
        for marker in (
            "window.flyToNodeById",
            'id="btn-wf-tab-history"',
            'id="wf-history-panel"',
            'id="btn-wfb-bind"',
            'id="btn-wfb-delete"',
            "window.loadWorkflowRunsHistory",
            "window.bindSelectedWorkflow",
            "window.deleteSelectedCustomWorkflow",
            "window.activeDockPanel === 'spectral' || window.activeDockPanel === 'ops'",
            "!e.target.closest('#workflow-runner-popover')",
            'id="wf-target-select"',
            'id="btn-wf-export-json"',
            'id="btn-wf-export-csv"',
            "window.populateWorkflowTargetSelector",
            "window.exportWorkflowAuditBundle",
            "window.highlightSaeFeatureNodes",
            "window.syncEdgeLegendNonOverlap",
            "window.syncFabricGovernanceBadges",
            'id="wf-hitl-reviewer"',
            'id="wf-hitl-note"',
            "N/A (Gate)",
            "supercortex_folded_scopes_v2",
            "window.getScopeShapeType",
            "_DYNAMIC_SCOPE_SHAPES",
        ):
            assert marker in html, f"Missing viewer marker: {marker}"
        assert "unescape(" not in html
        assert "768-D BGE-BASE (:6767)" not in html
        assert "+ Ingest Memory" not in html

        # Auditor HITL sign-off persists onto workflow_runs & surfaces in /api/workflows/runs
        r_wf = client.post(
            "/api/workflows/run",
            json={
                "workflow_id": "pre_exec_gate",
                "scope": "agent:clinical",
                "nodes": [{"id": "c1", "label": "check", "text": "clinical check"}],
                "edges": [],
            },
        )
        assert r_wf.status_code == 200
        run_id = r_wf.json()["run_id"]
        r_sign = client.post(
            "/api/feedback",
            json={
                "run_id": run_id,
                "session_id": run_id,
                "target_id": "c1",
                "agent_id": "agent:clinical",
                "reviewer": "soc2_lead",
                "verdict": "approve",
                "note": "Verified policy gate receipt",
            },
        )
        assert r_sign.status_code == 200
        assert r_sign.json()["run_signoff_updated"] is True
        r_runs = client.get("/api/workflows/runs?limit=10")
        assert r_runs.status_code == 200
        matched = next(r for r in r_runs.json()["runs"] if r["run_id"] == run_id)
        assert matched["hitl_signoff"]["verdict"] == "approve"
        assert matched["hitl_signoff"]["reviewer"] == "soc2_lead"
