import { useState } from "react";
import { Activity, ArrowRight, Clock, GitFork, ShieldAlert, Trash2, X } from "lucide-react";
import { api } from "../lib/api";
import {
  EDGE_STYLE_CATALOG,
  MEMORY_TYPE_COLORS,
  VISIBILITY_SCOPES,
  edgeKeyFor,
  shapeKeyForNode,
  type GraphLink,
  type GraphNode,
} from "../lib/types";
import { ShapeGlyph } from "./GraphLegend";

interface Props {
  selectedNode: GraphNode | null;
  selectedEdge: GraphLink | null;
  allNodes: GraphNode[];
  allLinks: GraphLink[];
  onClose: () => void;
  onSelectNode: (nodeId: string) => void;
  onSelectEdge: (link: GraphLink) => void;
  onRefresh: () => void;
  onOpenTrace: (traceId: string) => void;
  onOpenTimeline: () => void;
  onFocusScope: (scope: string) => void;
}

export function PropertyDrawer({
  selectedNode,
  selectedEdge,
  allNodes,
  allLinks,
  onClose,
  onSelectNode,
  onSelectEdge,
  onRefresh,
  onOpenTrace,
  onOpenTimeline,
  onFocusScope,
}: Props) {
  const [busy, setBusy] = useState(false);
  const [actionOutput, setActionOutput] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [editTitle, setEditTitle] = useState("");
  const [editContent, setEditContent] = useState("");

  if (!selectedNode && !selectedEdge) return null;

  const nodeById = new Map(allNodes.map((n) => [n.id, n]));
  const ladderIdx = (vis: string) => {
    const i = VISIBILITY_SCOPES.indexOf(vis as (typeof VISIBILITY_SCOPES)[number]);
    return i < 0 ? 0 : i;
  };

  // --- EDGE PROPERTY MODE ---
  if (selectedEdge && !selectedNode) {
    const srcNode = nodeById.get(selectedEdge.source);
    const dstNode = nodeById.get(selectedEdge.target);
    const edgeMeta = EDGE_STYLE_CATALOG.find((e) => e.edgeType === selectedEdge.edge_type);
    const confPct = Math.round((selectedEdge.confidence ?? 0.9) * 100);

    const handleDeleteRelation = async () => {
      if (!selectedEdge.relation_id) return;
      setBusy(true);
      try {
        await api.deleteRelation(selectedEdge.relation_id);
        onClose();
        onRefresh();
      } catch (e) {
        setActionOutput(String(e));
      } finally {
        setBusy(false);
      }
    };

    return (
      <aside className="glass-panel graph-inspector" aria-label="Edge Property Drawer">
        <div className="inspector-header">
          <div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginBottom: 4 }}>
              <span className="badge badge-info">
                <GitFork size={11} /> EDGE
              </span>
              <span
                className="badge"
                style={{
                  borderColor: edgeMeta?.color || "var(--border-default)",
                  color: edgeMeta?.color || "var(--text-secondary)",
                }}
              >
                {edgeMeta?.label || selectedEdge.edge_type}
              </span>
            </div>
            <div style={{ fontSize: 15, fontWeight: 680, color: "var(--text-primary)" }} className="mono">
              {selectedEdge.predicate}
            </div>
          </div>
          <button className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close property drawer">
            <X size={14} />
          </button>
        </div>

        <div className="inspector-body">
          {/* Clickable Source -> Predicate -> Target */}
          <div className="panel" style={{ padding: 10, display: "flex", flexDirection: "column", gap: 8 }}>
            <div className="section-label">Connected Nodes (click to inspect)</div>
            <button
              className="btn btn-ghost"
              style={{ justifyContent: "space-between", textAlign: "left", padding: "7px 9px", border: "1px solid var(--border-subtle)" }}
              onClick={() => onSelectNode(selectedEdge.source)}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                {srcNode && <ShapeGlyph shape={shapeKeyForNode(srcNode)} color={`#${srcNode.color.toString(16).padStart(6, "0")}`} size={14} />}
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {srcNode?.title || selectedEdge.source}
                </span>
              </span>
              <span className="badge">source</span>
            </button>

            <div style={{ textAlign: "center", color: edgeMeta?.color || "var(--accent)", fontSize: 11 }} className="mono">
              ↓ {selectedEdge.predicate} ↓
            </div>

            <button
              className="btn btn-ghost"
              style={{ justifyContent: "space-between", textAlign: "left", padding: "7px 9px", border: "1px solid var(--border-subtle)" }}
              onClick={() => onSelectNode(selectedEdge.target)}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                {dstNode && <ShapeGlyph shape={shapeKeyForNode(dstNode)} color={`#${dstNode.color.toString(16).padStart(6, "0")}`} size={14} />}
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {dstNode?.title || selectedEdge.target}
                </span>
              </span>
              <span className="badge">target</span>
            </button>
          </div>

          {edgeMeta?.note && (
            <div className="badge badge-info" style={{ whiteSpace: "normal", padding: "7px 10px" }}>
              v0.7 semantics: {edgeMeta.note}
            </div>
          )}

          {/* Confidence meter */}
          <div className="panel" style={{ padding: 10 }}>
            <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
              <span className="section-label">Confidence</span>
              <span className="mono" style={{ fontWeight: 650 }}>{confPct}%</span>
            </div>
            <div style={{ height: 7, borderRadius: 99, background: "rgba(148,163,184,0.14)", overflow: "hidden" }}>
              <div style={{ width: `${confPct}%`, height: "100%", borderRadius: 99, background: edgeMeta?.color || "var(--accent)" }} />
            </div>
          </div>

          {(selectedEdge.evidence_links || []).length > 0 && (
            <div>
              <div className="section-label" style={{ marginBottom: 4 }}>Evidence Links</div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                {selectedEdge.evidence_links!.map((ev, i) => (
                  <span key={i} className="badge mono" style={{ fontSize: 10 }}>{ev}</span>
                ))}
              </div>
            </div>
          )}

          <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
            <button
              className="btn btn-sm btn-primary"
              onClick={async () => {
                const res = await api
                  .causalTrace({
                    mode: "path",
                    source_id: selectedEdge.source,
                    target_id: selectedEdge.target,
                    max_depth: 6,
                  })
                  .catch((e) => ({ error: String(e) }));
                setActionOutput(JSON.stringify(res, null, 2).slice(0, 600));
              }}
            >
              Trace Causal Path
            </button>
            {selectedEdge.relation_id && (
              <button className="btn btn-sm btn-danger" disabled={busy} onClick={handleDeleteRelation}>
                <Trash2 size={12} /> Delete Relation
              </button>
            )}
          </div>

          <div>
            <div className="section-label" style={{ marginBottom: 4 }}>Raw Edge Properties</div>
            <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5, overflowX: "auto", maxHeight: 160 }}>
              {JSON.stringify(selectedEdge, null, 2)}
            </pre>
          </div>

          {actionOutput && (
            <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5, overflowY: "auto", maxHeight: 160 }}>
              {actionOutput}
            </pre>
          )}
        </div>
      </aside>
    );
  }

  // --- NODE PROPERTY MODE ---
  const node = selectedNode!;
  const connected = allLinks.filter((l) => l.source === node.id || l.target === node.id);

  const handleForget = async () => {
    setBusy(true);
    try {
      await api.forgetMemory(node.id);
      onClose();
      onRefresh();
    } finally {
      setBusy(false);
    }
  };

  return (
    <aside className="glass-panel graph-inspector" aria-label="Node Property Drawer">
      <div className="inspector-header">
        <div style={{ minWidth: 0 }}>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 5, marginBottom: 4 }}>
            <ShapeGlyph
              shape={shapeKeyForNode(node)}
              color={`#${node.color.toString(16).padStart(6, "0")}`}
              size={15}
            />
            <span className={`badge ${node.is_telemetry ? "badge-untrusted" : node.node_kind === "thought" ? "badge-pink" : "badge-info"}`}>
              {node.ontology_class}
            </span>
            {node.para_category && <span className="badge">{node.para_category.toUpperCase()}</span>}
          </div>
          <div style={{ fontSize: 14, fontWeight: 660, color: "var(--text-primary)", wordBreak: "break-word" }}>
            {node.title}
          </div>
        </div>
        <button className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close property drawer">
          <X size={14} />
        </button>
      </div>

      <div className="inspector-body">
        {node.node_kind === "thought" && (
          <div className="badge badge-pink" style={{ whiteSpace: "normal", padding: "7px 10px" }}>
            v0.7 xb:Thought — intermediate reasoning artifact (evidence of process, never a fact or authorization).
          </div>
        )}

        {node.is_telemetry && (
          <div className="badge badge-untrusted" style={{ whiteSpace: "normal", padding: "7px 10px" }}>
            <ShieldAlert size={13} /> Untrusted xb:OtelSpan telemetry — disjoint from signed xb:ExecutionSpan evidence.
          </div>
        )}

        {node.node_kind === "agent_hub" && (
          <div className="panel" style={{ padding: 10, display: "flex", flexDirection: "column", gap: 8 }}>
            <div className="section-label">v0.7 Identity &amp; FleetMembership</div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
              <span className={`badge ${node.did_class === "SubjectId" ? "badge-ok" : "badge-warn"}`}>
                {node.did_class || "unclassified DID"}
              </span>
              <span className="badge">liveness: {node.liveness_state || "unknown"}</span>
              <span className="badge">{node.deployment_scope || "dedicated_local"}</span>
            </div>
            {node.did && (
              <div className="mono" style={{ fontSize: 10.5, wordBreak: "break-all", color: "var(--text-secondary)" }}>
                {node.did}
              </div>
            )}
            <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
              asserted_by: <span className="mono">{node.asserted_by || "cortex-roster"}</span>
            </div>
            {(node.erc8004_identities || []).length > 0 && (
              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <div className="section-label">ERC-8004 Passports</div>
                {node.erc8004_identities!.map((c, idx) => (
                  <div key={idx} className="panel" style={{ padding: 6, fontSize: 11, display: "flex", justifyContent: "space-between" }}>
                    <span className="mono">chain {c.chain_id} · #{c.token_id}</span>
                    <span className={`badge ${c.binding_state === "BindingVerified" ? "badge-ok" : c.binding_state === "BindingRevoked" ? "badge-err" : "badge-warn"}`}>
                      {c.binding_state}
                    </span>
                  </div>
                ))}
              </div>
            )}
            <button className="btn btn-sm btn-primary" onClick={() => onFocusScope(node.scope)}>
              Focus Agent Scope
            </button>
          </div>
        )}

        {node.node_kind === "thought" ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {node.prompt_text && (
              <div>
                <div className="section-label" style={{ marginBottom: 4 }}>Prompt</div>
                <div className="panel" style={{ padding: 9, fontSize: 12, color: "var(--text-secondary)", whiteSpace: "pre-wrap" }}>{node.prompt_text}</div>
              </div>
            )}
            <div>
              <div className="section-label" style={{ marginBottom: 4 }}>Thinking / CoT</div>
              <div className="panel" style={{ padding: 9, fontSize: 12, color: "var(--text-primary)", whiteSpace: "pre-wrap" }}>{node.thinking_text || node.content}</div>
            </div>
            {node.response_text && (
              <div>
                <div className="section-label" style={{ marginBottom: 4 }}>Response</div>
                <div className="panel" style={{ padding: 9, fontSize: 12, color: "var(--text-secondary)", whiteSpace: "pre-wrap" }}>{node.response_text}</div>
              </div>
            )}
          </div>
        ) : (
          <div>
            <div className="section-label" style={{ marginBottom: 4 }}>Content</div>
            <div className="panel" style={{ padding: 10, fontSize: 12, color: "var(--text-primary)", whiteSpace: "pre-wrap" }}>
              {node.content}
            </div>
          </div>
        )}

        {/* Five v0.7 Axes */}
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
          <div className="panel" style={{ padding: 8 }}>
            <div className="section-label">Axis A · Type</div>
            <div style={{ fontWeight: 600, color: MEMORY_TYPE_COLORS[node.memory_type] }}>{node.memory_type}</div>
          </div>
          <div className="panel" style={{ padding: 8 }}>
            <div className="section-label">Axis B · Warrant</div>
            <div style={{ fontWeight: 600 }}>{node.epistemic_class}</div>
          </div>
          <div className="panel" style={{ padding: 8 }}>
            <div className="section-label">Axis C · Lifecycle</div>
            <div style={{ fontWeight: 600 }}>{node.lifecycle_status}</div>
          </div>
          <div className="panel" style={{ padding: 8 }}>
            <div className="section-label">Axis D · Namespace</div>
            <div style={{ fontWeight: 600 }}>{node.namespace_scope}</div>
          </div>
        </div>

        <div>
          <div className="section-label" style={{ marginBottom: 5 }}>Visibility Containment Ladder</div>
          <div className="ladder">
            {VISIBILITY_SCOPES.map((vs, idx) => (
              <div key={vs} className={`ladder-step ${idx <= ladderIdx(node.visibility) ? "reached" : ""}`}>{vs}</div>
            ))}
          </div>
        </div>

        {/* Connected Edges (click to inspect edge properties in 3D!) */}
        {connected.length > 0 && (
          <div>
            <div className="section-label" style={{ marginBottom: 5 }}>Connected Edges ({connected.length})</div>
            <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 150, overflowY: "auto" }}>
              {connected.slice(0, 16).map((lk) => {
                const outgoing = lk.source === node.id;
                const otherId = outgoing ? lk.target : lk.source;
                const otherNode = nodeById.get(otherId);
                return (
                  <button
                    key={edgeKeyFor(lk)}
                    className="btn btn-ghost"
                    style={{
                      justifyContent: "space-between",
                      padding: "5px 8px",
                      fontSize: 11,
                      border: "1px solid var(--border-subtle)",
                    }}
                    onClick={() => onSelectEdge(lk)}
                  >
                    <span className="mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 260 }}>
                      {outgoing ? "→" : "←"} <strong>{lk.predicate}</strong> {otherNode?.title || otherId}
                    </span>
                    <ArrowRight size={11} />
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {(node.triples || []).length > 0 && (
          <div>
            <div className="section-label" style={{ marginBottom: 5 }}>SOP Triples ({node.triples!.length})</div>
            <div className="panel" style={{ padding: 8, display: "flex", flexDirection: "column", gap: 4 }}>
              {node.triples!.map((tr, idx) => (
                <div key={idx} className="mono" style={{ fontSize: 11 }}>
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

        {node.bitemporal && (node.bitemporal.valid_from || node.bitemporal.tx_from) && (
          <div className="panel" style={{ padding: 9, fontSize: 11, display: "flex", flexDirection: "column", gap: 3 }}>
            <div className="section-label">Axis E · Bitemporal Interval</div>
            <div className="mono">valid_from: {node.bitemporal.valid_from || "—"}</div>
            <div className="mono">valid_until: {node.bitemporal.valid_until || "current"}</div>
            <div className="mono">tx_from: {node.bitemporal.tx_from || "—"}</div>
            <div className="mono">tx_to: {node.bitemporal.tx_to || "current"}</div>
          </div>
        )}

        {node.content_hash && (
          <div>
            <div className="section-label" style={{ marginBottom: 3 }}>SHA-256 Digest</div>
            <div className="mono" style={{ fontSize: 10.5, wordBreak: "break-all", color: "var(--text-muted)" }}>{node.content_hash}</div>
          </div>
        )}

        {/* Arbitrary / Custom Node Properties */}
        {node.properties && Object.keys(node.properties).length > 0 && (
          <div>
            <div className="section-label" style={{ marginBottom: 4 }}>
              Custom &amp; Arbitrary Properties ({Object.keys(node.properties).length})
            </div>
            <div className="panel" style={{ padding: 8, display: "flex", flexDirection: "column", gap: 4, maxHeight: 160, overflowY: "auto" }}>
              {Object.entries(node.properties).slice(0, 20).map(([k, v]) => (
                <div key={k} style={{ display: "grid", gridTemplateColumns: "110px 1fr", gap: 6, fontSize: 10.5 }}>
                  <span className="mono" style={{ color: "var(--accent)", overflow: "hidden", textOverflow: "ellipsis" }}>{k}</span>
                  <span className="mono" style={{ color: "var(--text-secondary)", wordBreak: "break-all" }}>
                    {typeof v === "object" ? JSON.stringify(v) : String(v)}
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

        {editing && (
          <div className="panel" style={{ padding: 10, display: "flex", flexDirection: "column", gap: 6 }}>
            <div className="section-label">Edit Node Properties</div>
            <input className="input" value={editTitle} onChange={(e) => setEditTitle(e.target.value)} placeholder="Title" />
            <textarea className="textarea" value={editContent} onChange={(e) => setEditContent(e.target.value)} placeholder="Content" />
            <div style={{ display: "flex", gap: 6 }}>
              <button
                className="btn btn-sm btn-primary"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    await api.updateNode(node.id, { title: editTitle, content: editContent });
                    setEditing(false);
                    onRefresh();
                  } catch (e) {
                    setActionOutput(String(e));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Save
              </button>
              <button className="btn btn-sm" onClick={() => setEditing(false)}>Cancel</button>
            </div>
          </div>
        )}

        <div style={{ display: "flex", flexWrap: "wrap", gap: 6, paddingTop: 4 }}>
          {node.node_kind === "memory" && (
            <button
              className="btn btn-sm"
              onClick={() => {
                setEditTitle(node.title);
                setEditContent(node.content);
                setEditing((v) => !v);
              }}
            >
              {editing ? "Cancel Edit" : "Edit"}
            </button>
          )}
          {node.trace_id && (
            <button className="btn btn-sm btn-primary" onClick={() => onOpenTrace(node.trace_id!)}>
              <Activity size={12} /> OTEL Waterfall
            </button>
          )}
          <button className="btn btn-sm" onClick={onOpenTimeline}>
            <Clock size={12} /> Timeline
          </button>
          <button
            className="btn btn-sm"
            onClick={async () => {
              const res = await api.tmsJustification(node.id).catch((e) => ({ error: String(e) }));
              setActionOutput(JSON.stringify(res, null, 2).slice(0, 500));
            }}
          >
            JTMS Justify
          </button>
          <button
            className="btn btn-sm"
            onClick={async () => {
              const res = await api.causalTrace({ mode: "root_cause", target_id: node.id, max_depth: 5 }).catch((e) => ({ error: String(e) }));
              setActionOutput(JSON.stringify(res, null, 2).slice(0, 500));
            }}
          >
            Causal Trace
          </button>
          {(node.node_kind === "memory" || node.is_telemetry) && (
            <>
              <button
                className="btn btn-sm"
                onClick={async () => {
                  const res = await api.tmsInvalidate(node.id).catch((e) => ({ error: String(e) }));
                  setActionOutput(JSON.stringify(res, null, 2).slice(0, 400));
                  onRefresh();
                }}
              >
                Invalidate
              </button>
              <button className="btn btn-sm btn-danger" disabled={busy} onClick={handleForget}>
                <Trash2 size={12} /> Forget
              </button>
            </>
          )}
        </div>

        {actionOutput && (
          <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5, maxHeight: 160, overflowY: "auto" }}>
            {actionOutput}
          </pre>
        )}
      </div>
    </aside>
  );
}
