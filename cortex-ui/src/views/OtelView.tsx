import { useCallback, useEffect, useState } from "react";
import { Copy, Play, RefreshCw, Search, ShieldAlert } from "lucide-react";
import { api } from "../lib/api";
import type { LiveEventItem } from "../lib/realtime";
import {
  STEP_KINDS,
  STEP_KIND_COLORS,
  type OtelLogEntry,
  type OtelServiceStat,
  type OtelSpan,
  type OtelTraceDetailResponse,
  type OtelTracesResponse,
} from "../lib/types";

interface Props {
  scope: string;
  initialTraceId: string | null;
  liveEvents: LiveEventItem[];
  onOpenMemoryInGraph: (memoryId: string) => void;
}

export function OtelView({ scope, initialTraceId, liveEvents, onOpenMemoryInGraph }: Props) {
  const [tab, setTab] = useState<"traces" | "logs" | "ingester">("traces");
  const [tracesData, setTracesData] = useState<OtelTracesResponse | null>(null);
  const [selectedTraceId, setSelectedTraceId] = useState<string | null>(initialTraceId);
  const [detail, setDetail] = useState<OtelTraceDetailResponse | null>(null);
  const [selectedSpan, setSelectedSpan] = useState<OtelSpan | null>(null);
  const [logs, setLogs] = useState<OtelLogEntry[]>([]);
  const [services, setServices] = useState<OtelServiceStat[]>([]);
  const [logServices, setLogServices] = useState<OtelServiceStat[]>([]);
  const [serviceFilter, setServiceFilter] = useState("");
  const [q, setQ] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [sendingSample, setSendingSample] = useState(false);
  const [sampleMsg, setSampleMsg] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);

  const loadTraces = useCallback(async () => {
    try {
      const res = await api.otelTraces({
        scope: scope === "all" ? undefined : scope,
        agent_id: serviceFilter || undefined,
        step_kind: kindFilter || undefined,
        status: statusFilter || undefined,
        q: q || undefined,
        limit: 80,
      });
      setTracesData(res);
      if (Array.isArray(res.services)) setServices(res.services);
      const stillExists = selectedTraceId && res.traces.some((t) => t.trace_id === selectedTraceId);
      if (!stillExists) {
        setSelectedTraceId(res.traces.length > 0 ? res.traces[0].trace_id : null);
      }
    } catch {
      // handled gracefully by shell
    }
  }, [scope, serviceFilter, kindFilter, statusFilter, q, selectedTraceId]);

  const loadLogs = useCallback(async () => {
    try {
      const res = await api.otelLogs({
        scope: scope === "all" ? undefined : scope,
        service: serviceFilter || undefined,
        q: q || undefined,
        limit: 120,
      });
      setLogs(res.logs || []);
      if (Array.isArray(res.services)) setLogServices(res.services);
    } catch {
      setLogs([]);
    }
  }, [scope, serviceFilter, q]);

  useEffect(() => {
    loadTraces();
  }, [loadTraces]);

  useEffect(() => {
    if (tab === "logs") loadLogs();
  }, [tab, loadLogs]);

  useEffect(() => {
    if (initialTraceId) {
      setSelectedTraceId(initialTraceId);
      setTab("traces");
    }
  }, [initialTraceId]);

  useEffect(() => {
    if (!selectedTraceId) {
      setDetail(null);
      setSelectedSpan(null);
      return;
    }
    api.otelTraceDetail(selectedTraceId)
      .then((d) => {
        setDetail(d);
        setSelectedSpan(d.spans[0] || null);
      })
      .catch(() => {
        setDetail(null);
        setSelectedSpan(null);
      });
  }, [selectedTraceId]);

  const sendSample = async () => {
    setSendingSample(true);
    setSampleMsg(null);
    try {
      const res = await api.sendSampleOtelTrace(scope === "all" ? "shared" : scope);
      setSampleMsg(`Ingested ${String(res.ingested_spans ?? 0)} spans into MongoDB spans + memories.`);
      await loadTraces();
      setTab("traces");
    } catch (e) {
      setSampleMsg(e instanceof Error ? e.message : "Failed to send sample trace");
    } finally {
      setSendingSample(false);
    }
  };

  const copyText = (key: string, text: string) => {
    navigator.clipboard?.writeText(text).catch(() => {});
    setCopied(key);
    setTimeout(() => setCopied(null), 1500);
  };

  const sum = tracesData?.summary;
  const errRate = sum && sum.total_spans > 0 ? ((sum.error_spans / sum.total_spans) * 100).toFixed(1) : "0.0";

  const origin = typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:10000";
  const collectorYaml = `exporters:\n  otlphttp/cortex:\n    endpoint: ${origin}\n    headers:\n      Authorization: "Bearer sc_live_..."\nservice:\n  pipelines:\n    traces:\n      exporters: [otlphttp/cortex]\n    logs:\n      exporters: [otlphttp/cortex]`;
  const curlSnippet = `curl -X POST ${origin}/v1/traces \\\n  -H "Content-Type: application/json" \\\n  -d '{"resourceSpans":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":"my-agent"}}]},"scopeSpans":[{"spans":[{"traceId":"0123456789abcdef0123456789abcdef","spanId":"0123456789abcdef","name":"tool.lookup"}]}]}]}'`;

  return (
    <div className="view-scroll">
      {/* Header + trust notice */}
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 660 }}>OTEL Observatory</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            GenAI traces, v0.7 <span className="mono">xb:StepKind</span> waterfalls, correlated logs &amp; live OTLP ingester
          </div>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <div className="tabs-bar">
            <button className={`tab-btn ${tab === "traces" ? "active" : ""}`} onClick={() => setTab("traces")}>
              Traces &amp; Waterfall
            </button>
            <button className={`tab-btn ${tab === "logs" ? "active" : ""}`} onClick={() => setTab("logs")}>
              Correlated Logs
            </button>
            <button className={`tab-btn ${tab === "ingester" ? "active" : ""}`} onClick={() => setTab("ingester")}>
              Ingester &amp; Live Feed
            </button>
          </div>
          <button className="btn btn-sm btn-primary" onClick={sendSample} disabled={sendingSample}>
            <Play size={12} /> {sendingSample ? "Sending…" : "Send Sample OTLP Trace"}
          </button>
          <button className="btn btn-sm" onClick={() => (tab === "logs" ? loadLogs() : loadTraces())}>
            <RefreshCw size={12} />
          </button>
        </div>
      </div>

      {sampleMsg && (
        <div className="badge badge-ok" style={{ width: "fit-content", padding: "5px 10px" }}>{sampleMsg}</div>
      )}

      <div className="badge badge-untrusted" style={{ width: "fit-content", padding: "5px 10px", whiteSpace: "normal" }}>
        <ShieldAlert size={13} /> v0.7 ontology invariant: <span className="mono">xb:OtelSpan</span> attributes are untrusted observability telemetry — disjoint from signed <span className="mono">xb:ExecutionSpan</span> evidence.
      </div>

      {/* KPI Ribbon */}
      <div className="kpi-grid">
        <div className="kpi-card">
          <span className="section-label">Traces</span>
          <span className="kpi-value">{sum?.total_traces ?? 0}</span>
          <span className="kpi-sub">Grouped by trace_id</span>
        </div>
        <div className="kpi-card">
          <span className="section-label">Spans (xb:OtelSpan)</span>
          <span className="kpi-value">{sum?.total_spans ?? 0}</span>
          <span className="kpi-sub">MongoDB spans + memories</span>
        </div>
        <div className="kpi-card">
          <span className="section-label">Error Rate</span>
          <span className="kpi-value" style={{ color: Number(errRate) > 0 ? "#fca5a5" : "var(--ok)" }}>{errRate}%</span>
          <span className="kpi-sub">{sum?.error_spans ?? 0} error spans</span>
        </div>
        <div className="kpi-card">
          <span className="section-label">Avg Duration</span>
          <span className="kpi-value">{sum?.avg_duration_ms ?? 0}ms</span>
          <span className="kpi-sub">Trace end-to-end</span>
        </div>
        <div className="kpi-card">
          <span className="section-label">Linked Memories</span>
          <span className="kpi-value">{sum?.linked_memories ?? 0}</span>
          <span className="kpi-sub">Correlated MemoryRecords</span>
        </div>
      </div>

      {(services.length > 0 || logServices.length > 0) && tab !== "ingester" && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
          <span className="section-label" style={{ marginRight: 2 }}>Service:</span>
          <button
            className={`btn btn-sm ${serviceFilter === "" ? "btn-primary" : ""}`}
            style={{ padding: "2px 8px", fontSize: 11 }}
            onClick={() => setServiceFilter("")}
          >
            All ({(tab === "logs" ? logServices : services).reduce((acc, s) => acc + s.span_count, 0)})
          </button>
          {(tab === "logs" ? logServices : services).map((svc) => (
            <button
              key={svc.service_name}
              className={`btn btn-sm mono ${serviceFilter === svc.service_name ? "btn-primary" : ""}`}
              style={{ padding: "2px 8px", fontSize: 11 }}
              onClick={() => setServiceFilter(serviceFilter === svc.service_name ? "" : svc.service_name)}
              title={`Latest: ${svc.latest_at || "unknown"}`}
            >
              {svc.service_name} ({svc.span_count})
            </button>
          ))}
        </div>
      )}

      {tab === "traces" && (
        <>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
            <div style={{ position: "relative" }}>
              <Search size={13} style={{ position: "absolute", left: 9, top: 8, color: "var(--text-dim)" }} />
              <input
                className="input"
                style={{ paddingLeft: 28, width: 240 }}
                placeholder="Search trace, span, service, model…"
                value={q}
                onChange={(e) => setQ(e.target.value)}
              />
            </div>
            <select
              className="select mono"
              aria-label="Filter by service"
              value={serviceFilter}
              onChange={(e) => setServiceFilter(e.target.value)}
            >
              <option value="">Service: All</option>
              {services.map((svc) => (
                <option key={svc.service_name} value={svc.service_name}>
                  {svc.service_name} ({svc.span_count})
                </option>
              ))}
            </select>
            <select className="select" value={kindFilter} onChange={(e) => setKindFilter(e.target.value)}>
              <option value="">StepKind: All (v0.7)</option>
              {STEP_KINDS.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
            <select className="select" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
              <option value="">Status: All</option>
              <option value="ok">ok</option>
              <option value="error">error</option>
              <option value="unset">unset</option>
            </select>
          </div>

          <div className="otel-split">
            {/* Trace list */}
            <div className="panel" style={{ overflowY: "auto", maxHeight: 580 }}>
              {(tracesData?.traces || []).length === 0 ? (
                <div style={{ padding: 24, color: "var(--text-muted)", textAlign: "center" }}>
                  No OTLP traces yet. Click <strong>Send Sample OTLP Trace</strong> above to populate MongoDB <span className="mono">spans</span>.
                </div>
              ) : (
                tracesData!.traces.map((tr) => (
                  <div
                    key={tr.trace_id}
                    className={`trace-item ${selectedTraceId === tr.trace_id ? "active" : ""}`}
                    onClick={() => setSelectedTraceId(tr.trace_id)}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                      <span style={{ fontWeight: 600, color: "var(--text-primary)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                        {tr.root_span_name}
                      </span>
                      <span className={`badge ${tr.status === "error" ? "badge-err" : "badge-ok"}`}>
                        {tr.status}
                      </span>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11, color: "var(--text-muted)" }}>
                      <span>{tr.service_name}</span>
                      <span className="mono">{tr.duration_ms}ms · {tr.span_count} spans</span>
                    </div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                      {Object.entries(tr.step_kinds).map(([sk, cnt]) => (
                        <span
                          key={sk}
                          className="badge mono"
                          style={{
                            fontSize: 10,
                            borderColor: STEP_KIND_COLORS[sk as keyof typeof STEP_KIND_COLORS] || "#64748b",
                          }}
                        >
                          {sk}:{cnt}
                        </span>
                      ))}
                      {tr.policy_verdict !== "ALLOW" && (
                        <span className="badge badge-warn">{tr.policy_verdict}</span>
                      )}
                    </div>
                  </div>
                ))
              )}
            </div>

            {/* Waterfall + span drawer */}
            <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 12, overflow: "hidden" }}>
              {!detail ? (
                <div style={{ padding: 30, color: "var(--text-muted)", textAlign: "center" }}>
                  Select a trace to inspect its v0.7 span waterfall.
                </div>
              ) : (
                <>
                  <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <div>
                      <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>trace_id: {detail.trace_id}</div>
                      <div style={{ fontSize: 14, fontWeight: 650 }}>
                        {detail.span_count} spans · {detail.duration_ms}ms total
                      </div>
                    </div>
                    <span className="badge badge-untrusted">untrusted telemetry</span>
                  </div>

                  <div className="otel-waterfall-split">
                    {/* Waterfall bars */}
                    <div style={{ display: "flex", flexDirection: "column", gap: 6, overflowY: "auto", maxHeight: 480 }}>
                      {detail.spans.map((sp) => {
                        const offsetPct = Math.min(96, ((sp.start_offset_ms || 0) / Math.max(detail.duration_ms, 1)) * 100);
                        const widthPct = Math.max(3, ((sp.duration_ms || 1) / Math.max(detail.duration_ms, 1)) * 100);
                        const color = STEP_KIND_COLORS[sp.step_kind] || "#64748b";
                        const isSel = selectedSpan?.span_id === sp.span_id;
                        return (
                          <div
                            key={sp.span_id}
                            onClick={() => setSelectedSpan(sp)}
                            style={{
                              padding: "7px 9px",
                              borderRadius: 7,
                              cursor: "pointer",
                              border: `1px solid ${isSel ? "var(--accent)" : "var(--border-subtle)"}`,
                              background: isSel ? "rgba(56,189,248,0.1)" : "rgba(12,18,32,0.7)",
                              marginLeft: sp.parent_span_id ? 14 : 0,
                            }}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 5 }}>
                              <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                                <span className="badge" style={{ borderColor: color, color, fontSize: 10 }}>{sp.step_kind}</span>
                                <span style={{ fontWeight: 550, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                  {sp.name}
                                </span>
                              </div>
                              <span className="mono" style={{ fontSize: 11, color: sp.status === "error" ? "#fca5a5" : "var(--text-muted)" }}>
                                {sp.duration_ms}ms
                              </span>
                            </div>
                            <div style={{ position: "relative", height: 7, borderRadius: 99, background: "rgba(148,163,184,0.1)", overflow: "hidden" }}>
                              <div
                                style={{
                                  position: "absolute",
                                  left: `${offsetPct}%`,
                                  width: `${Math.min(100 - offsetPct, widthPct)}%`,
                                  top: 0,
                                  bottom: 0,
                                  borderRadius: 99,
                                  background: sp.status === "error" ? "#ef4444" : color,
                                }}
                              />
                            </div>
                          </div>
                        );
                      })}
                    </div>

                    {/* Span Inspector */}
                    <div className="panel" style={{ padding: 12, display: "flex", flexDirection: "column", gap: 10, maxHeight: 480, overflowY: "auto" }}>
                      {selectedSpan ? (
                        <>
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                            <span className="badge">{selectedSpan.step_kind}</span>
                            <span className={`badge ${selectedSpan.status === "error" ? "badge-err" : "badge-ok"}`}>{selectedSpan.status}</span>
                          </div>
                          <div style={{ fontWeight: 650, fontSize: 13 }}>{selectedSpan.name}</div>
                          <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)" }}>
                            span_id: {selectedSpan.span_id}
                            {selectedSpan.parent_span_id ? ` · parent: ${selectedSpan.parent_span_id}` : ""}
                          </div>
                          <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                            <span className="badge">source: {selectedSpan.source}</span>
                            <span className="badge">policy: {selectedSpan.policy_verdict}</span>
                            {selectedSpan.redacted && <span className="badge badge-warn">redacted</span>}
                          </div>
                          {(selectedSpan.tokens_in > 0 || selectedSpan.tokens_out > 0 || selectedSpan.model) && (
                            <div className="panel" style={{ padding: 8, fontSize: 11 }}>
                              {selectedSpan.model && <div>model: <span className="mono">{selectedSpan.model}</span></div>}
                              <div className="mono">tokens: {selectedSpan.tokens_in} in / {selectedSpan.tokens_out} out</div>
                            </div>
                          )}
                          {selectedSpan.linked_memory_id && (
                            <button
                              className="btn btn-sm btn-primary"
                              onClick={() => onOpenMemoryInGraph(selectedSpan.linked_memory_id!)}
                            >
                              Jump to Memory in 3D Graph
                            </button>
                          )}
                          <div>
                            <div className="section-label" style={{ marginBottom: 4 }}>Attributes (Scrubbed)</div>
                            <pre
                              className="mono"
                              style={{
                                margin: 0,
                                padding: 8,
                                borderRadius: 6,
                                background: "rgba(4,7,13,0.9)",
                                fontSize: 10.5,
                                overflowX: "auto",
                                maxHeight: 210,
                                color: "var(--text-secondary)",
                              }}
                            >
                              {JSON.stringify(selectedSpan.attributes || {}, null, 2)}
                            </pre>
                          </div>
                        </>
                      ) : (
                        <div style={{ color: "var(--text-muted)" }}>Click a span bar to inspect details.</div>
                      )}
                    </div>
                  </div>
                </>
              )}
            </div>
          </div>
        </>
      )}

      {tab === "logs" && (
        <div className="data-table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>Time</th>
                <th>Severity</th>
                <th>Service</th>
                <th>Trace ID</th>
                <th>Body</th>
              </tr>
            </thead>
            <tbody>
              {logs.length === 0 ? (
                <tr>
                  <td colSpan={5} style={{ textAlign: "center", padding: 24, color: "var(--text-muted)" }}>
                    No OTLP logs found in MongoDB.
                  </td>
                </tr>
              ) : (
                logs.map((lg) => (
                  <tr key={lg.id}>
                    <td className="mono" style={{ fontSize: 11, whiteSpace: "nowrap" }}>{lg.timestamp}</td>
                    <td>
                      <span className={`badge ${lg.severity === "ERROR" ? "badge-err" : lg.severity === "WARN" ? "badge-warn" : "badge-info"}`}>
                        {lg.severity}
                      </span>
                    </td>
                    <td className="mono" style={{ fontSize: 11 }}>{lg.service_name}</td>
                    <td>
                      {lg.trace_id ? (
                        <button
                          className="btn btn-ghost btn-sm mono"
                          onClick={() => {
                            setSelectedTraceId(lg.trace_id);
                            setTab("traces");
                          }}
                        >
                          {lg.trace_id.slice(0, 12)}…
                        </button>
                      ) : "—"}
                    </td>
                    <td style={{ maxWidth: 520, wordBreak: "break-word" }}>{lg.body}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {tab === "ingester" && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 12 }}>
            <div className="section-label">OTLP / HTTP Endpoints</div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {["/v1/traces", "/v1/logs", "/api/otel/ingest"].map((ep) => (
                <div key={ep} className="panel" style={{ padding: "8px 10px", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="mono" style={{ fontSize: 12 }}>POST {origin}{ep}</span>
                  <button className="btn btn-sm" onClick={() => copyText(ep, `${origin}${ep}`)}>
                    <Copy size={11} /> {copied === ep ? "Copied" : "Copy"}
                  </button>
                </div>
              ))}
            </div>
            <div>
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
                <span className="section-label">Collector YAML</span>
                <button className="btn btn-ghost btn-sm" onClick={() => copyText("yaml", collectorYaml)}>
                  {copied === "yaml" ? "Copied" : "Copy"}
                </button>
              </div>
              <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 11, overflowX: "auto" }}>{collectorYaml}</pre>
            </div>
            <div>
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
                <span className="section-label">cURL Quick Probe</span>
                <button className="btn btn-ghost btn-sm" onClick={() => copyText("curl", curlSnippet)}>
                  {copied === "curl" ? "Copied" : "Copy"}
                </button>
              </div>
              <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 11, overflowX: "auto" }}>{curlSnippet}</pre>
            </div>
          </div>

          <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
            <div className="section-label">Live SSE Stream ({liveEvents.length})</div>
            <div style={{ overflowY: "auto", maxHeight: 420, display: "flex", flexDirection: "column", gap: 6 }}>
              {liveEvents.length === 0 ? (
                <div style={{ color: "var(--text-muted)", fontSize: 12, padding: 16 }}>
                  Listening on <span className="mono">/api/events/live</span>… Send a sample OTLP trace to watch live telemetry arrive.
                </div>
              ) : (
                liveEvents.map((ev) => (
                  <div key={ev.id} className="panel" style={{ padding: 8, fontSize: 11 }}>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span className="badge badge-info">{ev.type}</span>
                      <span className="mono" style={{ color: "var(--text-dim)" }}>{ev.timestamp.slice(11, 19)}</span>
                    </div>
                    <div className="mono" style={{ marginTop: 4, color: "var(--text-secondary)", overflow: "hidden", textOverflow: "ellipsis" }}>
                      {JSON.stringify(ev.data).slice(0, 140)}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
