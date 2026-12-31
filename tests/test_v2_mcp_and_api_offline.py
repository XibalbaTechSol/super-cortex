"""Phase 5 tests: v2 MCP tools, REST/WebSocket delta streaming, HTTP 423 legal hold, and Zero-CDN viewer audit."""
from __future__ import annotations

import json
import re
from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.server import create_server


def test_v2_mcp_tools_registered_and_end_to_end(tmp_path: Path) -> None:
    cfg = SuperCortexConfig(db_path=tmp_path / "mcp_v2.db")
    server = create_server(cfg)

    tool_map = server._tool_manager._tools  # type: ignore[attr-defined]
    expected_tools = {
        "cortex_stage_thought",
        "cortex_query_truth",
        "cortex_promote_claim",
        "cortex_tombstone_claim",
        "cortex_verify_step",
        "cortex_manage_legal_hold",
    }
    assert expected_tools.issubset(set(tool_map.keys()))

    # 1. Stage thought with PII -> scrubbed before persistence
    staged = json.loads(
        tool_map["cortex_stage_thought"].fn(
            namespace="shared",
            trajectory_id="traj_mcp_1",
            thought_text="Patient MRN: AB123456 requires PID Kp=1.85 validation.",
            valid_time=100,
            tx_time=100,
        )
    )
    assert staged["status"] == "ACTIVE"
    assert staged["redaction_count"] >= 1
    fact_id = staged["fact_id"]

    # 2. Query truth
    queried = json.loads(
        tool_map["cortex_query_truth"].fn(
            namespace="shared",
            valid_time=150,
            tx_time=150,
            query_text="PID validation",
            heuristic="MRA",
            top_k=5,
        )
    )
    assert len(queried["results"]) == 1
    assert queried["results"][0]["fact_id"] == fact_id
    assert "AB123456" not in queried["results"][0]["claim_json"]

    # 3. Promote STAGING -> EPISODIC
    promoted = json.loads(
        tool_map["cortex_promote_claim"].fn(
            namespace="shared",
            fact_id=fact_id,
            target_tier="EPISODIC",
            tx_time=160,
        )
    )
    assert promoted["to_tier"] == "EPISODIC"

    # 4. Place legal hold -> tombstone blocked with 423 code
    hold = json.loads(
        tool_map["cortex_manage_legal_hold"].fn(
            action="place",
            namespace="shared",
            reason="Audit preservation",
            tx_time=170,
        )
    )
    blocked = json.loads(
        tool_map["cortex_tombstone_claim"].fn(
            namespace="shared",
            fact_id=fact_id,
            tx_time=180,
            redaction_reason="GDPR Art 17",
        )
    )
    assert blocked["code"] == "LEGAL_HOLD_LOCKED"
    assert blocked["http_status"] == 423

    # 5. Release hold -> tombstone succeeds -> verify_step passes
    tool_map["cortex_manage_legal_hold"].fn(
        action="release",
        namespace="shared",
        hold_id=hold["hold_id"],
        tx_time=185,
    )
    erased = json.loads(
        tool_map["cortex_tombstone_claim"].fn(
            namespace="shared",
            fact_id=fact_id,
            tx_time=190,
            redaction_reason="GDPR Art 17",
        )
    )
    assert erased["status"] == "TOMBSTONED"

    verified = json.loads(
        tool_map["cortex_verify_step"].fn(
            namespace="shared",
            trajectory_id="traj_mcp_1",
            step_index=0,
            event_seq=erased["event_seq"],
        )
    )
    assert verified["verified"] is True


def test_v2_rest_endpoints_http_423_and_websocket_deltas(tmp_path: Path) -> None:
    cfg = SuperCortexConfig(db_path=tmp_path / "api_v2.db")
    app = create_app(config=cfg)

    with TestClient(app) as client:
        # WebSocket connects and immediately receives STRATA_SNAPSHOT
        with client.websocket_connect("/ws/v2/deltas") as ws:
            first_msg = json.loads(ws.receive_text())
            assert first_msg["type"] == "STRATA_SNAPSHOT"

            # Stage thought via REST -> triggers FACT_STAGED + SMT_ROOT_UPDATED over WS
            r_stage = client.post(
                "/api/v2/stage-thought",
                json={
                    "namespace": "shared",
                    "trajectory_id": "traj_ws_1",
                    "thought_text": "Contact alice@clinic.org about policy update",
                    "valid_time": 1000,
                    "tx_time": 1000,
                },
            )
            assert r_stage.status_code == 201
            fact_id = r_stage.json()["fact_id"]

            delta1 = json.loads(ws.receive_text())
            delta2 = json.loads(ws.receive_text())
            assert {delta1["type"], delta2["type"]} == {"FACT_STAGED", "SMT_ROOT_UPDATED"}

        # Query truth
        r_query = client.post(
            "/api/v2/query-truth",
            json={"namespace": "shared", "valid_time": 1100, "tx_time": 1100, "query_text": "policy update"},
        )
        assert r_query.status_code == 200
        assert len(r_query.json()["results"]) == 1

        # Promote
        r_prom = client.post(
            "/api/v2/promote",
            json={"namespace": "shared", "fact_id": fact_id, "target_tier": "EPISODIC", "tx_time": 1200},
        )
        assert r_prom.status_code == 200
        assert r_prom.json()["to_tier"] == "EPISODIC"

        # Place legal hold -> tombstone returns HTTP 423 Locked
        r_hold = client.post(
            "/api/v2/legal-holds",
            json={"action": "place", "namespace": "shared", "reason": "Litigation hold", "tx_time": 1250},
        )
        assert r_hold.status_code == 201
        hold_id = r_hold.json()["hold_id"]

        r_blocked = client.post(
            "/api/v2/tombstone",
            json={"namespace": "shared", "fact_id": fact_id, "tx_time": 1300, "redaction_reason": "erasure"},
        )
        assert r_blocked.status_code == 423

        # Release hold -> tombstone succeeds
        r_rel = client.post(
            "/api/v2/legal-holds",
            json={"action": "release", "hold_id": hold_id, "tx_time": 1350},
        )
        assert r_rel.status_code == 200

        r_tomb = client.post(
            "/api/v2/tombstone",
            json={"namespace": "shared", "fact_id": fact_id, "tx_time": 1400, "redaction_reason": "erasure"},
        )
        assert r_tomb.status_code == 200
        seq = r_tomb.json()["event_seq"]

        # Verify step
        r_ver = client.post(
            "/api/v2/verify-step",
            json={"namespace": "shared", "trajectory_id": "traj_ws_1", "step_index": 0, "event_seq": seq},
        )
        assert r_ver.status_code == 200
        assert r_ver.json()["verified"] is True

        # Strata snapshot
        r_snap = client.get("/api/v2/strata-snapshot?namespace=shared")
        assert r_snap.status_code == 200
        assert r_snap.json()["counts"]["TOMBSTONED"] == 1

        # Archived vendored offline assets preserved intact on disk
        repo_root = Path(__file__).resolve().parent.parent
        vendor_dir = repo_root / "archive" / "legacy-viewer" / "vendor"
        assert (vendor_dir / "three.min.js").is_file()
        assert (vendor_dir / "tailwindcss.min.js").is_file()
        assert (vendor_dir / "offline-fonts.css").is_file()
        if (repo_root / "cortex-ui" / "dist" / "index.html").exists():
            root_html = client.get("/").text
            m_js = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', root_html)
            assert m_js and client.get(m_js.group(1)).status_code == 200


def test_viewer_html_has_zero_external_cdn_tags() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    candidates = [repo_root / "archive" / "legacy-viewer" / "index.html"]
    built_html = repo_root / "cortex-ui" / "dist" / "index.html"
    candidates.append(built_html if built_html.exists() else (repo_root / "cortex-ui" / "index.html"))
    for path in candidates:
        viewer_html = path.read_text(encoding="utf-8")
        external_scripts = re.findall(r'<script\b[^>]*\bsrc=["\']https?://[^"\']+["\']', viewer_html, flags=re.IGNORECASE)
        external_links = re.findall(r'<link\b[^>]*\bhref=["\']https?://[^"\']+["\']', viewer_html, flags=re.IGNORECASE)
        assert external_scripts == [], f"External CDN <script> tags found in {path}: {external_scripts}"
        assert external_links == [], f"External CDN <link> tags found in {path}: {external_links}"
