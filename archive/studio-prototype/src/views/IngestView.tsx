import { useMemo, useState } from 'react';
import { Badge, EmptyState, Panel, TableWrap } from '../components';
import type { ViewKey } from '../App';

type SnippetTab = 'python' | 'typescript' | 'go' | 'collector';

const PYTHON = `# Agent harness → Super-Cortex (OTLP/HTTP, JSON)
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(
    OTLPSpanExporter(
        endpoint="https://cortex-managed-pilot.onrender.com/v1/traces",
        headers={
            "Authorization": "Bearer <tenant-api-key>",
            "X-Cortex-Namespace": "agent:claude",
        },
    )
))
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("my-agent")
with tracer.start_as_current_span("chat gpt-5") as span:
    span.set_attribute("gen_ai.operation.name", "chat")
    span.set_attribute("gen_ai.request.model", "gpt-5")`;

const TYPESCRIPT = `// Agent harness → Super-Cortex (OTLP/HTTP, JSON)
import { NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { BatchSpanProcessor } from "@opentelemetry/sdk-trace-base";
import { trace } from "@opentelemetry/api";

const provider = new NodeTracerProvider();
provider.addSpanProcessor(new BatchSpanProcessor(new OTLPTraceExporter({
  url: "https://cortex-managed-pilot.onrender.com/v1/traces",
  headers: {
    Authorization: "Bearer <tenant-api-key>",
    "X-Cortex-Namespace": "agent:claude",
  },
})));
trace.setGlobalTracerProvider(provider);

const tracer = trace.getTracer("my-agent");
await tracer.startActiveSpan("tool.shell", async (span) => {
  span.setAttribute("gen_ai.tool.name", "shell");
  span.end();
});`;

const GO = `// Agent harness → Super-Cortex (OTLP/HTTP, JSON)
ctx := context.Background()
exporter, _ := otlptracehttp.New(ctx,
    otlptracehttp.WithEndpointURL("https://cortex-managed-pilot.onrender.com/v1/traces"),
    otlptracehttp.WithHeaders(map[string]string{
        "Authorization":      "Bearer <tenant-api-key>",
        "X-Cortex-Namespace": "agent:claude",
    }),
)
provider := sdktrace.NewTracerProvider(
    sdktrace.WithBatcher(exporter),
)
otel.SetTracerProvider(provider)`;

const COLLECTOR = `# otel-collector → Super-Cortex (fan memories into the graph)
receivers:
  otlp:
    protocols:
      http:
        endpoint: 0.0.0.0:4318

processors:
  batch: {}

exporters:
  otlphttp/cortex:
    endpoint: https://cortex-managed-pilot.onrender.com
    headers:
      Authorization: "Bearer <tenant-api-key>"
      X-Cortex-Namespace: "agent:claude"

service:
  pipelines:
    traces:  { receivers: [otlp], processors: [batch], exporters: [otlphttp/cortex] }
    logs:    { receivers: [otlp], processors: [batch], exporters: [otlphttp/cortex] }
    metrics: { receivers: [otlp], processors: [batch], exporters: [otlphttp/cortex] }`;

const SNIPPETS: Record<SnippetTab, string> = { python: PYTHON, typescript: TYPESCRIPT, go: GO, collector: COLLECTOR };

interface FeedRow {
  id: number;
  endpoint: string;
  records: string;
  outcome: 'accepted' | 'partial' | 'rejected';
  redactions: number;
  ms: number;
}

export default function IngestView({
  live,
  onTestTrace,
  onNavigate,
}: {
  live: boolean;
  onTestTrace: () => void;
  onNavigate: (v: ViewKey) => void;
}) {
  const [tab, setTab] = useState<SnippetTab>('python');
  const [tenant, setTenant] = useState('xibalba');
  const [namespace, setNamespace] = useState('agent:claude');
  const [apiKey, setApiKey] = useState('');
  const [copied, setCopied] = useState(false);
  const [testResult, setTestResult] = useState<string | null>(null);

  const recent: FeedRow[] = useMemo(
    () => [
      { id: 5, endpoint: '/v1/traces', records: '1 trace · 7 spans', outcome: 'accepted', redactions: 0, ms: 42 },
      { id: 4, endpoint: '/v1/logs', records: '3 log records', outcome: 'accepted', redactions: 1, ms: 18 },
      { id: 3, endpoint: '/v1/traces', records: '1 trace · 6 spans', outcome: 'accepted', redactions: 0, ms: 37 },
      { id: 2, endpoint: '/v1/traces', records: '20,004 spans (cap 20k)', outcome: 'rejected', redactions: 0, ms: 9 },
      { id: 1, endpoint: '/v1/logs', records: '1 log record', outcome: 'partial', redactions: 2, ms: 26 },
    ],
    [],
  );

  const headerPreview = useMemo(() => {
    const key = apiKey ? `Bearer ${apiKey.slice(0, 4)}••••••••` : 'Bearer <tenant-api-key>';
    return `Authorization: ${key}\nX-Cortex-Tenant: ${tenant || '<tenant>'}\nX-Cortex-Namespace: ${namespace || '<namespace>'}`;
  }, [apiKey, tenant, namespace]);

  const sendTest = () => {
    onTestTrace();
    setTestResult('Test trace accepted — 1 trace · 4 spans · deduped by (tenant, trace_id, span_id). Watch the Overview feed, then open Traces.');
  };

  const copySnippet = async () => {
    try {
      await navigator.clipboard.writeText(SNIPPETS[tab]);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>OTEL Ingester</h2>
          <p>One endpoint per signal, tenant-scoped, redaction-first. Point any OpenTelemetry SDK or Collector at Super-Cortex and spans become graph memories with full provenance. This console is the contract — the backend routes already exist for traces and logs.</p>
        </div>
        <div className="view-head-actions">
          <Badge tone={live ? 'ok' : 'warn'}>{live ? 'listening' : 'paused'}</Badge>
          <button type="button" className="btn btn-primary btn-sm" onClick={sendTest}>Send test trace</button>
        </div>
      </div>

      {testResult && (
        <div role="status" className="panel" style={{ borderColor: '#1d4d3a', padding: '10px 14px' }}>
          {testResult}{' '}
          <button type="button" className="btn-quiet btn-sm" onClick={() => onNavigate('traces')}>Open Traces →</button>
        </div>
      )}

      <div className="grid-cards">
        {[
          { path: '/v1/traces', note: 'OTLP JSON + Protobuf · GenAI classification · caps enforced pre-persist', tone: 'accepted' as const },
          { path: '/v1/logs', note: 'Log records correlated by trace_id into span events', tone: 'accepted' as const },
          { path: '/v1/metrics', note: 'New in wiring phase — designed payload, same auth + redaction path', tone: 'partial' as const },
          { path: '/api/otel/ingest', note: 'Alias of /v1/traces for harnesses with a fixed ingest URL', tone: 'accepted' as const },
        ].map((e) => (
          <div className="stat-card" key={e.path}>
            <div className="mono" style={{ fontWeight: 650 }}>{e.path}</div>
            <p style={{ margin: '6px 0 10px', color: 'var(--text-dim)', fontSize: 12.5 }}>{e.note}</p>
            <Badge tone={e.tone === 'accepted' ? 'ok' : 'warn'}>{e.tone === 'accepted' ? 'live' : 'wiring phase'}</Badge>
          </div>
        ))}
      </div>

      <div className="grid-2" style={{ alignItems: 'start' }}>
        <Panel title="SDK & Collector setup" subtitle="Pick your harness language — headers carry tenant + namespace on every export">
          <div className="tabs" role="tablist" aria-label="Setup snippets">
            {(Object.keys(SNIPPETS) as SnippetTab[]).map((t) => (
              <button key={t} type="button" role="tab" className="tab-btn" aria-selected={tab === t} onClick={() => setTab(t)}>
                {t === 'collector' ? 'Collector YAML' : t[0].toUpperCase() + t.slice(1)}
              </button>
            ))}
            <span style={{ flex: 1 }} />
            <button type="button" className="btn-quiet btn-sm" onClick={copySnippet}>{copied ? 'Copied ✓' : 'Copy'}</button>
          </div>
          <pre className="code" tabIndex={0} aria-label={`${tab} setup snippet`}>{SNIPPETS[tab]}</pre>
        </Panel>

        <div>
          <Panel title="Auth header builder" subtitle="Hosted mode is default-deny — every ingest resolves tenant from the authenticated identity">
            <div style={{ display: 'grid', gap: 10 }}>
              <label className="field"><span>Tenant</span><input type="text" value={tenant} onChange={(e) => setTenant(e.target.value)} /></label>
              <label className="field"><span>Namespace (agent scope)</span><input type="text" value={namespace} onChange={(e) => setNamespace(e.target.value)} /></label>
              <label className="field"><span>API key (masked preview only)</span><input type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="sk-tenant-…" autoComplete="off" /></label>
            </div>
            <pre className="code" style={{ marginTop: 12 }} aria-label="Header preview">{headerPreview}</pre>
            <p className="stat-hint" style={{ marginTop: 10 }}>Rate-limited per tenant (120 rpm default). Oversize or over-cap payloads are rejected before any persistence.</p>
          </Panel>

          <Panel title="Payload inspector" subtitle="Raw → post-redaction. Secrets never reach storage; pseudonyms are salted HMAC per namespace">
            <pre className="code" tabIndex={0} aria-label="Sample OTLP payload after redaction">
{`{
  "resourceSpans": [{
    "resource": { "attributes": [
      { "key": "service.name",  "value": { "stringValue": "my-agent" } },
      { "key": "agent.id",      "value": { "stringValue": "agent:claude" } }
    ]},
    "scopeSpans": [{ "spans": [{
      "traceId": "a3f9c1e07b2d…", "spanId": "s12",
      "name": "chat gpt-5", "kind": 1,
      "attributes": [
        { "key": "gen_ai.operation.name",
          "value": { "stringValue": "chat" } },
        { "key": "gen_ai.prompt.preview",
          "value": { "stringValue": `}<span className="redacted">‹redacted: secret-shaped›</span>{` }
        { "key": "tool.target",
          "value": { "stringValue": "src/main.ts" } }
      ]
    }]}]
  }]
}`}
            </pre>
          </Panel>
        </div>
      </div>

      <Panel title="Reference: LangSmith-style OTLP endpoint" subtitle="The contract Super-Cortex mirrors — one OTLP/HTTP endpoint per signal, API-key header, project/namespace tagging via resource attributes. Inspiration only: no data leaves to LangSmith.">
        <pre className="code" tabIndex={0} aria-label="LangSmith OTLP endpoint reference compared with Super-Cortex">{`# Reference (LangSmith)
POST https://api.smith.langchain.com/otel/v1/traces
  Content-Type: application/json
  x-api-key: ls__<api-key>
  Langsmith-Project: <project-name>

# Super-Cortex equivalent (this console)
POST https://cortex-managed-pilot.onrender.com/v1/traces
  Authorization: Bearer <tenant-api-key>
  X-Cortex-Namespace: agent:<harness-id>
  # spans classified GenAI → graph memories, redacted pre-persist`}</pre>
        <p className="stat-hint" style={{ marginTop: 10 }}>
          Same move, memory-native backend: LangSmith stores runs for tracing; Super-Cortex additionally promotes every
          span into the bitemporal graph with provenance, so a run's Inputs/Outputs link straight to the memories they created.
        </p>
      </Panel>

      <Panel title="Recent ingests" subtitle="Accept · partial (some groups rejected at cap) · reject — every outcome auditable in the ledger">
        <TableWrap caption="Recent ingest requests">
          <thead><tr><th scope="col">Endpoint</th><th scope="col">Records</th><th scope="col">Outcome</th><th scope="col">Redactions</th><th scope="col">Latency</th></tr></thead>
          <tbody>
            {recent.map((r) => (
              <tr key={r.id}>
                <td data-label="Endpoint" className="mono">{r.endpoint}</td>
                <td data-label="Records">{r.records}</td>
                <td data-label="Outcome"><Badge tone={r.outcome === 'accepted' ? 'ok' : r.outcome === 'partial' ? 'warn' : 'err'}>{r.outcome}</Badge></td>
                <td data-label="Redactions" className="mono">{r.redactions}</td>
                <td data-label="Latency" className="mono">{r.ms}ms</td>
              </tr>
            ))}
          </tbody>
        </TableWrap>
        {recent.length === 0 && <EmptyState title="No ingests yet" body="Send a test trace to see the first accepted payload land." />}
      </Panel>
    </div>
  );
}
