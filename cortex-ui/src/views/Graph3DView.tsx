import { useEffect, useMemo, useState } from "react";
import {
  Activity,
  Clock,
  Layers,
  List,
  RotateCcw,
  Search,
  ShieldAlert,
  Trash2,
  X,
} from "lucide-react";
import { api } from "../lib/api";
import {
  EPISTEMIC_CLASSES,
  LIFECYCLE_STATUSES,
  MEMORY_TYPES,
  MEMORY_TYPE_COLORS,
  PARA_CATEGORIES,
  PARA_COLORS,
  VISIBILITY_SCOPES,
  type GraphLink,
  type GraphNode,
  type GraphV4Response,
  type ParaCategory,
} from "../lib/types";
import {
  ThreeGraphCanvas,
  type GraphColorMode,
  type GraphLayoutMode,
} from "../components/ThreeGraphCanvas";

interface Props {
  data: GraphV4Response | null;
  scope: string;
  selectedId: string | null;
  onSelectId: (id: string | null) => void;
  onRefresh: () => void;
  onOpenTrace: (traceId: string) => void;
  onOpenTimeline: () => void;
  onFocusScope: (scope: string) => void;
}

export function Graph3DView({
  data,
  scope,
  selectedId,
  onSelectId,
  onRefresh,
  onOpenTrace,
  onOpenTimeline,
  onFocusScope,
}: Props) {
  const [layout, setLayout] = useState<GraphLayoutMode>("constellation");
  const [colorMode, setColorMode] = useState<GraphColorMode>("memory_type");
  const [autoRotate, setAutoRotate] = useState(true);
  const [listMode, setListMode] = useState(false);
  const [resetSignal, setResetSignal] = useState(0);
  const [search, setSearch] = useState("");
  const [showThoughts, setShowThoughts] = useState(true);
  const [showTelemetry, setShowTelemetry] = useState(true);
  const [memTypeFilter, setMemTypeFilter] = useState<string>("");
  const [epistemicFilter, setEpistemicFilter] = useState<string>("");
  const [lifecycleFilter, setLifecycleFilter] = useState<string>("");
  const [visibilityFilter, setVisibilityFilter] = useState<string>("");
  const [paraFilter, setParaFilter] = useState<string>("");
  const [manifoldCoords, setManifoldCoords] = useState<Record<string, [number, number, number]>>({});
  const [busyDelete, setBusyDelete] = useState(false);
  const [lens, setLens] = useState<string>("");
  const [lensInfo, setLensInfo] = useState<string | null>(null);
  const [nodeActionResult, setNodeActionResult] = useState<string | null>(null);
  const [composerOpen, setComposerOpen] = useState(false);
  const [newNodeTitle, setNewNodeTitle] = useState("");
  const [relSub, setRelSub] = useState("");
  const [relPred, setRelPred] = useState("relates_to");
  const [relObj, setRelObj] = useState("");

  // Pull spectral action manifold coordinates lazily when switching to manifold layout
  useEffect(() => {
    if (layout !== "manifold" || Object.keys(manifoldCoords).length > 0) return;
    api.actionManifold(scope === "all" ? "shared" : scope)
      .then((res) => {
        const next: Record<string, [number, number, number]> = {};
        for (const p of res.points || []) {
          const id = p.id || p.node_id;
          if (!id) continue;
          const x = p.coords?.[0] ?? p.x ?? 0;
          const y = p.coords?.[1] ?? p.y ?? 0;
          const z = p.coords?.[2] ?? p.z ?? 0;
          next[id] = [x * 160, y * 160, z * 160];
        }
        for (const n of res.nodes || []) {
          if (!n.id) continue;
          next[n.id] = [
            (n.pos3D?.[0] ?? n.x ?? 0) * 1.1,
            (n.pos3D?.[1] ?? n.y ?? 0) * 1.1,
            (n.pos3D?.[2] ?? n.z ?? 0) * 1.1,
          ];
        }
        setManifoldCoords(next);
      })
      .catch(() => {
        // Fallback gracefully to constellation coordinates
      });
  }, [layout, scope, manifoldCoords]);

  const { filteredNodes, filteredLinks } = useMemo(() => {
    const allNodes = data?.nodes || [];
    const allLinks = data?.links || [];
    const kept = allNodes.filter((n) => {
      if (n.node_kind === "shared_hub" || n.node_kind === "agent_hub" || n.node_kind === "scope_hub") {
        return true;
      }
      if (n.node_kind === "thought" && !showThoughts) return false;
      if (n.is_telemetry && !showTelemetry) return false;
      if (memTypeFilter && n.memory_type !== memTypeFilter) return false;
      if (epistemicFilter && n.epistemic_class !== epistemicFilter) return false;
      if (lifecycleFilter && n.lifecycle_status !== lifecycleFilter) return false;
      if (visibilityFilter && n.visibility !== visibilityFilter) return false;
      if (paraFilter && n.para_category !== paraFilter) return false;
      return true;
    });
    const ids = new Set(kept.map((n) => n.id));
    const keptLinks: GraphLink[] = allLinks.filter((l) => ids.has(l.source) && ids.has(l.target));
    return { filteredNodes: kept, filteredLinks: keptLinks };
  }, [
    data,
    showThoughts,
    showTelemetry,
    memTypeFilter,
    epistemicFilter,
    lifecycleFilter,
    visibilityFilter,
    paraFilter,
  ]);

  const selectedNode: GraphNode | null = useMemo(() => {
    if (!selectedId || !data) return null;
    return data.nodes.find((n) => n.id === selectedId) || null;
  }, [data, selectedId]);

  const handleLensChange = async (nextLens: string) => {
    setLens(nextLens);
    if (!nextLens) {
      setLensInfo(null);
      return;
    }
    try {
      const res = await api.v3GraphLens(nextLens, scope === "all" ? "shared" : scope, 180);
      const count = Array.isArray((res as Record<string, unknown>).nodes)
        ? ((res as Record<string, unknown>).nodes as unknown[]).length
        : 0;
      setLensInfo(`Lens ${nextLens}: ${count} projected node(s)`);
    } catch {
      setLensInfo(`Lens ${nextLens} unavailable`);
    }
  };

  const handleForget = async (id: string) => {
    setBusyDelete(true);
    try {
      await api.forgetMemory(id);
      onSelectId(null);
      onRefresh();
    } finally {
      setBusyDelete(false);
    }
  };

  const ladderIdx = (vis: string) => {
    const i = VISIBILITY_SCOPES.indexOf(vis as (typeof VISIBILITY_SCOPES)[number]);
    return i < 0 ? 0 : i;
  };

  return (
    <div className="graph-stage">
      {/* Floating top toolbar */}
      <div className="graph-toolbar">
        <div className="tabs-bar">
          {(
            [
              ["constellation", "Constellation"],
              ["strata", "Ontology Strata"],
              ["bitemporal", "Bitemporal Depth"],
              ["manifold", "Action Manifold"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              className={`tab-btn ${layout === id ? "active" : ""}`}
              onClick={() => setLayout(id)}
            >
              {label}
            </button>
          ))}
        </div>

        <select
          className="select"
          value={colorMode}
          onChange={(e) => setColorMode(e.target.value as GraphColorMode)}
          aria-label="Color mode"
        >
          <option value="memory_type">Color: Memory Type (Axis A)</option>
          <option value="para">Color: PARA Category</option>
          <option value="lifecycle">Color: Lifecycle (Axis C)</option>
          <option value="visibility">Color: Visibility (Axis D)</option>
        </select>

        <button
          className={`btn btn-sm ${autoRotate ? "btn-primary" : ""}`}
          onClick={() => setAutoRotate((v) => !v)}
        >
          {autoRotate ? "Orbiting" : "Orbit Paused"}
        </button>

        <button className="btn btn-sm" onClick={() => setResetSignal((n) => n + 1)}>
          <RotateCcw size={12} /> Reset
        </button>

        <button
          className={`btn btn-sm ${listMode ? "btn-primary" : ""}`}
          onClick={() => setListMode((v) => !v)}
        >
          <List size={12} /> {listMode ? "3D View" : "List View"}
        </button>

        <select
          className="select"
          value={lens}
          onChange={(e) => handleLensChange(e.target.value)}
          aria-label="v3 Graph Lens"
        >
          <option value="">Lens: Default</option>
          <option value="zep_sop">Lens: Zep SOP</option>
          <option value="sae_mechanistic">Lens: SAE Mechanistic</option>
          <option value="spectral_gsp">Lens: Spectral GSP</option>
          <option value="path_governance">Lens: Path Governance</option>
          <option value="action_manifold">Lens: Action Manifold</option>
          <option value="union">Lens: Union</option>
        </select>

        <button className="btn btn-sm" onClick={() => setComposerOpen((v) => !v)}>
          + Node / Rel
        </button>

        <span className="badge mono">
          {filteredNodes.length} nodes · {filteredLinks.length} links
        </span>
        {lensInfo && <span className="badge badge-violet">{lensInfo}</span>}
      </div>

      {composerOpen && (
        <div className="glass-panel" style={{ position: "absolute", top: 62, left: 14, width: 320, padding: 12, zIndex: 20, display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Create Node / Relation</span>
            <button className="btn btn-ghost btn-sm" onClick={() => setComposerOpen(false)}><X size={12} /></button>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <input className="input" style={{ flex: 1 }} placeholder="Node title…" value={newNodeTitle} onChange={(e) => setNewNodeTitle(e.target.value)} />
            <button
              className="btn btn-sm btn-primary"
              disabled={!newNodeTitle.trim()}
              onClick={async () => {
                await api.createNode({ title: newNodeTitle.trim(), content: newNodeTitle.trim(), scope: scope === "all" ? "shared" : scope }).catch(() => {});
                setNewNodeTitle("");
                onRefresh();
              }}
            >
              Add
            </button>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <input className="input" placeholder="Subject" value={relSub} onChange={(e) => setRelSub(e.target.value)} />
            <input className="input" placeholder="Predicate" value={relPred} onChange={(e) => setRelPred(e.target.value)} />
            <input className="input" placeholder="Object" value={relObj} onChange={(e) => setRelObj(e.target.value)} />
            <button
              className="btn btn-sm"
              disabled={!relSub.trim() || !relObj.trim()}
              onClick={async () => {
                await api.createRelation({ subject: relSub.trim(), predicate: relPred.trim() || "relates_to", object: relObj.trim() }).catch(() => {});
                setRelSub("");
                setRelObj("");
                onRefresh();
              }}
            >
              Add Relation
            </button>
          </div>
        </div>
      )}

      {/* Main canvas or accessible table fallback */}
      {!listMode ? (
        <ThreeGraphCanvas
          nodes={filteredNodes}
          links={filteredLinks}
          layout={layout}
          colorMode={colorMode}
          selectedId={selectedId}
          searchQuery={search}
          autoRotate={autoRotate}
          manifoldCoords={manifoldCoords}
          resetSignal={resetSignal}
          onSelect={(n) => onSelectId(n?.id || null)}
        />
      ) : (
        <div
          style={{
            position: "absolute",
            inset: "62px 14px 72px 14px",
            overflowY: "auto",
            right: selectedNode ? 394 : 14,
          }}
        >
          <div className="data-table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Title</th>
                  <th>Ontology Class</th>
                  <th>Axis A / B / C / D</th>
                  <th>PARA</th>
                  <th>Triples</th>
                  <th>Scope</th>
                </tr>
              </thead>
              <tbody>
                {filteredNodes.map((n) => (
                  <tr key={n.id} style={{ cursor: "pointer" }} onClick={() => onSelectId(n.id)}>
                    <td style={{ color: "var(--text-primary)", fontWeight: 500 }}>{n.title}</td>
                    <td>
                      <span className={`badge ${n.is_telemetry ? "badge-untrusted" : n.node_kind === "thought" ? "badge-pink" : ""}`}>
                        {n.ontology_class}
                      </span>
                    </td>
                    <td>
                      <span className="mono" style={{ fontSize: 11 }}>
                        {n.memory_type} · {n.epistemic_class} · {n.lifecycle_status} · {n.visibility}
                      </span>
                    </td>
                    <td>
                      {n.para_category && (
                        <span className="badge" style={{ borderColor: PARA_COLORS[n.para_category as ParaCategory] }}>
                          {n.para_category}
                        </span>
                      )}
                    </td>
                    <td className="mono">{n.triples?.length || 0}</td>
                    <td className="mono" style={{ fontSize: 11 }}>{n.scope}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Right glassmorphic node inspector */}
      {selectedNode && (
        <aside className="glass-panel graph-inspector">
          <div
            style={{
              padding: "12px 14px",
              borderBottom: "1px solid var(--border-subtle)",
              display: "flex",
              alignItems: "flex-start",
              justifyContent: "space-between",
              gap: 8,
            }}
          >
            <div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginBottom: 4 }}>
                <span className={`badge ${selectedNode.is_telemetry ? "badge-untrusted" : selectedNode.node_kind === "thought" ? "badge-pink" : "badge-info"}`}>
                  {selectedNode.ontology_class}
                </span>
                {selectedNode.para_category && (
                  <span className="badge">{selectedNode.para_category.toUpperCase()}</span>
                )}
              </div>
              <div style={{ fontSize: 14, fontWeight: 650, color: "var(--text-primary)" }}>
                {selectedNode.title}
              </div>
            </div>
            <button className="btn btn-ghost btn-sm" onClick={() => onSelectId(null)} aria-label="Close inspector">
              <X size={14} />
            </button>
          </div>

          <div className="inspector-body">
            {selectedNode.node_kind === "thought" && (
              <div className="badge badge-pink" style={{ whiteSpace: "normal", padding: "7px 10px" }}>
                v0.7 xb:Thought — intermediate reasoning artifact (evidence of process, never a fact and never an authorization).
              </div>
            )}

            {selectedNode.is_telemetry && (
              <div className="badge badge-untrusted" style={{ whiteSpace: "normal", padding: "7px 10px" }}>
                <ShieldAlert size={13} /> Untrusted xb:OtelSpan telemetry — disjoint from signed xb:ExecutionSpan evidence.
              </div>
            )}

            {/* Agent Subject / Identity Inspector */}
            {selectedNode.node_kind === "agent_hub" && (
              <div className="panel" style={{ padding: 10, display: "flex", flexDirection: "column", gap: 8 }}>
                <div className="section-label">v0.7 Identity & FleetMembership</div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
                  <span className={`badge ${selectedNode.did_class === "SubjectId" ? "badge-ok" : "badge-warn"}`}>
                    {selectedNode.did_class || "unclassified DID"}
                  </span>
                  <span className="badge">liveness: {selectedNode.liveness_state || "unknown"}</span>
                  <span className="badge">{selectedNode.deployment_scope || "dedicated_local"}</span>
                </div>
                {selectedNode.did && (
                  <div className="mono" style={{ fontSize: 10.5, wordBreak: "break-all", color: "var(--text-secondary)" }}>
                    {selectedNode.did}
                  </div>
                )}
                <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                  asserted_by: <span className="mono">{selectedNode.asserted_by || "cortex-roster"}</span>
                </div>
                {(selectedNode.erc8004_identities || []).length > 0 && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <div className="section-label">ERC-8004 Passports</div>
                    {selectedNode.erc8004_identities!.map((c, idx) => (
                      <div key={idx} className="panel" style={{ padding: 6, fontSize: 11 }}>
                        <div style={{ display: "flex", justifyContent: "space-between" }}>
                          <span className="mono">chain {c.chain_id} · #{c.token_id}</span>
                          <span className={`badge ${c.binding_state === "BindingVerified" ? "badge-ok" : c.binding_state === "BindingRevoked" ? "badge-err" : "badge-warn"}`}>
                            {c.binding_state}
                          </span>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
                <button
                  className="btn btn-sm btn-primary"
                  onClick={() => onFocusScope(selectedNode.scope)}
                >
                  Focus Agent Scope
                </button>
              </div>
            )}

            {/* Thought details */}
            {selectedNode.node_kind === "thought" ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                {selectedNode.prompt_text && (
                  <div>
                    <div className="section-label" style={{ marginBottom: 4 }}>Prompt</div>
                    <div className="panel" style={{ padding: 9, fontSize: 12, color: "var(--text-secondary)", whiteSpace: "pre-wrap" }}>
                      {selectedNode.prompt_text}
                    </div>
                  </div>
                )}
                <div>
                  <div className="section-label" style={{ marginBottom: 4 }}>Thinking / CoT</div>
                  <div className="panel" style={{ padding: 9, fontSize: 12, color: "var(--text-primary)", whiteSpace: "pre-wrap" }}>
                    {selectedNode.thinking_text || selectedNode.content}
                  </div>
                </div>
                {selectedNode.response_text && (
                  <div>
                    <div className="section-label" style={{ marginBottom: 4 }}>Response</div>
                    <div className="panel" style={{ padding: 9, fontSize: 12, color: "var(--text-secondary)", whiteSpace: "pre-wrap" }}>
                      {selectedNode.response_text}
                    </div>
                  </div>
                )}
                {(selectedNode.tool_calls || []).length > 0 && (
                  <div>
                    <div className="section-label" style={{ marginBottom: 4 }}>Tool Calls ({selectedNode.tool_calls!.length})</div>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                      {selectedNode.tool_calls!.map((tc, i) => (
                        <span key={i} className="badge mono">{tc.name || "tool"}</span>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div>
                <div className="section-label" style={{ marginBottom: 4 }}>Content</div>
                <div className="panel" style={{ padding: 10, fontSize: 12, color: "var(--text-primary)", whiteSpace: "pre-wrap" }}>
                  {selectedNode.content}
                </div>
              </div>
            )}

            {/* Five v0.7 Axes */}
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
              <div className="panel" style={{ padding: 8 }}>
                <div className="section-label">Axis A · Type</div>
                <div style={{ fontWeight: 600, color: MEMORY_TYPE_COLORS[selectedNode.memory_type] }}>
                  {selectedNode.memory_type}
                </div>
              </div>
              <div className="panel" style={{ padding: 8 }}>
                <div className="section-label">Axis B · Warrant</div>
                <div style={{ fontWeight: 600 }}>{selectedNode.epistemic_class}</div>
              </div>
              <div className="panel" style={{ padding: 8 }}>
                <div className="section-label">Axis C · Lifecycle</div>
                <div style={{ fontWeight: 600 }}>{selectedNode.lifecycle_status}</div>
              </div>
              <div className="panel" style={{ padding: 8 }}>
                <div className="section-label">Axis D · Namespace</div>
                <div style={{ fontWeight: 600 }}>{selectedNode.namespace_scope}</div>
              </div>
            </div>

            {/* Containment ladder */}
            <div>
              <div className="section-label" style={{ marginBottom: 5 }}>Visibility Containment Ladder</div>
              <div className="ladder">
                {VISIBILITY_SCOPES.map((vs, idx) => (
                  <div key={vs} className={`ladder-step ${idx <= ladderIdx(selectedNode.visibility) ? "reached" : ""}`}>
                    {vs}
                  </div>
                ))}
              </div>
            </div>

            {/* SOP Triples */}
            {(selectedNode.triples || []).length > 0 && (
              <div>
                <div className="section-label" style={{ marginBottom: 5 }}>Extracted SOP Triples ({selectedNode.triples!.length})</div>
                <div className="panel" style={{ padding: 8, display: "flex", flexDirection: "column", gap: 5 }}>
                  {selectedNode.triples!.map((tr, idx) => (
                    <div key={idx} className="mono" style={{ fontSize: 11, lineHeight: 1.35 }}>
                      <span style={{ color: "var(--mt-semantic)" }}>{tr.subject}</span>
                      {" → "}
                      <span style={{ color: "var(--mt-procedural)" }}>{tr.predicate}</span>
                      {" → "}
                      <span style={{ color: "var(--mt-episodic)" }}>{tr.object}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Axis E Bitemporal */}
            {selectedNode.bitemporal && (selectedNode.bitemporal.valid_from || selectedNode.bitemporal.tx_from) && (
              <div className="panel" style={{ padding: 9, fontSize: 11, display: "flex", flexDirection: "column", gap: 3 }}>
                <div className="section-label">Axis E · Bitemporal Interval</div>
                <div className="mono">valid_from: {selectedNode.bitemporal.valid_from || "—"}</div>
                <div className="mono">valid_until: {selectedNode.bitemporal.valid_until || "current"}</div>
                <div className="mono">tx_from: {selectedNode.bitemporal.tx_from || "—"}</div>
                <div className="mono">tx_to: {selectedNode.bitemporal.tx_to || "current"}</div>
              </div>
            )}

            {selectedNode.content_hash && (
              <div>
                <div className="section-label" style={{ marginBottom: 3 }}>SHA-256 Digest</div>
                <div className="mono" style={{ fontSize: 10.5, wordBreak: "break-all", color: "var(--text-muted)" }}>
                  {selectedNode.content_hash}
                </div>
              </div>
            )}

            {/* Actions */}
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, paddingTop: 4 }}>
              {selectedNode.trace_id && (
                <button className="btn btn-sm btn-primary" onClick={() => onOpenTrace(selectedNode.trace_id!)}>
                  <Activity size={12} /> Open OTEL Waterfall
                </button>
              )}
              <button className="btn btn-sm" onClick={onOpenTimeline}>
                <Clock size={12} /> View in Timeline
              </button>
              <button
                className="btn btn-sm"
                onClick={async () => {
                  const res = await api.tmsJustification(selectedNode.id).catch((e) => ({ error: String(e) }));
                  setNodeActionResult(JSON.stringify(res, null, 2).slice(0, 500));
                }}
              >
                JTMS Justify
              </button>
              <button
                className="btn btn-sm"
                onClick={async () => {
                  const res = await api.causalTrace({ mode: "root_cause", target_id: selectedNode.id, max_depth: 5 }).catch((e) => ({ error: String(e) }));
                  setNodeActionResult(JSON.stringify(res, null, 2).slice(0, 500));
                }}
              >
                Causal Trace
              </button>
              {(selectedNode.node_kind === "memory" || selectedNode.is_telemetry) && (
                <>
                  <button
                    className="btn btn-sm"
                    onClick={async () => {
                      const res = await api.tmsInvalidate(selectedNode.id).catch((e) => ({ error: String(e) }));
                      setNodeActionResult(JSON.stringify(res, null, 2).slice(0, 400));
                      onRefresh();
                    }}
                  >
                    Invalidate
                  </button>
                  <button
                    className="btn btn-sm btn-danger"
                    disabled={busyDelete}
                    onClick={() => handleForget(selectedNode.id)}
                  >
                    <Trash2 size={12} /> Forget
                  </button>
                </>
              )}
            </div>
            {nodeActionResult && (
              <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5, maxHeight: 160, overflowY: "auto" }}>
                {nodeActionResult}
              </pre>
            )}
          </div>
        </aside>
      )}

      {/* Bottom floating v0.7 filter dock */}
      <div className="glass-panel graph-filter-dock">
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <Search size={13} color="var(--text-dim)" />
          <input
            className="input"
            style={{ width: 145, padding: "3px 8px", fontSize: 11 }}
            placeholder="Highlight node…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <select className="select" style={{ padding: "3px 7px", fontSize: 11 }} value={memTypeFilter} onChange={(e) => setMemTypeFilter(e.target.value)}>
          <option value="">Type: All (Axis A)</option>
          {MEMORY_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <select className="select" style={{ padding: "3px 7px", fontSize: 11 }} value={epistemicFilter} onChange={(e) => setEpistemicFilter(e.target.value)}>
          <option value="">Warrant: All (Axis B)</option>
          {EPISTEMIC_CLASSES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <select className="select" style={{ padding: "3px 7px", fontSize: 11 }} value={lifecycleFilter} onChange={(e) => setLifecycleFilter(e.target.value)}>
          <option value="">Lifecycle: All (Axis C)</option>
          {LIFECYCLE_STATUSES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <select className="select" style={{ padding: "3px 7px", fontSize: 11 }} value={visibilityFilter} onChange={(e) => setVisibilityFilter(e.target.value)}>
          <option value="">Visibility: All (Axis D)</option>
          {VISIBILITY_SCOPES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <select className="select" style={{ padding: "3px 7px", fontSize: 11 }} value={paraFilter} onChange={(e) => setParaFilter(e.target.value)}>
          <option value="">PARA: All</option>
          {PARA_CATEGORIES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <button className={`filter-pill ${showThoughts ? "active" : ""}`} onClick={() => setShowThoughts((v) => !v)}>
          <span className="badge-dot" style={{ background: "#f472b6" }} /> xb:Thought
        </button>

        <button className={`filter-pill ${showTelemetry ? "active" : ""}`} onClick={() => setShowTelemetry((v) => !v)}>
          <span className="badge-dot" style={{ background: "#94a3b8" }} /> xb:OtelSpan
        </button>

        {layout === "strata" && (
          <span className="badge badge-info">
            <Layers size={11} /> 5 Axis-A Strata Planes
          </span>
        )}
      </div>
    </div>
  );
}
