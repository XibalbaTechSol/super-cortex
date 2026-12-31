import { useMemo, useState } from 'react';
import type { Dataset, PositionedNode } from '../types';
import { buildStressGraph } from '../data';
import GraphCanvas, { LENSES, computeLayout, type LensId } from '../GraphCanvas';
import { Badge, EmptyState, TableWrap, shortId } from '../components';

const SCRUB_START = Date.UTC(2025, 0, 1);
const SCRUB_END = Date.UTC(2026, 11, 31);

const debounceDate = (pct: number) => new Date(SCRUB_START + ((SCRUB_END - SCRUB_START) * pct) / 100).toISOString().slice(0, 10);

export default function GraphView({ data, onOpenTrace }: { data: Dataset; onOpenTrace: (id: string) => void }) {
  const [lens, setLens] = useState<LensId>('layers');
  const [scope, setScope] = useState('all');
  const [kind, setKind] = useState('all');
  const [query, setQuery] = useState('');
  const [scrub, setScrub] = useState(100);
  const [stress, setStress] = useState(false);
  const [showList, setShowList] = useState(false);
  const [resetSignal, setResetSignal] = useState(0);
  const [tab, setTab] = useState<'overview' | 'provenance' | 'timeline' | 'spans' | 'raw'>('overview');
  const [selectedId, setSelectedId] = useState<string | null>(data.nodes.find((n) => n.kind === 'memory' && n.lifecycleStatus === 'active')?.id ?? null);

  const base = useMemo(() => (stress ? buildStressGraph() : { nodes: data.nodes, edges: data.edges }), [stress, data]);
  const { positioned, layoutMs } = useMemo(() => computeLayout(base.nodes, base.edges), [base]);

  const scrubDate = debounceDate(scrub);
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    return positioned.filter((n) => {
      if (scope !== 'all' && n.scope !== scope) return false;
      if (kind !== 'all' && n.kind !== kind) return false;
      if (q && !n.label.toLowerCase().includes(q) && !n.id.toLowerCase().includes(q)) return false;
      if (n.validFrom > scrubDate) return false;
      if (n.validTo && n.validTo < scrubDate) return false;
      return true;
    });
  }, [positioned, scope, kind, query, scrubDate]);

  const visibleIds = useMemo(() => new Set(visible.map((n) => n.id)), [visible]);
  const visibleEdges = useMemo(() => base.edges.filter((e) => visibleIds.has(e.source) && visibleIds.has(e.target)), [base.edges, visibleIds]);

  const selected: PositionedNode | undefined = positioned.find((n) => n.id === selectedId);
  const selectedVisible = selected ? visibleIds.has(selected.id) : false;

  const linkedSpans = useMemo(
    () => (selectedId ? data.traces.flatMap((t) => t.spans.filter((s) => s.memoryIds.includes(selectedId)).map((s) => ({ trace: t, span: s }))) : []),
    [data, selectedId],
  );

  const neighbors = useMemo(() => {
    if (!selectedId) return [];
    return base.edges
      .filter((e) => e.source === selectedId || e.target === selectedId)
      .map((e) => ({ edge: e, otherId: e.source === selectedId ? e.target : e.source, outgoing: e.source === selectedId }));
  }, [base.edges, selectedId]);

  const clearFilters = () => { setScope('all'); setKind('all'); setQuery(''); setScrub(100); };

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>Graph Memory</h2>
          <p>Bitemporal SOP knowledge graph over MongoDB. Drag to pan, scroll to zoom, click a node to inspect provenance. The <strong>Action manifold</strong> lens projects the same graph into the Fiedler 3D/Hodge view — drag to orbit.</p>
        </div>
        <div className="view-head-actions">
          <Badge tone="neutral">{visible.length} nodes · {visibleEdges.length} edges</Badge>
          <Badge tone="ok">layout {layoutMs}ms</Badge>
          {lens === 'alt_route' && <Badge tone="llm">3D lens — drag to orbit</Badge>}
        </div>
      </div>

      <div className="graph-layout">
        <div className="graph-frame">
          <div className="graph-toolbar" role="search">
            <label className="sr-only" htmlFor="graph-search">Search nodes</label>
            <input id="graph-search" type="search" placeholder="Search label or id…" value={query} onChange={(e) => setQuery(e.target.value)} />
            <label className="sr-only" htmlFor="graph-scope">Scope</label>
            <select id="graph-scope" value={scope} onChange={(e) => setScope(e.target.value)}>
              <option value="all">All scopes</option>
              {data.namespaces.map((ns) => <option key={ns} value={ns}>{ns}</option>)}
            </select>
            <label className="sr-only" htmlFor="graph-kind">Kind</label>
            <select id="graph-kind" value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="all">All kinds</option>
              <option value="memory">Memories</option>
              <option value="entity">Entities</option>
              <option value="agent">Agents</option>
              <option value="tool">Tools</option>
              <option value="model">Models</option>
            </select>
            <span className="grow" />
            <button type="button" className="btn-quiet btn-sm" aria-pressed={stress} onClick={() => setStress((s) => !s)} title="~540 nodes">
              Stress ×6
            </button>
            <button type="button" className="btn-quiet btn-sm" aria-pressed={showList} onClick={() => setShowList((s) => !s)}>
              List view
            </button>
            <button type="button" className="btn btn-sm" onClick={() => setResetSignal((n) => n + 1)}>Reset view</button>
          </div>

          <div className="lens-row" role="group" aria-label="Graph lens">
            <span className="lens-label">Lens</span>
            {LENSES.map((l) => (
              <button key={l.id} type="button" className="btn-quiet btn-sm" aria-pressed={lens === l.id} title={l.hint} onClick={() => setLens(l.id)}>
                {l.label}
              </button>
            ))}
          </div>

          <div className="canvas-zone">
            {visible.length === 0 ? (
              <EmptyState title="No nodes match these filters" body="The scrubber, scope, kind and search filters excluded everything. Loosen one constraint and the constellation returns." action={<button type="button" className="btn btn-sm" onClick={clearFilters}>Clear all filters</button>} />
            ) : (
              <GraphCanvas
                nodes={visible}
                edges={visibleEdges}
                lens={lens}
                selectedId={selectedVisible ? selectedId : null}
                onSelect={(id) => setSelectedId(id)}
                scopes={data.namespaces}
                resetSignal={resetSignal}
                ariaLabel={`Memory graph canvas: ${visible.length} nodes and ${visibleEdges.length} edges visible. Use the List view toggle for a sortable text alternative.`}
              />
            )}
          </div>

          <div className="legend" aria-label="Legend">
            <span><span className="sw" style={{ background: '#93c5fd' }} />memory</span>
            <span><span className="sw" style={{ background: '#a5b4c4' }} />entity</span>
            <span><span className="sw" style={{ background: '#2dd4bf' }} />agent / active</span>
            <span><span className="sw" style={{ background: '#60a5fa' }} />tool</span>
            <span><span className="sw" style={{ background: '#a78bfa' }} />model / LLM</span>
            <span><span className="sw" style={{ background: '#f87171' }} />contradicts</span>
            <span><span className="sw" style={{ background: '#fbbf24' }} />supersedes</span>
            <span className="mono" style={{ marginLeft: 'auto' }}>{LENSES.find((l) => l.id === lens)?.hint}</span>
          </div>

          <div className="scrubber">
            <label htmlFor="valid-scrub"><strong>Valid at</strong></label>
            <span className="scrub-date">{scrubDate}</span>
            <input id="valid-scrub" type="range" min={0} max={100} value={scrub} onChange={(e) => setScrub(Number(e.target.value))} aria-valuetext={scrubDate} />
            <span className="stat-hint">bitemporal validity — hides facts not true at this date</span>
          </div>

          {showList && (
            <div style={{ padding: 12 }}>
              <TableWrap caption={`All visible nodes (${visible.length}) — accessible alternative to the canvas`}>
                <thead><tr><th scope="col">Label</th><th scope="col">Kind</th><th scope="col">Scope</th><th scope="col">Salience</th><th scope="col">Degree</th></tr></thead>
                <tbody>
                  {[...visible].sort((a, b) => b.degree - a.degree).slice(0, 120).map((n) => (
                    <tr key={n.id} className={n.id === selectedId ? 'row-selected' : undefined}>
                      <td data-label="Label"><button type="button" className="btn-quiet btn-sm" onClick={() => setSelectedId(n.id)}>{n.label}</button></td>
                      <td data-label="Kind">{n.kind}</td><td data-label="Scope" className="mono">{n.scope}</td>
                      <td data-label="Salience" className="mono">{n.salience.toFixed(2)}</td>
                      <td data-label="Degree" className="mono">{n.degree}</td>
                    </tr>
                  ))}
                </tbody>
              </TableWrap>
              <p className="stat-hint" style={{ marginTop: 8 }}>Showing top 120 by degree of {visible.length} visible nodes.</p>
            </div>
          )}
        </div>

        <aside className="panel" aria-label="Node inspector" style={{ position: 'sticky', top: 0 }}>
          {!selected ? (
            <EmptyState title="Select a node" body="Click any node in the graph (or pick one from List view) to inspect its provenance, validity window and linked spans." />
          ) : !selectedVisible ? (
            <>
              <h2 style={{ marginTop: 0, fontSize: 14.5 }}>“{selected.label}”</h2>
              <p className="stat-hint">This node is currently filtered out by the scrubber or filters.</p>
              <button type="button" className="btn btn-sm" onClick={clearFilters}>Clear filters to reveal</button>
            </>
          ) : (
            <>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                <Badge tone={selected.kind === 'memory' ? 'tool' : selected.kind === 'agent' ? 'agent' : selected.kind === 'model' ? 'llm' : 'neutral'}>{selected.kind}</Badge>
                {selected.kind === 'memory' && <Badge tone={selected.lifecycleStatus === 'active' ? 'ok' : selected.lifecycleStatus === 'contradicted' ? 'err' : 'warn'}>{selected.lifecycleStatus}</Badge>}
                <Badge>{selected.scope}</Badge>
              </div>
              <h2 style={{ margin: '0 0 4px', fontSize: 15, lineHeight: 1.35 }}>{selected.label}</h2>
              <p className="mono stat-hint" style={{ marginTop: 0 }}>{selected.id} · hash {shortId(selected.contentHash)}</p>

              <div className="tabs" role="tablist" aria-label="Inspector sections">
                {(['overview', 'provenance', 'timeline', 'spans', 'raw'] as const).map((t) => (
                  <button key={t} type="button" role="tab" className="tab-btn" aria-selected={tab === t} onClick={() => setTab(t)}>
                    {t === 'spans' ? `Spans (${linkedSpans.length})` : t[0].toUpperCase() + t.slice(1)}
                  </button>
                ))}
              </div>

              {tab === 'overview' && (
                <>
                  <dl className="kv">
                    {selected.kind === 'memory' ? (
                      <>
                        <dt>Type</dt><dd>{selected.memoryType}</dd>
                        <dt>Epistemic</dt><dd>{selected.epistemicClass}</dd>
                      </>
                    ) : (
                      <><dt>Entity type</dt><dd>{selected.entityType}</dd></>
                    )}
                    <dt>Salience</dt><dd className="mono">{selected.salience.toFixed(2)}</dd>
                    <dt>Degree</dt><dd className="mono">{selected.degree} edges</dd>
                    <dt>Valid</dt><dd className="mono">{selected.validFrom} → {selected.validTo ?? 'now'}</dd>
                  </dl>
                  <h3 style={{ fontSize: 12.5, margin: '14px 0 6px' }}>Neighbors</h3>
                  <div className="node-list">
                    {neighbors.length === 0 && <p className="stat-hint">No edges under current dataset.</p>}
                    {neighbors.map(({ edge, otherId, outgoing }) => {
                      const other = positioned.find((n) => n.id === otherId);
                      if (!other) return null;
                      return (
                        <button key={edge.id} type="button" onClick={() => setSelectedId(otherId)}>
                          <span className="mono" style={{ color: 'var(--accent)' }}>{outgoing ? '→' : '←'} {edge.label}</span> · {other.label}
                        </button>
                      );
                    })}
                  </div>
                </>
              )}

              {tab === 'provenance' && (
                <>
                  <blockquote style={{ margin: '0 0 10px', borderLeft: '3px solid var(--accent)', paddingLeft: 12, color: 'var(--text)' }}>
                    {selected.quote}
                  </blockquote>
                  <dl className="kv">
                    <dt>Source</dt><dd className="mono">memory_sources · doc quote</dd>
                    <dt>Created</dt><dd className="mono">{selected.createdAt}</dd>
                    <dt>Content hash</dt><dd className="mono" style={{ fontSize: 11 }}>{selected.contentHash.slice(0, 24)}…</dd>
                    <dt>Chain</dt><dd>append-only SHA-256 · per-namespace verified</dd>
                  </dl>
                </>
              )}

              {tab === 'timeline' && (
                <>
                  <dl className="kv">
                    <dt>Valid from</dt><dd className="mono">{selected.validFrom}</dd>
                    <dt>Valid to</dt><dd className="mono">{selected.validTo ?? '— (current)'}</dd>
                    <dt>Superseded by</dt>
                    <dd>{selected.supersededBy ? <button type="button" className="btn-quiet btn-sm mono" onClick={() => setSelectedId(selected.supersededBy)}>{selected.supersededBy}</button> : '—'}</dd>
                  </dl>
                  <p className="stat-hint" style={{ marginTop: 10 }}>Drag the “Valid at” scrubber below the graph to travel through this fact’s lifetime. Superseded facts stay in the ledger — they are never deleted.</p>
                </>
              )}

              {tab === 'spans' && (
                linkedSpans.length === 0 ? (
                  <p className="stat-hint">No OTEL span created or consumed this memory in the fixture traces. In the wired build this reads the span↔memory link index.</p>
                ) : (
                  <div className="node-list">
                    {linkedSpans.map(({ trace, span }) => (
                      <button key={span.id} type="button" onClick={() => onOpenTrace(trace.id)}>
                        <span className="mono" style={{ color: 'var(--accent)' }}>{span.name}</span> · {trace.agent} · {shortId(trace.id)}
                      </button>
                    ))}
                  </div>
                )
              )}

              {tab === 'raw' && (
                <pre className="code" tabIndex={0}>{JSON.stringify({ ...selected, x: Math.round(selected.x), y: Math.round(selected.y) }, null, 2)}</pre>
              )}
            </>
          )}
        </aside>
      </div>
    </div>
  );
}
