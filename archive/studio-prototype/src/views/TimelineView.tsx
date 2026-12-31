import { useEffect, useMemo, useState } from 'react';
import type { Dataset } from '../types';
import GraphCanvas, { computeLayout } from '../GraphCanvas';
import { Badge, Panel } from '../components';

// Temporal Command Deck (prototype): one time brush drives three lanes —
// bitemporal graph validity, session playback, and the hash-chained ledger.
// Session/ledger fixture dates are assigned here (their source shapes carry
// clock times; the wired build reads real timestamps from Mongo `turns`/`events`).

const START = Date.UTC(2025, 0, 1);
const END = Date.UTC(2026, 11, 31);
const pctToDate = (pct: number) => new Date(START + ((END - START) * pct) / 100).toISOString().slice(0, 10);
const addDays = (iso: string, days: number) =>
  new Date(new Date(`${iso}T00:00:00Z`).getTime() + days * 86400000).toISOString().slice(0, 10);

const SESSION_DATES: Record<string, string> = {
  'sess-8830': '2026-12-20',
  'sess-8841': '2026-12-23',
  'sess-8847': '2026-12-24',
};

const MONTHS = Array.from({ length: 24 }, (_, i) => {
  const d = new Date(Date.UTC(2025 + Math.floor(i / 12), i % 12, 1));
  return { key: `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}`, label: d.toLocaleString('en', { month: 'short', timeZone: 'UTC' }), year: d.getUTCFullYear() };
});

export default function TimelineView({ data }: { data: Dataset }) {
  const [pct, setPct] = useState(100);
  const [playing, setPlaying] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const scrubDate = pctToDate(pct);

  useEffect(() => {
    if (!playing) return;
    const t = window.setInterval(() => {
      setPct((p) => {
        if (p >= 100) {
          setPlaying(false);
          return 100;
        }
        return p + 1;
      });
    }, 130);
    return () => window.clearInterval(t);
  }, [playing]);

  const togglePlay = () => {
    if (!playing && pct >= 100) setPct(0);
    setPlaying((v) => !v);
  };

  const { positioned } = useMemo(() => computeLayout(data.nodes, data.edges), [data]);

  const validNodes = useMemo(
    () => positioned.filter((n) => n.validFrom <= scrubDate && (!n.validTo || n.validTo >= scrubDate)),
    [positioned, scrubDate],
  );
  const validIds = useMemo(() => new Set(validNodes.map((n) => n.id)), [validNodes]);
  const validEdges = useMemo(() => data.edges.filter((e) => validIds.has(e.source) && validIds.has(e.target)), [data.edges, validIds]);
  const validMemories = validNodes.filter((n) => n.kind === 'memory');

  const density = useMemo(
    () => MONTHS.map((m) => data.nodes.filter((n) => n.createdAt.startsWith(m.key)).length),
    [data],
  );
  const densityMax = Math.max(1, ...density);
  const currentMonth = Math.floor((pct / 100) * 24);

  const ledger = useMemo(
    () => data.auditEvents.map((e, i) => ({ event: e, date: addDays('2025-01-15', (i + 1) * 78) })),
    [data],
  );
  const ledgerVisible = ledger.filter((l) => l.date <= scrubDate);

  const sessionsVisible = useMemo(
    () => data.sessions.filter((s) => (SESSION_DATES[s.id] ?? '2026-12-25') <= scrubDate),
    [data, scrubDate],
  );

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>Temporal Command Deck</h2>
          <p>One brush, three lanes: drag (or press play) to travel through bitemporal validity, session playback, and the hash-chained ledger replay — all synced to the same date. Prototype scope: the brush is local to this view; the wired build shares it globally.</p>
        </div>
        <div className="view-head-actions">
          <Badge tone="neutral">{validMemories.length} memories valid</Badge>
          <Badge tone="ok">{ledgerVisible.length}/{ledger.length} ledger events replayed</Badge>
          <Badge>{sessionsVisible.length} sessions reached</Badge>
        </div>
      </div>

      <Panel title="Time brush" subtitle="Click a month bar or drag the scrubber. Facts are shown only inside their valid-time window — superseded facts remain in the ledger.">
        <div style={{ display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap', marginBottom: 10 }}>
          <button type="button" className="btn btn-primary btn-sm" onClick={togglePlay} aria-pressed={playing}>
            {playing ? '❚❚ Pause' : '▶ Play timeline'}
          </button>
          <button type="button" className="btn-quiet btn-sm" onClick={() => { setPct(100); setPlaying(false); }}>Jump to present</button>
          <span className="mono" style={{ fontSize: 20, fontWeight: 700 }} aria-live="polite">{scrubDate}</span>
          {selectedId && <Badge tone="tool">selected {selectedId}</Badge>}
        </div>

        <svg viewBox="0 0 720 132" role="img" aria-label={`Facts asserted per month, brushed to ${scrubDate}`} style={{ width: '100%', height: 'auto', display: 'block' }}>
          {MONTHS.map((m, i) => {
            const h = 8 + (density[i] / densityMax) * 78;
            const x = i * 30 + 2;
            const active = i <= currentMonth;
            return (
              <g key={m.key} onClick={() => { setPlaying(false); setPct(((i + 0.5) / 24) * 100); }} style={{ cursor: 'pointer' }}>
                <title>{`${m.label} ${m.year} — ${density[i]} facts asserted`}</title>
                <rect x={x} y={104 - h} width={24} height={h} rx={3} fill={active ? 'var(--accent)' : 'var(--border-strong)'} opacity={active ? 0.85 : 0.5} />
                {(i % 3 === 0 || i === 23) && (
                  <text x={x + 12} y={120} textAnchor="middle" fontSize="10" fill="var(--text-faint)" fontFamily="var(--mono)">{m.label}</text>
                )}
              </g>
            );
          })}
          <line x1={(currentMonth / 24) * 720} x2={(currentMonth / 24) * 720} y1={6} y2={106} stroke="var(--warn)" strokeWidth="1.5" strokeDasharray="4 3" />
        </svg>

        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginTop: 4 }}>
          <span className="mono stat-hint">2025-01</span>
          <input
            type="range"
            min={0}
            max={100}
            value={pct}
            aria-label="Timeline brush date"
            aria-valuetext={scrubDate}
            onChange={(e) => { setPlaying(false); setPct(Number(e.target.value)); }}
            style={{ flex: 1 }}
          />
          <span className="mono stat-hint">2026-12</span>
        </div>
      </Panel>

      <div className="graph-layout">
        <section className="panel" aria-label="Graph validity lane">
          <div className="panel-head">
            <div>
              <h2>Graph validity lane</h2>
              <p>{validNodes.length} nodes · {validEdges.length} edges true at {scrubDate}</p>
            </div>
            <Badge tone="neutral">valid-time</Badge>
          </div>
          <div style={{ height: 330, position: 'relative' }}>
            {validNodes.length === 0 ? (
              <p className="stat-hint" role="status">Nothing is valid at {scrubDate} yet — the first facts are asserted later. Advance the brush.</p>
            ) : (
              <GraphCanvas
                nodes={validNodes}
                edges={validEdges}
                lens="layers"
                selectedId={selectedId}
                onSelect={setSelectedId}
                scopes={data.namespaces}
                resetSignal={0}
                ariaLabel={`Graph at ${scrubDate}: ${validNodes.length} valid nodes`}
              />
            )}
          </div>
          <div className="legend" style={{ borderTop: '1px solid var(--border)', paddingTop: 10 }}>
            <span><span className="sw" style={{ background: '#93c5fd' }} />memory</span>
            <span><span className="sw" style={{ background: '#a5b4c4' }} />entity</span>
            <span><span className="sw" style={{ background: '#2dd4bf' }} />agent</span>
            <span><span className="sw" style={{ background: '#60a5fa' }} />tool</span>
            <span><span className="sw" style={{ background: '#a78bfa' }} />model</span>
          </div>
        </section>

        <div>
          <Panel title="Session playback lane" subtitle="Turns appear once the brush reaches their session date">
            {sessionsVisible.length === 0 && <p className="stat-hint" role="status">No sessions yet at {scrubDate} — advance toward Dec 2026.</p>}
            {sessionsVisible.map((s) => (
              <div key={s.id} style={{ marginBottom: 14 }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'baseline', flexWrap: 'wrap' }}>
                  <strong style={{ fontSize: 13.5 }}>{s.title}</strong>
                  <span className="mono stat-hint">{SESSION_DATES[s.id]} · {s.agent}</span>
                </div>
                {s.turns.map((t) => (
                  <div className="turn" key={t.index} style={{ padding: '7px 0' }}>
                    <span className={`turn-role ${t.role}`}>{t.role}</span>
                    <p className="turn-text" style={{ fontSize: 13 }}>{t.text}</p>
                  </div>
                ))}
              </div>
            ))}
          </Panel>

          <Panel title="Ledger replay lane" subtitle="Hash chain verified up to the brush date">
            {ledgerVisible.length === 0 && <p className="stat-hint" role="status">Ledger starts 2025-01-15 — advance the brush.</p>}
            <div className="feed">
              {[...ledgerVisible].reverse().map(({ event, date }) => (
                <div className="feed-row" key={event.seq} style={{ gridTemplateColumns: '92px 112px minmax(0,1fr)' }}>
                  <span className="feed-time">{date}</span>
                  <Badge tone={event.verified ? 'ok' : 'err'}>{event.type}</Badge>
                  <span className="mono" style={{ fontSize: 11.5 }}>seq {event.seq} · {event.namespace} · {event.eventHash.slice(0, 8)}…</span>
                </div>
              ))}
            </div>
          </Panel>
        </div>
      </div>
    </div>
  );
}
