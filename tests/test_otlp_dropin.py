"""Tests for drop-in OpenTelemetry (OTLP/HTTP) JSON, gzip, Protobuf, GenAI DAG & live policy gating."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.governance import CortexGovernanceEngine
from super_cortex.mongo.store import MongoStore
from support_mongo import _PermissiveContext, compat_db, make_ledger


def _pb_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_bytes(field_num: int, data: bytes) -> bytes:
    return _pb_varint((field_num << 3) | 2) + _pb_varint(len(data)) + data


def _pb_str(field_num: int, text: str) -> bytes:
    return _pb_bytes(field_num, text.encode("utf-8"))


def _pb_kv_str(key: str, val: str) -> bytes:
    any_val = _pb_str(1, val)
    return _pb_str(1, key) + _pb_bytes(2, any_val)


def test_otlp_gzip_genai_dag_edges_and_live_policy_gating(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "otlp_dropin.db"
    ledger = make_ledger()
    monkeypatch.setattr("super_cortex.storage_backend.mongo_database", lambda: ledger._db)
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    # Place a legal hold on agent:otel_locked to verify POP-003 live gating on OTLP tool spans
    gov = CortexGovernanceEngine(ledger)
    gov.place_legal_hold("agent:otel_locked", reason="Litigation hold 99", tx_time=1_700_000_000_000)

    trace_payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "otel-agent"}},
                        {"key": "cortex.scope", "value": {"stringValue": "agent:otel_locked"}},
                    ]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "0123456789abcdef0123456789abcdef",
                                "spanId": "1111111111111111",
                                "name": "invoke_agent.cleanup",
                                "attributes": [
                                    {"key": "gen_ai.operation.name", "value": {"stringValue": "invoke_agent"}},
                                ],
                            },
                            {
                                "traceId": "0123456789abcdef0123456789abcdef",
                                "spanId": "2222222222222222",
                                "parentSpanId": "1111111111111111",
                                "name": "chat.claude",
                                "attributes": [
                                    {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                                    {"key": "gen_ai.request.model", "value": {"stringValue": "claude-3-7-sonnet"}},
                                ],
                            },
                            {
                                "traceId": "0123456789abcdef0123456789abcdef",
                                "spanId": "3333333333333333",
                                "parentSpanId": "2222222222222222",
                                "name": "tool.hard_purge",
                                "attributes": [
                                    {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                                    {"key": "gen_ai.tool.name", "value": {"stringValue": "hard_purge"}},
                                ],
                            },
                        ]
                    }
                ],
            }
        ]
    }
    gz_body = gzip.compress(json.dumps(trace_payload).encode("utf-8"))

    with TestClient(app) as client:
        r = client.post(
            "/v1/traces",
            content=gz_body,
            headers={
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ingested_spans"] == 3
        assert body["created_edges"] == 2
        assert body["classifications"]["goal"] == 1
        assert body["classifications"]["thought_trace"] == 1
        assert body["classifications"]["tool_call"] == 1
        assert len(body["policy_verdicts"]) == 1
        assert body["policy_verdicts"][0]["decision"] == "BLOCK"
        assert len(body["events"]) == 3
        assert any(ev["role"] == "tool_call" and ev["decision"] == "BLOCK" for ev in body["events"])

        # Verify directed edges were persisted in the store
        store = MongoStore(ledger._db, _PermissiveContext(tenant_id="default", namespace_ids=frozenset({"shared", "agent:otel_locked"})), namespace_id="shared")
        rels = store.list_relations(limit=20)
        preds = {rel["predicate"] for rel in rels}
        assert "deliberation" in preds
        assert "executes" in preds

        # Verify primary Observatory UI at / (when built) and legacy OTLP markers in archived viewer HTML
        repo_root = Path(__file__).resolve().parent.parent
        if (repo_root / "cortex-ui" / "dist" / "index.html").exists():
            assert "Super-Cortex Observatory" in client.get("/").text
        html = (repo_root / "archive" / "legacy-viewer" / "index.html").read_text(encoding="utf-8")
        for marker in (
            'id="connectors-otlp-card"',
            'id="btn-otlp-copy-env"',
            'id="btn-otlp-test-trace"',
            "window.copyOtlpEnvSnippet",
            "window.sendSampleOtlpTrace",
            'id="live-telemetry-feed-hud"',
            "window.pushLiveTelemetryEvents",
            "window.toggleLiveTelemetryFeed",
            "window.clearLiveTelemetryFeed",
            "otlp_telemetry",
        ):
            assert marker in html, f"Missing OTLP UI marker: {marker}"


def test_otlp_protobuf_traces_and_logs_ingestion(tmp_path: Path) -> None:
    db_path = tmp_path / "otlp_pb.db"
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    # Build a real OTLP ExportTraceServiceRequest protobuf wire message (2 linked spans)
    trace_id = bytes.fromhex("aabbccddeeff00112233445566778899")
    s1_id = bytes.fromhex("0102030405060708")
    s2_id = bytes.fromhex("090a0b0c0d0e0f10")

    span1 = (
        _pb_bytes(1, trace_id)
        + _pb_bytes(2, s1_id)
        + _pb_str(5, "chat.reasoning")
        + _pb_bytes(9, _pb_kv_str("gen_ai.operation.name", "chat"))
    )
    span2 = (
        _pb_bytes(1, trace_id)
        + _pb_bytes(2, s2_id)
        + _pb_bytes(4, s1_id)
        + _pb_str(5, "tool.search_docs")
        + _pb_bytes(9, _pb_kv_str("gen_ai.tool.name", "search_docs"))
    )
    resource = _pb_bytes(1, _pb_kv_str("service.name", "pb-agent")) + _pb_bytes(1, _pb_kv_str("cortex.scope", "agent:pb_agent"))
    scope_spans = _pb_bytes(2, span1) + _pb_bytes(2, span2)
    resource_spans = _pb_bytes(1, resource) + _pb_bytes(2, scope_spans)
    export_traces_pb = _pb_bytes(1, resource_spans)

    # Build a real OTLP ExportLogsServiceRequest protobuf wire message
    log_rec = (
        _pb_str(3, "WARN")
        + _pb_bytes(5, _pb_str(1, "Tool timeout warning for pb-agent"))
        + _pb_bytes(9, trace_id)
    )
    scope_logs = _pb_bytes(2, log_rec)
    resource_logs = _pb_bytes(1, resource) + _pb_bytes(2, scope_logs)
    export_logs_pb = _pb_bytes(1, resource_logs)

    with TestClient(app) as client:
        r_tr = client.post(
            "/v1/traces",
            content=gzip.compress(export_traces_pb),
            headers={"Content-Type": "application/x-protobuf", "Content-Encoding": "gzip"},
        )
        assert r_tr.status_code == 200, r_tr.text
        tr_body = r_tr.json()
        assert tr_body["ingested_spans"] == 2
        assert tr_body["created_edges"] == 1
        assert tr_body["classifications"]["thought_trace"] == 1
        assert tr_body["classifications"]["tool_call"] == 1

        r_lg = client.post(
            "/v1/logs",
            content=export_logs_pb,
            headers={"Content-Type": "application/x-protobuf"},
        )
        assert r_lg.status_code == 200, r_lg.text
        assert r_lg.json()["ingested_logs"] == 1


def test_otlp_cross_request_parent_linking_typed_graph_nodes_and_zero_nlp_entity_noise(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "otlp_stream.db"
    shared_db = compat_db()
    monkeypatch.setattr("super_cortex.storage_backend.mongo_database", lambda: shared_db)
    app = create_app(config=SuperCortexConfig(db_path=db_path))
    trace_id = "fedcba9876543210fedcba9876543210"
    root_sid = "aaaa000000000001"
    tool1_sid = "aaaa000000000002"
    tool2_sid = "aaaa000000000003"

    def _req(span: dict) -> dict:
        return {
            "resourceSpans": [{
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "agy"}},
                        {"key": "cortex.scope", "value": {"stringValue": "agent:stream_harness"}},
                    ]
                },
                "scopeSpans": [{"spans": [span]}],
            }]
        }

    with TestClient(app) as client:
        # Request 1: Root turn span
        r1 = client.post("/v1/traces", json=_req({
            "traceId": trace_id,
            "spanId": root_sid,
            "name": "invoke_agent.agy_turn",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "invoke_agent"}},
                {"key": "gen_ai.prompt.preview", "value": {"stringValue": "Fix unit tests in app.py"}},
            ],
        }))
        assert r1.status_code == 200

        # Request 2: Separate HTTP call for Tool 1 referencing root_sid
        r2 = client.post("/v1/traces", json=_req({
            "traceId": trace_id,
            "spanId": tool1_sid,
            "parentSpanId": root_sid,
            "name": "tool.edit_file",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": "edit_file"}},
                {"key": "tool.target", "value": {"stringValue": "/home/xibalba/Projects/demo/app.py"}},
            ],
        }))
        assert r2.status_code == 200
        assert r2.json()["created_edges"] == 1

        # Request 3: Separate HTTP call for Tool 2 referencing root_sid (creates executes + action_sequence)
        r3 = client.post("/v1/traces", json=_req({
            "traceId": trace_id,
            "spanId": tool2_sid,
            "parentSpanId": root_sid,
            "name": "tool.run_command",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": "run_command"}},
                {"key": "tool.target", "value": {"stringValue": "pytest -q"}},
            ],
        }))
        assert r3.status_code == 200
        assert r3.json()["created_edges"] == 2

        # Verify /api/graph promotes tool_call spans to native typed nodes with clean titles and zero NLP entity noise
        g = client.get("/api/graph?scope=agent:stream_harness").json()
        tool_nodes = [n for n in g["nodes"] if n.get("type") == "tool_call"]
        assert len(tool_nodes) == 2
        titles = {n["title"] for n in tool_nodes}
        assert "edit_file: app.py" in titles
        assert "run_command: pytest -q" in titles
        entity_nodes = [n for n in g["nodes"] if n.get("type") == "entity"]
        assert len(entity_nodes) == 0

        # Verify persisted cross-request relations include executes and action_sequence
        store = MongoStore(shared_db, _PermissiveContext(tenant_id="default", namespace_ids=frozenset({"shared"})), namespace_id="shared")
        preds = {rel["predicate"] for rel in store.list_relations(limit=20)}
        assert "executes" in preds
        assert "action_sequence" in preds
