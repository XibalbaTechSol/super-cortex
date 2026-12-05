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

    with TestClient(app) as client:
        # Insert a malformed bound workflow definition directly in SQLite to trigger validation/runtime error
        store = app.state.cortex.store if hasattr(app.state, "cortex") else None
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


def test_builtin_override_scope_isolation_hitl_and_mcp_parity(tmp_path: Path) -> None:
    db_path = tmp_path / "audit_remediation.db"
    cfg = SuperCortexConfig(db_path=db_path)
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
        from super_cortex.store import ProvenanceStore

        store = ProvenanceStore(db_path)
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

        # 5. Viewer security & null-guard contracts
        html = client.get("/").text
        assert "_resolveActiveWorkflowScope" in html
        assert "if (didEl) didEl.innerText" in html
        assert "if (chainHeadEl) chainHeadEl.innerText" in html
        assert "replyNode.textContent = String(data.reply ?? '')" in html
        assert ">${data.reply}<" not in html
