import { useMemo, useState } from 'react';
import type { Dataset, Span, TraceSummary } from '../types';
import { Badge, EmptyState, TableWrap, fmtMs, fmtUsd } from '../components';

// LangSmith-inspired runs UX (prototype): hierarchical run tree with
// expand/collapse, run-type badges (CHAIN/LLM/TOOL/RETRIEVER), inline
// duration bars, and a run-detail panel with Inputs/Outputs JSON —
// mirroring LangSmith's trace view, backed by Super-Cortex OTLP spans.

const KIND_TONE: Record<Span['kind'], 'agent' | 'llm' | 'tool' | 'retr' | 'neutral'> = {
  agent: 'agent', llm: 'llm', tool: 'tool', retrieval: 'retr', internal: 'neutral',
};

const KIND_LABEL: Record<Span['kind'], string> = {
  agent: 'CHAIN', llm: 'LLM', tool: 'TOOL', retrieval: 'RETRIEVER', internal: 'RUN',
};

const KIND_FILTERS: Array<{ key: Span['kind'] | 'all'; label: string }> = [
  { key: 'all', label: 'All run types' },
  { key: 'agent', label: 'Chain' },
  { key: 'llm', label: 'LLM' },
  { key: 'tool', label: 'Tool' },
  { key: 'retrieval', label: 'Retriever' },
];

/** Synthetic Inputs/Outputs per run type (wired build: real span attributes + events). */
function ioFor(span: Span, trace: TraceSummary): { inputs: unknown; outputs: unknown } {
  switch (span.kind) {
    case 'llm':
      return {
        inputs: {
          model: span.model ?? span.attributes['gen_ai.request.model'] ?? 'unknown',
          messages: [
            { role: 'system', content: 'You are a Super-Cortex agent. Quote sources verbatim.' },
            { role: 'user', content: span.attributes['gen_ai.prompt.preview'] ?? `Task: ${trace.rootName}` },
          ],
          temperature: 0.2,
        },
        outputs: {
          choices: [{ message: { role: 'assistant', content: 'Planned next step from traced context…' } }],
          usage: { input_tokens: span.tokensIn ?? 0, output_tokens: span.tokensOut ?? 0 },
        },
      };
    case 'tool':
      return {
        inputs: {
          tool: span.toolName ?? span.name.replace('tool.', ''),
          arguments: { target: span.attributes['tool.target'] ?? span.attributes['gen_ai.tool.name'] ?? '' },
        },
        outputs:
          span.status === 'error'
            ? { status: 'error', error_type: span.attributes['error.type'] ?? 'error', exit_code: 1 }
            : { status: 'ok', exit_code: 0, duration_ms: Math.round(span.durationMs) },
      };
    case 'retrieval':
      return {
        inputs: { query: span.attributes['retrieval.query'] ?? '', top_k: Number(span.attributes['retrieval.top_k'] ?? 8) },
        outputs: { documents: span.memoryIds, count: span.memoryIds.length },
      };
    case 'agent':
      return {
        inputs: { task: trace.rootName, agent_id: trace.agent },
        outputs: {
          status: span.status === 'error' ? 'error' : 'completed',
          spans: trace.spanCount,
          memories_written: [...new Set(trace.spans.flatMap((s) => s.memoryIds))].length,
        },
      };
    default:
      return {
        inputs: { operation: span.name, namespace: span.attributes['memory.namespace'] ?? trace.agent },
        outputs: { memories: span.memoryIds, chain: span.attributes['memory.chain'] ?? 'verified' },
      };
  }
}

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
  const [kindFilter, setKindFilter] = useState<Span['kind'] | 'all'>('all');
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());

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
  const childrenByParent = useMemo(() => {
    const m = new Map<string | null, Span[]>();
    (trace?.spans ?? []).forEach((s) => {
      const arr = m.get(s.parentId) ?? [];
      arr.push(s);
      m.set(s.parentId, arr);
    });
    m.forEach((arr) => arr.sort((a, b) => a.startOffsetMs - b.startOffsetMs));
    return m;
  }, [trace]);

  const selectedSpan =
    trace?.spans.find((s) => s.id === selectedSpanId) ??
    trace?.spans.find((s) => s.status === 'error') ??
    trace?.spans[0];

  const toggleCollapse = (id: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const renderRun = (span: Span, depth: number): React.ReactNode => {
    const children = childrenByParent.get(span.id) ?? [];
    const isCollapsed = collapsed.has(span.id);
    const dim = kindFilter !== 'all' && span.kind !== kindFilter;
    const barPct = trace ? Math.max(2, (span.durationMs / trace.durationMs) * 100) : 0;
    return (
      <div key={span.id}>
        <div
          className="run-row"
          role="listitem"
          aria-current={selectedSpan?.id === span.id}
          style={{ opacity: dim ? 0.35 : 1, marginLeft: depth * 18 }}
          onClick={() => setSelectedSpanId(span.id)}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setSelectedSpanId(span.id); } }}
          tabIndex={0}
        >
          <span className="run-name">
            {children.length > 0 ? (
              <button
                type="button"
                className="tree-chev"
                aria-expanded={!isCollapsed}
                aria-label={`${isCollapsed ? 'Expand' : 'Collapse'} ${span.name}`}
                onClick={(e) => { e.stopPropagation(); toggleCollapse(span.id); }}
              >
                {isCollapsed ? '▸' : '▾'}
              </button>
            ) : (
              <span className="tree-chev" aria-hidden="true" />
            )}
            <Badge tone={KIND_TONE[span.kind]}>{KIND_LABEL[span.kind]}</Badge>
            <span className="run-name-text">{span.name}</span>
            {span.status === 'error' && <Badge tone="err">error</Badge>}
          </span>
          <span className="dur-bar" aria-hidden="true"><span className={`dur-fill kind-${span.kind}${span.status === 'error' ? ' is-error' : ''}`} style={{ width: `${barPct}%` }} /></span>
          <span className="mono stat-hint">{span.tokensIn != null ? `${((span.tokensIn + (span.tokensOut ?? 0)) / 1000).toFixed(1)}k tok` : '—'}</span>
          <span className="mono">{fmtMs(span.durationMs)}</span>
        </div>
        {!isCollapsed && children.map((c) => renderRun(c, depth + 1))}
      </div>
    );
  };

  const io = selectedSpan && trace ? ioFor(selectedSpan, trace) : null;

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>Traces</h2>
          <p>LangSmith-style runs over Super-Cortex OTLP spans: hierarchical run tree, run-type badges (CHAIN / LLM / TOOL / RETRIEVER), Inputs/Outputs per run, token + cost accounting, and feedback — all classified from GenAI semantic conventions at ingest.</p>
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
            <TableWrap caption="Traces (runs)">
              <thead><tr><th scope="col">Root run</th><th scope="col">Agent</th><th scope="col">Started</th><th scope="col">Duration</th><th scope="col">Tokens</th><th scope="col">Cost</th><th scope="col">Feedback</th><th scope="col">Status</th></tr></thead>
              <tbody>
                {traces.map((t) => (
                  <tr key={t.id} className={trace?.id === t.id ? 'row-selected' : undefined}>
                    <td data-label="Root run"><button type="button" className="btn-quiet btn-sm" onClick={() => { onSelectTrace(t.id); setSelectedSpanId(null); }}><span className="mono">{t.id.slice(0, 8)}…</span> {t.rootName.replace('agent.run — ', '')}</button></td>
                    <td data-label="Agent">{t.agent}</td>
                    <td data-label="Started" className="mono">{t.startedAt}</td>
                    <td data-label="Duration" className="mono">{fmtMs(t.durationMs)}</td>
                    <td data-label="Tokens" className="mono">{(t.tokensIn + t.tokensOut).toLocaleString()}</td>
                    <td data-label="Cost" className="mono">{fmtUsd(t.costUsd)}</td>
                    <td data-label="Feedback">{t.errorCount > 0 ? <Badge tone="err">negative</Badge> : <Badge tone="ok">positive</Badge>}</td>
                    <td data-label="Status">{t.errorCount ? <Badge tone="err">{t.errorCount} err</Badge> : <Badge tone="ok">ok</Badge>}</td>
                  </tr>
                ))}
              </tbody>
            </TableWrap>

            {trace && (
              <section className="panel" style={{ marginTop: 14 }} aria-label="Run tree">
                <div className="panel-head">
                  <div>
                    <h2>Run tree · <span className="mono">{trace.id.slice(0, 12)}…</span></h2>
                    <p>{trace.rootName} · {trace.service} · {trace.spanCount} runs · {fmtMs(trace.durationMs)} total</p>
                  </div>
                  <Badge tone={trace.errorCount ? 'err' : 'ok'}>{trace.errorCount ? `${trace.errorCount} errors` : 'clean'}</Badge>
                </div>
                <div className="chip-row" role="group" aria-label="Filter run types">
                  {KIND_FILTERS.map((f) => (
                    <button key={f.key} type="button" className="btn-quiet btn-sm" aria-pressed={kindFilter === f.key} onClick={() => setKindFilter(f.key)}>
                      {f.label}
                    </button>
                  ))}
                  <span className="stat-hint" style={{ alignSelf: 'center' }}>non-matching runs dim; click a run for Inputs/Outputs →</span>
                </div>
                <div role="list" aria-label="Run tree" className="run-tree">
                  {(childrenByParent.get(null) ?? []).map((s) => renderRun(s, 0))}
                </div>
              </section>
            )}
          </div>

          <aside className="panel" aria-label="Run detail" style={{ position: 'sticky', top: 0 }}>
            {!selectedSpan || !io ? (
              <EmptyState title="Select a run" body="Pick any run in the tree to see its Inputs, Outputs, attributes and linked memories." />
            ) : (
              <>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                  <Badge tone={KIND_TONE[selectedSpan.kind]}>{KIND_LABEL[selectedSpan.kind]}</Badge>
                  {selectedSpan.status === 'error' ? <Badge tone="err">error</Badge> : <Badge tone="ok">ok</Badge>}
                  {selectedSpan.model && <Badge tone="llm">{selectedSpan.model}</Badge>}
                  <span className="mono stat-hint" style={{ alignSelf: 'center' }}>{selectedSpan.id}</span>
                </div>
                <h2 style={{ margin: '0 0 10px', fontSize: 15 }}>{selectedSpan.name}</h2>

                {selectedSpan.status === 'error' && (
                  <div className="err-box" role="alert" style={{ marginBottom: 12 }}>
                    {`${selectedSpan.attributes['error.type'] ?? 'error'} — ${selectedSpan.name} failed after ${fmtMs(selectedSpan.durationMs)} (trace ${selectedSpan.traceId.slice(0, 8)}…, run ${selectedSpan.id})`}
                  </div>
                )}

                <dl className="kv">
                  <dt>Duration</dt><dd className="mono">{fmtMs(selectedSpan.durationMs)}</dd>
                  <dt>Service</dt><dd>{selectedSpan.service}</dd>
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

                <h3 style={{ fontSize: 12.5, margin: '16px 0 6px' }}>Inputs</h3>
                <pre className="code io-pre" tabIndex={0}>{JSON.stringify(io.inputs, null, 2)}</pre>
                <h3 style={{ fontSize: 12.5, margin: '14px 0 6px' }}>Outputs</h3>
                <pre className="code io-pre" tabIndex={0}>{JSON.stringify(io.outputs, null, 2)}</pre>

                <h3 style={{ fontSize: 12.5, margin: '16px 0 6px' }}>Attributes (post-redaction)</h3>
                <TableWrap caption={`Attributes of ${selectedSpan.name}`}>
                  <thead><tr><th scope="col">Key</th><th scope="col">Value</th></tr></thead>
                  <tbody>
                    {Object.entries(selectedSpan.attributes).map(([k, v]) => (
                      <tr key={k}><td data-label="Key" className="mono">{k}</td><td data-label="Value" className="mono">{v}</td></tr>
                    ))}
                  </tbody>
                </TableWrap>
                <p className="stat-hint" style={{ marginTop: 10 }}>Secrets and PII are scrubbed before persistence — pseudonyms are deterministic per namespace (salted HMAC). Run Inputs/Outputs here are fixture-derived from span attributes.</p>
              </>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}
