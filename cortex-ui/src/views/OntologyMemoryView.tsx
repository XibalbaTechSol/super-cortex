import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Bot, Brain, Plus, RefreshCw, Shield, Trash2 } from "lucide-react";
import { api } from "../lib/api";
import {
  EPISTEMIC_CLASSES,
  LIFECYCLE_STATUSES,
  MEMORY_TYPES,
  MEMORY_TYPE_COLORS,
  PARA_CATEGORIES,
  PARA_COLORS,
  VISIBILITY_SCOPES,
  type FleetAgent,
  type GraphV4Response,
  type OntologyOverviewResponse,
  type ParaCategory,
} from "../lib/types";

interface Props {
  graphData: GraphV4Response | null;
  onRefresh: () => void;
  onOpenNodeInGraph: (nodeId: string) => void;
  onOpenCreate: (mode: "memory" | "thought") => void;
}

export function OntologyMemoryView({ graphData, onRefresh, onOpenNodeInGraph, onOpenCreate }: Props) {
  const [tab, setTab] = useState<"agents" | "ledger" | "matrix" | "profile">("agents");
  const [overview, setOverview] = useState<OntologyOverviewResponse | null>(null);
  const [loadingOverview, setLoadingOverview] = useState(false);
  const [selectedAgentId, setSelectedAgentId] = useState<string>("all");
  const [agentSubTab, setAgentSubTab] = useState<"memories" | "thoughts">("memories");
  const [contradictions, setContradictions] = useState<number | null>(null);
  const [contraList, setContraList] = useState<Array<Record<string, unknown>>>([]);
  const [scanningContra, setScanningContra] = useState(false);
  const [profileData, setProfileData] = useState<Record<string, unknown> | null>(null);
  const [showRegister, setShowRegister] = useState(false);
  const [regAgentId, setRegAgentId] = useState("");
  const [regName, setRegName] = useState("");
  const [regDid, setRegDid] = useState("");
  const [newScopeId, setNewScopeId] = useState("");
  const [newScopeName, setNewScopeName] = useState("");
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  // Ledger filters
  const [q, setQ] = useState("");
  const [mtFilter, setMtFilter] = useState("");
  const [epFilter, setEpFilter] = useState("");
  const [lcFilter, setLcFilter] = useState("");
  const [visFilter, setVisFilter] = useState("");
  const [paraFilter, setParaFilter] = useState("");

  const load = useCallback(async () => {
    setLoadingOverview(true);
    try {
      const ov = await api.ontologyOverview();
      setOverview(ov);
    } catch {
      // handled by shell
    } finally {
      setLoadingOverview(false);
    }
  }, []);

  const scanContradictions = async () => {
    setScanningContra(true);
    try {
      const ct = await api.contradictions();
      setContradictions(ct.count || 0);
      setContraList(ct.contradictions || []);
    } catch {
      setContradictions(0);
    } finally {
      setScanningContra(false);
    }
  };

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    if (tab === "profile" && !profileData) {
      api.profile().then((p) => setProfileData(p)).catch(() => setProfileData({}));
    }
  }, [tab, profileData]);

  const agents: FleetAgent[] = overview?.identity.agents || graphData?.agents || [];

  const { memoryNodes, thoughtNodes } = useMemo(() => {
    const all = graphData?.nodes || [];
    const mems = all.filter((n) => n.node_kind === "memory" || n.is_telemetry);
    const ths = all.filter((n) => n.node_kind === "thought");
    return { memoryNodes: mems, thoughtNodes: ths };
  }, [graphData]);

  const selectedAgent = agents.find((a) => a.agent_id === selectedAgentId) || null;

  const matchesAgent = (agentId?: string | null, scope?: string | null) => {
    if (selectedAgentId === "all") return true;
    const aid = (agentId || "").toLowerCase();
    const target = selectedAgentId.toLowerCase();
    const handle = (selectedAgent?.handle || "").toLowerCase();
    if (aid && (aid === target || (handle && aid === handle))) return true;
    if (scope && (scope.toLowerCase().includes(target) || (handle && scope.toLowerCase().includes(handle)))) return true;
    return false;
  };

  const agentMemories = memoryNodes.filter((m) => matchesAgent(m.agent_id, m.scope));
  const agentThoughts = thoughtNodes.filter((t) => matchesAgent(t.agent_id, t.scope));

  const filteredLedger = memoryNodes.filter((n) => {
    if (mtFilter && n.memory_type !== mtFilter) return false;
    if (epFilter && n.epistemic_class !== epFilter) return false;
    if (lcFilter && n.lifecycle_status !== lcFilter) return false;
    if (visFilter && n.visibility !== visFilter) return false;
    if (paraFilter && n.para_category !== paraFilter) return false;
    if (q.trim()) {
      const low = q.trim().toLowerCase();
      if (!n.title.toLowerCase().includes(low) && !n.content.toLowerCase().includes(low) && !n.scope.toLowerCase().includes(low)) {
        return false;
      }
    }
    return true;
  });

  const renderAxisBars = (title: string, map: Record<string, number>, colorFor?: (k: string) => string) => {
    const entries = Object.entries(map);
    const total = Math.max(1, entries.reduce((a, [, v]) => a + v, 0));
    return (
      <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 9 }}>
        <div className="section-label">{title}</div>
        {entries.map(([k, v]) => (
          <div key={k} style={{ display: "flex", flexDirection: "column", gap: 3 }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 11.5 }}>
              <span style={{ color: "var(--text-secondary)" }}>{k}</span>
              <span className="mono">{v}</span>
            </div>
            <div style={{ height: 6, borderRadius: 99, background: "rgba(148,163,184,0.12)", overflow: "hidden" }}>
              <div
                style={{
                  width: `${Math.round((v / total) * 100)}%`,
                  height: "100%",
                  borderRadius: 99,
                  background: colorFor ? colorFor(k) : "var(--accent)",
                }}
              />
            </div>
          </div>
        ))}
      </div>
    );
  };

  return (
    <div className="view-scroll">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 660 }}>Agents, Memories &amp; v0.7 Ontology</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Durable <span className="mono">xb:Subject</span> identities, <span className="mono">xb:MemoryRecord</span> five-axis model, <span className="mono">xb:Thought</span> reasoning &amp; PARA classification
          </div>
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
          <div className="tabs-bar">
            <button className={`tab-btn ${tab === "agents" ? "active" : ""}`} onClick={() => setTab("agents")}>
              Agents, Memories &amp; Thoughts
            </button>
            <button className={`tab-btn ${tab === "ledger" ? "active" : ""}`} onClick={() => setTab("ledger")}>
              Memory &amp; PARA Ledger
            </button>
            <button className={`tab-btn ${tab === "matrix" ? "active" : ""}`} onClick={() => setTab("matrix")}>
              Containment &amp; Axes
            </button>
            <button className={`tab-btn ${tab === "profile" ? "active" : ""}`} onClick={() => setTab("profile")}>
              Profile
            </button>
          </div>
          <button className="btn btn-sm" onClick={() => setShowRegister((v) => !v)}>
            + Agent / Scope
          </button>
          <button className="btn btn-sm" disabled={scanningContra} onClick={scanContradictions}>
            {scanningContra ? "Scanning…" : "Scan Contradictions"}
          </button>
          <button className="btn btn-sm" onClick={() => onOpenCreate("thought")}>
            <Plus size={12} /> Thought
          </button>
          <button className="btn btn-sm btn-primary" onClick={() => onOpenCreate("memory")}>
            <Plus size={12} /> Memory
          </button>
          <button className="btn btn-sm" onClick={() => { load(); onRefresh(); }}>
            <RefreshCw size={12} />
          </button>
        </div>
      </div>

      {/* KPI Strip */}
      <div className="kpi-grid">
        <div className="kpi-card">
          <span className="section-label">Fleet Subjects</span>
          <span className="kpi-value">{agents.length}</span>
          <span className="kpi-sub">
            {overview?.identity.did_class_counts.SubjectId ?? 0} SubjectId · {overview?.identity.did_class_counts.LegacyKeyId ?? 0} LegacyKeyId
          </span>
        </div>
        <div className="kpi-card">
          <span className="section-label">Memory Records</span>
          <span className="kpi-value">{overview?.evidence_vs_telemetry.memory_records ?? memoryNodes.length}</span>
          <span className="kpi-sub">Curated xb:MemoryRecord</span>
        </div>
        <div className="kpi-card">
          <span className="section-label">Agent Thoughts</span>
          <span className="kpi-value" style={{ color: "#f9a8d4" }}>{overview?.thought_count ?? thoughtNodes.length}</span>
          <span className="kpi-sub">xb:Thought artifacts</span>
        </div>
        <div className="kpi-card">
          <span className="section-label">SOP Relations</span>
          <span className="kpi-value">{overview?.sop_relation_count ?? 0}</span>
          <span className="kpi-sub">MongoDB knowledge triples</span>
        </div>
        <div className="kpi-card">
          <span className="section-label">Untrusted Telemetry</span>
          <span className="kpi-value">{overview?.evidence_vs_telemetry.otel_spans_collection ?? 0}</span>
          <span className="kpi-sub">xb:OtelSpan (disjoint)</span>
        </div>
      </div>

      {loadingOverview && (
        <div className="badge badge-info" style={{ width: "fit-content" }}>Loading v0.7 ontology metrics from MongoDB…</div>
      )}
      {statusMsg && (
        <div className="badge badge-ok" style={{ width: "fit-content" }}>{statusMsg}</div>
      )}
      {showRegister && (
        <div className="panel" style={{ padding: 12, display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <span className="section-label">Register v0.7 Agent</span>
            <input className="input" placeholder="agent_id" value={regAgentId} onChange={(e) => setRegAgentId(e.target.value)} />
            <input className="input" placeholder="Display Name" value={regName} onChange={(e) => setRegName(e.target.value)} />
            <input className="input mono" placeholder="DID (did:integrity:agent:...)" value={regDid} onChange={(e) => setRegDid(e.target.value)} />
            <button
              className="btn btn-sm btn-primary"
              disabled={!regAgentId.trim() || !regName.trim()}
              onClick={async () => {
                const res = await api.registerAgent({ agent_id: regAgentId.trim(), name: regName.trim(), did: regDid.trim() || undefined }).catch((e) => ({ error: String(e) }));
                setStatusMsg(`Register agent: ${JSON.stringify(res).slice(0, 140)}`);
                setRegAgentId(""); setRegName(""); setRegDid("");
                load(); onRefresh();
              }}
            >
              Register Agent
            </button>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <span className="section-label">Create Namespace / Scope</span>
            <input className="input" placeholder="scope_id (e.g. project:alpha)" value={newScopeId} onChange={(e) => setNewScopeId(e.target.value)} />
            <input className="input" placeholder="Scope Name" value={newScopeName} onChange={(e) => setNewScopeName(e.target.value)} />
            <button
              className="btn btn-sm btn-primary"
              disabled={!newScopeId.trim() || !newScopeName.trim()}
              onClick={async () => {
                const res = await api.createScope({ scope_id: newScopeId.trim(), name: newScopeName.trim() }).catch((e) => ({ error: String(e) }));
                setStatusMsg(`Create scope: ${JSON.stringify(res).slice(0, 140)}`);
                setNewScopeId(""); setNewScopeName("");
                load(); onRefresh();
              }}
            >
              Create Scope
            </button>
          </div>
        </div>
      )}

      {contradictions !== null && contradictions > 0 && (
        <div className="panel" style={{ padding: 10, borderColor: "rgba(239,68,68,0.4)", display: "flex", flexDirection: "column", gap: 6 }}>
          <div className="badge badge-err" style={{ width: "fit-content" }}>
            <AlertTriangle size={13} /> {contradictions} active contradiction(s) detected across memories
          </div>
          {contraList.slice(0, 3).map((c, idx) => (
            <div key={idx} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, fontSize: 11 }}>
              <span className="mono">{JSON.stringify(c).slice(0, 120)}</span>
              <button
                className="btn btn-sm"
                onClick={async () => {
                  await api.resolveContradiction({ action: "keep_winner", winner_id: c.memory_a_id || c.winner_id, loser_id: c.memory_b_id || c.loser_id }).catch(() => {});
                  scanContradictions();
                }}
              >
                Resolve
              </button>
            </div>
          ))}
        </div>
      )}

      {tab === "agents" && (
        <div style={{ display: "grid", gridTemplateColumns: "320px 1fr", gap: 12, minHeight: 460 }}>
          {/* Agent Directory */}
          <div className="panel" style={{ overflowY: "auto", maxHeight: 620, display: "flex", flexDirection: "column" }}>
            <div
              className={`trace-item ${selectedAgentId === "all" ? "active" : ""}`}
              onClick={() => setSelectedAgentId("all")}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ fontWeight: 650, display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <Bot size={14} color="var(--accent)" /> All Agents
                </span>
                <span className="badge mono">{memoryNodes.length} mem · {thoughtNodes.length} th</span>
              </div>
              <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Tenant-wide view across every xb:Subject</div>
            </div>

            {agents.map((a) => (
              <div
                key={a.agent_id}
                className={`trace-item ${selectedAgentId === a.agent_id ? "active" : ""}`}
                onClick={() => setSelectedAgentId(a.agent_id)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: 6 }}>
                  <span style={{ fontWeight: 600, color: "var(--text-primary)" }}>{a.name}</span>
                  <span className={`badge ${a.did_class === "SubjectId" ? "badge-ok" : a.did_class === "LegacyKeyId" ? "badge-warn" : ""}`}>
                    {a.did_class || "no DID"}
                  </span>
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                  <span className="badge">liveness: {a.liveness_state}</span>
                  <span className="badge">{a.deployment_scope}</span>
                  {(a.erc8004_identities || []).some((c) => c.binding_state === "BindingVerified") && (
                    <span className="badge badge-ok">ERC-8004</span>
                  )}
                </div>
                <div style={{ fontSize: 11, color: "var(--text-dim)" }} className="mono">
                  {a.memories} mem · {a.sessions} sess · {a.asserted_by}
                </div>
              </div>
            ))}
          </div>

          {/* Agent detail + Memories / Thoughts tabs */}
          <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 12, maxHeight: 620, overflow: "hidden" }}>
            {selectedAgent && (
              <div className="panel" style={{ padding: 12, background: "rgba(6,10,18,0.7)", display: "flex", flexDirection: "column", gap: 8 }}>
                <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", gap: 8 }}>
                  <div>
                    <div style={{ fontSize: 15, fontWeight: 680 }}>{selectedAgent.name}</div>
                    <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", wordBreak: "break-all" }}>
                      {selectedAgent.did || "No DID recorded"}
                    </div>
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 5, alignItems: "center" }}>
                    <span className={`badge ${selectedAgent.did_class === "SubjectId" ? "badge-ok" : "badge-warn"}`}>
                      {selectedAgent.did_class || "unclassified"}
                    </span>
                    <span className="badge">role: {selectedAgent.agent_role}</span>
                    <span className="badge">liveness: {selectedAgent.liveness_state}</span>
                  </div>
                </div>
                {(selectedAgent.erc8004_identities || []).length > 0 && (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {selectedAgent.erc8004_identities.map((c, idx) => (
                      <span
                        key={idx}
                        className={`badge mono ${c.binding_state === "BindingVerified" ? "badge-ok" : c.binding_state === "BindingRevoked" ? "badge-err" : "badge-warn"}`}
                      >
                        <Shield size={11} /> ERC-8004 chain {c.chain_id} #{c.token_id} ({c.binding_state})
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <div className="tabs-bar">
                <button className={`tab-btn ${agentSubTab === "memories" ? "active" : ""}`} onClick={() => setAgentSubTab("memories")}>
                  Memories ({agentMemories.length})
                </button>
                <button className={`tab-btn ${agentSubTab === "thoughts" ? "active" : ""}`} onClick={() => setAgentSubTab("thoughts")}>
                  xb:Thought ({agentThoughts.length})
                </button>
              </div>
              <span className="badge badge-info">v0.7 five-axis projection</span>
            </div>

            <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column", gap: 8 }}>
              {agentSubTab === "memories" ? (
                agentMemories.length === 0 ? (
                  <div style={{ padding: 24, textAlign: "center", color: "var(--text-muted)" }}>
                    No memories recorded for this agent yet.
                  </div>
                ) : (
                  agentMemories.map((m) => (
                    <div
                      key={m.id}
                      className="panel"
                      style={{ padding: 11, cursor: "pointer" }}
                      onClick={() => onOpenNodeInGraph(m.id)}
                    >
                      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", gap: 6, marginBottom: 5 }}>
                        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                          <span className="badge" style={{ borderColor: MEMORY_TYPE_COLORS[m.memory_type], color: MEMORY_TYPE_COLORS[m.memory_type] }}>
                            {m.memory_type}
                          </span>
                          <span className="badge">{m.epistemic_class}</span>
                          <span className="badge">{m.lifecycle_status}</span>
                          <span className="badge">{m.visibility}</span>
                          {m.para_category && (
                            <span className="badge" style={{ borderColor: PARA_COLORS[m.para_category as ParaCategory] }}>
                              PARA: {m.para_category}
                            </span>
                          )}
                          {m.is_telemetry && <span className="badge badge-untrusted">untrusted OTel</span>}
                        </div>
                        <button
                          className="btn btn-ghost btn-sm"
                          onClick={(e) => {
                            e.stopPropagation();
                            onOpenNodeInGraph(m.id);
                          }}
                        >
                          <Brain size={12} /> 3D
                        </button>
                      </div>
                      <div style={{ fontWeight: 600, color: "var(--text-primary)", marginBottom: 3 }}>{m.title}</div>
                      <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>{m.content.slice(0, 260)}</div>
                      {(m.triples || []).length > 0 && (
                        <div style={{ marginTop: 6, display: "flex", flexWrap: "wrap", gap: 4 }}>
                          {m.triples!.slice(0, 3).map((tr, i) => (
                            <span key={i} className="badge mono" style={{ fontSize: 10 }}>
                              {tr.subject} → {tr.predicate} → {tr.object}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))
                )
              ) : agentThoughts.length === 0 ? (
                <div style={{ padding: 24, textAlign: "center", color: "var(--text-muted)" }}>
                  No <span className="mono">xb:Thought</span> reasoning exchanges found. Use <strong>+ Thought</strong> to anchor one.
                </div>
              ) : (
                agentThoughts.map((th) => (
                  <div
                    key={th.id}
                    className="panel"
                    style={{ padding: 11, borderColor: "rgba(244,114,182,0.34)", cursor: "pointer" }}
                    onClick={() => onOpenNodeInGraph(th.id)}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 5 }}>
                      <div style={{ display: "flex", gap: 5, flexWrap: "wrap" }}>
                        <span className="badge badge-pink">xb:Thought</span>
                        <span className="badge">epistemic: inference</span>
                        <span className="badge">visibility: private</span>
                        {th.para_category && <span className="badge">PARA: {th.para_category}</span>}
                      </div>
                      <span className="mono" style={{ fontSize: 10.5, color: "var(--text-dim)" }}>{th.agent_id}</span>
                    </div>
                    {th.prompt_text && (
                      <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginBottom: 4 }}>
                        <strong>Prompt:</strong> {th.prompt_text.slice(0, 180)}
                      </div>
                    )}
                    <div style={{ fontSize: 12, color: "var(--text-primary)", whiteSpace: "pre-wrap" }}>
                      {th.thinking_text || th.content}
                    </div>
                    {th.response_text && (
                      <div style={{ fontSize: 11.5, color: "var(--text-secondary)", marginTop: 4 }}>
                        <strong>Response:</strong> {th.response_text.slice(0, 180)}
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      {tab === "ledger" && (
        <>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            <input className="input" style={{ width: 220 }} placeholder="Search memories…" value={q} onChange={(e) => setQ(e.target.value)} />
            <select className="select" value={mtFilter} onChange={(e) => setMtFilter(e.target.value)}>
              <option value="">Type: All</option>
              {MEMORY_TYPES.map((v) => <option key={v} value={v}>{v}</option>)}
            </select>
            <select className="select" value={epFilter} onChange={(e) => setEpFilter(e.target.value)}>
              <option value="">Warrant: All</option>
              {EPISTEMIC_CLASSES.map((v) => <option key={v} value={v}>{v}</option>)}
            </select>
            <select className="select" value={lcFilter} onChange={(e) => setLcFilter(e.target.value)}>
              <option value="">Lifecycle: All</option>
              {LIFECYCLE_STATUSES.map((v) => <option key={v} value={v}>{v}</option>)}
            </select>
            <select className="select" value={visFilter} onChange={(e) => setVisFilter(e.target.value)}>
              <option value="">Visibility: All</option>
              {VISIBILITY_SCOPES.map((v) => <option key={v} value={v}>{v}</option>)}
            </select>
            <select className="select" value={paraFilter} onChange={(e) => setParaFilter(e.target.value)}>
              <option value="">PARA: All</option>
              {PARA_CATEGORIES.map((v) => <option key={v} value={v}>{v}</option>)}
            </select>
          </div>

          <div className="data-table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Title</th>
                  <th>Memory Type</th>
                  <th>Warrant</th>
                  <th>Lifecycle</th>
                  <th>Visibility</th>
                  <th>PARA</th>
                  <th>SOP Triples</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {filteredLedger.map((n) => (
                  <tr key={n.id}>
                    <td style={{ color: "var(--text-primary)", fontWeight: 500, cursor: "pointer" }} onClick={() => onOpenNodeInGraph(n.id)}>
                      {n.title}
                    </td>
                    <td><span className="badge" style={{ borderColor: MEMORY_TYPE_COLORS[n.memory_type] }}>{n.memory_type}</span></td>
                    <td>{n.epistemic_class}</td>
                    <td>{n.lifecycle_status}</td>
                    <td>{n.visibility}</td>
                    <td>{n.para_category || "area"}</td>
                    <td className="mono">{n.triples?.length || 0}</td>
                    <td>
                      <button
                        className="btn btn-ghost btn-sm"
                        title="Forget memory"
                        onClick={async () => {
                          await api.forgetMemory(n.id);
                          onRefresh();
                          load();
                        }}
                      >
                        <Trash2 size={12} />
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {tab === "matrix" && overview && (
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))", gap: 12 }}>
          {renderAxisBars("Axis A · Memory Type (rdf:type)", overview.axes.memory_type, (k) => MEMORY_TYPE_COLORS[k as keyof typeof MEMORY_TYPE_COLORS] || "#38bdf8")}
          {renderAxisBars("Axis B · Epistemic Class", overview.axes.epistemic_class)}
          {renderAxisBars("Axis C · Lifecycle Status", overview.axes.lifecycle_status)}
          {renderAxisBars("Axis D · Visibility Scope", overview.axes.visibility)}
          {overview.para_counts && renderAxisBars("PARA Inference Distribution", overview.para_counts, (k) => PARA_COLORS[k as ParaCategory] || "#38bdf8")}

          <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
            <div className="section-label">Active xb:MemoryShare Grants ({overview.containment.memory_shares.length})</div>
            {overview.containment.memory_shares.length === 0 ? (
              <div style={{ fontSize: 12, color: "var(--text-muted)" }}>No cross-tenant memory shares active. Default containment is private/tenant.</div>
            ) : (
              overview.containment.memory_shares.map((s, i) => (
                <div key={i} className="panel" style={{ padding: 8, fontSize: 11 }}>
                  <div className="mono">→ {s.recipient_kind}: {s.recipient_id}</div>
                  <div style={{ color: "var(--text-muted)" }}>{s.purpose}</div>
                  <div className="mono" style={{ color: "var(--text-dim)" }}>expires: {s.expires_at}</div>
                </div>
              ))
            )}
          </div>
        </div>
      )}

      {tab === "profile" && (
        <div className="panel" style={{ padding: 14 }}>
          <div className="section-label" style={{ marginBottom: 8 }}>Synthesized Cognitive Profile (/api/profile)</div>
          <pre className="mono" style={{ margin: 0, fontSize: 11, maxHeight: 420, overflowY: "auto" }}>
            {JSON.stringify(profileData || { status: "loading" }, null, 2)}
          </pre>
        </div>
      )}
    </div>
  );
}
