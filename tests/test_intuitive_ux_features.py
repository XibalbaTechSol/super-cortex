"""Tests for the 6 intuitive clinical/domain UX features and HITL feedback API."""
from __future__ import annotations

from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig


def test_intuitive_ux_viewer_contracts_and_hitl_feedback_api(tmp_path: Path) -> None:
    db_path = tmp_path / "intuitive_ux.db"
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    with TestClient(app) as client:
        repo_root = Path(__file__).resolve().parent.parent
        if (repo_root / "cortex-ui" / "dist" / "index.html").exists():
            r_html = client.get("/")
            assert r_html.status_code == 200
            assert "Super-Cortex Observatory" in r_html.text
        html = (repo_root / "archive" / "legacy-viewer" / "index.html").read_text(encoding="utf-8")

        # All 6 intuitive UX DOM & controller primitives present
        markers = [
            'id="ux-mode-switch"',
            'id="btn-ux-plain"',
            'id="btn-ux-tech"',
            'id="btn-header-domain-picker"',
            'id="domain-lens-modal"',
            'id="ashud-diagnostic-pills"',
            'id="decision-story-drawer"',
            'id="decision-story-body"',
            "window.setUxComplexityMode",
            "window.selectDomainPreset",
            "window.openDomainLensModal",
            "window.openDecisionStory",
            "window.closeDecisionStory",
            "window.spotlightGoalChain",
            "window.clearGoalSpotlight",
            "window.runDiagnosticQuestion",
            "window.submitHitlFeedback",
            'id="onboarding-tour-overlay"',
            'id="onboarding-spotlight-ring"',
            'id="onboarding-tooltip-card"',
            'id="btn-onboarding-ff"',
            'id="btn-header-tour-help"',
            "window.startOnboardingTour",
            "window.toggleOnboardingFastForward",
            "window.onboardingNext",
            "window.finishOnboardingTour",
            'id="btn-bottom-canvas-studio"',
            'id="canvas-studio-popover"',
            "window.toggleCanvasStudioPopover",
            "window.applyCanvasQuickTheme",
            "window.updateCanvasStudioSetting",
            "window.resetCanvasStudio",
            'id="cad-triad-hud"',
            'id="cad-triad-canvas"',
            'id="cad-view-orientation-bar"',
            'data-ctheme="solidworks"',
            'data-ctheme="sw_dark"',
            "window.setCadCameraView",
            "window.renderCadTriad",
            'id="canvas-studio-grid-section"',
            'id="cs-grid-stems-toggle"',
            'id="btn-cs-snap-3d"',
            'id="btn-cs-snap-xz"',
            "window.rebuildCartesianGrid",
            "window.refreshGridDropLines",
            "window.snapAllNodesToGrid",
            "window.snapNodesToGroundPlane",
            'id="btn-bottom-workflows"',
            'id="workflow-runner-popover"',
            'id="wf-sae-feature-strip"',
            "window.toggleWorkflowRunnerPopover",
            "window.runMechanisticWorkflow",
            "window.ablateNodeFeature",
            "window.applyWorkflowCircuitOverlay",
            "window.renderCounterfactualGhost",
            'id="wf-builder-panel"',
            'id="btn-wf-tab-builder"',
            'id="btn-wfb-save"',
            "window.switchWorkflowPopoverTab",
            "window.addBuilderStage",
            "window.saveCustomWorkflow",
            'id="btn-bottom-edge-legend"',
            'id="edge-style-legend-popover"',
            'id="edge-legend-rows"',
            "window.EDGE_TYPE_STYLES",
            "window.classifyEdgeType",
            "window.toggleEdgeStyleLegend",
            "window.toggleEdgeTypeVisibility",
            "window.setAllEdgeTypesVisible",
            "window.renderEdgeStyleLegend",
            "window.applyTypedEdgeTheme",
        ]
        for m in markers:
            assert m in html, f"Missing intuitive UX marker: {m}"

        # Feature 5: HITL Feedback API records verified approve / reject / steer events
        for verdict in ("approve", "reject", "steer"):
            r_fb = client.post(
                "/api/feedback",
                json={
                    "target_id": f"node_{verdict}_001",
                    "session_id": "sess_clinical_01",
                    "agent_id": "shield_guard",
                    "verdict": verdict,
                    "note": f"Clinician verified {verdict}",
                },
            )
            assert r_fb.status_code == 200, r_fb.text
            body = r_fb.json()
            assert body["status"] == "recorded"
            assert body["verdict"] == verdict
            assert body["memory_id"]
            assert body["event_hash"]
