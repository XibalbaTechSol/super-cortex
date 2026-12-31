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

        # Primary Observatory UI served at / with bundled local JS asset (> 10 KB, zero CDN)
        import re

        repo_root = Path(__file__).resolve().parent.parent
        if (repo_root / "cortex-ui" / "dist" / "index.html").exists():
            root_res = client.get("/")
            assert root_res.status_code == 200
            assert "Super-Cortex Observatory" in root_res.text
            m_js = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', root_res.text)
            assert m_js, "Expected bundled /assets/*.js script in index.html"
            r_js = client.get(m_js.group(1))
            assert r_js.status_code == 200
            assert len(r_js.content) > 10_000
        else:
            assert "Super-Cortex Observatory" in (repo_root / "cortex-ui" / "index.html").read_text(encoding="utf-8")
        # Archived legacy offline font asset preserved intact
        legacy_font = (
            repo_root
            / "archive"
            / "legacy-viewer"
            / "vendor"
            / "material-symbols-outlined.woff2"
        )
        assert legacy_font.exists() and legacy_font.stat().st_size > 10_000
