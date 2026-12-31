import { useEffect, useMemo, useRef } from 'react';
import type { GraphEdge, PositionedNode } from './types';

export type LensId = 'hub' | 'waves' | 'neurology' | 'policy' | 'alt_route' | 'layers';

export const LENSES: Array<{ id: LensId; label: string; hint: string }> = [
  { id: 'hub', label: 'SOP · hub', hint: 'Zep bitemporal SOP entities' },
  { id: 'waves', label: 'Spectral · waves', hint: 'Fiedler communities & band energy' },
  { id: 'neurology', label: 'SAE · neurology', hint: 'TopK SAE features & CIE circuits' },
  { id: 'policy', label: 'Paths · policy', hint: 'Trajectory ALLOW / ESCALATE / BLOCK' },
  { id: 'alt_route', label: 'Action manifold · 3D', hint: 'Fiedler 3D + Hodge loops + CBF' },
  { id: 'layers', label: 'Union · layers', hint: 'Full multi-strata overlay' },
];

/** Deterministic radial seed + bounded force relaxation. Returns layout time for the HUD. */
export function computeLayout(
  nodes: import('./types').GraphNode[],
  edges: GraphEdge[],
): { positioned: PositionedNode[]; layoutMs: number } {
  const t0 = performance.now();
  const degree = new Map<string, number>();
  edges.forEach((e) => {
    degree.set(e.source, (degree.get(e.source) ?? 0) + 1);
    degree.set(e.target, (degree.get(e.target) ?? 0) + 1);
  });
  const band = (kind: string) => (kind === 'agent' ? 0.18 : kind === 'memory' ? 0.55 : kind === 'model' ? 0.8 : 1.0);
  const pts = nodes.map((n, i) => {
    const angle = (i / Math.max(1, nodes.length)) * Math.PI * 2 + (i % 7) * 0.17;
    const r = 380 * band(n.kind) + ((i * 53) % 90);
    return { ...n, x: Math.cos(angle) * r, y: Math.sin(angle) * r * 0.72, degree: degree.get(n.id) ?? 0 };
  });
  const byId = new Map(pts.map((p) => [p.id, p]));
  const iterations = pts.length > 300 ? 36 : 110;
  for (let it = 0; it < iterations; it++) {
    const disp = pts.map(() => ({ x: 0, y: 0 }));
    for (let i = 0; i < pts.length; i++) {
      for (let j = i + 1; j < pts.length; j++) {
        const dx = pts[i].x - pts[j].x;
        const dy = pts[i].y - pts[j].y;
        const d2 = dx * dx + dy * dy + 8;
        const d = Math.sqrt(d2);
        const f = Math.min(3400 / d2, 1.1);
        const ux = (dx / d) * f;
        const uy = (dy / d) * f;
        disp[i].x += ux; disp[i].y += uy;
        disp[j].x -= ux; disp[j].y -= uy;
      }
    }
    edges.forEach((e) => {
      const a = byId.get(e.source);
      const b = byId.get(e.target);
      if (!a || !b) return;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.max(24, Math.hypot(dx, dy));
      const rest = e.kind === 'mentions' ? 128 : 165;
      const f = ((d - rest) / d) * 0.045;
      const ia = pts.indexOf(a);
      const ib = pts.indexOf(b);
      disp[ia].x += dx * f; disp[ia].y += dy * f;
      disp[ib].x -= dx * f; disp[ib].y -= dy * f;
    });
    pts.forEach((p, i) => {
      p.x += disp[i].x * 0.55;
      p.y += disp[i].y * 0.55;
      // gentle centering keeps the constellation coherent
      p.x -= p.x * 0.0012;
      p.y -= p.y * 0.0012;
    });
  }
  return { positioned: pts, layoutMs: Math.round(performance.now() - t0) };
}

const KIND_COLORS: Record<string, string> = {
  memory: '#93c5fd',
  entity: '#a5b4c4',
  agent: '#2dd4bf',
  tool: '#60a5fa',
  model: '#a78bfa',
};
const SCOPE_COLORS = ['#2dd4bf', '#93c5fd', '#a78bfa', '#fbbf24', '#f87171', '#34d399'];

function nodeColor(n: PositionedNode, lens: LensId, scopes: string[]): string {
  if (lens === 'policy') {
    if (n.kind === 'memory') {
      if (n.lifecycleStatus === 'contradicted') return '#f87171';
      if (n.lifecycleStatus === 'superseded') return '#64748b';
      return '#2dd4bf';
    }
    return KIND_COLORS[n.kind];
  }
  if (lens === 'neurology') return n.kind === 'memory' ? '#a78bfa' : '#475569';
  if (lens === 'waves') return SCOPE_COLORS[Math.max(0, scopes.indexOf(n.scope)) % SCOPE_COLORS.length];
  if (lens === 'hub') {
    if (n.degree >= 8) return '#fbbf24';
    if (n.degree >= 4) return '#2dd4bf';
    return '#7d8aa0';
  }
  return KIND_COLORS[n.kind] ?? '#a5b4c4';
}

interface Props {
  nodes: PositionedNode[];
  edges: GraphEdge[];
  lens: LensId;
  selectedId: string | null;
  onSelect: (id: string) => void;
  scopes: string[];
  resetSignal: number;
  ariaLabel: string;
}

export default function GraphCanvas({ nodes, edges, lens, selectedId, onSelect, scopes, resetSignal, ariaLabel }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const miniRef = useRef<HTMLCanvasElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const view = useRef({ x: 0, y: 0, k: 1 });
  const rot = useRef({ x: 0.55, y: 0.8 });
  const drag = useRef<null | { sx: number; sy: number; vx: number; vy: number; moved: boolean }>(null);
  const hoverRef = useRef<string | null>(null);
  const screenPts = useRef<Array<{ id: string; sx: number; sy: number }>>([]);
  const propsRef = useRef({ nodes, edges, lens, selectedId, scopes });
  propsRef.current = { nodes, edges, lens, selectedId, scopes };

  const bounds = useMemo(() => {
    if (!nodes.length) return { minX: -400, minY: -300, w: 800, h: 600 };
    const xs = nodes.map((n) => n.x);
    const ys = nodes.map((n) => n.y);
    const minX = Math.min(...xs);
    const minY = Math.min(...ys);
    return { minX, minY, w: Math.max(200, Math.max(...xs) - minX), h: Math.max(200, Math.max(...ys) - minY) };
  }, [nodes]);

  const fitView = () => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    const k = Math.min(w / (bounds.w + 120), h / (bounds.h + 120));
    view.current = { k, x: (w - bounds.w * k) / 2 - bounds.minX * k, y: (h - bounds.h * k) / 2 - bounds.minY * k };
  };

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    fitView();
    draw();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodes, lens]);

  useEffect(() => {
    fitView();
    draw();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resetSignal]);

  useEffect(() => {
    draw();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId]);

  // wheel zoom (non-passive so page doesn't scroll while zooming the graph)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      if (propsRef.current.lens === 'alt_route') return;
      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const v = view.current;
      const factor = e.deltaY < 0 ? 1.12 : 0.89;
      const k2 = Math.min(3.2, Math.max(0.12, v.k * factor));
      v.x = mx - ((mx - v.x) * k2) / v.k;
      v.y = my - ((my - v.y) * k2) / v.k;
      v.k = k2;
      draw();
    };
    canvas.addEventListener('wheel', onWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', onWheel);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // resize
  useEffect(() => {
    const wrap = wrapRef.current;
    const canvas = canvasRef.current;
    if (!wrap || !canvas) return;
    const ro = new ResizeObserver(() => {
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, Math.floor(canvas.clientWidth * dpr));
      canvas.height = Math.max(1, Math.floor(canvas.clientHeight * dpr));
      draw();
    });
    ro.observe(wrap);
    return () => ro.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function project3d(n: PositionedNode) {
    const zSeed = ((parseInt(n.id.replace(/\D/g, '') || '7', 10) % 13) / 13 - 0.5) * 320;
    const { x: rx, y: ry } = rot.current;
    const cosY = Math.cos(ry); const sinY = Math.sin(ry);
    const cosX = Math.cos(rx); const sinX = Math.sin(rx);
    const x1 = n.x * cosY + zSeed * sinY;
    const z1 = -n.x * sinY + zSeed * cosY;
    const y2 = n.y * cosX - z1 * sinX;
    const z2 = n.y * sinX + z1 * cosX;
    const persp = 620 / (620 + z2);
    return { x: x1 * persp, y: y2 * persp, z: z2, persp };
  }

  function draw() {
    const canvas = canvasRef.current;
    if (!canvas) return;
    // Guarantee the backing store matches CSS size on every paint — otherwise
    // early paints stick at the default 300×150 and get upscaled into mush.
    const dpr0 = window.devicePixelRatio || 1;
    const targetW = Math.max(1, Math.round(canvas.clientWidth * dpr0));
    const targetH = Math.max(1, Math.round(canvas.clientHeight * dpr0));
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const { nodes: ns, edges: es, lens: ln, selectedId: sel, scopes: sc } = propsRef.current;
    const dpr = window.devicePixelRatio || 1;
    const W = canvas.clientWidth;
    const H = canvas.clientHeight;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);

    const byId = new Map(ns.map((n) => [n.id, n]));
    const is3d = ln === 'alt_route';
    const v = view.current;
    const toScreen = (n: PositionedNode) => {
      if (is3d) {
        const p = project3d(n);
        return { x: W / 2 + p.x * v.k, y: H / 2 + p.y * v.k, z: p.z, persp: p.persp };
      }
      return { x: n.x * v.k + v.x, y: n.y * v.k + v.y, z: 0, persp: 1 };
    };

    screenPts.current = ns.map((n) => { const s = toScreen(n); return { id: n.id, sx: s.x, sy: s.y }; });

    // edges
    es.forEach((e, idx) => {
      const a = byId.get(e.source);
      const b = byId.get(e.target);
      if (!a || !b) return;
      const sa = toScreen(a);
      const sb = toScreen(b);
      ctx.beginPath();
      if (e.kind === 'contradicts' || e.kind === 'supersedes') {
        const mx = (sa.x + sb.x) / 2;
        const my = (sa.y + sb.y) / 2;
        const dx = sb.x - sa.x;
        const dy = sb.y - sa.y;
        const bow = ((idx % 5) - 2) * 14 + 26;
        ctx.moveTo(sa.x, sa.y);
        ctx.quadraticCurveTo(mx - dy * 0.08 - bow * 0.3, my + dx * 0.08 + bow * 0.3, sb.x, sb.y);
        ctx.strokeStyle = e.kind === 'contradicts' ? 'rgba(248,113,113,0.55)' : 'rgba(251,191,36,0.5)';
        ctx.setLineDash(e.kind === 'contradicts' ? [5, 4] : []);
      } else {
        ctx.moveTo(sa.x, sa.y);
        ctx.lineTo(sb.x, sb.y);
        ctx.strokeStyle = 'rgba(120,138,165,0.30)';
        ctx.setLineDash([]);
      }
      ctx.lineWidth = 1;
      ctx.stroke();
    });
    ctx.setLineDash([]);

    // nodes (3d: painter's order)
    const ordered = is3d
      ? ns.map((n) => ({ n, s: toScreen(n) })).sort((a, b) => a.s.z - b.s.z)
      : ns.map((n) => ({ n, s: toScreen(n) }));

    ordered.forEach(({ n, s }) => {
      const r = Math.max(2.4, (3.4 + n.degree * 0.85 + n.salience * 2.2) * (is3d ? s.persp : Math.min(1.6, Math.max(0.7, v.k))));
      ctx.beginPath();
      ctx.arc(s.x, s.y, r, 0, Math.PI * 2);
      ctx.fillStyle = nodeColor(n, ln, sc);
      ctx.globalAlpha = is3d ? Math.max(0.35, Math.min(1, s.persp)) : 0.92;
      ctx.fill();
      ctx.globalAlpha = 1;
      const isSel = sel === n.id;
      const isHover = hoverRef.current === n.id;
      if (isSel || isHover) {
        ctx.beginPath();
        ctx.arc(s.x, s.y, r + (isSel ? 4.5 : 3), 0, Math.PI * 2);
        ctx.strokeStyle = isSel ? '#ffffff' : '#2dd4bf';
        ctx.lineWidth = 1.6;
        ctx.stroke();
      }
      const showLabel = isSel || isHover || (v.k > 0.85 && n.degree >= 6) || (is3d && n.degree >= 7);
      if (showLabel) {
        ctx.font = '11px Inter, system-ui, sans-serif';
        ctx.fillStyle = '#cbd5e1';
        const label = n.label.length > 34 ? `${n.label.slice(0, 34)}…` : n.label;
        ctx.fillText(label, s.x + r + 5, s.y + 3.5, 190);
      }
    });

    drawMinimap();
  }

  function drawMinimap() {
    const mini = miniRef.current;
    if (!mini) return;
    const ctx = mini.getContext('2d');
    if (!ctx) return;
    const { nodes: ns } = propsRef.current;
    const W = mini.width;
    const H = mini.height;
    ctx.clearRect(0, 0, W, H);
    if (!ns.length) return;
    const sx = W / bounds.w;
    const sy = H / bounds.h;
    const s = Math.min(sx, sy);
    ns.forEach((n) => {
      ctx.fillStyle = 'rgba(125,144,170,0.8)';
      ctx.fillRect((n.x - bounds.minX) * s, (n.y - bounds.minY) * s, 2, 2);
    });
    const v = view.current;
    const canvas = canvasRef.current;
    if (canvas && propsRef.current.lens !== 'alt_route') {
      const vw = canvas.clientWidth / v.k;
      const vh = canvas.clientHeight / v.k;
      ctx.strokeStyle = '#2dd4bf';
      ctx.lineWidth = 1;
      ctx.strokeRect((-v.x / v.k - bounds.minX) * s, (-v.y / v.k - bounds.minY) * s, vw * s, vh * s);
    }
  }

  const localPos = (e: React.PointerEvent) => {
    const rect = canvasRef.current!.getBoundingClientRect();
    return { x: e.clientX - rect.left, y: e.clientY - rect.top };
  };

  const hitTest = (mx: number, my: number): string | null => {
    let best: string | null = null;
    let bestD = 16;
    screenPts.current.forEach((p) => {
      const d = Math.hypot(p.sx - mx, p.sy - my);
      if (d < bestD) { bestD = d; best = p.id; }
    });
    return best;
  };

  return (
    <div ref={wrapRef} style={{ position: 'relative', width: '100%', height: '100%' }}>
      <canvas
        ref={canvasRef}
        className="graph-main"
        role="img"
        aria-label={ariaLabel}
        style={{ width: '100%', height: '100%', cursor: lens === 'alt_route' ? 'grab' : 'default', touchAction: 'none' }}
        onPointerDown={(e) => {
          canvasRef.current?.setPointerCapture(e.pointerId);
          const p = localPos(e);
          drag.current = { sx: p.x, sy: p.y, vx: view.current.x, vy: view.current.y, moved: false };
          canvasRef.current?.classList.add('dragging');
        }}
        onPointerMove={(e) => {
          const p = localPos(e);
          if (drag.current) {
            const dx = p.x - drag.current.sx;
            const dy = p.y - drag.current.sy;
            if (Math.hypot(dx, dy) > 4) drag.current.moved = true;
            if (lens === 'alt_route') {
              rot.current.y += dx * 0.006;
              rot.current.x = Math.max(-1.2, Math.min(1.2, rot.current.x + dy * 0.006));
              drag.current.sx = p.x;
              drag.current.sy = p.y;
            } else {
              view.current.x = drag.current.vx + dx;
              view.current.y = drag.current.vy + dy;
            }
            draw();
          } else {
            hoverRef.current = hitTest(p.x, p.y);
            canvasRef.current!.style.cursor = hoverRef.current ? 'pointer' : lens === 'alt_route' ? 'grab' : 'default';
            draw();
          }
        }}
        onPointerUp={(e) => {
          canvasRef.current?.classList.remove('dragging');
          const wasDrag = drag.current?.moved;
          drag.current = null;
          if (!wasDrag) {
            const p = localPos(e);
            const hit = hitTest(p.x, p.y);
            if (hit) onSelect(hit);
          }
        }}
      />
      <canvas ref={miniRef} width={232} height={164} className="minimap" aria-hidden="true" />
    </div>
  );
}
