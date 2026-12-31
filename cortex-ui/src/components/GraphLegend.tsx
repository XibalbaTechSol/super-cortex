import { ChevronDown, ChevronUp, Layers } from "lucide-react";
import {
  EDGE_STYLE_CATALOG,
  MEMORY_TYPE_COLORS,
  PARA_COLORS,
  SHAPE_CATALOG,
  type ShapeKey,
} from "../lib/types";
import type { GraphColorMode } from "./ThreeGraphCanvas";

interface Props {
  open: boolean;
  colorMode: GraphColorMode;
  shapeCounts: Record<ShapeKey, number>;
  edgeCounts: Record<string, number>;
  activeShapeFilter: ShapeKey | "";
  activeEdgeFilter: string;
  onToggleOpen: () => void;
  onSelectShapeFilter: (key: ShapeKey | "") => void;
  onSelectEdgeFilter: (edgeType: string) => void;
}

export function ShapeGlyph({ shape, color, size = 14 }: { shape: ShapeKey; color: string; size?: number }) {
  switch (shape) {
    case "shared_hub":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <ellipse cx="10" cy="10" rx="8.5" ry="3.2" fill="none" stroke={color} strokeWidth="1.2" opacity="0.7" transform="rotate(-22 10 10)" />
          <polygon points="10,3 16,6.5 16,13.5 10,17 4,13.5 4,6.5" fill={color} opacity="0.88" />
        </svg>
      );
    case "agent_hub":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <ellipse cx="10" cy="10" rx="8.5" ry="3" fill="none" stroke={color} strokeWidth="1.4" opacity="0.85" />
          <circle cx="10" cy="10" r="4.6" fill={color} />
        </svg>
      );
    case "scope_hub":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <polygon points="6,4 14,4 18,10 14,16 6,16 2,10" fill={color} opacity="0.88" stroke="#c7d2fe" strokeWidth="0.9" />
        </svg>
      );
    case "semantic":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <circle cx="10" cy="10" r="6" fill={color} />
        </svg>
      );
    case "episodic":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <rect x="6" y="3" width="8" height="14" rx="4" fill={color} />
        </svg>
      );
    case "procedural":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <polygon points="10,3 17,16 3,16" fill={color} />
        </svg>
      );
    case "taxonomic":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <polygon points="10,2.5 16.5,7.2 14,15 6,15 3.5,7.2" fill={color} />
        </svg>
      );
    case "thought":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <polygon points="10,2 17,10 10,18 3,10" fill={color} />
        </svg>
      );
    case "telemetry":
      return (
        <svg width={size} height={size} viewBox="0 0 20 20" aria-hidden="true">
          <rect x="4" y="4" width="12" height="12" fill={color} opacity="0.55" stroke="#fde68a" strokeWidth="1.5" />
        </svg>
      );
  }
}

const COLOR_SWATCHES: Record<GraphColorMode, Array<[string, string]>> = {
  memory_type: Object.entries(MEMORY_TYPE_COLORS),
  para: Object.entries(PARA_COLORS),
  lifecycle: [
    ["active", "#10b981"],
    ["superseded", "#64748b"],
    ["contradicted", "#ef4444"],
    ["quarantined", "#f59e0b"],
    ["forgotten", "#334155"],
  ],
  visibility: [
    ["private", "#94a3b8"],
    ["namespace", "#38bdf8"],
    ["tenant", "#2dd4bf"],
    ["shared", "#a78bfa"],
    ["public", "#f59e0b"],
  ],
  community: [
    ["C1", "#38bdf8"],
    ["C2", "#34d399"],
    ["C3", "#f59e0b"],
    ["C4", "#a78bfa"],
    ["C5", "#f472b6"],
  ],
  pagerank: [
    ["low", "#0ea5e9"],
    ["mid", "#f59e0b"],
    ["high", "#ec4899"],
  ],
};

export function GraphLegend({
  open,
  colorMode,
  shapeCounts,
  edgeCounts,
  activeShapeFilter,
  activeEdgeFilter,
  onToggleOpen,
  onSelectShapeFilter,
  onSelectEdgeFilter,
}: Props) {
  if (!open) {
    return (
      <button
        className="glass-panel legend-collapsed-btn"
        onClick={onToggleOpen}
        title="Show 3D Shape & Edge Legend (L)"
      >
        <Layers size={13} color="var(--accent)" />
        <span>Legend</span>
        <ChevronUp size={13} />
      </button>
    );
  }

  return (
    <aside className="glass-panel legend-hud" aria-label="3D Graph Legend">
      <div className="legend-header">
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, fontWeight: 650, fontSize: 11.5 }}>
          <Layers size={13} color="var(--accent)" />
          SHAPE &amp; EDGE LEGEND
        </span>
        <button className="btn btn-ghost btn-sm" onClick={onToggleOpen} title="Collapse Legend (L)" aria-label="Collapse Legend">
          <ChevronDown size={13} />
        </button>
      </div>

      <div className="legend-body">
        <div className="section-label">3D Category Shapes (click to filter)</div>
        <div className="legend-list">
          {SHAPE_CATALOG.map((item) => {
            const active = activeShapeFilter === item.key;
            return (
              <button
                key={item.key}
                className={`legend-row ${active ? "active" : ""}`}
                onClick={() => onSelectShapeFilter(active ? "" : item.key)}
                title={`${item.ontologyClass} · ${item.description}`}
              >
                <ShapeGlyph shape={item.key} color={item.color} size={15} />
                <span className="legend-name">{item.label}</span>
                <span className="legend-geom">{item.geometry}</span>
                <span className="mono legend-count">{shapeCounts[item.key] ?? 0}</span>
              </button>
            );
          })}
        </div>

        <div className="section-label" style={{ marginTop: 6 }}>
          Status Halos
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
          <span className="badge" style={{ borderColor: "#fbbf24", color: "#fde68a", fontSize: 10 }}>
            ◯ Goal Halo
          </span>
          <span className="badge" style={{ borderColor: "#ef4444", color: "#fca5a5", fontSize: 10 }}>
            ◎ Contradicted
          </span>
          <span className="badge" style={{ borderColor: "#10b981", color: "#6ee7b7", fontSize: 10 }}>
            ◯ ERC-8004
          </span>
        </div>

        <div className="section-label" style={{ marginTop: 6 }}>
          Color Key ({colorMode.replace("_", " ")})
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
          {COLOR_SWATCHES[colorMode].map(([label, hex]) => (
            <span key={label} className="badge" style={{ fontSize: 10 }}>
              <span className="badge-dot" style={{ background: hex }} />
              {label}
            </span>
          ))}
        </div>

        <div className="section-label" style={{ marginTop: 6 }}>
          Edge Styles (click to filter)
        </div>
        <div className="legend-list">
          {EDGE_STYLE_CATALOG.filter((e) => (edgeCounts[e.edgeType] ?? 0) > 0 || activeEdgeFilter === e.edgeType).map((e) => {
            const active = activeEdgeFilter === e.edgeType;
            return (
              <button
                key={e.edgeType}
                className={`legend-row ${active ? "active" : ""}`}
                onClick={() => onSelectEdgeFilter(active ? "" : e.edgeType)}
                title={e.note}
              >
                <span className="legend-line-swatch" style={{ background: e.color }} />
                <span className="legend-name">{e.label}</span>
                <span className="mono legend-count">{edgeCounts[e.edgeType] ?? 0}</span>
              </button>
            );
          })}
        </div>
      </div>
    </aside>
  );
}
