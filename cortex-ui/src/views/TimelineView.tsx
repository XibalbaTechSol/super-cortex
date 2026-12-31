import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Pause, Play, RefreshCw, ShieldCheck } from "lucide-react";
import { api } from "../lib/api";
import { MEMORY_TYPE_COLORS, PARA_COLORS, type ParaCategory, type TimelineFeedResponse } from "../lib/types";

interface Props {
  scope: string;
  onOpenNodeInGraph: (nodeId: string) => void;
  onOpenTrace: (traceId: string) => void;
}

export function TimelineView({ scope, onOpenNodeInGraph, onOpenTrace }: Props) {
  const [feed, setFeed] = useState<TimelineFeedResponse | null>(null);
  const [brushPct, setBrushPct] = useState(100);
  const [txEnabled, setTxEnabled] = useState(false);
  const [txPct, setTxPct] = useState(100);
  const [playing, setPlaying] = useState(false);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [sessionTurns, setSessionTurns] = useState<Array<{
    turn_index?: number;
    prompt_text?: string;
    thinking_text?: string;
    response_text?: string;
    turn_hash?: string;
    created_at?: string;
  }>>([]);
  const [proofResult, setProofResult] = useState<Record<string, unknown> | null>(null);
  const [actionsList, setActionsList] = useState<Array<Record<string, unknown>>>([]);
  const [showActions, setShowActions] = useState(false);
  const [sessionMsg, setSessionMsg] = useState<string | null>(null);

  const pctToIso = useCallback(
    (pct: number): string | undefined => {
      if (!feed?.bounds.min_ts || !feed?.bounds.max_ts || pct >= 100) return undefined;
      const min = new Date(feed.bounds.min_ts).getTime();
      const max = new Date(feed.bounds.max_ts).getTime();
      if (!Number.isFinite(min) || !Number.isFinite(max) || max <= min) return undefined;
      return new Date(min + ((max - min) * pct) / 100).toISOString();
    },
    [feed?.bounds.min_ts, feed?.bounds.max_ts]
  );

  const load = useCallback(async () => {
    try {
      const res = await api.timelineFeed({
        scope: scope === "all" ? undefined : scope,
        valid_at: pctToIso(brushPct),
        tx_at: txEnabled ? pctToIso(txPct) : undefined,
        limit: 200,
      });
      setFeed(res);
    } catch {
      // handled by shell
    }
  }, [scope, brushPct, txEnabled, txPct, pctToIso]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (!playing) return;
    const timer = window.setInterval(() => {
      setBrushPct((p) => (p >= 100 ? 0 : Math.min(100, p + 4)));
    }, 650);
    return () => window.clearInterval(timer);
  }, [playing]);

  const openSession = async (sessionId: string) => {
    setSelectedSessionId(sessionId);
    setProofResult(null);
    try {
      const d = await api.sessionDetail(sessionId);
      setSessionTurns(d.turns || []);
    } catch {
      setSessionTurns([]);
    }
  };

  const verifyProof = async (sessionId: string) => {
    try {
      const p = await api.sessionProof(sessionId, 0);
      setProofResult(p);
    } catch (e) {
      setProofResult({ error: e instanceof Error ? e.message : "Proof verification failed" });
    }
  };

  const buckets = feed?.density_buckets || [];
  const maxBucket = Math.max(
    1,
    ...buckets.map((b) => b.memories + b.sessions + b.events + b.traces)
  );
  const thoughts = feed?.thoughts || [];

  return (
    <div className="view-scroll">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 660 }}>Bitemporal Timeline</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Axis E Command Deck: scrub World Time (<span className="mono">valid_at</span>) &amp; Knowledge Time (<span className="mono">tx_at</span>) across memories, <span className="mono">xb:Thought</span>, sessions &amp; hash-chain ledger
          </div>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button className={`btn btn-sm ${playing ? "btn-primary" : ""}`} onClick={() => setPlaying((v) => !v)}>
            {playing ? <Pause size={12} /> : <Play size={12} />} {playing ? "Pause" : "Time-Lapse"}
          </button>
          <button className="btn btn-sm" onClick={() => { setBrushPct(100); setTxPct(100); setTxEnabled(false); setPlaying(false); }}>
            Jump to Now
          </button>
          <button
            className="btn btn-sm"
            onClick={async () => {
              const next = !showActions;
              setShowActions(next);
              if (next) {
                const res = await api.actions({ limit: 80 }).catch(() => ({ action_count: 0, actions: [] }));
                setActionsList(res.actions || []);
              }
            }}
          >
            {showActions ? "Hide Actions" : "Actions Log"}
          </button>
          <button
            className="btn btn-sm"
            onClick={async () => {
              const res = await api.importLocalSessions().catch((e) => ({ error: String(e) }));
              setSessionMsg(`Import: ${JSON.stringify(res).slice(0, 140)}`);
              load();
            }}
          >
            Import Local
          </button>
          <button className="btn btn-sm" onClick={load}>
            <RefreshCw size={12} />
          </button>
        </div>
      </div>
      {sessionMsg && <div className="badge badge-info" style={{ width: "fit-content" }}>{sessionMsg}</div>}
      {showActions && (
        <div className="panel" style={{ padding: 12, maxHeight: 200, overflowY: "auto" }}>
          <div className="section-label" style={{ marginBottom: 6 }}>Chronological Actions ({actionsList.length})</div>
          {actionsList.slice(0, 25).map((a, idx) => (
            <div key={idx} className="mono" style={{ fontSize: 11, borderBottom: "1px solid rgba(148,163,184,0.08)", padding: "3px 0" }}>
              {String(a.tool_name || a.name || a.action || "action")} · {String(a.session_id || "")} · {String(a.created_at || "")}
            </div>
          ))}
        </div>
      )}

      {/* Density Brush + Dual Bitemporal Scrubbers */}
      <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
        <div style={{ display: "grid", gridTemplateColumns: `repeat(${Math.max(buckets.length, 1)}, 1fr)`, gap: 3, height: 64, alignItems: "end" }}>
          {buckets.map((b) => {
            const total = b.memories + b.sessions + b.events + b.traces;
            const hPct = Math.max(4, Math.round((total / maxBucket) * 100));
            const active = ((b.index + 0.5) / Math.max(buckets.length, 1)) * 100 <= brushPct;
            return (
              <div
                key={b.index}
                title={`${b.start} · ${b.memories} mem · ${b.sessions} sess · ${b.events} ev · ${b.traces} traces`}
                onClick={() => setBrushPct(Math.round(((b.index + 1) / buckets.length) * 100))}
                style={{
                  height: `${hPct}%`,
                  borderRadius: 3,
                  cursor: "pointer",
                  background: active
                    ? "linear-gradient(180deg, #38bdf8, #6366f1)"
                    : "rgba(148,163,184,0.16)",
                  transition: "all 120ms ease",
                }}
              />
            );
          })}
        </div>

        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 14 }}>
          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }}>
              <span className="section-label">World Time (valid_at)</span>
              <span className="mono" style={{ color: "var(--accent)" }}>{pctToIso(brushPct)?.slice(0, 19).replace("T", " ") || "NOW"}</span>
            </div>
            <input type="range" min={0} max={100} value={brushPct} onChange={(e) => setBrushPct(Number(e.target.value))} />
          </label>
          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11 }}>
              <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <input type="checkbox" checked={txEnabled} onChange={(e) => setTxEnabled(e.target.checked)} />
                <span className="section-label">Knowledge Time (tx_at)</span>
              </span>
              <span className="mono" style={{ color: txEnabled ? "#a78bfa" : "var(--text-dim)" }}>
                {txEnabled ? (pctToIso(txPct)?.slice(0, 19).replace("T", " ") || "NOW") : "Latest"}
              </span>
            </div>
            <input type="range" min={0} max={100} disabled={!txEnabled} value={txPct} onChange={(e) => setTxPct(Number(e.target.value))} />
          </label>
        </div>
      </div>

      {/* Three Synchronized Lanes */}
      <div className="timeline-lanes">
        {/* Lane 1: Memories & Thoughts */}
        <div className="panel lane-card">
          <div style={{ padding: "10px 12px", borderBottom: "1px solid var(--border-subtle)", display: "flex", justifyContent: "space-between" }}>
            <span className="section-label">Memories &amp; xb:Thought</span>
            <span className="badge mono">{(feed?.memories.length || 0) + thoughts.length}</span>
          </div>
          <div className="lane-scroll">
            {thoughts.slice(0, 12).map((th) => (
              <div
                key={th.exchange_id}
                className="panel"
                style={{ padding: 9, borderColor: "rgba(244,114,182,0.3)", cursor: "pointer" }}
                onClick={() => onOpenNodeInGraph(`thought_${th.exchange_id}`)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: 6, marginBottom: 4 }}>
                  <span className="badge badge-pink">xb:Thought</span>
                  <span className="mono" style={{ fontSize: 10, color: "var(--text-dim)" }}>{th.agent_id}</span>
                </div>
                <div style={{ fontSize: 12, color: "var(--text-primary)" }}>{th.thinking_text.slice(0, 160)}</div>
              </div>
            ))}
            {(feed?.memories || []).map((m) => (
              <div
                key={m.id}
                className="panel"
                style={{ padding: 9, cursor: "pointer", opacity: m.bitemporal_state === "future_at_cursor" ? 0.42 : 1 }}
                onClick={() => onOpenNodeInGraph(m.id)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: 6, marginBottom: 4 }}>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                    <span className="badge" style={{ borderColor: MEMORY_TYPE_COLORS[m.memory_type], color: MEMORY_TYPE_COLORS[m.memory_type] }}>
                      {m.memory_type}
                    </span>
                    <span className="badge">{m.epistemic_class}</span>
                    {m.para_category && (
                      <span className="badge" style={{ borderColor: PARA_COLORS[m.para_category as ParaCategory] }}>{m.para_category}</span>
                    )}
                  </div>
                  <span className={`badge ${m.bitemporal_state === "active_at_cursor" ? "badge-ok" : m.bitemporal_state === "contradicted" ? "badge-err" : ""}`}>
                    {m.bitemporal_state.replace("_at_cursor", "")}
                  </span>
                </div>
                <div style={{ fontSize: 12, fontWeight: 550, color: "var(--text-primary)" }}>{m.title}</div>
                <div style={{ display: "flex", justifyContent: "space-between", marginTop: 4, fontSize: 10.5, color: "var(--text-dim)" }}>
                  <span className="mono">{m.bitemporal.valid_from?.slice(0, 19).replace("T", " ")}</span>
                  {m.trace_id && (
                    <button
                      className="btn btn-ghost btn-sm mono"
                      style={{ padding: "1px 5px" }}
                      onClick={(e) => {
                        e.stopPropagation();
                        onOpenTrace(m.trace_id!);
                      }}
                    >
                      trace →
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>

        {/* Lane 2: Agent Sessions & Turns */}
        <div className="panel lane-card">
          <div style={{ padding: "10px 12px", borderBottom: "1px solid var(--border-subtle)", display: "flex", justifyContent: "space-between" }}>
            <span className="section-label">Agent Sessions &amp; Merkle Proofs</span>
            <span className="badge mono">{feed?.sessions.length || 0}</span>
          </div>
          <div className="lane-scroll">
            {(feed?.sessions || []).map((s) => (
              <div
                key={s.session_id}
                className="panel"
                style={{
                  padding: 9,
                  cursor: "pointer",
                  borderColor: selectedSessionId === s.session_id ? "var(--accent)" : undefined,
                }}
                onClick={() => openSession(s.session_id)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: 6 }}>
                  <span className="mono" style={{ fontSize: 11.5, color: "var(--text-primary)", fontWeight: 600 }}>
                    {s.session_id.slice(0, 22)}
                  </span>
                  <span className="badge">{s.turn_count} turns</span>
                </div>
                <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                  agent: {s.agent_id || "—"}
                </div>
                <div style={{ marginTop: 6, display: "flex", flexWrap: "wrap", gap: 6 }}>
                  <button
                    className="btn btn-sm"
                    onClick={(e) => {
                      e.stopPropagation();
                      verifyProof(s.session_id);
                    }}
                  >
                    <ShieldCheck size={12} /> Verify Merkle Proof
                  </button>
                  <button
                    className="btn btn-sm"
                    onClick={async (e) => {
                      e.stopPropagation();
                      const res = await api.sessionRebuild(s.session_id).catch((err) => ({ error: String(err) }));
                      setProofResult(res);
                    }}
                  >
                    Rebuild
                  </button>
                  <button
                    className="btn btn-sm"
                    onClick={async (e) => {
                      e.stopPropagation();
                      const res = await api.sessionCausal(s.session_id).catch((err) => ({ error: String(err) }));
                      setProofResult(res);
                    }}
                  >
                    Causal
                  </button>
                </div>
              </div>
            ))}

            {proofResult && (
              <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5, overflowX: "auto", borderColor: "var(--ok)" }}>
                {JSON.stringify(proofResult, null, 2)}
              </pre>
            )}

            {selectedSessionId && sessionTurns.length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 6 }}>
                <div className="section-label">Turns ({sessionTurns.length})</div>
                {sessionTurns.slice(0, 8).map((t, i) => (
                  <div key={i} className="panel" style={{ padding: 8, fontSize: 11 }}>
                    <div className="mono" style={{ color: "var(--accent)", marginBottom: 3 }}>turn #{t.turn_index ?? i}</div>
                    {t.prompt_text && <div style={{ color: "var(--text-secondary)" }}><strong>Q:</strong> {t.prompt_text.slice(0, 140)}</div>}
                    {t.thinking_text && <div style={{ color: "#f9a8d4", marginTop: 3 }}><strong>Thought:</strong> {t.thinking_text.slice(0, 140)}</div>}
                    {t.response_text && <div style={{ color: "var(--text-muted)", marginTop: 3 }}><strong>A:</strong> {t.response_text.slice(0, 140)}</div>}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* Lane 3: Cryptographic Hash-Chain Ledger */}
        <div className="panel lane-card">
          <div style={{ padding: "10px 12px", borderBottom: "1px solid var(--border-subtle)", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Hash-Chain Ledger</span>
            <span className={`badge ${feed?.chain.valid ? "badge-ok" : "badge-warn"}`}>
              <CheckCircle2 size={11} /> {feed?.chain.valid ? "verified" : "pending"} · {feed?.chain.event_count ?? 0}
            </span>
          </div>
          <div className="lane-scroll">
            {(feed?.strata?.namespaces || []).map((ns) => (
              <div key={ns.namespace} className="panel" style={{ padding: 8, fontSize: 11 }}>
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <span className="mono" style={{ color: "var(--text-primary)", fontWeight: 600 }}>{ns.namespace}</span>
                  <span className="badge mono">seq {ns.chain_seq}</span>
                </div>
                <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", marginTop: 2 }}>
                  root: {ns.merkle_state_root.slice(0, 20)}…
                </div>
              </div>
            ))}

            {(feed?.ledger_events || []).map((ev) => (
              <div key={ev.id} className="panel" style={{ padding: 8, fontSize: 11 }}>
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <span className="badge mono">#{ev.id} {ev.transition}</span>
                  <span className="mono" style={{ fontSize: 10, color: "var(--text-dim)" }}>{ev.timestamp?.slice(11, 19)}</span>
                </div>
                <div className="mono" style={{ fontSize: 10, color: "var(--text-muted)", marginTop: 3 }}>
                  {ev.prior_hash.slice(0, 8)} → {ev.event_hash.slice(0, 8)}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
