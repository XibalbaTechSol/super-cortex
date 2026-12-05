"""Tests for the v3 Bitemporal Cognitive Oscilloscope Timeline and Panel Visibility Settings."""
from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.timeline_oscilloscope import build_timeline_oscilloscope
from super_cortex.zep_memory import ZepTemporalMemory


def test_bitemporal_oscilloscope_tracks_and_loop_arcs(tmp_path: Path) -> None:
    db = tmp_path / "osc.db"
    ns = "agent:agy"
    zep = ZepTemporalMemory(db, embedding_dim=32, sae_latent_dim=128, sae_top_k=6)

    # Seed chronological episodes with a repeated tool action (forms a Hodge loop arc)
    zep.ingest_episode(
        ns,
        episode_id="ep1",
        session_id="s1",
        content="Edit api.py and run pytest",
        valid_time=1_700_000_001_000,
        tx_time=1_700_000_001_000,
        triples=[
            {"subject": "agent:agy", "predicate": "invokes_tool", "object": "tool:edit_file"},
            {"subject": "agent:agy", "predicate": "invokes_tool", "object": "tool:run_command"},
        ],
    )
    zep.ingest_episode(
        ns,
        episode_id="ep2",
        session_id="s1",
        content="Retry edit_file after test failure",
        valid_time=1_700_000_005_000,
        tx_time=1_700_000_005_000,
        triples=[
            {"subject": "agent:agy", "predicate": "invokes_tool", "object": "tool:edit_file"},
            {"subject": "agent:agy", "predicate": "touches_file", "object": "file:api.py"},
        ],
    )

    osc = build_timeline_oscilloscope(db, namespace=ns, limit=50)
    assert osc["event_count"] >= 4
    assert len(osc["tracks"]["action_events"]) == osc["event_count"]
    assert len(osc["tracks"]["cbf_series"]) == osc["event_count"]
    assert len(osc["tracks"]["sae_spikes"]) == osc["event_count"]
    assert len(osc["tracks"]["merkle_pins"]) >= 1
    assert osc["bitemporal_bounds"]["valid_max"] >= osc["bitemporal_bounds"]["valid_min"]
    assert osc["bitemporal_bounds"]["tx_max"] >= osc["bitemporal_bounds"]["tx_min"]

    # Verify REST API endpoint + bitemporal slice filtering
    app = create_app(SuperCortexConfig(db_path=db, supermemory_url="http://127.0.0.1:19999"))
    with TestClient(app) as client:
        r_full = client.get(f"/api/v3/timeline/oscilloscope?namespace={ns}&limit=50")
        assert r_full.status_code == 200
        d_full = r_full.json()
        assert d_full["event_count"] >= 4

        # Slice at ep1 time (should exclude ep2 facts)
        r_early = client.get(
            f"/api/v3/timeline/oscilloscope?namespace={ns}&valid_time=1700000002000&tx_time=1700000002000"
        )
        assert r_early.status_code == 200
        assert r_early.json()["event_count"] < d_full["event_count"]


def test_panel_visibility_settings_and_oscilloscope_ui_hooks() -> None:
    viewer_html = (Path(__file__).resolve().parent.parent / "viewer" / "index.html").read_text(encoding="utf-8")

    # All 8 hideable panel toggles present in Settings modal
    expected_panels = [
        "app-top-header",
        "left-navbar",
        "graph-right-rail",
        "graph-unified-right-dock",
        "graph-intent-action-filter-bar",
        "graph-bottom-quickbar",
        "graph-radar-minimap",
        "graph-causal-flow-hud",
    ]
    for pid in expected_panels:
        assert f'data-panel-id="{pid}"' in viewer_html, f"Missing panel toggle for {pid}"

    assert "window.applyZenPanelPreset" in viewer_html
    assert "window.showAllPanels" in viewer_html
    assert 'id="zen-restore-panels-btn"' in viewer_html
    assert "super_cortex_hidden_panels_v1" in viewer_html

    # Bitemporal Cognitive Oscilloscope UI hooks present
    assert 'id="timeline-v3-oscilloscope"' in viewer_html
    assert 'id="osc-bitemp-pad"' in viewer_html
    assert 'id="oscilloscope-svg"' in viewer_html
    assert "window.loadBitemporalOscilloscope" in viewer_html
