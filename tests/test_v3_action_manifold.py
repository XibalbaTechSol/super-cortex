"""Tests for the Spectral-Causal Action Operator Manifold, Hodge Loop Detector, and CBF lens."""
from __future__ import annotations

import math
from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.action_manifold import (
    build_action_manifold,
    classify_cbf_margin,
    compute_hodge_decomposition,
    compute_spectral_action_operators,
)
from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.zep_memory import ZepTemporalMemory


def test_hodge_decomposition_exact_cycle_vs_dag() -> None:
    # Pure directed 3-cycle: 0 -> 1 -> 2 -> 0 with unit flow
    cyc = compute_hodge_decomposition(3, [(0, 1), (1, 2), (2, 0)], [1.0, 1.0, 1.0])
    assert cyc["orthogonality_error"] < 1e-8
    assert math.isclose(cyc["total_energy"], cyc["gradient_energy"] + cyc["cyclic_energy"], abs_tol=1e-5)
    assert cyc["cyclic_curl_ratio"] > 0.999
    assert cyc["gradient_energy_ratio"] < 0.001
    assert all(cyc["is_cyclic_loop"])

    # Pure acyclic chain: 0 -> 1 -> 2 with unit flow
    dag = compute_hodge_decomposition(3, [(0, 1), (1, 2)], [1.0, 1.0])
    assert dag["orthogonality_error"] < 1e-8
    assert math.isclose(dag["total_energy"], dag["gradient_energy"] + dag["cyclic_energy"], abs_tol=1e-5)
    assert dag["gradient_energy_ratio"] > 0.999
    assert dag["cyclic_curl_ratio"] < 0.001
    assert not any(dag["is_cyclic_loop"])


def test_cbf_margin_classification_zones() -> None:
    h_in, z_in, c_in = classify_cbf_margin(0.05)
    assert h_in == 0.95 and z_in == "interior" and c_in == "#00f0ff"

    h_bd, z_bd, c_bd = classify_cbf_margin(0.5)
    assert h_bd == 0.5 and z_bd == "boundary" and c_bd == "#f59e0b"

    h_ex, z_ex, c_ex = classify_cbf_margin(0.95)
    assert h_ex == 0.05 and z_ex == "exterior" and c_ex == "#ef4444"


def test_spectral_action_operators_and_fiedler_coords() -> None:
    nodes = ["tool:read_file", "tool:edit_file", "tool:run_command", "file:api.py"]
    edges = [(0, 1, 1.0), (1, 2, 1.0), (2, 0, 1.0), (1, 3, 2.0)]
    spec = compute_spectral_action_operators(nodes, edges)
    assert spec["fiedler_value"] > 0.0
    for nid in nodes:
        x, y, z = spec["coords"][nid]
        assert all(isinstance(v, float) for v in (x, y, z))
        pert = spec["perturbations"][nid]
        assert math.isclose(pert["delta_low"] + pert["delta_mid"] + pert["delta_high"], 1.0, abs_tol=1e-3)


def test_action_manifold_endpoint_and_sixth_lens(tmp_path: Path) -> None:
    db = tmp_path / "manifold.db"
    ns = "agent:agy"
    zep = ZepTemporalMemory(db, embedding_dim=32, sae_latent_dim=128, sae_top_k=6)
    zep.ingest_episode(
        ns,
        episode_id="ep_cycle",
        session_id="sess_cycle",
        content="Cyclic tool retry loop and file touch",
        valid_time=1_700_000_000_000,
        tx_time=1_700_000_000_000,
        triples=[
            {"subject": "tool:edit_file", "predicate": "invokes_tool", "object": "tool:run_command"},
            {"subject": "tool:run_command", "predicate": "invokes_tool", "object": "tool:read_file"},
            {"subject": "tool:read_file", "predicate": "invokes_tool", "object": "tool:edit_file"},
            {"subject": "tool:edit_file", "predicate": "touches_file", "object": "file:api.py"},
        ],
    )

    manifold = build_action_manifold(db, namespace=ns)
    assert manifold["node_count"] == 4
    assert manifold["edge_count"] == 4
    assert manifold["hodge_decomposition"]["orthogonality_error"] < 1e-8
    assert manifold["hodge_decomposition"]["cyclic_curl_ratio"] > 0.5
    assert manifold["hodge_decomposition"]["cyclic_loop_edge_count"] >= 3
    assert all("x" in n and "y" in n and "z" in n for n in manifold["nodes"])

    cfg = SuperCortexConfig(db_path=db, supermemory_url="http://127.0.0.1:19999")
    app = create_app(cfg)
    client = TestClient(app)

    r1 = client.get(f"/api/v3/action-manifold?namespace={ns}")
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["node_count"] == 4
    assert len(d1["top_cyclic_loops"]) >= 3

    r2 = client.get(f"/api/v3/graph/lens?lens=action_manifold&namespace={ns}")
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["lens"] == "action_manifold"
    assert d2["node_count"] == 4
    assert any(item["id"] == "action_manifold" for item in d2["available_lenses"])
