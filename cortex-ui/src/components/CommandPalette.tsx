import { useEffect, useMemo, useState } from "react";
import { Activity, Bot, Brain, Clock, Plug, Search, Settings, ShieldCheck, Sparkles, Table2, X } from "lucide-react";
import type { FleetAgent, GraphNode, OtelTraceSummary } from "../lib/types";

export type AppView = "graph" | "sheet" | "timeline" | "otel";
export type ToolDrawer = "ontology" | "inference" | "connectors" | "governance" | "settings";

interface Props {
  open: boolean;
  onClose: () => void;
  nodes: GraphNode[];
  agents: FleetAgent[];
  traces: OtelTraceSummary[];
  onNavigateView: (view: AppView) => void;
  onOpenDrawer: (drawer: ToolDrawer) => void;
  onSelectNode: (nodeId: string) => void;
  onSelectTrace: (traceId: string) => void;
}

export function CommandPalette({
  open,
  onClose,
  nodes,
  agents,
  traces,
  onNavigateView,
  onOpenDrawer,
  onSelectNode,
  onSelectTrace,
}: Props) {
  const [query, setQuery] = useState("");

  useEffect(() => {
    if (open) setQuery("");
  }, [open]);

  const results = useMemo(() => {
    const q = query.trim().toLowerCase();
    const matchedAgents = agents
      .filter((a) => !q || a.name.toLowerCase().includes(q) || (a.did || "").toLowerCase().includes(q))
      .slice(0, 4);
    const matchedNodes = nodes
      .filter(
        (n) =>
          n.node_kind !== "shared_hub" &&
          (!q ||
            n.title.toLowerCase().includes(q) ||
            n.content.toLowerCase().includes(q) ||
            n.ontology_class.toLowerCase().includes(q))
      )
      .slice(0, 6);
    const matchedTraces = traces
      .filter(
        (t) =>
          !q ||
          t.root_span_name.toLowerCase().includes(q) ||
          t.trace_id.toLowerCase().includes(q) ||
          t.service_name.toLowerCase().includes(q)
      )
      .slice(0, 4);
    return { matchedAgents, matchedNodes, matchedTraces };
  }, [query, nodes, agents, traces]);

  if (!open) return null;

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="glass-panel modal-card" onClick={(e) => e.stopPropagation()}>
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 10,
            padding: "12px 14px",
            borderBottom: "1px solid var(--border-subtle)",
          }}
        >
          <Search size={16} color="var(--accent)" />
          <input
            autoFocus
            className="input"
            style={{ flex: 1, border: "none", background: "transparent", padding: 0, fontSize: 14 }}
            placeholder="Jump to memory, xb:Thought, agent, OTLP trace, or view…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close palette">
            <X size={14} />
          </button>
        </div>
        <div style={{ overflowY: "auto", padding: 10, display: "flex", flexDirection: "column", gap: 12 }}>
          <div>
            <div className="section-label" style={{ padding: "0 6px 6px" }}>Dominant Views</div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, padding: "0 6px", marginBottom: 8 }}>
              <button className="btn btn-sm btn-primary" onClick={() => { onNavigateView("graph"); onClose(); }}>
                <Brain size={13} /> Graph 3D/2D [1]
              </button>
              <button className="btn btn-sm btn-primary" onClick={() => { onNavigateView("sheet"); onClose(); }}>
                <Table2 size={13} /> Spreadsheet [2]
              </button>
              <button className="btn btn-sm btn-primary" onClick={() => { onNavigateView("timeline"); onClose(); }}>
                <Clock size={13} /> Timeline [3]
              </button>
              <button className="btn btn-sm btn-primary" onClick={() => { onNavigateView("otel"); onClose(); }}>
                <Activity size={13} /> OTEL Observatory [4]
              </button>
            </div>
            <div className="section-label" style={{ padding: "0 6px 6px" }}>Workbench Drawers</div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, padding: "0 6px" }}>
              {[
                { id: "ontology" as const, label: "Agents & v0.7 Ontology", icon: Bot },
                { id: "inference" as const, label: "Inference Studio", icon: Sparkles },
                { id: "connectors" as const, label: "Connectors Hub", icon: Plug },
                { id: "governance" as const, label: "Governance & Audit", icon: ShieldCheck },
                { id: "settings" as const, label: "Global Settings & MCP", icon: Settings },
              ].map((v) => (
                <button
                  key={v.id}
                  className="btn btn-sm"
                  onClick={() => {
                    onOpenDrawer(v.id);
                    onClose();
                  }}
                >
                  <v.icon size={13} />
                  {v.label}
                </button>
              ))}
            </div>
          </div>

          {results.matchedAgents.length > 0 && (
            <div>
              <div className="section-label" style={{ padding: "0 6px 4px" }}>Agents (xb:Agent)</div>
              {results.matchedAgents.map((a) => (
                <button
                  key={a.agent_id}
                  className="btn btn-ghost"
                  style={{ width: "100%", justifyContent: "space-between", padding: "7px 8px" }}
                  onClick={() => {
                    onOpenDrawer("ontology");
                    onClose();
                  }}
                >
                  <span>{a.name}</span>
                  <span className="badge">{a.did_class || "no DID"}</span>
                </button>
              ))}
            </div>
          )}

          {results.matchedNodes.length > 0 && (
            <div>
              <div className="section-label" style={{ padding: "0 6px 4px" }}>Memories &amp; Thoughts</div>
              {results.matchedNodes.map((n) => (
                <button
                  key={n.id}
                  className="btn btn-ghost"
                  style={{ width: "100%", justifyContent: "space-between", padding: "7px 8px", textAlign: "left" }}
                  onClick={() => {
                    onSelectNode(n.id);
                    onNavigateView("graph");
                    onClose();
                  }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 390 }}>
                    {n.title}
                  </span>
                  <span className="badge">{n.ontology_class}</span>
                </button>
              ))}
            </div>
          )}

          {results.matchedTraces.length > 0 && (
            <div>
              <div className="section-label" style={{ padding: "0 6px 4px" }}>OTEL Traces (xb:OtelSpan)</div>
              {results.matchedTraces.map((t) => (
                <button
                  key={t.trace_id}
                  className="btn btn-ghost"
                  style={{ width: "100%", justifyContent: "space-between", padding: "7px 8px" }}
                  onClick={() => {
                    onSelectTrace(t.trace_id);
                    onNavigateView("otel");
                    onClose();
                  }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 360 }}>
                    {t.root_span_name}
                  </span>
                  <span className="badge mono">{t.duration_ms}ms</span>
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
