"""Tests for drop-in OpenTelemetry (OTLP/HTTP) JSON, gzip, Protobuf, GenAI DAG & live policy gating."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.bitemporal_store import BitemporalLedger
from super_cortex.config import SuperCortexConfig
from super_cortex.governance import CortexGovernanceEngine
from super_cortex.store import ProvenanceStore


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


def test_otlp_gzip_genai_dag_edges_and_live_policy_gating(tmp_path: Path) -> None:
    db_path = tmp_path / "otlp_dropin.db"
    app = create_app(config=SuperCortexConfig(db_path=db_path))

    # Place a legal hold on agent:otel_locked to verify POP-003 live gating on OTLP tool spans
    gov = CortexGovernanceEngine(BitemporalLedger(db_path))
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

        # Verify directed edges were persisted in ProvenanceStore
        store = ProvenanceStore(db_path)
        rels = store.list_relations(limit=20)
        preds = {rel["predicate"] for rel in rels}
        assert "deliberation" in preds
        assert "executes" in preds

        # Verify viewer OTLP quick-connect UI markers
        html = client.get("/").text
        for marker in (
            'id="connectors-otlp-card"',
            'id="btn-otlp-copy-env"',
            'id="btn-otlp-test-trace"',
            "window.copyOtlpEnvSnippet",
            "window.sendSampleOtlpTrace",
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
