"""Deterministic secret/PII redaction and OpenTelemetry (OTLP/HTTP) trace & log ingestion for Super-Cortex."""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import zlib
from datetime import datetime, timezone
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


# ---------------------------------------------------------------------------
# OTLP ingest limits (P1#6): bound bytes before/after decompression and the
# number/size of spans, log records and attributes accepted per request.
# Env overrides exist for operators with legitimately larger batches; the
# defaults bound a single request to a few MiB of work.
# ---------------------------------------------------------------------------

def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, "") or default))
    except ValueError:
        return default


OTLP_MAX_COMPRESSED_BYTES = _env_int("SUPER_CORTEX_OTLP_MAX_COMPRESSED_BYTES", 2 * 1024 * 1024)
OTLP_MAX_DECOMPRESSED_BYTES = _env_int("SUPER_CORTEX_OTLP_MAX_DECOMPRESSED_BYTES", 8 * 1024 * 1024)
OTLP_MAX_SPANS_PER_REQUEST = _env_int("SUPER_CORTEX_OTLP_MAX_SPANS", 1000)
OTLP_MAX_LOGS_PER_REQUEST = _env_int("SUPER_CORTEX_OTLP_MAX_LOGS", 1000)
OTLP_MAX_RESOURCE_GROUPS = 100
OTLP_MAX_SCOPE_GROUPS_PER_RESOURCE = 100
OTLP_MAX_ATTRIBUTES = 64
OTLP_MAX_ATTRIBUTE_KEY_CHARS = 256
OTLP_MAX_ATTRIBUTE_VALUE_CHARS = 4096
OTLP_MAX_ARRAY_ITEMS = 32
OTLP_MAX_TEXT_CHARS = 8192


class OtlpPayloadTooLarge(ValueError):
    """OTLP payload exceeds a configured size/count cap (HTTP 413)."""


# Attribute keys whose values are never persisted, whatever they contain:
# pattern redaction alone misses opaque tokens/PHI under obvious key names.
_SENSITIVE_ATTR_KEY = re.compile(
    r"(?i)(password|passwd|secret|token|api[-_.]?key|access[-_.]?key|private[-_.]?key"
    r"|authorization|cookie|credential|ssn|social[-_.]?security|mrn|medical[-_.]?record"
    r"|date[-_.]?of[-_.]?birth|\bdob\b|patient|diagnosis|credit[-_.]?card|card[-_.]?number"
    r"|email|phone|prompt|completion|gen_ai\.(input|output)|llm\.(input|output))",
)

_default_redactor: Any | None = None


def _get_default_redactor() -> Any:
    """Process-wide PII/PHI redactor used when a caller passes none.

    Salt comes from SUPER_CORTEX_REDACTION_SALT when set (stable pseudonyms
    across restarts); otherwise a random per-process salt — never a
    predictable value such as a filesystem path.
    """
    global _default_redactor
    if _default_redactor is None:
        from .pii_redactor import DeterministicPiiPhiRedactor

        salt = os.getenv("SUPER_CORTEX_REDACTION_SALT", "").strip()
        _default_redactor = DeterministicPiiPhiRedactor(master_salt=salt or None)
    return _default_redactor


def scrub_otlp_text(redactor: Any, text: Any, *, namespace: str, max_chars: int = OTLP_MAX_TEXT_CHARS) -> str:
    """Secrets + PII/PHI scrub for one OTLP string field, length-capped."""
    value = "" if text is None else str(text)
    if len(value) > max_chars:
        value = value[:max_chars]
    # Opaque credentials in URL query strings match no secret pattern.
    value = re.sub(
        r"(?i)([?&](?:token|access_token|api[-_]?key|key|secret|password|auth|signature|sig|code)=)[^&\s\"']+",
        r"\1[REDACTED:URL_PARAM]",
        value,
    )
    return redactor.scrub(value, namespace=namespace).scrubbed_text


def scrub_otlp_attributes(redactor: Any, attrs: dict[str, Any], *, namespace: str) -> dict[str, Any]:
    """Cap + scrub an attribute mapping: count, key/value size, sensitive
    keys blanked, every remaining string secrets+PII/PHI scrubbed."""
    out: dict[str, Any] = {}
    for raw_key, raw_val in list(attrs.items())[:OTLP_MAX_ATTRIBUTES]:
        key = scrub_otlp_text(redactor, raw_key, namespace=namespace,
                              max_chars=OTLP_MAX_ATTRIBUTE_KEY_CHARS)
        if _SENSITIVE_ATTR_KEY.search(str(raw_key)):
            out[key] = "[REDACTED:SENSITIVE_ATTRIBUTE]"
        else:
            out[key] = _scrub_otlp_value(redactor, raw_val, namespace=namespace, depth=0)
    return out


def _scrub_otlp_value(redactor: Any, value: Any, *, namespace: str, depth: int) -> Any:
    if isinstance(value, str):
        return scrub_otlp_text(redactor, value, namespace=namespace,
                               max_chars=OTLP_MAX_ATTRIBUTE_VALUE_CHARS)
    if isinstance(value, dict):
        if depth >= 3:
            return "[REDACTED:DEPTH_LIMIT]"
        return scrub_otlp_attributes(redactor, value, namespace=namespace)
    if isinstance(value, (list, tuple)):
        if depth >= 3:
            return "[REDACTED:DEPTH_LIMIT]"
        return [
            _scrub_otlp_value(redactor, item, namespace=namespace, depth=depth + 1)
            for item in list(value)[:OTLP_MAX_ARRAY_ITEMS]
        ]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return scrub_otlp_text(redactor, value, namespace=namespace,
                           max_chars=OTLP_MAX_ATTRIBUTE_VALUE_CHARS)


def _count_otlp_records(payload: dict[str, Any], signal: str) -> int:
    """Count spans/log records, enforcing group caps before any persistence."""
    if signal == "logs":
        groups = payload.get("resourceLogs") or payload.get("resource_logs") or []
        scope_key, alt_scope_key, record_key, alt_record_key = (
            "scopeLogs", "scope_logs", "logRecords", "log_records")
        cap, label = OTLP_MAX_LOGS_PER_REQUEST, "log records"
    else:
        groups = payload.get("resourceSpans") or payload.get("resource_spans") or []
        scope_key, alt_scope_key, record_key, alt_record_key = (
            "scopeSpans", "scope_spans", "spans", "spans")
        cap, label = OTLP_MAX_SPANS_PER_REQUEST, "spans"
    if not isinstance(groups, list):
        raise ValueError("OTLP payload groups must be a list")
    if len(groups) > OTLP_MAX_RESOURCE_GROUPS:
        raise OtlpPayloadTooLarge(f"OTLP payload exceeds {OTLP_MAX_RESOURCE_GROUPS} resource groups")
    total = 0
    for group in groups:
        if not isinstance(group, dict):
            continue
        scopes = group.get(scope_key) or group.get(alt_scope_key) or []
        if not isinstance(scopes, list):
            continue
        if len(scopes) > OTLP_MAX_SCOPE_GROUPS_PER_RESOURCE:
            raise OtlpPayloadTooLarge(
                f"OTLP payload exceeds {OTLP_MAX_SCOPE_GROUPS_PER_RESOURCE} scope groups per resource")
        for scope_group in scopes:
            if not isinstance(scope_group, dict):
                continue
            records = scope_group.get(record_key) or scope_group.get(alt_record_key) or []
            if isinstance(records, list):
                total += len(records)
                if total > cap:
                    raise OtlpPayloadTooLarge(f"OTLP payload exceeds {cap} {label} per request")
    return total


def _extract_otlp_attr_value(val_obj: dict[str, Any] | Any) -> Any:
    if not isinstance(val_obj, dict):
        return val_obj
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in val_obj:
            return val_obj[key]
    if "arrayValue" in val_obj and isinstance(val_obj["arrayValue"], dict):
        values = val_obj["arrayValue"].get("values") or []
        return [_extract_otlp_attr_value(v) for v in list(values)[:OTLP_MAX_ARRAY_ITEMS]]
    if "kvlistValue" in val_obj and isinstance(val_obj["kvlistValue"], dict):
        return _otlp_attributes_to_dict(val_obj["kvlistValue"].get("values"))
    return str(val_obj)[:OTLP_MAX_ATTRIBUTE_VALUE_CHARS]


def _otlp_attributes_to_dict(attrs: list[dict[str, Any]] | None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for item in list(attrs or [])[:OTLP_MAX_ATTRIBUTES]:
        if isinstance(item, dict) and "key" in item:
            key = str(item["key"])[:OTLP_MAX_ATTRIBUTE_KEY_CHARS]
            result[key] = _extract_otlp_attr_value(item.get("value", {}))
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


def _decompress_capped(data: bytes, *, wbits: int) -> bytes:
    decompressor = zlib.decompressobj(wbits)
    out = decompressor.decompress(data, OTLP_MAX_DECOMPRESSED_BYTES + 1)
    if len(out) > OTLP_MAX_DECOMPRESSED_BYTES or decompressor.unconsumed_tail:
        raise OtlpPayloadTooLarge(
            f"OTLP payload exceeds {OTLP_MAX_DECOMPRESSED_BYTES} decompressed bytes")
    tail = decompressor.flush()
    if len(out) + len(tail) > OTLP_MAX_DECOMPRESSED_BYTES:
        raise OtlpPayloadTooLarge(
            f"OTLP payload exceeds {OTLP_MAX_DECOMPRESSED_BYTES} decompressed bytes")
    return out + tail


def decode_otlp_payload(
    raw_bytes: bytes,
    *,
    content_type: str = "",
    content_encoding: str = "",
    signal: str = "traces",
) -> dict[str, Any]:
    """Decode OTLP/HTTP payload supporting gzip/deflate, JSON, and Protobuf v1 wire format.

    Compressed and decompressed sizes are capped; decompression streams with
    a hard output ceiling so a zip bomb never allocates its full expansion.
    """
    if len(raw_bytes) > OTLP_MAX_COMPRESSED_BYTES:
        raise OtlpPayloadTooLarge(
            f"OTLP payload exceeds {OTLP_MAX_COMPRESSED_BYTES} compressed bytes")
    data = raw_bytes
    enc = content_encoding.lower().strip()
    if enc not in {"", "identity", "gzip", "deflate"}:
        raise ValueError(f"Unsupported OTLP content-encoding: {enc}")
    if enc == "gzip" or (len(data) >= 2 and data[:2] == b"\x1f\x8b"):
        data = _decompress_capped(data, wbits=31)
    elif enc == "deflate":
        data = _decompress_capped(data, wbits=zlib.MAX_WBITS)
    if len(data) > OTLP_MAX_DECOMPRESSED_BYTES:
        raise OtlpPayloadTooLarge(
            f"OTLP payload exceeds {OTLP_MAX_DECOMPRESSED_BYTES} decompressed bytes")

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


V7_STEP_KINDS: frozenset[str] = frozenset({
    "llm", "tool", "memory", "guardrail", "policy", "a2a", "graph", "human_review"
})


def _map_role_to_v7_step_kind(role: str, span_name: str, span_attrs: dict[str, Any]) -> str:
    """Map an OTLP span onto the canonical v0.7 ``xb:StepKind`` enum."""
    explicit = str(span_attrs.get("cortex.step_kind") or span_attrs.get("xb.step_kind") or "").strip().lower()
    if explicit in V7_STEP_KINDS:
        return explicit
    oi_kind = str(span_attrs.get("openinference.span.kind") or span_attrs.get("traceloop.span.kind") or "").upper().strip()
    op = str(span_attrs.get("gen_ai.operation.name") or span_attrs.get("llm.request.type") or "").lower().strip()
    name_low = str(span_name or "").lower()
    if oi_kind == "GUARDRAIL" or any(k in name_low for k in ("guardrail", "redact", "shacl", "pii")):
        return "guardrail"
    if any(k in name_low for k in ("policy", "bcc", "governance", "authorize")):
        return "policy"
    if any(k in name_low for k in ("human", "approval", "hitl", "review")):
        return "human_review"
    if any(k in name_low for k in ("a2a", "delegate", "handoff")):
        return "a2a"
    if oi_kind == "RETRIEVER" or any(k in name_low for k in ("memory", "remember", "retrieve", "recall", "embed")):
        return "memory"
    if role == "tool_call" or oi_kind == "TOOL" or op in ("execute_tool", "tool"):
        return "tool"
    if role == "thought_trace" or oi_kind == "LLM" or op in ("chat", "text_completion", "completion"):
        return "llm"
    return "graph"


def _unix_nano_to_iso_utc(raw: Any) -> str | None:
    if raw in (None, "", 0, "0"):
        return None
    try:
        ns = int(raw)
        if ns <= 0:
            return None
        dt = datetime.fromtimestamp(ns / 1_000_000_000.0, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    except (TypeError, ValueError, OSError):
        text = str(raw).strip()
        if len(text) >= 20 and "T" in text:
            return text
        return None


def _parse_span_timing(span: dict[str, Any]) -> tuple[str, str | None, float | None]:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    raw_start = span.get("startTimeUnixNano") or span.get("start_time_unix_nano") or span.get("start_time")
    raw_end = span.get("endTimeUnixNano") or span.get("end_time_unix_nano") or span.get("end_time")
    start_iso = _unix_nano_to_iso_utc(raw_start) or now_iso
    end_iso = _unix_nano_to_iso_utc(raw_end)
    duration_ms: float | None = None
    try:
        if raw_start not in (None, "", 0, "0") and raw_end not in (None, "", 0, "0"):
            s_ns = int(raw_start)
            e_ns = int(raw_end)
            if e_ns >= s_ns > 0:
                duration_ms = round((e_ns - s_ns) / 1_000_000.0, 2)
    except (TypeError, ValueError):
        pass
    if duration_ms is None and start_iso and end_iso:
        try:
            s_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
            e_dt = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
            diff = (e_dt - s_dt).total_seconds() * 1000.0
            if diff >= 0:
                duration_ms = round(diff, 2)
        except ValueError:
            pass
    return start_iso, end_iso, duration_ms


def _extract_int_attr(attrs: dict[str, Any], *keys: str) -> int:
    for key in keys:
        val = attrs.get(key)
        if val not in (None, ""):
            try:
                return max(0, int(float(val)))
            except (TypeError, ValueError):
                continue
    return 0


def _span_status_enum(status_obj: dict[str, Any], span_attrs: dict[str, Any]) -> str:
    code = str(status_obj.get("code") or "").strip().upper()
    if code in ("2", "ERROR", "STATUS_CODE_ERROR") or bool(span_attrs.get("tool.error")):
        return "error"
    if code in ("1", "OK", "STATUS_CODE_OK"):
        return "ok"
    return "unset"


def _normalize_otel_hex(raw: str, *, length: int) -> str:
    low = str(raw or "").strip().lower()
    if re.fullmatch(rf"[0-9a-f]{{{length}}}", low):
        return low
    if not low:
        return ""
    return hashlib.sha256(low.encode("utf-8")).hexdigest()[:length]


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
    """Ingest OpenTelemetry OTLP/HTTP `resourceSpans` into typed Super-Cortex memories, causal edges, and live policy checks.

    Every persisted/broadcast/forwarded field (attributes, title, service,
    span name, target, status) is secrets+PII/PHI scrubbed first; a default
    redactor is used when the caller passes none.
    """
    _count_otlp_records(payload, "traces")  # caps enforced before persistence
    if redactor is None:
        redactor = _get_default_redactor()
    resource_spans = payload.get("resourceSpans") or payload.get("resource_spans") or []
    ingested_count = 0
    created_edges = 0
    memory_ids: list[str] = []
    span_to_mem: dict[str, str] = {}
    last_tool_by_trace: dict[str, str] = {}
    hydrated_scopes: set[str] = set()
    pending_edges: list[tuple[str, str, str]] = []
    pending_spans: list[dict[str, Any]] = []
    trace_paths: dict[str, list[dict[str, Any]]] = {}
    policy_verdicts: list[dict[str, Any]] = []
    ingested_events: list[dict[str, Any]] = []
    classification_counts: dict[str, int] = {}

    store = getattr(cortex, "store", None)

    def _hydrate_scope_spans(target_scope: str) -> None:
        """Load recent persisted OTLP span_id -> memory_id mappings for cross-request parentSpanId linking."""
        if target_scope in hydrated_scopes or store is None or not hasattr(store, "iter_memory_rows"):
            return
        hydrated_scopes.add(target_scope)
        try:
            rows = store.iter_memory_rows(
                exclude_lifecycle=(),
                source_id="otlp:traces",
                scope=target_scope,
                order="created_desc",
                limit=120,
            )
        except Exception:
            return
        for row in rows:
            raw_meta = row["metadata"]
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
        if not isinstance(rs, dict):
            continue
        res_attrs = _otlp_attributes_to_dict((rs.get("resource") or {}).get("attributes"))
        raw_scope = str(res_attrs.get("cortex.scope") or default_scope)[:256]
        scope = raw_scope
        if tenant_id and not scope.startswith(f"tenant:{tenant_id}:"):
            scope = f"tenant:{tenant_id}:{scope}"
        # Namespace for pseudonyms is the tenant scope; service identity is
        # scrubbed before it is persisted, broadcast or used as agent_id.
        service_name = scrub_otlp_text(
            redactor,
            res_attrs.get("service.name") or res_attrs.get("agent.id") or "otlp-service",
            namespace=scope, max_chars=256,
        ) or "otlp-service"
        _hydrate_scope_spans(scope)
        scope_spans = rs.get("scopeSpans") or rs.get("scope_spans") or []

        for ss in scope_spans:
            if not isinstance(ss, dict):
                continue
            spans = ss.get("spans") or []
            for span in spans:
                if not isinstance(span, dict):
                    continue
                span_name = scrub_otlp_text(
                    redactor, span.get("name") or "unnamed_span",
                    namespace=scope, max_chars=512) or "unnamed_span"
                trace_id = scrub_otlp_text(
                    redactor, span.get("traceId") or span.get("trace_id") or "",
                    namespace=scope, max_chars=128)
                span_id = scrub_otlp_text(
                    redactor, span.get("spanId") or span.get("span_id") or "",
                    namespace=scope, max_chars=128)
                parent_span_id = scrub_otlp_text(
                    redactor, span.get("parentSpanId") or span.get("parent_span_id") or "",
                    namespace=scope, max_chars=128)
                raw_span_attrs = _otlp_attributes_to_dict(span.get("attributes"))
                span_attrs = scrub_otlp_attributes(
                    redactor, raw_span_attrs,
                    namespace=scope)
                status_obj = span.get("status") or {}
                if not isinstance(status_obj, dict):
                    status_obj = {}
                status_msg = scrub_otlp_text(
                    redactor, status_obj.get("message") or status_obj.get("code") or "OK",
                    namespace=scope, max_chars=512)

                cls_info = classify_otlp_span(span_name, span_attrs, parent_span_id)
                # Classification derives action/target/model from scrubbed
                # inputs; scrub again so no derived field can reintroduce PII.
                for _field in ("action", "target", "model"):
                    cls_info[_field] = scrub_otlp_text(
                        redactor, cls_info.get(_field) or "", namespace=scope, max_chars=1024)
                role = cls_info["role"]
                step_kind = _map_role_to_v7_step_kind(role, span_name, span_attrs)
                start_time_iso, end_time_iso, duration_ms = _parse_span_timing(span)
                span_status = _span_status_enum(status_obj, span_attrs)
                tokens_in = _extract_int_attr(
                    raw_span_attrs,
                    "gen_ai.usage.input_tokens",
                    "gen_ai.usage.prompt_tokens",
                    "llm.token_count.prompt",
                )
                tokens_out = _extract_int_attr(
                    raw_span_attrs,
                    "gen_ai.usage.output_tokens",
                    "gen_ai.usage.completion_tokens",
                    "llm.token_count.completion",
                )
                classification_counts[role] = classification_counts.get(role, 0) + 1
                clean_title = scrub_otlp_text(
                    redactor,
                    _format_otlp_title(service_name, span_name, role, cls_info, span_attrs, status_obj),
                    namespace=scope, max_chars=256)
                node_type = role if role in ("tool_call", "thought_trace") else "memory"

                summary_parts = [
                    f"[OTLP:{role.upper()}] {service_name} :: {span_name} (status={status_msg})",
                ]
                for k, v in list(span_attrs.items())[:12]:
                    summary_parts.append(f"{k}={v}")
                joined = " | ".join(summary_parts)
                summary_text = scrub_otlp_text(redactor, joined, namespace=scope)

                session_id_val = f"otlp_trace_{trace_id[:16]}" if trace_id else None
                res = await cortex.remember(
                    text=summary_text,
                    epistemic_class=cls_info["epistemic_class"],
                    scope=scope,
                    agent_id=service_name,
                    session_id=session_id_val,
                    source_origin="otlp:traces",
                    metadata={
                        **({"tenant_id": tenant_id} if tenant_id else {}),
                        "otlp_type": "span",
                        "type": node_type,
                        "title": clean_title,
                        "role": role,
                        "step_kind": step_kind,
                        "start_time": start_time_iso,
                        "end_time": end_time_iso,
                        "duration_ms": duration_ms,
                        "status": span_status,
                        "tokens_in": tokens_in,
                        "tokens_out": tokens_out,
                        "telemetry_trust": "untrusted_otel_span",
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
                if store is not None and (hasattr(store, "insert_spans_batch") or hasattr(store, "insert_span")) and trace_id and span_id:
                    norm_trace = _normalize_otel_hex(trace_id, length=32)
                    norm_span = _normalize_otel_hex(span_id, length=16)
                    norm_parent = _normalize_otel_hex(parent_span_id, length=16) if parent_span_id else None
                    pending_spans.append({
                        "tenant_id": tenant_id,
                        "namespace_id": scope,
                        "trace_id": norm_trace,
                        "span_id": norm_span,
                        "parent_span_id": norm_parent,
                        "session_id": session_id_val,
                        "agent_id": service_name,
                        "step_kind": step_kind,
                        "name": clean_title,
                        "start_time": start_time_iso,
                        "end_time": end_time_iso,
                        "status": span_status,
                        "attributes": {
                            **span_attrs,
                            "cortex.raw_trace_id": trace_id,
                            "cortex.raw_span_id": span_id,
                            "cortex.raw_parent_span_id": parent_span_id,
                            "cortex.span_name": span_name,
                            "cortex.role": role,
                            "cortex.service_name": service_name,
                            "cortex.scope": scope,
                            "cortex.memory_id": mem_id,
                            "cortex.duration_ms": duration_ms,
                            "cortex.tokens_in": tokens_in,
                            "cortex.tokens_out": tokens_out,
                            "cortex.model": cls_info["model"],
                            "cortex.telemetry_trust": "untrusted_otel_span",
                        },
                    })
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

                        db_path = getattr(getattr(cortex, "store", None), "db_path", None) or "mongo"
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

    if pending_spans and store is not None:
        if hasattr(store, "insert_spans_batch"):
            store.insert_spans_batch(pending_spans)
        elif hasattr(store, "insert_span"):
            for sp_doc in pending_spans:
                store.insert_span(sp_doc)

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
    """Ingest OpenTelemetry OTLP/JSON `resourceLogs` into Super-Cortex memories and provenance chains.

    Log body, severity, service name and attributes are secrets+PII/PHI
    scrubbed before persistence/broadcast/backend forwarding.
    """
    _count_otlp_records(payload, "logs")
    if redactor is None:
        redactor = _get_default_redactor()
    resource_logs = payload.get("resourceLogs") or payload.get("resource_logs") or []
    ingested_count = 0
    memory_ids: list[str] = []
    ingested_events: list[dict[str, Any]] = []

    for rl in resource_logs:
        if not isinstance(rl, dict):
            continue
        res_attrs = _otlp_attributes_to_dict((rl.get("resource") or {}).get("attributes"))
        scope = str(res_attrs.get("cortex.scope") or default_scope)[:256]
        if tenant_id and not scope.startswith(f"tenant:{tenant_id}:"):
            scope = f"tenant:{tenant_id}:{scope}"
        service_name = scrub_otlp_text(
            redactor,
            res_attrs.get("service.name") or res_attrs.get("agent.id") or "otlp-logger",
            namespace=scope, max_chars=256,
        ) or "otlp-logger"
        scope_logs = rl.get("scopeLogs") or rl.get("scope_logs") or []

        for sl in scope_logs:
            if not isinstance(sl, dict):
                continue
            log_records = sl.get("logRecords") or sl.get("log_records") or []
            for lr in log_records:
                if not isinstance(lr, dict):
                    continue
                severity = scrub_otlp_text(
                    redactor, lr.get("severityText") or lr.get("severity_text") or "INFO",
                    namespace=scope, max_chars=64) or "INFO"
                body_raw = _extract_otlp_attr_value(lr.get("body") or {})
                if isinstance(body_raw, (dict, list)):
                    body_raw = _scrub_otlp_value(redactor, body_raw, namespace=scope, depth=0)
                    body_str = json.dumps(body_raw, default=str)
                else:
                    body_str = str(body_raw or "").strip()
                if not body_str:
                    continue
                body_str = scrub_otlp_text(redactor, body_str, namespace=scope)
                log_attrs = scrub_otlp_attributes(
                    redactor, _otlp_attributes_to_dict(lr.get("attributes")),
                    namespace=scope)
                trace_id = scrub_otlp_text(
                    redactor, lr.get("traceId") or lr.get("trace_id") or "",
                    namespace=scope, max_chars=128)

                raw_text = f"[OTLP Log:{severity}] {service_name}: {body_str}"
                text = scrub_otlp_text(redactor, raw_text, namespace=scope)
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
                        "title": scrub_otlp_text(
                            redactor, f"{service_name}: {body_str[:80]}",
                            namespace=scope, max_chars=256),
                        "service_name": service_name,
                        "severity": severity,
                        "trace_id": trace_id,
                        "attributes": log_attrs,
                    },
                )
                ingested_count += 1
                if res.get("memory_id"):
                    memory_ids.append(res["memory_id"])
                ingested_events.append({
                    "memory_id": res.get("memory_id"),
                    "title": scrub_otlp_text(
                        redactor, f"{service_name}: {body_str[:80]}",
                        namespace=scope, max_chars=256),
                    "role": "log",
                    "service_name": service_name,
                    "scope": scope,
                    "decision": "ALLOW",
                })

    return {
        "status": "ok",
        "ingested_logs": ingested_count,
        "events": ingested_events,
        "memory_ids": memory_ids,
    }
