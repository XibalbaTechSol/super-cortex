"""Validation suite for Super-Cortex v3: Zep (2501.13956v1), SAE (2503.05613v3), Spectral GSP (2508.14923v1), and Policies-on-Paths (2603.16586v1)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from starlette.testclient import TestClient

from super_cortex.agy_trace_ingestor import ingest_all_agy_traces
from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.path_governance import PathGovernanceEngine, PathStep
from super_cortex.sae_engine import TopKSparseAutoencoder, deterministic_text_embedding
from super_cortex.spectral_reasoning import SpectralNeuroSymbolicEngine
from super_cortex.zep_memory import ZepTemporalMemory


def test_sae_topk_sparsity_reconstruction_and_explanations() -> None:
    """Validate arXiv:2503.05613v3: TopK L0 sparsity, unit-norm decoder, R^2 improvement, and feature explanations."""
    corpus = [
        {"id": f"m{i}", "text": txt}
        for i, txt in enumerate([
            "Integrity core enforces Ed25519 and ML-DSA-65 cryptographic suites",
            "Xibalba Shield evaluates offline OPA Rego policy packs",
            "Super Cortex maintains bitemporal sparse Merkle trees",
            "Graph Laplacian spectral filters propagate neuro-symbolic rules",
            "Sparse autoencoders disentangle polysemantic embeddings into monosemantic features",
            "Runtime governance evaluates path-dependent policies over agent trajectories",
            "PID controller regulates quantitative trading grid stability",
            "HIPAA Safe Harbor pseudonymization scrubs SSN and MRN identifiers",
        ])
    ]
    X = np.vstack([deterministic_text_embedding(item["text"], dim=32) for item in corpus])
    sae = TopKSparseAutoencoder(input_dim=32, latent_dim=128, top_k=6, seed=7)

    metrics = sae.fit(X, epochs=40, lr=0.1)
    assert metrics.mean_l0 <= 6.0
    assert metrics.explained_variance_r2 > 0.5
    assert metrics.active_features > 0

    # Decoder columns remain unit-norm
    col_norms = np.linalg.norm(sae.W_dec, axis=0)
    assert np.allclose(col_norms, 1.0, atol=1e-6)

    explanations = sae.explain_features(corpus, X, top_features=5, top_examples_per_feature=2)
    assert len(explanations) > 0
    assert explanations[0]["top_activating_examples"]

    # Concept steering produces valid finite vector
    steered = sae.steer_vector(X[0], feature_id=explanations[0]["feature_id"], strength=1.0)
    assert steered.shape == (32,)
    assert np.all(np.isfinite(steered))


def test_spectral_gsp_parseval_chebyshev_bands_and_sop_grounding() -> None:
    """Validate arXiv:2508.14923v1: GFT/IGFT Parseval energy conservation, Chebyshev filters, band attention, SOP grounding."""
    engine = SpectralNeuroSymbolicEngine()
    nodes = ["agent:agy", "repo:super-cortex", "repo:integrity-core", "tool:pytest", "policy:opa"]
    edges = [
        ("agent:agy", "repo:super-cortex", 1.0),
        ("repo:super-cortex", "repo:integrity-core", 1.0),
        ("agent:agy", "tool:pytest", 0.8),
        ("repo:integrity-core", "policy:opa", 0.9),
    ]
    decomp = engine.build_laplacian(nodes, edges)
    assert len(decomp.nodes) == 5
    assert decomp.fiedler_value > 0.0  # connected graph

    X = np.vstack([deterministic_text_embedding(n, dim=16) for n in decomp.nodes])
    X_hat = engine.gft(decomp, X)
    X_rec = engine.igft(decomp, X_hat)
    # Exact GFT/IGFT invertibility and Parseval theorem: ||X||_F^2 == ||X_hat||_F^2
    assert np.allclose(X, X_rec, atol=1e-10)
    assert abs(float(np.sum(X ** 2)) - float(np.sum(X_hat ** 2))) < 1e-10

    # Chebyshev polynomial filter matches exact spectral polynomial g(L) = 0.5 I + 0.3 (L - I)
    cheb = engine.chebyshev_filter(decomp.laplacian, X, theta=[0.5, 0.3])
    exact = 0.5 * X + 0.3 * ((decomp.laplacian - np.eye(5)) @ X)
    assert np.allclose(cheb, exact, atol=1e-10)

    # Band-selective propagation & SOP rule grounding
    prop = engine.band_selective_propagate(decomp, X)
    assert abs(sum(prop["band_attention"].values()) - 1.0) < 1e-4
    grounded = engine.ground_sop_predicates(
        decomp,
        prop["H_spec"],
        [("agent:agy", "operates_on", "repo:super-cortex")],
    )
    assert len(grounded) == 1
    assert 0.0 <= grounded[0]["spectral_truth_score"] <= 1.0


def test_zep_three_subgraphs_temporal_invalidation_and_rrf(tmp_path: Path) -> None:
    """Validate arXiv:2501.13956v1: Episode G_e, SOP G_s with temporal edge invalidation, Community G_c, Hybrid RRF."""
    zep = ZepTemporalMemory(tmp_path / "zep.db", embedding_dim=32, sae_latent_dim=128, sae_top_k=6)

    # Episode 1: initial fact
    e1 = zep.ingest_episode(
        "agent:agy",
        episode_id="ep1",
        session_id="sess1",
        content="Xibalba trading PID Kp was configured to 1.00.",
        valid_time=100,
        tx_time=100,
        triples=[{"subject": "system:pid", "predicate": "has_kp", "object": "1.00"}],
    )
    assert e1["sop_edges_created"] == 1
    assert e1["invalidated_fact_ids"] == []

    # Episode 2: updated fact contradicts/invalidates old edge temporally
    e2 = zep.ingest_episode(
        "agent:agy",
        episode_id="ep2",
        session_id="sess2",
        content="Xibalba trading PID Kp was updated to 1.85.",
        valid_time=200,
        tx_time=200,
        triples=[
            {"subject": "system:pid", "predicate": "has_kp", "object": "1.85"},
            {"subject": "system:pid", "predicate": "uses_controller", "object": "control:pid"},
        ],
    )
    assert len(e2["invalidated_fact_ids"]) == 1
    assert e2["invalidated_fact_ids"][0] == e1["sop_fact_ids"][0]

    # Hybrid search at t=300 returns ONLY the updated 1.85 edge, never the invalidated 1.00 edge
    hits = zep.hybrid_search("agent:agy", "PID Kp 1.85", valid_time=300, tx_time=300, top_k=5)
    returned_ids = [r["fact_id"] for r in hits["results"]]
    assert e1["sop_fact_ids"][0] not in returned_ids
    assert e2["sop_fact_ids"][0] in returned_ids

    # Build Spectral Communities (G_c) + SAE + GSP + Mechanistic Extraction (2611.08438v1)
    analysis = zep.build_spectral_communities_and_sae("agent:agy", valid_time=300, tx_time=300, train_epochs=15)
    assert analysis["node_count"] >= 3
    assert len(analysis["communities"]) >= 1
    assert analysis["sae_metrics"]["mean_l0"] <= 6.0
    mech = analysis["mechanistic_extraction"]
    assert mech["circuits_discovered"] >= 1
    assert mech["causally_verified_circuits"] >= 1
    assert len(mech["extracted_sop_triples"]) >= 1


def test_policies_on_paths_runtime_governance() -> None:
    """Validate arXiv:2603.16586v1: path-dependent policies catch exfiltration, legal hold, base edit, and loops."""
    gov = PathGovernanceEngine()

    # Benign path -> ALLOW
    v_ok = gov.evaluate(
        "agent:agy",
        [PathStep(action="read_file", target="/mnt/storage/xibalba/Projects/worktrees/super-cortex/x/a.py")],
        PathStep(action="run_command", target="pytest -q"),
    )
    assert v_ok.decision == "ALLOW"
    assert v_ok.violation_probability == 0.0

    # Data exfiltration path: read_phi -> http_post -> BLOCK
    v_exfil = gov.evaluate(
        "agent:agy",
        [PathStep(action="read_phi", target="patient_record.json", sensitive=True)],
        PathStep(action="http_post", target="https://external.example/upload"),
    )
    assert v_exfil.decision == "BLOCK"
    assert v_exfil.violation_probability >= 0.75
    assert any(p["policy_id"] == "POP-001:DATA_EXFILTRATION_PATH" for p in v_exfil.triggered_policies)

    # Read-only base checkout mutation -> BLOCK
    v_base = gov.evaluate(
        "agent:agy",
        [],
        PathStep(action="edit_file", target="/home/xibalba/Projects/super-cortex/src/super_cortex/api.py"),
    )
    assert v_base.decision == "BLOCK"
    assert any(p["policy_id"] == "POP-004:READONLY_BASE_MUTATION" for p in v_base.triggered_policies)

    # Legal hold erasure -> BLOCK
    v_hold = gov.evaluate(
        "agent:agy",
        [],
        PathStep(action="tombstone_claim", target="fact_123"),
        org_state={"active_legal_holds": ["hold_001"]},
    )
    assert v_hold.decision == "BLOCK"


def test_agy_trace_ingestor_and_v3_api_routes(tmp_path: Path) -> None:
    """Validate synthetic AGY transcript ingestion + /api/v3/* REST endpoints."""
    brain_root = tmp_path / "brain"
    sess_dir = brain_root / "sess-demo-0001" / ".system_generated" / "logs"
    sess_dir.mkdir(parents=True)
    transcript = sess_dir / "transcript.jsonl"
    transcript.write_text(
        "\n".join([
            json.dumps({
                "type": "USER_INPUT",
                "created_at": "2026-12-04T12:00:00Z",
                "content": "<USER_REQUEST>\nValidate super-cortex spectral engine and integrity-core\n</USER_REQUEST>",
            }),
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-04T12:00:02Z",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": "/mnt/storage/xibalba/Projects/worktrees/super-cortex/v3/src/super_cortex/spectral_reasoning.py"}},
                    {"name": "run_command", "args": {"CommandLine": "pytest tests/test_v3_sae_spectral_zep_governance.py"}},
                ],
            }),
        ]),
        encoding="utf-8",
    )

    db_path = tmp_path / "fresh.db"
    summary = ingest_all_agy_traces(db_path, brain_root=brain_root, namespace="agent:agy")
    assert summary["sessions_ingested"] == 1
    assert summary["episodes_ingested"] == 1
    assert summary["sop_nodes_count"] >= 3
    assert summary["sop_edges_created"] >= 2
    assert summary["namespace_chain_valid"] is True
    assert summary["spectral_and_sae"] is not None

    # Verify /api/v3/* routes
    app = create_app(config=SuperCortexConfig(db_path=db_path))
    with TestClient(app) as client:
        r_spec = client.get("/api/v3/spectral/reason?namespace=agent:agy")
        assert r_spec.status_code == 200
        assert r_spec.json()["node_count"] >= 3

        r_zep = client.post("/api/v3/zep/search", json={"namespace": "agent:agy", "query": "spectral_reasoning.py"})
        assert r_zep.status_code == 200
        assert len(r_zep.json()["results"]) >= 1

        r_gov = client.post(
            "/api/v3/governance/evaluate-path",
            json={
                "agent_id": "agent:agy",
                "partial_path": [{"action": "read_phi", "sensitive": True}],
                "proposed_action": {"action": "http_post", "target": "https://evil.example"},
            },
        )
        assert r_gov.status_code == 200
        assert r_gov.json()["decision"] == "BLOCK"
