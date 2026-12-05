"""Tests for Phase 3 Custom Visual Workflow DAG Builder & Live Scope Policy Binding."""
from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig


def test_custom_workflow_dag_crud_persistence_and_live_scope_binding(tmp_path: Path) -> None:
    db_path = tmp_path / "custom_wf.db"

    # App session 1: create, validate, bind, and trigger on evaluate-path
    app1 = create_app(config=SuperCortexConfig(db_path=db_path))
    with TestClient(app1) as client:
        r_seed = client.post("/api/demo/seed")
        assert r_seed.status_code == 200

        # Reject duplicate/cyclic stage IDs
        r_dup = client.post(
            "/api/workflows/definitions",
            json={
                "workflow_id": "bad_cycle",
                "name": "Bad Cycle",
                "stages": [
                    {"stage_id": "s1", "kind": "isolate_cone"},
                    {"stage_id": "s1", "kind": "sae_decompose"},
                ],
            },
        )
        assert r_dup.status_code == 400

        # Protect built-ins from overwrite or delete
        r_ov = client.post(
            "/api/workflows/definitions",
            json={
                "workflow_id": "faithfulness_audit",
                "name": "Overwrite Attempt",
                "stages": [{"stage_id": "s1", "kind": "isolate_cone"}],
            },
        )
        assert r_ov.status_code == 400
        r_del_bi = client.delete("/api/workflows/definitions/faithfulness_audit")
        assert r_del_bi.status_code == 400

        # Create valid custom 4-stage workflow bound to agent:shield_guard
        r_save = client.post(
            "/api/workflows/definitions",
            json={
                "workflow_id": "shield_intent_guard",
                "name": "Shield Intent Guard",
                "description": "Custom 4-stage mechanistic audit for shield_guard",
                "stages": [
                    {"stage_id": "c1", "kind": "isolate_cone", "params": {"max_hops": 3}},
                    {"stage_id": "c2", "kind": "sae_decompose", "params": {"latent_dim": 128, "top_k": 6}},
                    {"stage_id": "c3", "kind": "causal_ablation", "params": {"causal_threshold": 0.05}},
                    {"stage_id": "c4", "kind": "verdict_anchor", "params": {}},
                ],
                "bound_scopes": ["agent:shield_guard"],
                "enforcement_mode": "escalate",
            },
        )
        assert r_save.status_code == 200, r_save.text
        assert r_save.json()["status"] == "saved"

        # Execute custom workflow directly
        r_run = client.post(
            "/api/workflows/run",
            json={"workflow_id": "shield_intent_guard", "scope": "all"},
        )
        assert r_run.status_code == 200, r_run.text
        assert r_run.json()["workflow_id"] == "shield_intent_guard"
        assert len(r_run.json()["stages"]) == 4

        # Live scope binding triggers automatically during /api/v3/governance/evaluate-path
        r_eval = client.post(
            "/api/v3/governance/evaluate-path",
            json={
                "agent_id": "agent:shield_guard",
                "scope": "agent:shield_guard",
                "partial_path": [{"action": "observe", "target": "notes", "scope": "agent:shield_guard"}],
                "proposed_action": {"action": "summarize", "target": "report", "scope": "agent:shield_guard"},
            },
        )
        assert r_eval.status_code == 200, r_eval.text
        ev = r_eval.json()
        assert len(ev["bound_workflow_verdicts"]) == 1
        assert ev["bound_workflow_verdicts"][0]["workflow_id"] == "shield_intent_guard"
        assert len(ev["bound_workflow_verdicts"][0]["receipt_hash"]) == 64

    # App session 2: verify SQLite persistence across restart + bind update + delete
    app2 = create_app(config=SuperCortexConfig(db_path=db_path))
    with TestClient(app2) as client2:
        r_cat = client2.get("/api/workflows/catalog")
        assert r_cat.status_code == 200
        ids = {w["workflow_id"] for w in r_cat.json()["workflows"]}
        assert "shield_intent_guard" in ids

        r_bind = client2.post(
            "/api/workflows/definitions/shield_intent_guard/bind",
            json={"bound_scopes": ["agent:*"], "enforcement_mode": "block"},
        )
        assert r_bind.status_code == 200
        assert r_bind.json()["workflow"]["enforcement_mode"] == "block"

        r_del = client2.delete("/api/workflows/definitions/shield_intent_guard")
        assert r_del.status_code == 200
        assert r_del.json()["status"] == "deleted"
