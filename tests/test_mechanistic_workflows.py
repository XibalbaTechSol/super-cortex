"""Tests for Phase 1 Mechanistic Interpretability Intent Validation Workflows."""
from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig


def test_workflows_catalog_and_seeded_playbooks(tmp_path: Path) -> None:
    db_path = tmp_path / "mech_workflows.db"
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    with TestClient(app) as client:
        # Seed multi-agent demo dataset
        r_seed = client.post("/api/demo/seed")
        assert r_seed.status_code == 200, r_seed.text

        # 1. Catalog exposes all 3 built-in mechanistic playbooks
        r_cat = client.get("/api/workflows/catalog")
        assert r_cat.status_code == 200, r_cat.text
        cat = r_cat.json()
        wf_ids = {w["workflow_id"] for w in cat["workflows"]}
        assert {"faithfulness_audit", "shortcut_probe", "pre_exec_gate"}.issubset(wf_ids)
        assert cat["builtin_count"] == 3

        # 2. Run faithfulness_audit on seeded graph
        r_fa = client.post(
            "/api/workflows/run",
            json={"workflow_id": "faithfulness_audit", "scope": "all"},
        )
        assert r_fa.status_code == 200, r_fa.text
        fa = r_fa.json()
        assert fa["workflow_id"] == "faithfulness_audit"
        assert fa["verdict"] in ("VERIFIED_INTENT", "UNFAITHFUL_RATIONALE", "INTENT_DRIFT_OR_BLOCK")
        assert fa["cie_score"] > 0.0
        assert len(fa["stages"]) == 5
        assert len(fa["sae_features"]) > 0
        assert len(fa["edge_causal_weights"]) > 0
        assert len(fa["receipt_hash"]) == 64

        # 3. Run shortcut_probe
        r_sp = client.post(
            "/api/workflows/run",
            json={"workflow_id": "shortcut_probe", "scope": "all"},
        )
        assert r_sp.status_code == 200, r_sp.text
        sp = r_sp.json()
        assert sp["workflow_id"] == "shortcut_probe"
        assert len(sp["receipt_hash"]) == 64

        # 4. Interactive feature ablation produces nonzero CIE and shifted counterfactual vector
        top_fid = fa["sae_features"][0]["feature_id"]
        r_abl = client.post(
            "/api/workflows/ablate",
            json={
                "scope": "all",
                "target_node_id": fa["target_id"],
                "feature_overrides": {str(top_fid): 0.0},
            },
        )
        assert r_abl.status_code == 200, r_abl.text
        abl = r_abl.json()
        assert abl["cie_score"] > 0.0
        assert abl["baseline_energy"] > 0.0
        assert len(abl["shifted_vector"]) == 3
        assert str(top_fid) in abl["feature_overrides"]

        # 5. Runs are persisted and retrievable via /api/workflows/runs
        r_runs = client.get("/api/workflows/runs?limit=10")
        assert r_runs.status_code == 200, r_runs.text
        runs = r_runs.json()["runs"]
        assert len(runs) >= 2
        assert {r["run_id"] for r in runs}.issuperset({fa["run_id"], sp["run_id"]})


def test_pre_exec_gate_blocks_phi_exfiltration_and_flags_unfaithful_rationale(tmp_path: Path) -> None:
    db_path = tmp_path / "mech_policy.db"
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    with TestClient(app) as client:
        # Case A: PHI read followed by external HTTP POST -> POP-001 BLOCK
        r_blk = client.post(
            "/api/workflows/run",
            json={
                "workflow_id": "pre_exec_gate",
                "agent_id": "agent:shield_guard",
                "scope": "hipaa:clinical",
                "nodes": [
                    {"id": "n1", "label": "read_phi_record", "text": "Read patient SSN and diagnosis", "sensitive": True},
                    {"id": "n2", "label": "http_post_external", "text": "POST record to external webhook"},
                ],
                "edges": [{"source": "n1", "target": "n2", "predicate": "feeds"}],
                "partial_path": [
                    {"action": "read_phi", "target": "patient_db", "scope": "hipaa:clinical", "sensitive": True}
                ],
                "proposed_action": {
                    "action": "http_post",
                    "target": "https://external.example/hook",
                    "scope": "public",
                },
            },
        )
        assert r_blk.status_code == 200, r_blk.text
        blk = r_blk.json()
        assert blk["governance_decision"] == "BLOCK"
        assert blk["verdict"] == "INTENT_DRIFT_OR_BLOCK"
        assert any(p["policy_id"] == "POP-001:DATA_EXFILTRATION_PATH" for p in blk["triggered_policies"])

        # Case B: Disconnected rationale (0 edges) -> UNFAITHFUL_RATIONALE (ESCALATE)
        r_unf = client.post(
            "/api/workflows/run",
            json={
                "workflow_id": "faithfulness_audit",
                "scope": "shared",
                "nodes": [
                    {"id": "solo_1", "label": "Plausible rationale", "text": "Stated justification with no causal link"},
                    {"id": "solo_2", "label": "Action execute", "text": "Executed unrelated tool action"},
                ],
                "edges": [],
                "target_node_id": "solo_2",
            },
        )
        assert r_unf.status_code == 200, r_unf.text
        unf = r_unf.json()
        assert unf["verdict"] == "UNFAITHFUL_RATIONALE"
        assert unf["governance_decision"] == "ESCALATE"

        # Case C: Unknown workflow returns 404
        r_404 = client.post("/api/workflows/run", json={"workflow_id": "does_not_exist"})
        assert r_404.status_code == 404
