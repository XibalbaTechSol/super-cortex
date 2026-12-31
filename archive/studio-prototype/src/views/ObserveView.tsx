import { useMemo, useState } from 'react';
import type { Dataset } from '../types';
import { Badge, MetricChart, Panel, StatCard, TableWrap } from '../components';

const LEVEL_TONE: Record<string, 'err' | 'warn' | 'neutral' | 'ok'> = {
  error: 'err', warn: 'warn', info: 'neutral', debug: 'ok',
};

export default function ObserveView({
  data,
  onOpenTrace,
}: {
  data: Dataset;
  onOpenTrace: (id: string) => void;
}) {
  const [level, setLevel] = useState('all');
  const [query, setQuery] = useState('');

  const logs = useMemo(() => {
    const q = query.trim().toLowerCase();
    return data.logs.filter((l) => (level === 'all' || l.level === level) && (!q || `${l.message} ${l.service}`.toLowerCase().includes(q)));
  }, [data, level, query]);

  const latency = data.metrics.find((m) => m.id === 'm2')!;
  const errors = data.metrics.find((m) => m.id === 'm3')!;
  const throughput = data.metrics.find((m) => m.id === 'm1')!;

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>Logs &amp; Metrics</h2>
          <p>Every OTLP signal, correlated: log records carry <span className="mono">trace_id</span> straight into the waterfall, and metrics are computed from the same spans — no second datastore. Metrics ingest (<span className="mono">POST /v1/metrics</span>) is designed here and added with the backend wiring phase.</p>
        </div>
        <div className="view-head-actions">
          <Badge tone="neutral">profiles · experimental stub</Badge>
        </div>
      </div>

      <div className="grid-cards">
        <StatCard label="Throughput" value={throughput.current} delta={`+${throughput.deltaPct}%`} hint="spans ingested" />
        <StatCard label="p95 latency" value={latency.current} delta={`${latency.deltaPct}%`} hint="agent.run traces" />
        <StatCard label="Error rate" value={errors.current} delta={`+${errors.deltaPct}%`} hint="tool.shell exit 1 ×2" />
        <StatCard label="Log records" value={String(data.logs.length)} hint="OTLP /v1/logs" />
      </div>

      <div className="grid-2">
        {data.metrics.map((m) => (
          <Panel key={m.id} title={m.label} subtitle={`${m.unit} · last 48 minutes · now ${m.current}`}>
            <MetricChart points={m.points} label={m.label} />
          </Panel>
        ))}
      </div>

      <Panel title="Log stream" subtitle="Click a trace id to land on its waterfall with the failing span pre-selected in context">
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12 }}>
          <input type="search" placeholder="Filter messages…" value={query} onChange={(e) => setQuery(e.target.value)} aria-label="Filter log messages" style={{ minWidth: 220 }} />
          <select value={level} onChange={(e) => setLevel(e.target.value)} aria-label="Filter by level">
            <option value="all">All levels</option>
            <option value="error">error</option>
            <option value="warn">warn</option>
            <option value="info">info</option>
            <option value="debug">debug</option>
          </select>
          <Badge>{logs.length} records</Badge>
        </div>
        <TableWrap caption="OTLP log records">
          <thead><tr><th scope="col">Time</th><th scope="col">Level</th><th scope="col">Service</th><th scope="col">Message</th><th scope="col">Trace</th></tr></thead>
          <tbody>
            {logs.map((l) => (
              <tr key={l.id}>
                <td data-label="Time" className="mono">{l.ts}</td>
                <td data-label="Level"><Badge tone={LEVEL_TONE[l.level]}>{l.level}</Badge></td>
                <td data-label="Service" className="mono">{l.service}</td>
                <td data-label="Message">{l.message}</td>
                <td data-label="Trace"><button type="button" className="btn-quiet btn-sm mono" onClick={() => onOpenTrace(l.traceId)}>{l.traceId.slice(0, 8)}…</button></td>
              </tr>
            ))}
            {logs.length === 0 && (
              <tr><td data-label="Log stream" colSpan={5}>No log records match. Loosen the level filter or clear the search.</td></tr>
            )}
          </tbody>
        </TableWrap>
      </Panel>
    </div>
  );
}
