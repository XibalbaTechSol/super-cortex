import { useEffect, useMemo, useState } from "react";
import { Activity, Bot, Brain, Clock, Plug, Search, Settings, ShieldCheck, Sparkles, X } from "lucide-react";
import type { FleetAgent, GraphNode, OtelTraceSummary } from "../lib/types";

export type AppView = "graph" | "otel" | "timeline" | "ontology" | "inference" | "connectors" | "governance" | "settings";

interface Props {
  open: boolean;
  onClose: () => void;
  nodes: GraphNode[];
  agents: FleetAgent[];
  traces: OtelTraceSummary[];
  onNavigate: (view: AppView) => void;
  onSelectNode: (nodeId: string) => void;
  onSelectTrace: (traceId: string) => void;
}

export function CommandPalette({
  open,
  onClose,
  nodes,
  agents,
  traces,
  onNavigate,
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
            <div className="section-label" style={{ padding: "0 6px 6px" }}>Quick Views</div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, padding: "0 6px" }}>
              {[
                { id: "graph" as const, label: "3D Knowledge Graph", icon: Brain },
                { id: "otel" as const, label: "OTEL Observatory", icon: Activity },
                { id: "timeline" as const, label: "Bitemporal Timeline", icon: Clock },
                { id: "ontology" as const, label: "Agents & v0.7 Ontology", icon: Bot },
                { id: "inference" as const, label: "Inference Studio", icon: Sparkles },
                { id: "connectors" as const, label: "Connectors Hub", icon: Plug },
                { id: "governance" as const, label: "Governance & Audit", icon: ShieldCheck },
                { id: "settings" as const, label: "Settings & MCP", icon: Settings },
              ].map((v) => (
                <button
                  key={v.id}
                  className="btn btn-sm"
                  onClick={() => {
                    onNavigate(v.id);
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
                    onNavigate("ontology");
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
              <div className="section-label" style={{ padding: "0 6px 4px" }}>Memories & Thoughts</div>
              {results.matchedNodes.map((n) => (
                <button
                  key={n.id}
                  className="btn btn-ghost"
                  style={{ width: "100%", justifyContent: "space-between", padding: "7px 8px", textAlign: "left" }}
                  onClick={() => {
                    onSelectNode(n.id);
                    onNavigate("graph");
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
                    onNavigate("otel");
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
