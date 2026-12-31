import type { ReactNode } from 'react';

export function Badge({ tone = 'neutral', children }: { tone?: 'neutral' | 'ok' | 'warn' | 'err' | 'llm' | 'tool' | 'agent' | 'retr'; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

export function StatCard({ label, value, delta, hint, children }: { label: string; value: string; delta?: string; hint?: string; children?: ReactNode }) {
  const up = delta?.startsWith('+');
  const downGood = delta?.startsWith('-') && /%/.test(delta) && !/error/i.test(label);
  return (
    <div className="stat-card">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      <div className="stat-foot">
        {delta && <span className={`delta ${up || downGood ? 'delta-up' : ''}`}>{delta}</span>}
        {hint && <span className="stat-hint">{hint}</span>}
      </div>
      {children}
    </div>
  );
}

export function Sparkline({ points, width = 180, height = 44, stroke = 'var(--accent)' }: { points: number[]; width?: number; height?: number; stroke?: string }) {
  const max = Math.max(...points);
  const min = Math.min(...points);
  const range = max - min || 1;
  const coords = points.map((p, i) => `${(i / (points.length - 1)) * width},${height - 3 - ((p - min) / range) * (height - 8)}`);
  const line = coords.join(' ');
  const area = `0,${height} ${line} ${width},${height}`;
  return (
    <svg className="spark" viewBox={`0 0 ${width} ${height}`} width={width} height={height} role="img" aria-label={`Trend, latest ${points[points.length - 1].toFixed(1)}`}>
      <polygon points={area} fill={stroke} opacity="0.12" />
      <polyline points={line} fill="none" stroke={stroke} strokeWidth="1.8" strokeLinejoin="round" />
    </svg>
  );
}

export function MetricChart({ points, label }: { points: number[]; label: string }) {
  const w = 560;
  const h = 120;
  const max = Math.max(...points) * 1.08;
  const min = 0;
  const xy = points.map((p, i) => [(i / (points.length - 1)) * w, h - 6 - ((p - min) / (max - min || 1)) * (h - 18)] as const);
  const line = xy.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
  return (
    <svg className="metric-chart" viewBox={`0 0 ${w} ${h}`} role="img" aria-label={`${label} chart`}>
      {[0.25, 0.5, 0.75].map((f) => (
        <line key={f} x1="0" x2={w} y1={h * f} y2={h * f} stroke="var(--border)" strokeDasharray="3 4" />
      ))}
      <polygon points={`0,${h} ${line} ${w},${h}`} fill="var(--accent)" opacity="0.1" />
      <polyline points={line} fill="none" stroke="var(--accent)" strokeWidth="2" strokeLinejoin="round" />
      <circle cx={xy[xy.length - 1][0]} cy={xy[xy.length - 1][1]} r="3.5" fill="var(--accent)" />
    </svg>
  );
}

/** Semantic table in a keyboard-scrollable region (modern-web-guidance: responsive-table). */
export function TableWrap({ caption, children }: { caption: string; children: ReactNode }) {
  return (
    <div className="table-wrap" tabIndex={0} role="region" aria-label={caption}>
      <table className="data-table">
        <caption>{caption}</caption>
        {children}
      </table>
    </div>
  );
}

export function EmptyState({ title, body, action }: { title: string; body: string; action?: ReactNode }) {
  return (
    <div className="empty-state" role="status">
      <div className="empty-title">{title}</div>
      <p>{body}</p>
      {action}
    </div>
  );
}

export function Panel({ title, subtitle, children, actions }: { title: string; subtitle?: string; children: ReactNode; actions?: ReactNode }) {
  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>{title}</h2>
          {subtitle && <p>{subtitle}</p>}
        </div>
        {actions}
      </header>
      {children}
    </section>
  );
}

export const fmtUsd = (n: number) => `$${n.toFixed(3)}`;
export const fmtMs = (ms: number) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`);
export const shortId = (id: string) => (id.length > 14 ? `${id.slice(0, 8)}…${id.slice(-4)}` : id);
