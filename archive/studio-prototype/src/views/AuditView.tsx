import type { Dataset } from '../types';
import { Badge, Panel, TableWrap } from '../components';

export default function AuditView({ data }: { data: Dataset }) {
  const verified = data.auditEvents.filter((e) => e.verified).length;

  return (
    <div>
      <div className="view-head">
        <div>
          <h2>Audit &amp; Provenance</h2>
          <p>Every state transition extends a per-namespace SHA-256 hash chain anchored to a 256-bit StateSMT root. If a link breaks, verification fails loudly here — tampering has nowhere to hide.</p>
        </div>
        <div className="view-head-actions">
          <Badge tone={verified === data.auditEvents.length ? 'ok' : 'err'}>
            chain {verified}/{data.auditEvents.length} verified
          </Badge>
        </div>
      </div>

      <div className="grid-2" style={{ alignItems: 'start' }}>
        <Panel title="Event ledger" subtitle="remember · contradict · supersede · forget · link_entities · otlp_ingest">
          <TableWrap caption="Hash-chained events">
            <thead><tr><th scope="col">Seq</th><th scope="col">Type</th><th scope="col">Namespace</th><th scope="col">Actor</th><th scope="col">Hash</th><th scope="col">Status</th></tr></thead>
            <tbody>
              {data.auditEvents.map((e) => (
                <tr key={e.seq}>
                  <td data-label="Seq" className="mono">{e.seq}</td>
                  <td data-label="Type" className="mono">{e.type}</td>
                  <td data-label="Namespace" className="mono">{e.namespace}</td>
                  <td data-label="Actor">{e.actor}</td>
                  <td data-label="Hash" className="mono" title={e.eventHash}>{e.eventHash.slice(0, 6)}…</td>
                  <td data-label="Status">{e.verified ? <Badge tone="ok">verified</Badge> : <Badge tone="err" >failed</Badge>}</td>
                </tr>
              ))}
            </tbody>
          </TableWrap>
        </Panel>

        <div>
          <Panel title="Contradiction scanner" subtitle="Temporal contradiction invalidation flags incompatible bitemporal facts">
            <div className="feed">
              <div className="feed-row">
                <span className="feed-time mono">mem-4 ↔ mem-11</span>
                <Badge tone="err">contradicts</Badge>
                <span>Overlapping validity windows assert incompatible storage decisions. Newest assertion wins; the loser is tombstoned, not deleted.</span>
              </div>
              <div className="feed-row">
                <span className="feed-time mono">mem-0 → mem-1</span>
                <Badge tone="warn">superseded</Badge>
                <span>mem-0 was superseded by mem-1 at the SQLite→Mongo cutover. Chain link preserved for replay.</span>
              </div>
              <div className="feed-row">
                <span className="feed-time mono">namespace</span>
                <Badge tone="ok">clean</Badge>
                <span>agent:hermes queue: no open contradictions, chain head matches StateSMT root.</span>
              </div>
            </div>
          </Panel>

          <Panel title="Verify replay" subtitle="Recomputes every namespace chain from the ledger and compares heads">
            <dl className="kv">
              <dt>Method</dt><dd className="mono">verify-replay / verify_chain</dd>
              <dt>Namespaces checked</dt><dd className="mono">{data.namespaces.length}</dd>
              <dt>Last run</dt><dd className="mono">10:36:41 · 38ms</dd>
              <dt>Result</dt><dd><Badge tone="ok">all heads match</Badge> <span className="stat-hint">(1 fixture event intentionally unverified)</span></dd>
            </dl>
          </Panel>
        </div>
      </div>
    </div>
  );
}
