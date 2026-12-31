import { useState } from 'react';
import type { Dataset } from '../types';
import { Badge, EmptyState, Panel } from '../components';

export default function SessionsView({
  data,
  onOpenTrace,
}: {
  data: Dataset;
  onOpenTrace: (id: string) => void;
}) {
  const [sessionId, setSessionId] = useState(data.sessions[0]?.id ?? null);
  const session = data.sessions.find((s) => s.id === sessionId) ?? data.sessions[0];

  if (!session) {
    return <EmptyState title="No sessions" body="Sessions appear here once an agent harness exports turn transcripts." />;
  }

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>Sessions</h2>
          <p>Multi-turn agent sessions with Merkle-committed turns. Each turn links to the spans that executed it and the memories it produced — the same evidence chain the <span className="mono">.cortex.proof</span> export attests.</p>
        </div>
        <div className="view-head-actions">
          <button type="button" className="btn btn-sm" onClick={() => onOpenTrace(session.traceId)}>Open trace waterfall</button>
        </div>
      </div>

      <div className="split-list">
        <Panel title="Sessions" subtitle={`${data.sessions.length} fixture sessions`}>
          <div className="node-list" role="listbox" aria-label="Agent sessions">
            {data.sessions.map((s) => (
              <button key={s.id} type="button" role="option" aria-selected={s.id === session.id} aria-current={s.id === session.id} onClick={() => setSessionId(s.id)}>
                <strong>{s.title}</strong>
                <span className="mono stat-hint" style={{ display: 'block', marginTop: 2 }}>
                  {s.agent} · {s.id} · started {s.startedAt} · {s.durationMin}min · {s.turns.length} turns
                </span>
              </button>
            ))}
          </div>
        </Panel>

        <Panel
          title={session.title}
          subtitle={`${session.agent} · ${session.id} · Merkle root committed per turn`}
          actions={<Badge tone="ok">proof available</Badge>}
        >
          {session.turns.map((turn) => (
            <div className="turn" key={turn.index}>
              <span className={`turn-role ${turn.role}`}>{turn.role}</span>
              <div>
                <p className="turn-text">{turn.text}</p>
                <div className="turn-links">
                  <span className="stat-hint mono">+{turn.offsetMin}min</span>
                  {turn.spanIds.map((id) => (
                    <button key={id} type="button" className="btn-quiet btn-sm mono" onClick={() => onOpenTrace(session.traceId)} title="Open in waterfall">{id}</button>
                  ))}
                  {turn.memoryIds.map((id) => <Badge key={id} tone="tool">{id}</Badge>)}
                </div>
              </div>
            </div>
          ))}
          <p className="stat-hint" style={{ marginTop: 12 }}>
            Turn hashes chain into a domain-separated Merkle tree (<span className="mono">memory_session_merkle_root</span>); inclusion proofs export as <span className="mono">.cortex.proof</span>.
          </p>
        </Panel>
      </div>
    </div>
  );
}
