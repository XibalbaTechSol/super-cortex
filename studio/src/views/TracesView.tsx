import { useMemo, useState } from 'react';
import type { Dataset, Span, TraceSummary } from '../types';
import { Badge, EmptyState, TableWrap, fmtMs, fmtUsd } from '../components';

function depthOf(span: Span, byId: Map<string, Span>): number {
  let d = 0;
  let cur: Span | undefined = span;
  const seen = new Set<string>();
  while (cur?.parentId && !seen.has(cur.id)) {
    seen.add(cur.id);
    d += 1;
    cur = byId.get(cur.parentId);
  }
  return d;
}

const KIND_TONE: Record<Span['kind'], 'agent' | 'llm' | 'tool' | 'retr' | 'neutral'> = {
  agent: 'agent', llm: 'llm', tool: 'tool', retrieval: 'retr', internal: 'neutral',
};

export default function TracesView({
  data,
  selectedTraceId,
  onSelectTrace,
}: {
  data: Dataset;
  selectedTraceId: string | null;
  onSelectTrace: (id: string | null) => void;
}) {
  const [query, setQuery] = useState('');
  const [agent, setAgent] = useState('all');
  const [status, setStatus] = useState('all');
  const [selectedSpanId, setSelectedSpanId] = useState<string | null>(null);

  const traces = useMemo(() => {
    const q = query.trim().toLowerCase();
    return data.traces.filter((t) => {
      if (agent !== 'all' && t.agent !== agent) return false;
      if (status === 'error' && t.errorCount === 0) return false;
      if (status === 'ok' && t.errorCount > 0) return false;
      if (q && !`${t.id} ${t.rootName} ${t.agent} ${t.service}`.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [data, query, agent, status]);

  const trace: TraceSummary | undefined = data.traces.find((t) => t.id === selectedTraceId) ?? traces[0];
  const spanById = useMemo(() => new Map((trace?.spans ?? []).map((s) => [s.id, s])), [trace]);
  const selectedSpan = trace?.spans.find((s) => s.id === selectedSpanId) ?? trace?.spans.find((s) => s.status === 'error') ?? trace?.spans[0];

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>Traces</h2>
          <p>OTLP spans classified with OpenTelemetry GenAI semantics — agent, LLM, tool, retrieval. Error spans expand first; every span links back to the memories it touched.</p>
        </div>
      </div>

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 14 }} role="search">
        <input type="search" placeholder="Search trace id, name, service…" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Search traces" style={{ minWidth: 260 }} />
        <select value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Filter by agent">
          <option value="all">All agents</option>
          {data.agents.map((a) => <option key={a} value={a}>{a}</option>)}
        </select>
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Filter by status">
          <option value="all">Any status</option>
          <option value="ok">No errors</option>
          <option value="error">Has errors</option>
        </select>
        <Badge>{traces.length} traces</Badge>
      </div>

      {traces.length === 0 ? (
        <EmptyState
          title="No traces match"
          body="Try clearing the search or status filter — or send a test trace from the OTEL Ingester console to see one land here live."
          action={<button type="button" className="btn btn-sm" onClick={() => { setQuery(''); setAgent('all'); setStatus('all'); }}>Clear filters</button>}
        />
      ) : (
        <div className="split-list">
          <div>
            <TableWrap caption="Traces">
              <thead><tr><th scope="col">Trace</th><th scope="col">Agent</th><th scope="col">Started</th><th scope="col">Duration</th><th scope="col">Tokens</th><th scope="col">Cost</th><th scope="col">Status</th></tr></thead>
              <tbody>
                {traces.map((t) => (
                  <tr key={t.id} className={trace?.id === t.id ? 'row-selected' : undefined}>
                    <td data-label="Trace"><button type="button" className="btn-quiet btn-sm" onClick={() => { onSelectTrace(t.id); setSelectedSpanId(null); }}><span className="mono">{t.id.slice(0, 8)}…</span> {t.rootName.replace('agent.run — ', '')}</button></td>
                    <td data-label="Agent">{t.agent}</td>
                    <td data-label="Started" className="mono">{t.startedAt}</td>
                    <td data-label="Duration" className="mono">{fmtMs(t.durationMs)}</td>
                    <td data-label="Tokens" className="mono">{(t.tokensIn + t.tokensOut).toLocaleString()}</td>
                    <td data-label="Cost" className="mono">{fmtUsd(t.costUsd)}</td>
                    <td data-label="Status">{t.errorCount ? <Badge tone="err">{t.errorCount} err</Badge> : <Badge tone="ok">ok</Badge>}</td>
                  </tr>
                ))}
              </tbody>
            </TableWrap>

            {trace && (
              <section className="panel" style={{ marginTop: 14 }} aria-label="Trace waterfall">
                <div className="panel-head">
                  <div>
                    <h2>Waterfall · <span className="mono">{trace.id.slice(0, 12)}…</span></h2>
                    <p>{trace.rootName} · {trace.service} · {trace.spanCount} spans · {fmtMs(trace.durationMs)} total</p>
                  </div>
                  <Badge tone={trace.errorCount ? 'err' : 'ok'}>{trace.errorCount ? `${trace.errorCount} errors` : 'clean'}</Badge>
                </div>
                <div className="waterfall" role="list" aria-label="Spans in time order">
                  {trace.spans.map((s) => {
                    const depth = depthOf(s, spanById);
                    const left = Math.max(0, (s.startOffsetMs / trace.durationMs) * 100);
                    const width = Math.max(0.6, (s.durationMs / trace.durationMs) * 100);
                    return (
                      <button
                        key={s.id}
                        type="button"
                        role="listitem"
                        className="wf-row"
                        aria-current={selectedSpan?.id === s.id}
                        aria-label={`${s.name}, ${s.kind}, ${fmtMs(s.durationMs)}${s.status === 'error' ? ', error' : ''}`}
                        onClick={() => setSelectedSpanId(s.id)}
                      >
                        <span className="wf-name" style={{ paddingLeft: depth * 14 }}>
                          <Badge tone={KIND_TONE[s.kind]}>{s.kind}</Badge>
                          <span>{s.name}</span>
                        </span>
                        <span className="wf-track" aria-hidden="true">
                          <span className={`wf-bar kind-${s.kind}${s.status === 'error' ? ' is-error' : ''}`} style={{ left: `${left}%`, width: `${width}%` }} />
                        </span>
                        <span className="wf-dur">{fmtMs(s.durationMs)}</span>
                      </button>
                    );
                  })}
                </div>
              </section>
            )}
          </div>

          <aside className="panel" aria-label="Span detail" style={{ position: 'sticky', top: 0 }}>
            {!selectedSpan ? (
              <EmptyState title="Select a span" body="Pick a span in the waterfall to see its GenAI attributes, token usage and linked memories." />
            ) : (
              <>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                  <Badge tone={KIND_TONE[selectedSpan.kind]}>{selectedSpan.kind}</Badge>
                  {selectedSpan.status === 'error' ? <Badge tone="err">error</Badge> : <Badge tone="ok">ok</Badge>}
                  {selectedSpan.model && <Badge tone="llm">{selectedSpan.model}</Badge>}
                </div>
                <h2 style={{ margin: '0 0 10px', fontSize: 15 }}>{selectedSpan.name}</h2>
                <dl className="kv">
                  <dt>Span id</dt><dd className="mono">{selectedSpan.id}</dd>
                  <dt>Trace id</dt><dd className="mono">{selectedSpan.traceId.slice(0, 16)}…</dd>
                  <dt>Service</dt><dd>{selectedSpan.service}</dd>
                  <dt>Duration</dt><dd className="mono">{fmtMs(selectedSpan.durationMs)}</dd>
                  {selectedSpan.toolName && <><dt>Tool</dt><dd className="mono">{selectedSpan.toolName}</dd></>}
                  {selectedSpan.tokensIn != null && (
                    <>
                      <dt>Tokens in/out</dt>
                      <dd className="mono">{selectedSpan.tokensIn.toLocaleString()} / {selectedSpan.tokensOut?.toLocaleString()}</dd>
                    </>
                  )}
                  {selectedSpan.costUsd != null && <><dt>Cost</dt><dd className="mono">{fmtUsd(selectedSpan.costUsd)}</dd></>}
                  <dt>Linked memories</dt>
                  <dd>{selectedSpan.memoryIds.length ? selectedSpan.memoryIds.map((m) => <Badge key={m}>{m}</Badge>) : <span className="stat-hint">none</span>}</dd>
                </dl>
                <h3 style={{ fontSize: 12.5, margin: '16px 0 6px' }}>Attributes (post-redaction)</h3>
                <TableWrap caption={`Attributes of ${selectedSpan.name}`}>
                  <thead><tr><th scope="col">Key</th><th scope="col">Value</th></tr></thead>
                  <tbody>
                    {Object.entries(selectedSpan.attributes).map(([k, v]) => (
                      <tr key={k}><td data-label="Key" className="mono">{k}</td><td data-label="Value" className="mono">{v}</td></tr>
                    ))}
                  </tbody>
                </TableWrap>
                <p className="stat-hint" style={{ marginTop: 10 }}>Secrets and PII are scrubbed before persistence — pseudonyms are deterministic per namespace (salted HMAC).</p>
              </>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}
