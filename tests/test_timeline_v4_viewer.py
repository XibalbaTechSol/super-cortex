"""Tests for the reimagined Timeline v4 (Temporal Command Deck) viewer experience."""
from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig


def test_timeline_v4_viewer_contract_and_sessions_api(tmp_path: Path) -> None:
    db_path = tmp_path / "timeline_v4.db"
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    with TestClient(app) as client:
        r_html = client.get("/")
        assert r_html.status_code == 200
        html = r_html.text

        # Core v4 Temporal Command Deck structural elements
        required_ids = [
            'id="view-timeline"',
            'id="timeline-mode-switch"',
            'id="btn-tl-group-agent"',
            'id="timeline-range-presets"',
            'id="timeline-minimap-container"',
            'id="timeline-minimap-brush"',
            'id="timeline-minimap-playhead"',
            'id="timeline-layer-toggles"',
            'id="timeline-agent-chips"',
            'id="cortex-timeline-grid"',
            'id="cortex-tl-playhead"',
            'id="cortex-tl-cursor-pill"',
            'id="cortex-tl-brush-pill"',
            'id="timeline-chronicle-view"',
            'id="timeline-chronicle-list"',
            'id="timeline-hover-hud"',
            'id="timeline-inspector-drawer"',
            'id="timeline-inspector-body"',
            'id="btn-tl-inspector-toggle"',
            'id="btn-timeline-expand-all"',
        ]
        for marker in required_ids:
            assert marker in html, f"Missing timeline v4 element: {marker}"

        # Interactive JS APIs exposed on window
        required_fns = [
            "window.setTimelineViewMode",
            "window.toggleTimelineGroupByAgent",
            "window.setTimelineRangePreset",
            "window.toggleTimelineLayer",
            "window.toggleTimelineAgentChip",
            "window.toggleTimelineLaneExpand",
            "window.toggleExpandAllTimelineLanes",
            "window.toggleTimelineInspector",
            "window.stepTimelineEvent",
            "window.tlInspectorAction",
            "window.loadCortexTimelineData",
            "window.resetTimelineZoom",
            "window.filterTimelineLanes",
        ]
        for fn in required_fns:
            assert fn in html, f"Missing timeline v4 controller function: {fn}"

        # Regression guard: SVG causal splines must use numeric viewBox coords, never %
        assert "M ${x}% ${y}" not in html
        assert "viewBox', '0 0 1000 52'" in html

        # Sessions API contract still healthy
        r_sessions = client.get("/api/sessions")
        assert r_sessions.status_code == 200
        body = r_sessions.json()
        assert "sessions" in body
        assert isinstance(body["sessions"], list)
