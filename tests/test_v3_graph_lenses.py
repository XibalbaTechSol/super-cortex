"""Tests for switchable 5-paper analytical graph lenses and offline Material Symbols icon font."""
from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.zep_memory import ZepTemporalMemory


def test_all_five_graph_lenses_and_offline_icon_font(tmp_path: Path) -> None:
    db_path = tmp_path / "lenses.db"
    zep = ZepTemporalMemory(db_path, embedding_dim=32, sae_latent_dim=128, sae_top_k=6)
    zep.ingest_episode(
        "agent:agy",
        episode_id="ep1",
        session_id="sess1",
        content="AGY operates on super-cortex and integrity-core using pytest.",
        valid_time=100,
        tx_time=100,
        triples=[
            {"subject": "agent:agy", "predicate": "operates_on_repo", "object": "repo:super-cortex"},
            {"subject": "agent:agy", "predicate": "operates_on_repo", "object": "repo:integrity-core"},
            {"subject": "agent:agy", "predicate": "invokes_tool", "object": "tool:pytest"},
        ],
    )
    zep.ingest_episode(
        "agent:agy",
        episode_id="ep2",
        session_id="sess1",
        content="AGY runs spectral reasoning on super-cortex.",
        valid_time=200,
        tx_time=200,
        triples=[
            {"subject": "repo:super-cortex", "predicate": "uses_engine", "object": "engine:spectral_gsp"},
        ],
    )

    app = create_app(config=SuperCortexConfig(db_path=db_path))
    with TestClient(app) as client:
        for lens in ("zep_sop", "spectral_gsp", "sae_mechanistic", "path_governance", "action_manifold", "union"):
            r = client.get(f"/api/v3/graph/lens?lens={lens}&namespace=agent:agy")
            assert r.status_code == 200, f"lens {lens} failed: {r.text}"
            body = r.json()
            assert body["lens"] == lens
            assert body["node_count"] >= 1
            assert len(body["available_lenses"]) == 6

        # Vendored Material Symbols woff2 served locally with HTTP 200 (fixes icon text rendering offline!)
        r_font = client.get("/vendor/material-symbols-outlined.woff2")
        assert r_font.status_code == 200
        assert len(r_font.content) > 10_000
