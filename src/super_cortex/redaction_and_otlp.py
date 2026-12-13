"""Deterministic secret/PII redaction and OpenTelemetry (OTLP/HTTP) trace & log ingestion for Super-Cortex."""
from __future__ import annotations

import gzip
import json
import re
import struct
import zlib
from typing import Any

# Ordered deterministic secret & PII scrubbing patterns
_REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # PEM private keys
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.MULTILINE,
        ),
        "[REDACTED:PRIVATE_KEY]",
    ),
    # Anthropic keys (must run before generic sk-)
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED:ANTHROPIC_KEY]"),
    # Stripe live/test secret & restricted keys
    (re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}\b"), "[REDACTED:STRIPE_KEY]"),
    # Stripe webhook signing secrets
    (re.compile(r"\bwhsec_[A-Za-z0-9]{12,}\b"), "[REDACTED:STRIPE_WEBHOOK_SECRET]"),
    # OpenAI project/service/standard keys
    (re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{16,}\b"), "[REDACTED:OPENAI_KEY]"),
    # GitHub personal/fine-grained/oauth tokens
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED:GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED:GITHUB_PAT]"),
    # AWS Access Key IDs
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED:AWS_ACCESS_KEY]"),
    # Slack tokens
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED:SLACK_TOKEN]"),
    # Google API keys
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), "[REDACTED:GOOGLE_API_KEY]"),
    # Authorization Bearer tokens in headers/logs
    (
        re.compile(r"(?i)\b(Authorization\s*:\s*Bearer\s+)[A-Za-z0-9._\-+/=]{12,}"),
        r"\1[REDACTED:BEARER_TOKEN]",
    ),
    # US Social Security Numbers (XXX-XX-XXXX, excluding obvious 000/666/9xx prefixes)
    (
        re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b"),
        "[REDACTED:SSN]",
    ),
]


def redact_secrets(text: str) -> str:
    """Deterministically scrub API keys, bearer tokens, private keys, and SSNs prior to persistence."""
    if not text:
        return text
    scrubbed = text
    for pattern, replacement in _REDACTION_PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)
    return scrubbed


def _extract_otlp_attr_value(val_obj: dict[str, Any] | Any) -> Any:
    if not isinstance(val_obj, dict):
        return val_obj
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in val_obj:
            return val_obj[key]
    if "arrayValue" in val_obj and isinstance(val_obj["arrayValue"], dict):
        values = val_obj["arrayValue"].get("values") or []
        return [_extract_otlp_attr_value(v) for v in values]
    return str(val_obj)


def _otlp_attributes_to_dict(attrs: list[dict[str, Any]] | None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for item in attrs or []:
        if isinstance(item, dict) and "key" in item:
            result[str(item["key"])] = _extract_otlp_attr_value(item.get("value", {}))
    return result


# ---------------------------------------------------------------------------
# Zero-dependency OTLP/HTTP wire decoder (JSON + gzip/deflate + Protobuf v1)
# ---------------------------------------------------------------------------

def _pb_read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    val = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("Truncated protobuf varint")


def _pb_iter_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    """Iterate (field_number, wire_type, raw_value) over a protobuf message buffer."""
    out: list[tuple[int, int, Any]] = []
    pos = 0
    n = len(buf)
    while pos < n:
        tag, pos = _pb_read_varint(buf, pos)
        field_num = tag >> 3
        wire_type = tag & 0x7
        if wire_type == 0:  # varint
            val, pos = _pb_read_varint(buf, pos)
            out.append((field_num, wire_type, val))
        elif wire_type == 1:  # 64-bit
            if pos + 8 > n:
                raise ValueError("Truncated 64-bit field")
            out.append((field_num, wire_type, buf[pos:pos + 8]))
            pos += 8
        elif wire_type == 2:  # length-delimited
            length, pos = _pb_read_varint(buf, pos)
            if pos + length > n:
                raise ValueError("Truncated length-delimited field")
            out.append((field_num, wire_type, buf[pos:pos + length]))
            pos += length
        elif wire_type == 5:  # 32-bit
            if pos + 4 > n:
                raise ValueError("Truncated 32-bit field")
            out.append((field_num, wire_type, buf[pos:pos + 4]))
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wire_type}")
    return out


def _pb_decode_any_value(buf: bytes) -> dict[str, Any]:
    for fnum, wtype, val in _pb_iter_fields(buf):
        if fnum == 1 and wtype == 2:
            return {"stringValue": val.decode("utf-8", errors="replace")}
        if fnum == 2 and wtype == 0:
            return {"boolValue": bool(val)}
        if fnum == 3 and wtype == 0:
            return {"intValue": int(val)}
        if fnum == 4 and wtype == 1:
            return {"doubleValue": struct.unpack("<d", val)[0]}
        if fnum == 5 and wtype == 2:
            arr = [_pb_decode_any_value(v) for fn, wt, v in _pb_iter_fields(val) if fn == 1 and wt == 2]
            return {"arrayValue": {"values": arr}}
    return {}


def _pb_decode_key_value(buf: bytes) -> dict[str, Any]:
    key = ""
    value: dict[str, Any] = {}
    for fnum, wtype, val in _pb_iter_fields(buf):
        if fnum == 1 and wtype == 2:
            key = val.decode("utf-8", errors="replace")
        elif fnum == 2 and wtype == 2:
            value = _pb_decode_any_value(val)
    return {"key": key, "value": value}


def _pb_decode_resource(buf: bytes) -> dict[str, Any]:
    attrs = [_pb_decode_key_value(v) for fn, wt, v in _pb_iter_fields(buf) if fn == 1 and wt == 2]
    return {"attributes": attrs}


def _pb_decode_status(buf: bytes) -> dict[str, Any]:
    status: dict[str, Any] = {}
    for fnum, wtype, val in _pb_iter_fields(buf):
        if fnum == 2 and wtype == 2:
            status["message"] = val.decode("utf-8", errors="replace")
        elif fnum == 3 and wtype == 0:
            status["code"] = int(val)
    return status


def _pb_decode_span(buf: bytes) -> dict[str, Any]:
    span: dict[str, Any] = {"attributes": []}
    for fnum, wtype, val in _pb_iter_fields(buf):
        if fnum == 1 and wtype == 2:
            span["traceId"] = val.hex()
        elif fnum == 2 and wtype == 2:
            span["spanId"] = val.hex()
        elif fnum == 4 and wtype == 2:
            span["parentSpanId"] = val.hex()
        elif fnum == 5 and wtype == 2:
            span["name"] = val.decode("utf-8", errors="replace")
        elif fnum == 6 and wtype == 0:
            span["kind"] = int(val)
        elif fnum == 7 and wtype == 1:
            span["startTimeUnixNano"] = str(struct.unpack("<Q", val)[0])
        elif fnum == 8 and wtype == 1:
            span["endTimeUnixNano"] = str(struct.unpack("<Q", val)[0])
        elif fnum == 9 and wtype == 2:
            span["attributes"].append(_pb_decode_key_value(val))
        elif fnum == 15 and wtype == 2:
            span["status"] = _pb_decode_status(val)
    return span


def _pb_decode_traces_request(buf: bytes) -> dict[str, Any]:
    resource_spans: list[dict[str, Any]] = []
    for fnum, wtype, rs_buf in _pb_iter_fields(buf):
        if fnum != 1 or wtype != 2:
            continue
        rs_obj: dict[str, Any] = {"resource": {"attributes": []}, "scopeSpans": []}
        for rf, rw, rval in _pb_iter_fields(rs_buf):
            if rf == 1 and rw == 2:
                rs_obj["resource"] = _pb_decode_resource(rval)
            elif rf == 2 and rw == 2:
                spans = [_pb_decode_span(sv) for sf, sw, sv in _pb_iter_fields(rval) if sf == 2 and sw == 2]
                rs_obj["scopeSpans"].append({"spans": spans})
        resource_spans.append(rs_obj)
    return {"resourceSpans": resource_spans}


def _pb_decode_log_record(buf: bytes) -> dict[str, Any]:
    rec: dict[str, Any] = {"attributes": []}
    for fnum, wtype, val in _pb_iter_fields(buf):
        if fnum == 3 and wtype == 2:
            rec["severityText"] = val.decode("utf-8", errors="replace")
        elif fnum == 5 and wtype == 2:
            rec["body"] = _pb_decode_any_value(val)
        elif fnum == 6 and wtype == 2:
            rec["attributes"].append(_pb_decode_key_value(val))
        elif fnum == 9 and wtype == 2:
            rec["traceId"] = val.hex()
        elif fnum == 10 and wtype == 2:
            rec["spanId"] = val.hex()
    return rec


def _pb_decode_logs_request(buf: bytes) -> dict[str, Any]:
    resource_logs: list[dict[str, Any]] = []
    for fnum, wtype, rl_buf in _pb_iter_fields(buf):
        if fnum != 1 or wtype != 2:
            continue
        rl_obj: dict[str, Any] = {"resource": {"attributes": []}, "scopeLogs": []}
        for rf, rw, rval in _pb_iter_fields(rl_buf):
            if rf == 1 and rw == 2:
                rl_obj["resource"] = _pb_decode_resource(rval)
            elif rf == 2 and rw == 2:
                logs = [_pb_decode_log_record(lv) for lf, lw, lv in _pb_iter_fields(rval) if lf == 2 and lw == 2]
                rl_obj["scopeLogs"].append({"logRecords": logs})
        resource_logs.append(rl_obj)
    return {"resourceLogs": resource_logs}


def decode_otlp_payload(
    raw_bytes: bytes,
    *,
    content_type: str = "",
    content_encoding: str = "",
    signal: str = "traces",
) -> dict[str, Any]:
    """Decode OTLP/HTTP payload supporting gzip/deflate, JSON, and Protobuf v1 wire format."""
    data = raw_bytes
    enc = content_encoding.lower().strip()
    if enc == "gzip" or (len(data) >= 2 and data[:2] == b"\x1f\x8b"):
        data = gzip.decompress(data)
    elif enc == "deflate":
        data = zlib.decompress(data)

    ctype = content_type.lower()
    if "protobuf" in ctype or "x-protobuf" in ctype:
        return _pb_decode_logs_request(data) if signal == "logs" else _pb_decode_traces_request(data)

    parsed = json.loads(data.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("OTLP payload must be a JSON object")
    return parsed


def classify_otlp_span(
    span_name: str,
    span_attrs: dict[str, Any],
    parent_span_id: str = "",
) -> dict[str, Any]:
    """Map OpenTelemetry GenAI / OpenInference / Traceloop span semantics to Super-Cortex node & edge types."""
    op = str(span_attrs.get("gen_ai.operation.name") or span_attrs.get("llm.request.type") or "").lower().strip()
    oi_kind = str(span_attrs.get("openinference.span.kind") or span_attrs.get("traceloop.span.kind") or "").upper().strip()
    name_low = span_name.lower()

    tool_name = str(
        span_attrs.get("gen_ai.tool.name")
        or span_attrs.get("tool.name")
        or span_attrs.get("function.name")
        or ""
    ).strip()
    model_name = str(
        span_attrs.get("gen_ai.request.model")
        or span_attrs.get("gen_ai.response.model")
        or span_attrs.get("llm.model_name")
        or ""
    ).strip()

    if op in ("execute_tool", "tool") or oi_kind == "TOOL" or tool_name or name_low.startswith("tool."):
        resolved_tool = tool_name or span_name
        return {
            "epistemic_class": "decision",
            "role": "tool_call",
            "edge_predicate": "executes",
            "action": resolved_tool,
            "target": str(span_attrs.get("gen_ai.tool.call.id") or span_attrs.get("tool.target") or span_attrs.get("http.url") or ""),
            "model": model_name,
        }
    if op in ("chat", "text_completion", "completion", "embeddings") or oi_kind == "LLM" or model_name:
        return {
            "epistemic_class": "inference",
            "role": "thought_trace",
            "edge_predicate": "deliberation",
            "action": op or "llm_call",
            "target": model_name,
            "model": model_name,
        }
    if op in ("invoke_agent", "create_agent") or oi_kind in ("AGENT", "CHAIN") or (not parent_span_id and "agent" in name_low):
        return {
            "epistemic_class": "goal",
            "role": "goal",
            "edge_predicate": "causal",
            "action": op or "invoke_agent",
            "target": span_name,
            "model": model_name,
        }
    return {
        "epistemic_class": "fact",
        "role": "span",
        "edge_predicate": "causal",
        "action": span_name,
        "target": "",
        "model": model_name,
    }


def _format_otlp_title(
    service_name: str,
    span_name: str,
    role: str,
    cls_info: dict[str, Any],
    span_attrs: dict[str, Any],
    status_obj: dict[str, Any],
) -> str:
    """Format a clean, human-scannable title for an ingested OTLP harness span."""
    is_err = str(status_obj.get("code") or "") == "2" or bool(span_attrs.get("tool.error"))
    prefix = "[ERR] " if is_err else ""
    if role == "tool_call":
        tool = cls_info.get("action") or span_name.removeprefix("tool.")
        target = str(span_attrs.get("tool.target") or cls_info.get("target") or "").strip()
        if target:
            # Show basename for filesystem paths, otherwise compact command/target
            if "/" in target and " " not in target:
                target = target.rstrip("/").rsplit("/", 1)[-1] or target
            return f"{prefix}{tool}: {target}"[:68]
        return f"{prefix}{tool}"[:68]
    if role == "thought_trace":
        model = cls_info.get("model") or span_name.removeprefix("chat.")
        return f"{prefix}chat: {model}"[:68]
    if role == "goal":
        prompt = str(span_attrs.get("gen_ai.prompt.preview") or "").strip()
        if prompt:
            return f"{prefix}{service_name}: {prompt}"[:68]
        return f"{prefix}{service_name}: {span_name}"[:68]
    return f"{prefix}{service_name}: {span_name}"[:68]


async def ingest_otlp_traces(
    cortex: Any,
    payload: dict[str, Any],
    *,
    default_scope: str = "shared",
    redactor: Any | None = None,
    evaluate_policies: bool = True,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Ingest OpenTelemetry OTLP/HTTP `resourceSpans` into typed Super-Cortex memories, causal edges, and live policy checks."""
    resource_spans = payload.get("resourceSpans") or payload.get("resource_spans") or []
    ingested_count = 0
    created_edges = 0
    memory_ids: list[str] = []
    span_to_mem: dict[str, str] = {}
    last_tool_by_trace: dict[str, str] = {}
    hydrated_scopes: set[str] = set()
    pending_edges: list[tuple[str, str, str]] = []
    trace_paths: dict[str, list[dict[str, Any]]] = {}
    policy_verdicts: list[dict[str, Any]] = []
    ingested_events: list[dict[str, Any]] = []
    classification_counts: dict[str, int] = {}

    store = getattr(cortex, "store", None)

    def _hydrate_scope_spans(target_scope: str) -> None:
        """Load recent persisted OTLP span_id -> memory_id mappings for cross-request parentSpanId linking."""
        if target_scope in hydrated_scopes or store is None or not hasattr(store, "_get_conn"):
            return
        hydrated_scopes.add(target_scope)
        try:
            with store._get_conn() as conn:
                rows = conn.execute(
                    """
                    SELECT id, metadata_json FROM memories
                    WHERE source_id = 'otlp:traces'
                      AND coalesce(json_extract(metadata_json, '$.scope'), 'shared') = ?
                    ORDER BY created_at DESC LIMIT 120
                    """,
                    (target_scope,),
                ).fetchall()
        except Exception:
            return
        for row in rows:
            try:
                raw_meta = json.loads(row["metadata_json"] or "{}")
            except Exception:
                continue
            if not isinstance(raw_meta, dict) or raw_meta.get("otlp_type") != "span":
                continue
            sid = str(raw_meta.get("span_id") or "")
            mid = str(row["id"] or "")
            tid = str(raw_meta.get("trace_id") or "")
            if sid and mid and sid not in span_to_mem:
                span_to_mem[sid] = mid
            if tid and mid and raw_meta.get("role") == "tool_call" and tid not in last_tool_by_trace:
                last_tool_by_trace[tid] = mid

    for rs in resource_spans:
        res_attrs = _otlp_attributes_to_dict((rs.get("resource") or {}).get("attributes"))
        service_name = str(res_attrs.get("service.name") or res_attrs.get("agent.id") or "otlp-service")
        scope = str(res_attrs.get("cortex.scope") or default_scope)
        if tenant_id and not scope.startswith(f"tenant:{tenant_id}:"):
            scope = f"tenant:{tenant_id}:{scope}"
        _hydrate_scope_spans(scope)
        scope_spans = rs.get("scopeSpans") or rs.get("scope_spans") or []

        for ss in scope_spans:
            spans = ss.get("spans") or []
            for span in spans:
                span_name = str(span.get("name") or "unnamed_span")
                trace_id = str(span.get("traceId") or span.get("trace_id") or "")
                span_id = str(span.get("spanId") or span.get("span_id") or "")
                parent_span_id = str(span.get("parentSpanId") or span.get("parent_span_id") or "")
                span_attrs = _otlp_attributes_to_dict(span.get("attributes"))
                if redactor is not None:
                    span_attrs = redactor.scrub_mapping(span_attrs, namespace=scope)
                status_obj = span.get("status") or {}
                status_msg = str(status_obj.get("message") or status_obj.get("code") or "OK")

                cls_info = classify_otlp_span(span_name, span_attrs, parent_span_id)
                role = cls_info["role"]
                classification_counts[role] = classification_counts.get(role, 0) + 1
                clean_title = _format_otlp_title(service_name, span_name, role, cls_info, span_attrs, status_obj)
                node_type = role if role in ("tool_call", "thought_trace") else "memory"

                summary_parts = [
                    f"[OTLP:{role.upper()}] {service_name} :: {span_name} (status={status_msg})",
                ]
                for k, v in list(span_attrs.items())[:12]:
                    summary_parts.append(f"{k}={v}")
                joined = " | ".join(summary_parts)
                summary_text = (
                    redactor.scrub(joined, namespace=scope).scrubbed_text
                    if redactor is not None
                    else redact_secrets(joined)
                )

                res = await cortex.remember(
                    text=summary_text,
                    epistemic_class=cls_info["epistemic_class"],
                    scope=scope,
                    agent_id=service_name,
                    session_id=f"otlp_trace_{trace_id[:16]}" if trace_id else None,
                    source_origin="otlp:traces",
                    metadata={
                        **({"tenant_id": tenant_id} if tenant_id else {}),
                        "otlp_type": "span",
                        "type": node_type,
                        "title": clean_title,
                        "role": role,
                        "action": cls_info["action"],
                        "target": cls_info["target"],
                        "model": cls_info["model"],
                        "service_name": service_name,
                        "span_name": span_name,
                        "trace_id": trace_id,
                        "span_id": span_id,
                        "parent_span_id": parent_span_id,
                        "attributes": span_attrs,
                    },
                )
                ingested_count += 1
                mem_id = res.get("memory_id")
                event_summary = {
                    "memory_id": mem_id,
                    "title": clean_title,
                    "role": role,
                    "service_name": service_name,
                    "scope": scope,
                    "span_name": span_name,
                    "trace_id": trace_id,
                    "decision": "ALLOW",
                }
                ingested_events.append(event_summary)
                if mem_id:
                    memory_ids.append(mem_id)
                    if span_id:
                        span_to_mem[span_id] = mem_id
                    if parent_span_id:
                        pending_edges.append((parent_span_id, mem_id, cls_info["edge_predicate"]))
                    if trace_id and role == "tool_call":
                        prev_tool = last_tool_by_trace.get(trace_id)
                        if prev_tool and prev_tool != mem_id and store is not None and hasattr(store, "add_relation"):
                            store.add_relation(
                                subject=prev_tool,
                                predicate="action_sequence",
                                object=mem_id,
                                confidence=0.9,
                            )
                            created_edges += 1
                        last_tool_by_trace[trace_id] = mem_id

                # Track per-trace execution path for live policy evaluation on tool spans
                trace_key = trace_id or service_name
                step_entry = {
                    "action": cls_info["action"] or span_name,
                    "target": cls_info["target"] or span_name,
                    "scope": scope,
                    "sensitive": bool(
                        any(tok in summary_text.lower() for tok in ("phi", "ssn", "redacted", "secret", "read_phi"))
                    ),
                }
                prior_steps = list(trace_paths.get(trace_key, []))
                trace_paths.setdefault(trace_key, []).append(step_entry)

                if evaluate_policies and (role == "tool_call" or span_attrs.get("cortex.evaluate_policy") is True):
                    try:
                        from .path_governance import PathGovernanceEngine
                        from .workflow_engine import (
                            enrich_org_state_with_legal_holds,
                            evaluate_scope_bound_workflows,
                        )

                        db_path = getattr(getattr(cortex, "store", None), "db_path", None)
                        org_state = enrich_org_state_with_legal_holds(db_path, scope, {})
                        pg_verdict = PathGovernanceEngine().evaluate(
                            service_name,
                            prior_steps,
                            step_entry,
                            org_state=org_state,
                        )
                        eff_dec, bound_v = evaluate_scope_bound_workflows(
                            cortex.store,
                            scope=scope,
                            agent_id=service_name,
                            partial_path=prior_steps,
                            proposed_action=step_entry,
                            org_state=org_state,
                            base_decision=pg_verdict.decision,
                        )
                        event_summary["decision"] = eff_dec
                        policy_verdicts.append({
                            "span_id": span_id,
                            "span_name": span_name,
                            "memory_id": mem_id,
                            "decision": eff_dec,
                            "base_decision": pg_verdict.decision,
                            "violation_probability": pg_verdict.violation_probability,
                            "triggered_policies": pg_verdict.triggered_policies,
                            "bound_workflow_verdicts": bound_v,
                        })
                    except Exception:
                        pass

    # Materialize parentSpanId -> childSpanId directed graph relations
    store = getattr(cortex, "store", None)
    if store is not None and hasattr(store, "add_relation"):
        for parent_sid, child_mem_id, predicate in pending_edges:
            parent_mem_id = span_to_mem.get(parent_sid)
            if parent_mem_id and parent_mem_id != child_mem_id:
                store.add_relation(
                    subject=parent_mem_id,
                    predicate=predicate,
                    object=child_mem_id,
                    confidence=0.95,
                )
                created_edges += 1

    return {
        "status": "ok",
        "ingested_spans": ingested_count,
        "created_edges": created_edges,
        "classifications": classification_counts,
        "policy_verdicts": policy_verdicts,
        "events": ingested_events,
        "memory_ids": memory_ids,
    }


async def ingest_otlp_logs(
    cortex: Any,
    payload: dict[str, Any],
    *,
    default_scope: str = "shared",
    redactor: Any | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """Ingest OpenTelemetry OTLP/JSON `resourceLogs` into Super-Cortex memories and provenance chains."""
    resource_logs = payload.get("resourceLogs") or payload.get("resource_logs") or []
    ingested_count = 0
    memory_ids: list[str] = []

    for rl in resource_logs:
        res_attrs = _otlp_attributes_to_dict((rl.get("resource") or {}).get("attributes"))
        service_name = str(res_attrs.get("service.name") or res_attrs.get("agent.id") or "otlp-logger")
        scope = str(res_attrs.get("cortex.scope") or default_scope)
        if tenant_id and not scope.startswith(f"tenant:{tenant_id}:"):
            scope = f"tenant:{tenant_id}:{scope}"
        scope_logs = rl.get("scopeLogs") or rl.get("scope_logs") or []

        for sl in scope_logs:
            log_records = sl.get("logRecords") or sl.get("log_records") or []
            for lr in log_records:
                severity = str(lr.get("severityText") or lr.get("severity_text") or "INFO")
                body_raw = _extract_otlp_attr_value(lr.get("body") or {})
                body_str = str(body_raw or "").strip()
                if not body_str:
                    continue
                log_attrs = _otlp_attributes_to_dict(lr.get("attributes"))
                if redactor is not None:
                    log_attrs = redactor.scrub_mapping(log_attrs, namespace=scope)
                trace_id = str(lr.get("traceId") or lr.get("trace_id") or "")

                raw_text = f"[OTLP Log:{severity}] {service_name}: {body_str}"
                text = (
                    redactor.scrub(raw_text, namespace=scope).scrubbed_text
                    if redactor is not None
                    else redact_secrets(raw_text)
                )
                res = await cortex.remember(
                    text=text,
                    epistemic_class="fact",
                    scope=scope,
                    agent_id=service_name,
                    session_id=f"otlp_trace_{trace_id[:16]}" if trace_id else None,
                    source_origin="otlp:logs",
                    metadata={
                        **({"tenant_id": tenant_id} if tenant_id else {}),
                        "otlp_type": "log",
                        "service_name": service_name,
                        "severity": severity,
                        "trace_id": trace_id,
                        "attributes": log_attrs,
                    },
                )
                ingested_count += 1
                if res.get("memory_id"):
                    memory_ids.append(res["memory_id"])

    return {
        "status": "ok",
        "ingested_logs": ingested_count,
        "memory_ids": memory_ids,
    }
