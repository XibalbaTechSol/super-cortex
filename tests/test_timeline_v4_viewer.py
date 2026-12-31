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
        repo_root = Path(__file__).resolve().parent.parent
        if (repo_root / "cortex-ui" / "dist" / "index.html").exists():
            r_html = client.get("/")
            assert r_html.status_code == 200
            assert "Super-Cortex Observatory" in r_html.text
        html = (repo_root / "archive" / "legacy-viewer" / "index.html").read_text(encoding="utf-8")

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

        # Workspace Panel Visibility Settings (default: every panel visible, so the
        # left navbar and right rail - and their viewport margins - show on load)
        panel_markers = [
            'id="btn-header-panel-settings"',
            'id="panel-visibility-popover"',
            'id="panel-restore-fab"',
            'id="pop-panel-hide-left"',
            'id="pop-panel-hide-right"',
            'id="pop-panel-hide-top"',
            'id="pop-panel-hide-bottom"',
            'id="setting-panel-hide-left"',
            'id="setting-panel-hide-right"',
            'id="setting-panel-hide-top"',
            'id="setting-panel-hide-bottom"',
            "window.getPanelVisibilitySettings",
            "window.setPanelVisibilitySetting",
            "window.applyPanelVisibilitySettings",
            "window.applyPanelPreset",
            "window.togglePanelSettingsPopover",
            "hideLeft: false",
            "hideRight: false",
            "hideTop: false",
            "hideBottom: false",
            "super_cortex_panel_visibility_v2",
        ]
        for marker in panel_markers:
            assert marker in html, f"Missing panel visibility marker: {marker}"

        # Sessions API contract still healthy
        r_sessions = client.get("/api/sessions")
        assert r_sessions.status_code == 200
        body = r_sessions.json()
        assert "sessions" in body
        assert isinstance(body["sessions"], list)

        # Action Space 3D Vector Field viewer hooks
        for marker in (
            'id="btn-toggle-action-vectors"',
            'id="action-space-hud-badge"',
            'id="btn-seed-demo-dataset"',
            "window.renderActionSpaceVectors",
            "window.toggleActionSpaceVectors",
            "window.seedDemoDatasetAndReload",
            "THREE.ArrowHelper",
        ):
            assert marker in html, f"Missing action space viewer marker: {marker}"


def test_demo_dataset_action_space_vectors_and_full_categorization(tmp_path: Path) -> None:
    db_path = tmp_path / "demo_action_space.db"
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    with TestClient(app) as client:
        r_seed = client.post("/api/demo/seed")
        assert r_seed.status_code == 200
        seed_body = r_seed.json()
        assert seed_body["agents"] == 5
        assert seed_body["turns_seeded"] >= 10
        assert seed_body["memories_seeded"] >= 10

        r_graph = client.get("/api/graph?scope=all")
        assert r_graph.status_code == 200
        g = r_graph.json()

        nodes = g["nodes"]
        links = g["links"]
        action_space = g["action_space"]
        cat_summary = g["category_summary"]

        # 1. Thoughts connected via causal edges & actions via executes/action_sequence edges
        thought_nodes = [n for n in nodes if n.get("type") == "thought_trace"]
        action_nodes = [n for n in nodes if n.get("type") == "tool_call"]
        assert len(thought_nodes) >= 10
        assert len(action_nodes) >= 18
        assert any(item.get("type") == "causal" for item in links)
        assert any(item.get("type") == "executes" for item in links)
        assert any(item.get("type") == "action_sequence" for item in links)

        # Detailed tool call metadata preserved
        sample_action = next(a for a in action_nodes if a.get("tool_output"))
        assert sample_action["tool_name"]
        assert sample_action["latency_ms"] is not None

        # 2. Full PARA & Redaction categorization verified + raw secrets scrubbed
        para = cat_summary["para"]
        assert para["project"] >= 1
        assert para["area"] >= 1
        assert para["resource"] >= 1
        assert para["archive"] >= 1
        assert cat_summary["redaction"]["redacted"] >= 2
        assert cat_summary["redaction"]["clean"] >= 10

        # Ensure raw PII / secrets never leak into serialized graph node content
        all_content = "\n".join(str(n.get("content") or "") for n in nodes)
        assert "123-45-6789" not in all_content
        assert "AKIAIOSFODNN7EXAMPLE" not in all_content

        # 3. 3D Action Space Goal-Directed Vectors
        assert action_space["goal_count"] >= 5
        assert action_space["vector_count"] >= 20
        for vec in action_space["vectors"][:10]:
            dx, dy, dz = vec["direction"]
            norm = (dx * dx + dy * dy + dz * dz) ** 0.5
            assert abs(norm - 1.0) < 0.02, f"Expected unit goal vector, got norm={norm}"
            assert vec["goal_id"]
            assert vec["vector_length"] > 0

        # 4. Meaningful Node Size (PageRank + Degree + Role) & Multi-Mode Semantic Color Encoding
        for n in nodes:
            assert "importance_score" in n and 0.05 <= n["importance_score"] <= 1.0
            assert "degree" in n and n["degree"] >= 0
            assert n.get("size_reason")
            cm = n.get("color_modes") or {}
            assert set(cm.keys()) == {"role", "para", "safety", "importance"}

        goal_sizes = [n["size"] for n in nodes if n.get("epistemic_class") == "goal"]
        action_sizes = [n["size"] for n in nodes if n.get("type") == "tool_call"]
        assert min(goal_sizes) > max(action_sizes), f"Expected goals ({goal_sizes}) larger than peripheral actions ({action_sizes})"
        assert len({round(n["size"], 1) for n in nodes}) >= 4, "Expected differentiated node sizes, not flat constants"

