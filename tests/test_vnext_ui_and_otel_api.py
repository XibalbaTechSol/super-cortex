"""Tests for Super-Cortex Observatory UI (/ + /next), Standard OAuth parity, CORS, and OTEL multi-service APIs."""

from __future__ import annotations

import re
from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.managed import ManagedConfig


def _make_local_app(tmp_path: Path, **env_overrides):
    cfg = SuperCortexConfig(
        db_path=tmp_path / "vnext_test.db",
        supermemory_url="http://127.0.0.1:19999",
    )
    m_cfg = ManagedConfig(
        home=tmp_path / "managed",
        public_url=env_overrides.get("public_url", "http://127.0.0.1:10000"),
        require_auth=env_overrides.get("require_auth", False),
    )
    return create_app(config=cfg, managed_config=m_cfg)


def test_primary_ui_at_root_next_alias_and_zero_cdn(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    dist_dir = repo_root / "cortex-ui" / "dist"
    src_html_path = repo_root / "cortex-ui" / "index.html"
    assert (repo_root / "archive" / "legacy-viewer" / "index.html").exists()

    if (dist_dir / "index.html").exists():
        html = (dist_dir / "index.html").read_text(encoding="utf-8")
        assert '"/assets/' in html or "'/assets/" in html, "vite base must be '/' for root & static site parity"
        app = _make_local_app(tmp_path)
    else:
        # Python-only CI runner: verify source HTML has zero CDNs and mount a synthetic dist
        html = src_html_path.read_text(encoding="utf-8")
        syn_dist = tmp_path / "ui-dist"
        (syn_dist / "assets").mkdir(parents=True, exist_ok=True)
        (syn_dist / "assets" / "app.js").write_text("console.log('ok');\n", encoding="utf-8")
        (syn_dist / "index.html").write_text(
            '<!doctype html><html><head><title>Super-Cortex Observatory</title>'
            '<script type="module" src="/assets/app.js"></script></head>'
            '<body><div id="root"></div></body></html>',
            encoding="utf-8",
        )
        cfg = SuperCortexConfig(
            db_path=tmp_path / "vnext_test.db",
            supermemory_url="http://127.0.0.1:19999",
        )
        m_cfg = ManagedConfig(
            home=tmp_path / "managed",
            public_url="http://127.0.0.1:10000",
            require_auth=False,
        )
        app = create_app(config=cfg, managed_config=m_cfg, next_ui_dist=syn_dist)

    ext_scripts = re.findall(r'<script\b[^>]*\bsrc=["\']https?://[^"\']+["\']', html, flags=re.IGNORECASE)
    ext_links = re.findall(r'<link\b[^>]*\bhref=["\']https?://[^"\']+["\']', html, flags=re.IGNORECASE)
    assert ext_scripts == [], f"External script CDNs forbidden: {ext_scripts}"
    assert ext_links == [], f"External link CDNs forbidden: {ext_links}"

    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "Super-Cortex Observatory" in root.text

        auth_page = client.get("/auth")
        assert auth_page.status_code == 200
        assert "Super-Cortex Observatory" in auth_page.text

        nxt = client.get("/next")
        assert nxt.status_code == 200
        assert "Super-Cortex Observatory" in nxt.text

        nxt_sub = client.get("/next/timeline")
        assert nxt_sub.status_code == 200
        assert "Super-Cortex Observatory" in nxt_sub.text

        missing_api = client.get("/api/does-not-exist-xyz")
        assert missing_api.status_code == 404


def test_standard_oauth_providers_callback_and_cors(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SUPER_CORTEX_OAUTH_REDIRECT_ORIGINS", "https://super-cortex-ui.onrender.com,https://cortex-managed-pilot.onrender.com")
    app = _make_local_app(tmp_path)
    with TestClient(app) as client:
        provs_res = client.get("/api/managed/oauth/providers")
        assert provs_res.status_code == 200
        pbody = provs_res.json()
        assert "google" in pbody and "github" in pbody and "auth0" in pbody
        ids = {p["id"]: p for p in pbody["providers"]}
        assert ids["google"]["authorize_url"] == "/api/managed/oauth/google/authorize"
        assert ids["github"]["authorize_url"] == "/api/managed/oauth/github/authorize"

        me_res = client.get("/api/managed/me")
        assert me_res.status_code == 200
        assert "require_auth" in me_res.json()

        # Browser callback error redirects to /auth?auth0_error=1
        cb_redirect = client.get("/api/managed/oauth/auth0/callback?error=access_denied", follow_redirects=False)
        assert cb_redirect.status_code == 302
        assert "auth0_error=1" in cb_redirect.headers.get("location", "")

        # ?json=1 keeps returning JSON 400
        cb_json = client.get("/api/managed/oauth/auth0/callback?error=access_denied&json=1")
        assert cb_json.status_code == 400
        assert "error" in cb_json.json()

        # Credentialed CORS for Render static site origin
        preflight = client.options(
            "/api/managed/me",
            headers={
                "Origin": "https://super-cortex-ui.onrender.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight.headers.get("access-control-allow-origin") == "https://super-cortex-ui.onrender.com"
        assert preflight.headers.get("access-control-allow-credentials") == "true"


def test_otel_ingest_and_read_apis(tmp_path: Path) -> None:
    app = _make_local_app(tmp_path)
    with TestClient(app) as client:
        trace_id = "0123456789abcdef0123456789abcdef"
        root_span = "1111111111111111"
        llm_span = "2222222222222222"
        mem_span = "3333333333333333"
        payload = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {"key": "service.name", "value": {"stringValue": "test-agent"}},
                            {"key": "cortex.scope", "value": {"stringValue": "shared"}},
                        ]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": trace_id,
                                    "spanId": root_span,
                                    "name": "invoke_agent: demo",
                                    "startTimeUnixNano": "1735123200000000000",
                                    "endTimeUnixNano": "1735123201000000000",
                                    "status": {"code": 1, "message": "OK"},
                                    "attributes": [
                                        {"key": "gen_ai.operation.name", "value": {"stringValue": "invoke_agent"}},
                                    ],
                                },
                                {
                                    "traceId": trace_id,
                                    "spanId": llm_span,
                                    "parentSpanId": root_span,
                                    "name": "chat: claude-sonnet",
                                    "startTimeUnixNano": "1735123200100000000",
                                    "endTimeUnixNano": "1735123200500000000",
                                    "status": {"code": 1, "message": "OK"},
                                    "attributes": [
                                        {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                                        {"key": "gen_ai.request.model", "value": {"stringValue": "claude-sonnet"}},
                                        {"key": "gen_ai.usage.input_tokens", "value": {"intValue": 120}},
                                        {"key": "gen_ai.usage.output_tokens", "value": {"intValue": 45}},
                                    ],
                                },
                                {
                                    "traceId": trace_id,
                                    "spanId": mem_span,
                                    "parentSpanId": root_span,
                                    "name": "memory.retrieve",
                                    "startTimeUnixNano": "1735123200550000000",
                                    "endTimeUnixNano": "1735123200700000000",
                                    "status": {"code": 1, "message": "OK"},
                                    "attributes": [
                                        {"key": "cortex.step_kind", "value": {"stringValue": "memory"}},
                                    ],
                                },
                            ]
                        }
                    ],
                }
            ]
        }
        ing = client.post("/v1/traces", json=payload)
        assert ing.status_code == 200
        assert ing.json()["ingested_spans"] == 3

        traces_resp = client.get("/api/otel/traces")
        assert traces_resp.status_code == 200
        tr_body = traces_resp.json()
        assert tr_body["ontology_version"] == "0.7.0"
        assert tr_body["summary"]["total_traces"] >= 1
        assert isinstance(tr_body.get("services"), list)
        assert any(s["service_name"] == "test-agent" for s in tr_body["services"])
        found = next(t for t in tr_body["traces"] if t["trace_id"] == trace_id)
        assert found["span_count"] == 3
        assert found["tokens_in"] == 120
        assert found["tokens_out"] == 45
        assert found["step_kinds"].get("llm") == 1
        assert found["step_kinds"].get("memory") == 1

        # Filter by service alias
        svc_resp = client.get("/api/otel/traces?service=test-agent")
        assert svc_resp.status_code == 200
        assert any(t["trace_id"] == trace_id for t in svc_resp.json()["traces"])

        detail = client.get(f"/api/otel/traces/{trace_id}")
        assert detail.status_code == 200
        d_body = detail.json()
        assert d_body["span_count"] == 3
        assert all(s["telemetry_class"] == "xb:OtelSpan" for s in d_body["spans"])
        assert all(s["untrusted_telemetry"] is True for s in d_body["spans"])


def test_v4_graph_thoughts_para_sop_timeline_and_ontology(tmp_path: Path) -> None:
    app = _make_local_app(tmp_path)
    with TestClient(app) as client:
        # Store a memory + a thought
        mem_res = client.post(
            "/api/remember",
            json={
                "text": "Super-Cortex validates agent memories using SHACL ontology shapes.",
                "epistemic_class": "rule",
                "scope": "shared",
                "metadata": {"title": "SHACL Validation Rule", "memory_type": "procedural", "visibility": "tenant"},
            },
        )
        assert mem_res.status_code == 200

        th_res = client.post(
            "/api/thoughts",
            json={
                "thought_text": "Checking whether xb:Thought remains isolated from facts.",
                "prompt_context": "Verify v0.7 reasoning projection",
                "agent_id": "tester",
                "scope": "agent:tester",
            },
        )
        assert th_res.status_code == 200

        # v4 3D Graph
        g_resp = client.get("/api/v4/graph?include_thoughts=true&include_telemetry=true")
        assert g_resp.status_code == 200
        g_body = g_resp.json()
        assert g_body["ontology_summary"]["version"] == "0.7.0"
        assert g_body["ontology_summary"]["thought_count"] >= 1
        assert "para_counts" in g_body["ontology_summary"]

        mem_nodes = [n for n in g_body["nodes"] if n["node_kind"] == "memory"]
        assert len(mem_nodes) >= 1
        m0 = mem_nodes[0]
        for key in ("memory_type", "epistemic_class", "lifecycle_status", "visibility", "bitemporal", "posConstellation", "posStrata", "posBitemporal", "pos2D", "para_category", "triples", "properties"):
            assert key in m0, f"missing v0.7/graph key: {key}"
        assert isinstance(g_body.get("clusters"), list) and len(g_body["clusters"]) >= 1

        # Persistent global Cortex settings
        save_st = client.post("/api/settings", json={"default_namespace": "observatory", "auto_extract_sop": True})
        assert save_st.status_code == 200
        get_st = client.get("/api/settings")
        assert get_st.status_code == 200
        assert get_st.json()["default_namespace"] == "observatory"

        thought_nodes = [n for n in g_body["nodes"] if n["node_kind"] == "thought"]
        assert len(thought_nodes) >= 1
        assert thought_nodes[0]["ontology_class"] == "xb:Thought"
        assert thought_nodes[0]["memory_type"] == "thought"
        assert thought_nodes[0]["is_telemetry"] is False

        # Timeline feed
        tl_resp = client.get("/api/timeline/feed")
        assert tl_resp.status_code == 200
        tl_body = tl_resp.json()
        assert len(tl_body["density_buckets"]) == 32
        assert len(tl_body["thoughts"]) >= 1
        assert len(tl_body["memories"]) >= 1
