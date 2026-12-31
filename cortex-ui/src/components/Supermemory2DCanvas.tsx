import { useEffect, useRef, useState } from "react";
import {
  EDGE_STYLE_CATALOG,
  MEMORY_TYPE_COLORS,
  PARA_COLORS,
  SHAPE_CATALOG,
  edgeKeyFor,
  shapeKeyForNode,
  type GraphCluster,
  type GraphLink,
  type GraphNode,
  type ParaCategory,
  type ShapeKey,
} from "../lib/types";
import type { GraphColorMode } from "./ThreeGraphCanvas";

interface Props {
  nodes: GraphNode[];
  links: GraphLink[];
  clusters: GraphCluster[];
  colorMode: GraphColorMode;
  selectedId: string | null;
  selectedEdgeKey: string | null;
  searchQuery: string;
  resetSignal: number;
  onSelect: (node: GraphNode | null) => void;
  onSelectEdge: (edge: GraphLink | null) => void;
}

const LIFECYCLE_COLORS: Record<string, string> = {
  active: "#10b981",
  superseded: "#64748b",
  contradicted: "#ef4444",
  quarantined: "#f59e0b",
  forgotten: "#475569",
};

const VISIBILITY_COLORS: Record<string, string> = {
  private: "#94a3b8",
  namespace: "#38bdf8",
  tenant: "#2dd4bf",
  shared: "#a78bfa",
  public: "#f59e0b",
};

const EDGE_COLORS = Object.fromEntries(EDGE_STYLE_CATALOG.map((e) => [e.edgeType, e.color]));
const SHAPE_NAMES = Object.fromEntries(SHAPE_CATALOG.map((s) => [s.key, s.geometry]));

function numOrStrHex(v: number | string | undefined, fallback = "#38bdf8"): string {
  if (typeof v === "string") return v.startsWith("#") ? v : `#${v}`;
  if (typeof v === "number") return `#${v.toString(16).padStart(6, "0")}`;
  return fallback;
}

function colorForNode(node: GraphNode, mode: GraphColorMode): string {
  if (node.node_kind === "shared_hub") return "#22d3ee";
  if (node.node_kind === "agent_hub") {
    return node.erc8004_verified ? "#10b981" : node.did_class === "LegacyKeyId" ? "#f59e0b" : "#2dd4bf";
  }
  if (node.node_kind === "scope_hub") return "#6366f1";
  if (node.is_telemetry && mode === "memory_type") return "#94a3b8";
  if (mode === "para") return PARA_COLORS[(node.para_category || "area") as ParaCategory] || "#38bdf8";
  if (mode === "lifecycle") return LIFECYCLE_COLORS[node.lifecycle_status] || "#38bdf8";
  if (mode === "visibility") return VISIBILITY_COLORS[node.visibility] || "#94a3b8";
  if (node.lifecycle_status === "contradicted") return "#ef4444";
  return MEMORY_TYPE_COLORS[node.memory_type] || numOrStrHex(node.color);
}

function node2D(node: GraphNode): [number, number] {
  if (node.pos2D && node.pos2D.length >= 2) return [node.pos2D[0], node.pos2D[1]];
  return [node.posConstellation[0] * 1.4, node.posConstellation[2] * 1.4];
}

function distToSegment(px: number, py: number, x1: number, y1: number, x2: number, y2: number): number {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const lenSq = dx * dx + dy * dy;
  if (lenSq < 1e-4) return Math.hypot(px - x1, py - y1);
  const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / lenSq));
  return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
}

function drawShape(ctx: CanvasRenderingContext2D, shape: ShapeKey, x: number, y: number, r: number, color: string) {
  ctx.fillStyle = color;
  ctx.strokeStyle = color;
  ctx.beginPath();
  switch (shape) {
    case "shared_hub": {
      for (let i = 0; i < 6; i++) {
        const a = (Math.PI / 3) * i - Math.PI / 6;
        const px = x + Math.cos(a) * r;
        const py = y + Math.sin(a) * r;
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
      ctx.fill();
      ctx.save();
      ctx.globalAlpha *= 0.65;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.ellipse(x, y, r * 1.55, r * 0.55, -0.35, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
      return;
    }
    case "agent_hub": {
      ctx.arc(x, y, r * 0.85, 0, Math.PI * 2);
      ctx.fill();
      ctx.save();
      ctx.lineWidth = 1.6;
      ctx.globalAlpha *= 0.8;
      ctx.beginPath();
      ctx.arc(x, y, r * 1.32, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
      return;
    }
    case "scope_hub": {
      for (let i = 0; i < 6; i++) {
        const a = (Math.PI / 3) * i;
        const px = x + Math.cos(a) * r * 1.05;
        const py = y + Math.sin(a) * r * 1.05;
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
      ctx.fill();
      return;
    }
    case "episodic": {
      const w = r * 1.05;
      const h = r * 1.85;
      ctx.roundRect(x - w / 2, y - h / 2, w, h, w / 2);
      ctx.fill();
      return;
    }
    case "procedural": {
      ctx.moveTo(x, y - r * 1.15);
      ctx.lineTo(x + r * 1.1, y + r * 0.85);
      ctx.lineTo(x - r * 1.1, y + r * 0.85);
      ctx.closePath();
      ctx.fill();
      return;
    }
    case "taxonomic": {
      for (let i = 0; i < 5; i++) {
        const a = (Math.PI * 2 * i) / 5 - Math.PI / 2;
        const px = x + Math.cos(a) * r * 1.1;
        const py = y + Math.sin(a) * r * 1.1;
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
      ctx.fill();
      return;
    }
    case "thought": {
      ctx.moveTo(x, y - r * 1.25);
      ctx.lineTo(x + r * 1.1, y);
      ctx.lineTo(x, y + r * 1.25);
      ctx.lineTo(x - r * 1.1, y);
      ctx.closePath();
      ctx.fill();
      return;
    }
    case "telemetry": {
      const s = r * 1.5;
      ctx.save();
      ctx.globalAlpha *= 0.68;
      ctx.fillRect(x - s / 2, y - s / 2, s, s);
      ctx.restore();
      ctx.strokeStyle = "#fde68a";
      ctx.lineWidth = 1.3;
      ctx.strokeRect(x - s / 2, y - s / 2, s, s);
      return;
    }
    default: {
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

type Hover2D =
  | { kind: "node"; node: GraphNode; x: number; y: number }
  | { kind: "edge"; link: GraphLink; sourceTitle: string; targetTitle: string; x: number; y: number };

export function Supermemory2DCanvas({
  nodes,
  links,
  clusters,
  colorMode,
  selectedId,
  selectedEdgeKey,
  searchQuery,
  resetSignal,
  onSelect,
  onSelectEdge,
}: Props) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [hovered, setHovered] = useState<Hover2D | null>(null);
  const camRef = useRef({ tx: 0, ty: 0, scale: 0.65, dragging: false, lastX: 0, lastY: 0, moved: false });
  const redrawRef = useRef<() => void>(() => {});

  // Fit bounds on reset
  useEffect(() => {
    const el = wrapRef.current;
    if (!el || nodes.length === 0) return;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of nodes) {
      const [x, y] = node2D(n);
      minX = Math.min(minX, x);
      maxX = Math.max(maxX, x);
      minY = Math.min(minY, y);
      maxY = Math.max(maxY, y);
    }
    const spanX = Math.max(200, maxX - minX + 180);
    const spanY = Math.max(200, maxY - minY + 180);
    const scale = Math.max(0.18, Math.min(1.6, Math.min(el.clientWidth / spanX, el.clientHeight / spanY) * 0.88));
    camRef.current.scale = scale;
    camRef.current.tx = -((minX + maxX) / 2) * scale;
    camRef.current.ty = -((minY + maxY) / 2) * scale;
    redrawRef.current();
  }, [resetSignal, nodes.length > 0]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap) return;

    const draw = () => {
      const w = Math.max(1, wrap.clientWidth);
      const h = Math.max(1, wrap.clientHeight);
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, w, h);

      // Subtle architectural dot grid
      const cam = camRef.current;
      const cx = w / 2 + cam.tx;
      const cy = h / 2 + cam.ty;
      const step = Math.max(24, 56 * cam.scale);
      ctx.fillStyle = "rgba(148, 163, 184, 0.14)";
      const startX = ((cx % step) + step) % step;
      const startY = ((cy % step) + step) % step;
      for (let x = startX; x < w; x += step) {
        for (let y = startY; y < h; y += step) {
          ctx.fillRect(x, y, 1.2, 1.2);
        }
      }

      ctx.translate(cx, cy);
      ctx.scale(cam.scale, cam.scale);

      // 1. Supermemory-style circular cluster boundaries
      for (const cl of clusters) {
        const col = numOrStrHex(cl.color, "#38bdf8");
        ctx.save();
        ctx.beginPath();
        ctx.arc(cl.center[0], cl.center[1], cl.radius, 0, Math.PI * 2);
        ctx.fillStyle = `${col}12`;
        ctx.fill();
        ctx.lineWidth = 1.5 / cam.scale;
        ctx.setLineDash([7 / cam.scale, 5 / cam.scale]);
        ctx.strokeStyle = `${col}55`;
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.font = `600 ${Math.max(10, 12 / Math.max(0.55, cam.scale))}px -apple-system, BlinkMacSystemFont, sans-serif`;
        ctx.fillStyle = `${col}cc`;
        ctx.textAlign = "center";
        ctx.fillText(`${cl.title} (${cl.count})`, cl.center[0], cl.center[1] - cl.radius - 10);
        ctx.restore();
      }

      const posMap = new Map<string, [number, number]>();
      for (const n of nodes) posMap.set(n.id, node2D(n));

      // 2. Edges
      for (const lk of links) {
        const s = posMap.get(lk.source);
        const d = posMap.get(lk.target);
        if (!s || !d) continue;
        const eKey = edgeKeyFor(lk);
        const isEdgeSel = eKey === selectedEdgeKey;
        const isNodeHl = selectedId && (lk.source === selectedId || lk.target === selectedId);
        const col = EDGE_COLORS[lk.edge_type] || "#475569";
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(s[0], s[1]);
        ctx.lineTo(d[0], d[1]);
        ctx.strokeStyle = isEdgeSel ? "#22d3ee" : isNodeHl ? "#38bdf8" : col;
        ctx.globalAlpha = isEdgeSel ? 1 : isNodeHl ? 0.92 : lk.edge_type === "inNamespace" ? 0.16 : 0.48;
        ctx.lineWidth = (isEdgeSel ? 3.2 : isNodeHl ? 1.8 : 1.0) / Math.max(0.4, cam.scale);
        ctx.stroke();

        // Midpoint directional dot on highlighted or selected edge
        if (isEdgeSel || isNodeHl) {
          const mx = (s[0] + d[0]) / 2;
          const my = (s[1] + d[1]) / 2;
          ctx.fillStyle = isEdgeSel ? "#f8fafc" : "#38bdf8";
          ctx.beginPath();
          ctx.arc(mx, my, (isEdgeSel ? 4.5 : 2.6) / Math.max(0.5, cam.scale), 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }

      // 3. Unique Category Node Silhouettes + Crisp Labels
      const q = searchQuery.trim().toLowerCase();
      for (const n of nodes) {
        const [x, y] = posMap.get(n.id)!;
        const col = colorForNode(n, colorMode);
        const shape = shapeKeyForNode(n);
        const isSel = n.id === selectedId;
        const matches =
          !q ||
          n.title.toLowerCase().includes(q) ||
          n.content.toLowerCase().includes(q) ||
          (n.scope || "").toLowerCase().includes(q);
        const alpha = n.lifecycle_status === "forgotten" ? 0.25 : matches ? 0.98 : 0.18;
        const r = Math.max(5.5, n.size * 1.15);

        ctx.save();
        ctx.globalAlpha = alpha;
        if (isSel) {
          ctx.beginPath();
          ctx.arc(x, y, r + 6, 0, Math.PI * 2);
          ctx.strokeStyle = "#38bdf8";
          ctx.lineWidth = 2.2 / Math.max(0.5, cam.scale);
          ctx.stroke();
        } else if (n.lifecycle_status === "contradicted") {
          ctx.beginPath();
          ctx.arc(x, y, r + 4.5, 0, Math.PI * 2);
          ctx.strokeStyle = "#ef4444";
          ctx.lineWidth = 2 / Math.max(0.5, cam.scale);
          ctx.stroke();
        } else if (n.epistemic_class === "goal" && n.node_kind === "memory") {
          ctx.beginPath();
          ctx.arc(x, y, r + 4.5, 0, Math.PI * 2);
          ctx.strokeStyle = "#fbbf24";
          ctx.lineWidth = 1.6 / Math.max(0.5, cam.scale);
          ctx.stroke();
        }
        drawShape(ctx, shape, x, y, r, col);

        if (cam.scale > 0.55 || n.node_kind !== "memory" || isSel) {
          ctx.font = `${isSel || n.node_kind !== "memory" ? 600 : 450} ${11 / Math.max(0.65, Math.min(1.2, cam.scale))}px -apple-system, BlinkMacSystemFont, sans-serif`;
          ctx.fillStyle = isSel ? "#f8fafc" : "rgba(226, 232, 240, 0.85)";
          ctx.textAlign = "center";
          const label = n.title.length > 26 ? `${n.title.slice(0, 24)}…` : n.title;
          ctx.fillText(label, x, y + r + 13);
        }
        ctx.restore();
      }

      ctx.restore();
    };

    redrawRef.current = draw;
    draw();

    const ro = new ResizeObserver(draw);
    ro.observe(wrap);
    return () => ro.disconnect();
  }, [nodes, links, clusters, colorMode, selectedId, selectedEdgeKey, searchQuery]);

  const hitTest = (clientX: number, clientY: number) => {
    const wrap = wrapRef.current;
    if (!wrap) return { kind: "none" as const, lx: 0, ly: 0 };
    const rect = wrap.getBoundingClientRect();
    const lx = clientX - rect.left;
    const ly = clientY - rect.top;
    const cam = camRef.current;
    const wx = (lx - rect.width / 2 - cam.tx) / cam.scale;
    const wy = (ly - rect.height / 2 - cam.ty) / cam.scale;

    // 1. Check nodes first
    for (let i = nodes.length - 1; i >= 0; i--) {
      const n = nodes[i];
      const [nx, ny] = node2D(n);
      const r = Math.max(9, n.size * 1.45);
      if (Math.hypot(wx - nx, wy - ny) <= r) {
        return { kind: "node" as const, node: n, lx, ly };
      }
    }

    // 2. Check edges
    const nodeMap = new Map(nodes.map((n) => [n.id, n]));
    const thresh = 7 / Math.max(0.35, cam.scale);
    for (const lk of links) {
      const s = nodeMap.get(lk.source);
      const d = nodeMap.get(lk.target);
      if (!s || !d) continue;
      const [x1, y1] = node2D(s);
      const [x2, y2] = node2D(d);
      if (distToSegment(wx, wy, x1, y1, x2, y2) <= thresh) {
        return { kind: "edge" as const, link: lk, sourceTitle: s.title, targetTitle: d.title, lx, ly };
      }
    }
    return { kind: "none" as const, lx, ly };
  };

  return (
    <div
      ref={wrapRef}
      style={{ width: "100%", height: "100%", position: "relative", overflow: "hidden", cursor: hovered ? "pointer" : "grab" }}
      onPointerDown={(e) => {
        camRef.current.dragging = true;
        camRef.current.lastX = e.clientX;
        camRef.current.lastY = e.clientY;
        camRef.current.moved = false;
      }}
      onPointerMove={(e) => {
        if (camRef.current.dragging) {
          const dx = e.clientX - camRef.current.lastX;
          const dy = e.clientY - camRef.current.lastY;
          camRef.current.lastX = e.clientX;
          camRef.current.lastY = e.clientY;
          if (Math.abs(dx) + Math.abs(dy) > 2) camRef.current.moved = true;
          camRef.current.tx += dx;
          camRef.current.ty += dy;
          redrawRef.current();
          return;
        }
        const h = hitTest(e.clientX, e.clientY);
        if (h.kind === "node") setHovered({ kind: "node", node: h.node, x: h.lx, y: h.ly });
        else if (h.kind === "edge") setHovered({ kind: "edge", link: h.link, sourceTitle: h.sourceTitle, targetTitle: h.targetTitle, x: h.lx, y: h.ly });
        else setHovered(null);
      }}
      onPointerUp={(e) => {
        const wasClick = camRef.current.dragging && !camRef.current.moved;
        camRef.current.dragging = false;
        if (wasClick) {
          const h = hitTest(e.clientX, e.clientY);
          if (h.kind === "node") {
            onSelectEdge(null);
            onSelect(h.node);
          } else if (h.kind === "edge") {
            onSelect(null);
            onSelectEdge(h.link);
          } else {
            onSelect(null);
            onSelectEdge(null);
          }
        }
      }}
      onWheel={(e) => {
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.12 : 0.89;
        camRef.current.scale = Math.max(0.14, Math.min(3.5, camRef.current.scale * factor));
        redrawRef.current();
      }}
    >
      <canvas ref={canvasRef} style={{ width: "100%", height: "100%", display: "block" }} />

      {hovered && hovered.kind === "node" && (
        <div
          className="glass-panel"
          style={{
            position: "absolute",
            left: Math.min(hovered.x + 14, (wrapRef.current?.clientWidth || 800) - 270),
            top: Math.max(12, hovered.y - 10),
            padding: "8px 10px",
            pointerEvents: "none",
            zIndex: 20,
            maxWidth: 270,
          }}
        >
          <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 4 }}>{hovered.node.title}</div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
            <span className="badge badge-info">{SHAPE_NAMES[shapeKeyForNode(hovered.node)]}</span>
            <span className="badge">{hovered.node.ontology_class}</span>
            {hovered.node.para_category && <span className="badge">{hovered.node.para_category.toUpperCase()}</span>}
          </div>
        </div>
      )}

      {hovered && hovered.kind === "edge" && (
        <div
          className="glass-panel"
          style={{
            position: "absolute",
            left: Math.min(hovered.x + 14, (wrapRef.current?.clientWidth || 800) - 290),
            top: Math.max(12, hovered.y - 10),
            padding: "8px 10px",
            pointerEvents: "none",
            zIndex: 20,
            maxWidth: 290,
          }}
        >
          <div style={{ fontSize: 10, color: "var(--accent)", fontWeight: 700 }}>EDGE · {hovered.link.edge_type}</div>
          <div className="mono" style={{ fontSize: 11, margin: "3px 0" }}>
            {hovered.sourceTitle.slice(0, 24)} → <strong>{hovered.link.predicate}</strong> → {hovered.targetTitle.slice(0, 24)}
          </div>
          <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>
            Confidence: {Math.round((hovered.link.confidence ?? 0.9) * 100)}% · Click to inspect
          </div>
        </div>
      )}
    </div>
  );
}
