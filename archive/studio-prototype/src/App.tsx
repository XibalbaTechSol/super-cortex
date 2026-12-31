import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { buildDataset } from './data';
import Overview from './views/Overview';
import GraphView from './views/GraphView';
import TracesView from './views/TracesView';
import TimelineView from './views/TimelineView';
import ObserveView from './views/ObserveView';
import SessionsView from './views/SessionsView';
import IngestView from './views/IngestView';
import AuditView from './views/AuditView';
import './styles.css';

export type ViewKey = 'overview' | 'graph' | 'traces' | 'timeline' | 'observe' | 'sessions' | 'ingest' | 'audit';

const NAV: Array<{ key: ViewKey; label: string; icon: string }> = [
  { key: 'overview', label: 'Overview', icon: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z' },
  { key: 'graph', label: 'Graph Memory', icon: 'M6 6h.01M18 6h.01M12 12h.01M6 18h.01M18 18h.01M7.5 7.5l3 3M16.5 7.5l-3 3M7.5 16.5l3-3M16.5 16.5l-3-3' },
  { key: 'traces', label: 'Traces', icon: 'M3 12h4l3 8 4-16 3 8h4' },
  { key: 'timeline', label: 'Timeline', icon: 'M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18zM12 7v5l3 2' },
  { key: 'observe', label: 'Logs & Metrics', icon: 'M5 20V10M12 20V4M19 20v-7' },
  { key: 'sessions', label: 'Sessions', icon: 'M4 6h16M4 12h16M4 18h10' },
  { key: 'ingest', label: 'OTEL Ingester', icon: 'M12 3v10M7 8l5-5 5 5M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2' },
  { key: 'audit', label: 'Audit', icon: 'M12 3l7 3v5c0 5-3 8-7 10-4-2-7-5-7-10V6l7-3zM9 12l2 2 4-4' },
];

const TITLES: Record<ViewKey, string> = {
  overview: 'Overview',
  graph: 'Graph Memory',
  traces: 'Traces',
  timeline: 'Timeline',
  observe: 'Logs & Metrics',
  sessions: 'Sessions',
  ingest: 'OTEL Ingester',
  audit: 'Audit & Provenance',
};

interface FeedItem {
  id: number;
  time: string;
  text: string;
  tone: 'ok' | 'warn' | 'err' | 'neutral';
}

const FEED_POOL: Array<Omit<FeedItem, 'id' | 'time'>> = [
  { text: '/v1/traces · 1 trace · 5 spans · agent:codex', tone: 'ok' },
  { text: '/v1/logs · 2 records · secret-shaped attr pseudonymized', tone: 'warn' },
  { text: '/v1/traces · 1 trace · 6 spans · retry cycle detected', tone: 'ok' },
  { text: '/v1/traces · group rejected at 20k span cap', tone: 'err' },
  { text: '/v1/logs · quant-daemon heartbeat', tone: 'neutral' },
  { text: '/v1/traces · 1 trace · 7 spans · chain extended', tone: 'ok' },
];

let feedSeq = FEED_POOL.length;

export default function App() {
  const data = useMemo(() => buildDataset(), []);
  const [view, setView] = useState<ViewKey>(() => {
    const h = window.location.hash.replace('#/', '') as ViewKey;
    return (Object.keys(TITLES) as ViewKey[]).includes(h) ? h : 'overview';
  });
  const [live, setLive] = useState(true);
  const [selectedTraceId, setSelectedTraceId] = useState<string | null>(null);
  const [feed, setFeed] = useState<FeedItem[]>(() =>
    FEED_POOL.slice(0, 4).map((f, i) => ({ ...f, id: i, time: `10:3${i}:0${i * 7 % 10}` })),
  );
  const [paletteQuery, setPaletteQuery] = useState('');
  const dialogRef = useRef<HTMLDialogElement>(null);

  const navigate = useCallback((v: ViewKey) => {
    setView(v);
    window.location.hash = `/${v}`;
  }, []);

  useEffect(() => {
    const onHash = () => {
      const h = window.location.hash.replace('#/', '') as ViewKey;
      if ((Object.keys(TITLES) as ViewKey[]).includes(h)) setView(h);
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // simulated OTLP broadcast (replaced by real WebSocket in wiring phase)
  useEffect(() => {
    if (!live) return;
    const t = window.setInterval(() => {
      const item = FEED_POOL[feedSeq % FEED_POOL.length];
      const now = new Date();
      const time = now.toTimeString().slice(0, 8);
      setFeed((prev) => [{ ...item, id: feedSeq, time }, ...prev].slice(0, 9));
      feedSeq += 1;
    }, 4200);
    return () => window.clearInterval(t);
  }, [live]);

  const openTrace = useCallback(
    (id: string) => {
      setSelectedTraceId(id);
      navigate('traces');
    },
    [navigate],
  );

  const testTrace = useCallback(() => {
    setLive(true);
    const now = new Date().toTimeString().slice(0, 8);
    setFeed((prev) => [{ id: feedSeq++, time: now, text: '/v1/traces · test trace · 4 spans · deduped · chain extended', tone: 'ok' as const }, ...prev].slice(0, 9));
  }, []);

  // ⌘K palette — native <dialog> (guide: dialog Rule 1): no manual focus trap,
  // Esc + backdrop handling and focus return come from the platform.
  const openPalette = useCallback(() => {
    const d = dialogRef.current;
    if (d && !d.open) d.showModal();
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        const d = dialogRef.current;
        if (!d) return;
        if (d.open) d.close();
        else d.showModal();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const paletteItems = useMemo(() => {
    const q = paletteQuery.trim().toLowerCase();
    const items: Array<{ id: string; label: string; kind: string; run: () => void }> = [
      ...NAV.map((n) => ({ id: `view-${n.key}`, label: `Go to ${n.label}`, kind: 'view', run: () => navigate(n.key) })),
      ...data.traces.map((t) => ({ id: `trace-${t.id}`, label: t.rootName, kind: 'trace', run: () => openTrace(t.id) })),
      ...data.nodes
        .filter((n) => n.kind === 'memory')
        .sort((a, b) => b.salience - a.salience)
        .slice(0, 8)
        .map((n) => ({ id: `mem-${n.id}`, label: n.label, kind: 'memory', run: () => navigate('graph') })),
    ];
    return q ? items.filter((i) => i.label.toLowerCase().includes(q)) : items;
  }, [paletteQuery, data, navigate, openTrace]);

  const counts: Partial<Record<ViewKey, string>> = {
    graph: String(data.nodes.length),
    traces: String(data.traces.length),
    timeline: '24mo',
    sessions: String(data.sessions.length),
    audit: `${data.auditEvents.filter((e) => e.verified).length}/${data.auditEvents.length}`,
  };

  return (
    <div className="app-shell">
      <nav className="rail" aria-label="Studio">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">SC</span>
          <span>
            <span className="brand-name">Super-Cortex</span>
            <span className="brand-sub" style={{ display: 'block' }}>studio · prototype</span>
          </span>
        </div>

        <div className="nav-label">Observe</div>
        {NAV.slice(0, 4).map((n) => (
          <button key={n.key} type="button" className={`nav-item${view === n.key ? ' active' : ''}`} aria-current={view === n.key ? 'page' : undefined} onClick={() => navigate(n.key)}>
            <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={n.icon} /></svg>
            <span className="nav-label-text">{n.label}</span>
            {counts[n.key] && <span className="nav-count">{counts[n.key]}</span>}
          </button>
        ))}

        <div className="nav-label">Operate</div>
        {NAV.slice(4).map((n) => (
          <button key={n.key} type="button" className={`nav-item${view === n.key ? ' active' : ''}`} aria-current={view === n.key ? 'page' : undefined} onClick={() => navigate(n.key)}>
            <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={n.icon} /></svg>
            <span className="nav-label-text">{n.label}</span>
            {counts[n.key] && <span className="nav-count">{counts[n.key]}</span>}
          </button>
        ))}

        <div className="rail-foot">
          <span className="dot-ok">●</span> MongoDB Atlas · super_cortex
          <br />fixture data — old Studio untouched
        </div>
      </nav>

      <div className="main-col">
        <header className="topbar">
          <h1>{TITLES[view]}</h1>
          <span className="prototype-flag">PROTOTYPE · fixtures, no live wiring</span>
          <span className="topbar-spacer" />
          <button type="button" className="search-launch" onClick={openPalette} aria-haspopup="dialog">
            Search views, traces, memories… <kbd>⌘K</kbd>
          </button>
          <button type="button" className="btn-quiet live-toggle" aria-pressed={live} onClick={() => setLive((v) => !v)} title={live ? 'Pause live ingest simulation' : 'Resume live ingest simulation'}>
            <span className={`live-dot${live ? ' on' : ''}`} aria-hidden="true" />
            {live ? 'Live' : 'Paused'}
          </button>
        </header>

        <main className="view-scroll" id="main">
          {view === 'overview' && <Overview data={data} live={live} feed={feed} onNavigate={navigate} onOpenTrace={openTrace} />}
          {view === 'graph' && <GraphView data={data} onOpenTrace={openTrace} />}
          {view === 'traces' && <TracesView data={data} selectedTraceId={selectedTraceId} onSelectTrace={setSelectedTraceId} />}
          {view === 'timeline' && <TimelineView data={data} />}
          {view === 'observe' && <ObserveView data={data} onOpenTrace={openTrace} />}
          {view === 'sessions' && <SessionsView data={data} onOpenTrace={openTrace} />}
          {view === 'ingest' && <IngestView live={live} onTestTrace={testTrace} onNavigate={navigate} />}
          {view === 'audit' && <AuditView data={data} />}
        </main>
      </div>

      <dialog
        ref={dialogRef}
        className="palette"
        aria-labelledby="palette-title"
        {...({ closedby: 'any' } as Record<string, string>)}
        onClose={() => setPaletteQuery('')}
      >
        <div className="palette-head">
          <h2 id="palette-title">Search Super-Cortex Studio</h2>
          <input
            type="search"
            value={paletteQuery}
            onChange={(e) => setPaletteQuery(e.target.value)}
            placeholder="Views, traces, memories…"
            aria-label="Search views, traces and memories"
            autoFocus
          />
          <button type="button" className="btn-quiet btn-sm" onClick={() => dialogRef.current?.close()} aria-label="Close search">Esc</button>
        </div>
        <div className="palette-list" role="listbox" aria-label="Results">
          {paletteItems.length === 0 && <p className="stat-hint" style={{ padding: '10px 12px' }}>No matches. Try “trace”, “graph” or an agent name.</p>}
          {paletteItems.slice(0, 14).map((item) => (
            <button
              key={item.id}
              type="button"
              role="option"
              aria-selected="false"
              className="palette-item"
              onClick={() => {
                item.run();
                dialogRef.current?.close();
              }}
            >
              <span>{item.label}</span>
              <span className="pal-kind">{item.kind}</span>
            </button>
          ))}
        </div>
      </dialog>
    </div>
  );
}
