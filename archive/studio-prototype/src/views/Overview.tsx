import { useMemo } from 'react';
import type { Dataset } from '../types';
import { Badge, Panel, Sparkline, StatCard, TableWrap, fmtMs, fmtUsd, shortId } from '../components';

type ViewKey = 'overview' | 'graph' | 'traces' | 'observe' | 'sessions' | 'ingest' | 'audit';

const initials = (name: string) =>
  name.replace('agent:', '').split(/[:\s]/).filter(Boolean).slice(0, 2).map((s) => s[0]?.toUpperCase()).join('');

export default function Overview({
  data,
  live,
  feed,
  onNavigate,
  onOpenTrace,
}: {
  data: Dataset;
  live: boolean;
  feed: Array<{ id: number; time: string; text: string; tone: 'ok' | 'warn' | 'err' | 'neutral' }>;
  onNavigate: (v: ViewKey) => void;
  onOpenTrace: (id: string) => void;
}) {
  const totals = useMemo(() => ({
    memories: data.nodes.filter((n) => n.kind === 'memory').length,
    spans: data.traces.reduce((a, t) => a + t.spanCount, 0),
    errors: data.traces.reduce((a, t) => a + t.errorCount, 0),
    cost: data.traces.reduce((a, t) => a + t.costUsd, 0),
    tokens: data.traces.reduce((a, t) => a + t.tokensIn + t.tokensOut, 0),
  }), [data]);

  const byModel = useMemo(() => {
    const m = new Map<string, number>();
    data.traces.forEach((t) => t.spans.forEach((s) => { if (s.model) m.set(s.model, (m.get(s.model) ?? 0) + (s.costUsd ?? 0)); }));
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [data]);

  const byTool = useMemo(() => {
    const m = new Map<string, number>();
    data.traces.forEach((t) => t.spans.forEach((s) => { if (s.toolName) m.set(s.toolName, (m.get(s.toolName) ?? 0) + 1); }));
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [data]);

  const metric = (id: string) => data.metrics.find((m) => m.id === id)!;

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>Memory Observatory</h2>
          <p>Agent cognition and execution in one picture: bitemporal memory graph, OTEL traces, logs and metrics from the MongoDB plane. Fixture data — shapes mirror the live collections.</p>
        </div>
        <div className="view-head-actions">
          <Badge tone={live ? 'ok' : 'warn'}>{live ? 'LIVE INGEST' : 'PAUSED'}</Badge>
          <button type="button" className="btn" onClick={() => onNavigate('ingest')}>Send test trace</button>
        </div>
      </div>

      <div className="grid-cards" role="group" aria-label="Key indicators">
        <StatCard label="Memories" value={String(totals.memories)} delta="+12 today" hint="Mongo · memories">
          <Sparkline points={metric('m1').points} />
        </StatCard>
        <StatCard label="Spans / trace" value={String(totals.spans)} hint={`${data.traces.length} fixture traces`}>
          <Sparkline points={metric('m4').points} stroke="var(--llm)" />
        </StatCard>
        <StatCard label="Error spans" value={String(totals.errors)} delta="retry loop ×2" hint="agent:agy · shell">
          <Sparkline points={metric('m3').points} stroke="var(--err)" />
        </StatCard>
        <StatCard label="LLM cost (sample)" value={fmtUsd(totals.cost)} delta="+8.2%" hint={`${(totals.tokens / 1000).toFixed(1)}k tokens`}>
          <Sparkline points={metric('m5').points} stroke="var(--warn)" />
        </StatCard>
      </div>

      <div className="grid-2">
        <Panel title="Slowest recent trace" subtitle="GenAI spans carry model, tokens and cost on every attribute set">
          <TableWrap caption="Recent traces">
            <thead>
              <tr><th scope="col">Trace</th><th scope="col">Agent</th><th scope="col">Duration</th><th scope="col">Cost</th><th scope="col">Status</th></tr>
            </thead>
            <tbody>
              {[...data.traces].sort((a, b) => b.durationMs - a.durationMs).map((t) => (
                <tr key={t.id}>
                  <td data-label="Trace"><button type="button" className="btn-quiet btn-sm mono" onClick={() => onOpenTrace(t.id)} title={t.id}>{shortId(t.id)}</button> {t.rootName.replace('agent.run — ', '')}</td>
                  <td data-label="Agent">{t.agent}</td>
                  <td data-label="Duration" className="mono">{fmtMs(t.durationMs)}</td>
                  <td data-label="Cost" className="mono">{fmtUsd(t.costUsd)}</td>
                  <td data-label="Status">{t.errorCount ? <Badge tone="err">{t.errorCount} errors</Badge> : <Badge tone="ok">ok</Badge>}</td>
                </tr>
              ))}
            </tbody>
          </TableWrap>
        </Panel>

        <Panel title="Live ingest feed" subtitle="Simulated from the OTLP broadcast channel (otlp_telemetry) — pause from the top bar">
          <div className="feed" aria-live="polite">
            {feed.slice(0, 7).map((f) => (
              <div className="feed-row" key={f.id}>
                <span className="feed-time">{f.time}</span>
                <Badge tone={f.tone === 'neutral' ? 'neutral' : f.tone}>{f.tone === 'ok' ? 'accepted' : f.tone === 'err' ? 'rejected' : f.tone === 'warn' ? 'redacted' : 'event'}</Badge>
                <span>{f.text}</span>
              </div>
            ))}
          </div>
        </Panel>
      </div>

      <div className="grid-2">
        <Panel title="Cost by model" subtitle="From gen_ai.usage.* span attributes">
          {byModel.map(([model, cost]) => (
            <div className="bar-row" key={model}>
              <span className="mono">{model}</span>
              <span className="bar-track" aria-hidden="true"><span className="bar-fill" style={{ display: 'block', width: `${(cost / (byModel[0][1] || 1)) * 100}%`, background: 'var(--llm)' }} /></span>
              <span className="bar-val">{fmtUsd(cost)}</span>
            </div>
          ))}
        </Panel>
        <Panel title="Tool calls by agent" subtitle="Highest concentration first — loops surface here before they surface in transcripts">
          <TableWrap caption="Tool calls">
            <thead><tr><th scope="col">Tool</th><th scope="col">Calls</th><th scope="col">Agents</th></tr></thead>
            <tbody>
              {byTool.map(([tool, count]) => (
                <tr key={tool}>
                  <td data-label="Tool" className="mono">{tool}</td>
                  <td data-label="Calls" className="mono">{count}</td>
                  <td data-label="Agents">{data.traces.filter((t) => t.spans.some((s) => s.toolName === tool)).map((t) => initials(t.agent)).join(' · ')}</td>
                </tr>
              ))}
            </tbody>
          </TableWrap>
        </Panel>
      </div>
    </div>
  );
}
