import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import {
  EDGE_STYLE_CATALOG,
  MEMORY_TYPE_COLORS,
  PARA_COLORS,
  SHAPE_CATALOG,
  edgeKeyFor,
  shapeKeyForNode,
  type GraphLink,
  type GraphNode,
  type ParaCategory,
} from "../lib/types";
import type { NodeGraphMetrics } from "../lib/graphMath";

export type GraphLayoutMode = "constellation" | "strata" | "bitemporal" | "manifold";
export type GraphColorMode =
  | "memory_type"
  | "para"
  | "lifecycle"
  | "visibility"
  | "community"
  | "pagerank";

interface Props {
  nodes: GraphNode[];
  links: GraphLink[];
  layout: GraphLayoutMode;
  colorMode: GraphColorMode;
  selectedId: string | null;
  selectedEdgeKey: string | null;
  searchQuery: string;
  autoRotate: boolean;
  manifoldCoords: Record<string, [number, number, number]>;
  resetSignal: number;
  nodeMetrics?: Record<string, NodeGraphMetrics>;
  highlightedPathIds?: string[];
  onSelect: (node: GraphNode | null) => void;
  onSelectEdge: (edge: GraphLink | null) => void;
}

const LIFECYCLE_HEX: Record<string, number> = {
  active: 0x10b981,
  superseded: 0x64748b,
  contradicted: 0xef4444,
  quarantined: 0xf59e0b,
  forgotten: 0x334155,
};

const VISIBILITY_HEX: Record<string, number> = {
  private: 0x94a3b8,
  namespace: 0x38bdf8,
  tenant: 0x2dd4bf,
  shared: 0xa78bfa,
  public: 0xf59e0b,
};

const EDGE_COLOR_HEX: Record<string, number> = Object.fromEntries(
  EDGE_STYLE_CATALOG.map((e) => [e.edgeType, parseInt(e.color.replace("#", ""), 16)])
);

const SHAPE_LABEL_MAP = Object.fromEntries(SHAPE_CATALOG.map((s) => [s.key, s.geometry]));

function hexFromCss(css: string, fallback: number): number {
  const clean = css.replace("#", "");
  const n = parseInt(clean, 16);
  return Number.isFinite(n) ? n : fallback;
}

const COMMUNITY_PALETTE = [
  0x38bdf8, 0x34d399, 0xf59e0b, 0xa78bfa, 0xf472b6, 0x22d3ee, 0xfb7185, 0x818cf8,
];

function lerpHex(c1: number, c2: number, t: number): number {
  const k = Math.max(0, Math.min(1, t));
  const r1 = (c1 >> 16) & 255, g1 = (c1 >> 8) & 255, b1 = c1 & 255;
  const r2 = (c2 >> 16) & 255, g2 = (c2 >> 8) & 255, b2 = c2 & 255;
  return (Math.round(r1 + (r2 - r1) * k) << 16) | (Math.round(g1 + (g2 - g1) * k) << 8) | Math.round(b1 + (b2 - b1) * k);
}

function resolveNodeColor(
  node: GraphNode,
  colorMode: GraphColorMode,
  metrics?: NodeGraphMetrics,
  maxPageRank = 0.05
): number {
  if (colorMode === "community" && metrics) {
    return COMMUNITY_PALETTE[(metrics.community - 1) % COMMUNITY_PALETTE.length] ?? 0x38bdf8;
  }
  if (colorMode === "pagerank" && metrics) {
    const t = maxPageRank > 0 ? Math.min(1, metrics.pageRank / maxPageRank) : 0;
    return t < 0.5 ? lerpHex(0x0ea5e9, 0xf59e0b, t * 2) : lerpHex(0xf59e0b, 0xec4899, (t - 0.5) * 2);
  }
  if (node.node_kind === "shared_hub") return 0x22d3ee;
  if (node.node_kind === "agent_hub") {
    if (node.erc8004_verified) return 0x10b981;
    if (node.did_class === "LegacyKeyId") return 0xf59e0b;
    return 0x2dd4bf;
  }
  if (node.node_kind === "scope_hub") return 0x6366f1;
  if (node.is_telemetry && colorMode === "memory_type") return 0x94a3b8;
  if (colorMode === "para") {
    const p = (node.para_category || "area") as ParaCategory;
    return hexFromCss(PARA_COLORS[p] || "#38bdf8", node.color);
  }
  if (colorMode === "lifecycle") {
    return LIFECYCLE_HEX[node.lifecycle_status] ?? 0x38bdf8;
  }
  if (colorMode === "visibility") {
    return VISIBILITY_HEX[node.visibility] ?? 0x94a3b8;
  }
  if (node.lifecycle_status === "contradicted") return 0xef4444;
  return hexFromCss(MEMORY_TYPE_COLORS[node.memory_type] || "#38bdf8", node.color);
}

function targetPos(
  node: GraphNode,
  layout: GraphLayoutMode,
  manifoldCoords: Record<string, [number, number, number]>
): THREE.Vector3 {
  if (layout === "strata") {
    return new THREE.Vector3(...node.posStrata);
  }
  if (layout === "bitemporal") {
    return new THREE.Vector3(...node.posBitemporal);
  }
  if (layout === "manifold" && manifoldCoords[node.id]) {
    return new THREE.Vector3(...manifoldCoords[node.id]);
  }
  return new THREE.Vector3(...node.posConstellation);
}

type HoverInfo =
  | { kind: "node"; node: GraphNode; x: number; y: number }
  | { kind: "edge"; link: GraphLink; sourceTitle: string; targetTitle: string; x: number; y: number };

export function ThreeGraphCanvas({
  nodes,
  links,
  layout,
  colorMode,
  selectedId,
  selectedEdgeKey,
  searchQuery,
  autoRotate,
  manifoldCoords,
  resetSignal,
  nodeMetrics,
  highlightedPathIds,
  onSelect,
  onSelectEdge,
}: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [webglError, setWebglError] = useState<string | null>(null);
  const [hovered, setHovered] = useState<HoverInfo | null>(null);

  const cameraStateRef = useRef({
    theta: 0.65,
    phi: 1.08,
    radius: 460,
    target: new THREE.Vector3(0, 0, 0),
    desiredTarget: new THREE.Vector3(0, 0, 0),
    desiredRadius: 460,
    dragging: false,
    panning: false,
    lastX: 0,
    lastY: 0,
    moved: false,
  });
  const autoRotateRef = useRef(autoRotate);
  autoRotateRef.current = autoRotate;
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const onSelectEdgeRef = useRef(onSelectEdge);
  onSelectEdgeRef.current = onSelectEdge;

  const sceneRefs = useRef<{
    scene: THREE.Scene;
    renderer: THREE.WebGLRenderer;
    camera: THREE.PerspectiveCamera;
    nodeGroup: THREE.Group;
    linkGroup: THREE.Group;
    highlightGroup: THREE.Group;
    strataGroup: THREE.Group;
    meshMap: Map<string, { mesh: THREE.Object3D; node: GraphNode; baseColor: number; target: THREE.Vector3 }>;
    linkEntries: Array<{ line: THREE.Line; link: GraphLink; edgeKey: string; sourceId: string; targetId: string }>;
    selectedEdgeMesh: { tube: THREE.Mesh; beacon: THREE.Mesh; sourceId: string; targetId: string } | null;
    sharedGeos: Record<string, THREE.BufferGeometry>;
  } | null>(null);

  // Initialize Three.js scene once
  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
    } catch {
      setWebglError("WebGL context unavailable in this browser. Switch to List view above to inspect all nodes.");
      return;
    }

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(el.clientWidth, el.clientHeight);
    el.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.fog = new THREE.FogExp2(0x020408, 0.00072);

    const camera = new THREE.PerspectiveCamera(48, Math.max(1, el.clientWidth) / Math.max(1, el.clientHeight), 1, 3200);

    // Three-point lighting for crisp 3D silhouettes
    scene.add(new THREE.AmbientLight(0x94a3b8, 0.78));
    const keyLight = new THREE.DirectionalLight(0xe0f2fe, 1.25);
    keyLight.position.set(220, 340, 260);
    scene.add(keyLight);
    const rimLight = new THREE.DirectionalLight(0xa78bfa, 0.7);
    rimLight.position.set(-280, -160, -220);
    scene.add(rimLight);
    const coreLight = new THREE.PointLight(0x22d3ee, 1.9, 440);
    scene.add(coreLight);

    // Deep space subtle starfield
    const starCount = 720;
    const starPos = new Float32Array(starCount * 3);
    for (let i = 0; i < starCount; i++) {
      const r = 680 + Math.random() * 880;
      const th = Math.random() * Math.PI * 2;
      const ph = Math.acos(2 * Math.random() - 1);
      starPos[i * 3] = r * Math.sin(ph) * Math.cos(th);
      starPos[i * 3 + 1] = r * Math.cos(ph);
      starPos[i * 3 + 2] = r * Math.sin(ph) * Math.sin(th);
    }
    const starGeo = new THREE.BufferGeometry();
    starGeo.setAttribute("position", new THREE.BufferAttribute(starPos, 3));
    const starMat = new THREE.PointsMaterial({ color: 0x93c5fd, size: 1.6, transparent: true, opacity: 0.42 });
    scene.add(new THREE.Points(starGeo, starMat));

    // Faint reference grid
    const grid = new THREE.GridHelper(680, 24, 0x1e3a5f, 0x0f1b2e);
    grid.position.y = -138;
    const gridMat = grid.material as THREE.Material;
    gridMat.transparent = true;
    gridMat.opacity = 0.26;
    scene.add(grid);

    // Translucent strata planes (shown in Ontology Strata layout)
    const strataGroup = new THREE.Group();
    const layerDefs = [
      { y: 95, color: 0x38bdf8 },
      { y: 45, color: 0x34d399 },
      { y: -5, color: 0xf59e0b },
      { y: -55, color: 0xa78bfa },
      { y: -105, color: 0xf472b6 },
    ];
    for (const ld of layerDefs) {
      const planeGeo = new THREE.RingGeometry(18, 225, 48);
      planeGeo.rotateX(-Math.PI / 2);
      const planeMat = new THREE.MeshBasicMaterial({
        color: ld.color,
        transparent: true,
        opacity: 0.05,
        side: THREE.DoubleSide,
        depthWrite: false,
      });
      const plane = new THREE.Mesh(planeGeo, planeMat);
      plane.position.y = ld.y;
      strataGroup.add(plane);
    }
    strataGroup.visible = false;
    scene.add(strataGroup);

    const linkGroup = new THREE.Group();
    const highlightGroup = new THREE.Group();
    const nodeGroup = new THREE.Group();
    scene.add(linkGroup);
    scene.add(highlightGroup);
    scene.add(nodeGroup);

    const sharedGeos: Record<string, THREE.BufferGeometry> = {
      shared_hub: new THREE.IcosahedronGeometry(1, 1),
      agent_hub: new THREE.SphereGeometry(1, 20, 14),
      scope_hub: new THREE.CylinderGeometry(1, 1, 0.65, 6),
      thought: new THREE.OctahedronGeometry(1.15, 0),
      telemetry: new THREE.BoxGeometry(1.35, 1.35, 1.35),
      telemetry_wire: new THREE.EdgesGeometry(new THREE.BoxGeometry(1.35, 1.35, 1.35)),
      episodic: new THREE.CapsuleGeometry(0.62, 0.85, 6, 12),
      procedural: new THREE.ConeGeometry(1.05, 1.65, 4),
      taxonomic: new THREE.DodecahedronGeometry(1.02, 0),
      semantic: new THREE.SphereGeometry(1, 16, 12),
      ring_thin: new THREE.TorusGeometry(1.42, 0.06, 8, 28),
      alert_ring: new THREE.RingGeometry(1.32, 1.54, 24),
      sel_sphere: new THREE.SphereGeometry(1.58, 12, 10),
      beacon: new THREE.OctahedronGeometry(3.2, 0),
    };

    sceneRefs.current = {
      scene,
      renderer,
      camera,
      nodeGroup,
      linkGroup,
      highlightGroup,
      strataGroup,
      meshMap: new Map(),
      linkEntries: [],
      selectedEdgeMesh: null,
      sharedGeos,
    };

    const raycaster = new THREE.Raycaster();
    raycaster.params.Line = { threshold: 7 };
    const pointer = new THREE.Vector2();

    const pickTarget = (clientX: number, clientY: number) => {
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.x = ((clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, camera);

      // 1. Prioritize nodes over edges
      const nodeTargets = nodeGroup.children.filter((c) => c.userData?.node);
      const nodeHits = raycaster.intersectObjects(nodeTargets, true);
      if (nodeHits.length > 0) {
        let obj: THREE.Object3D | null = nodeHits[0].object;
        while (obj && !obj.userData?.node) obj = obj.parent;
        if (obj?.userData?.node) {
          return { kind: "node" as const, node: obj.userData.node as GraphNode, rect };
        }
      }

      // 2. Fallback to clickable edges
      const edgeHits = raycaster.intersectObjects(linkGroup.children, false);
      if (edgeHits.length > 0) {
        const lineObj = edgeHits[0].object;
        if (lineObj?.userData?.link) {
          return {
            kind: "edge" as const,
            link: lineObj.userData.link as GraphLink,
            sourceTitle: String(lineObj.userData.sourceTitle || lineObj.userData.link.source),
            targetTitle: String(lineObj.userData.targetTitle || lineObj.userData.link.target),
            rect,
          };
        }
      }
      return { kind: "none" as const, rect };
    };

    const onPointerDown = (e: PointerEvent) => {
      const st = cameraStateRef.current;
      st.dragging = true;
      st.panning = e.button === 2 || e.shiftKey;
      st.lastX = e.clientX;
      st.lastY = e.clientY;
      st.moved = false;
    };

    const onPointerMove = (e: PointerEvent) => {
      const st = cameraStateRef.current;
      if (st.dragging) {
        const dx = e.clientX - st.lastX;
        const dy = e.clientY - st.lastY;
        st.lastX = e.clientX;
        st.lastY = e.clientY;
        if (Math.abs(dx) + Math.abs(dy) > 2) st.moved = true;
        if (st.panning) {
          st.desiredTarget.x -= dx * 0.45;
          st.desiredTarget.y += dy * 0.45;
        } else {
          st.theta -= dx * 0.006;
          st.phi = Math.max(0.18, Math.min(Math.PI - 0.18, st.phi - dy * 0.006));
        }
        return;
      }

      const hit = pickTarget(e.clientX, e.clientY);
      if (hit.kind === "node") {
        renderer.domElement.style.cursor = "pointer";
        setHovered({
          kind: "node",
          node: hit.node,
          x: e.clientX - hit.rect.left,
          y: e.clientY - hit.rect.top,
        });
      } else if (hit.kind === "edge") {
        renderer.domElement.style.cursor = "pointer";
        setHovered({
          kind: "edge",
          link: hit.link,
          sourceTitle: hit.sourceTitle,
          targetTitle: hit.targetTitle,
          x: e.clientX - hit.rect.left,
          y: e.clientY - hit.rect.top,
        });
      } else {
        renderer.domElement.style.cursor = "grab";
        setHovered(null);
      }
    };

    const onPointerUp = (e: PointerEvent) => {
      const st = cameraStateRef.current;
      const wasClick = st.dragging && !st.moved;
      st.dragging = false;
      st.panning = false;
      if (wasClick) {
        const hit = pickTarget(e.clientX, e.clientY);
        if (hit.kind === "node") {
          onSelectEdgeRef.current(null);
          onSelectRef.current(hit.node);
        } else if (hit.kind === "edge") {
          onSelectRef.current(null);
          onSelectEdgeRef.current(hit.link);
        } else {
          onSelectRef.current(null);
          onSelectEdgeRef.current(null);
        }
      }
    };

    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const st = cameraStateRef.current;
      st.desiredRadius = Math.max(95, Math.min(1250, st.desiredRadius + e.deltaY * 0.42));
    };

    const onContextMenu = (e: MouseEvent) => e.preventDefault();

    renderer.domElement.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerUp);
    renderer.domElement.addEventListener("wheel", onWheel, { passive: false });
    renderer.domElement.addEventListener("contextmenu", onContextMenu);

    const onResize = () => {
      if (!containerRef.current) return;
      const w = Math.max(1, containerRef.current.clientWidth);
      const h = Math.max(1, containerRef.current.clientHeight);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    };
    window.addEventListener("resize", onResize);

    let rafId = 0;
    const animate = (t: number) => {
      rafId = requestAnimationFrame(animate);
      const refs = sceneRefs.current;
      if (!refs) return;
      const st = cameraStateRef.current;
      if (autoRotateRef.current && !st.dragging) {
        st.theta += 0.0014;
      }
      st.radius += (st.desiredRadius - st.radius) * 0.08;
      st.target.lerp(st.desiredTarget, 0.08);
      camera.position.set(
        st.target.x + st.radius * Math.sin(st.phi) * Math.cos(st.theta),
        st.target.y + st.radius * Math.cos(st.phi),
        st.target.z + st.radius * Math.sin(st.phi) * Math.sin(st.theta)
      );
      camera.lookAt(st.target);

      const pulse = 1 + Math.sin(t * 0.004) * 0.14;
      for (const entry of refs.meshMap.values()) {
        entry.mesh.position.lerp(entry.target, 0.09);
        if (entry.node.node_kind === "shared_hub") {
          entry.mesh.rotation.y += 0.004;
          entry.mesh.rotation.x += 0.0015;
        } else if (entry.node.node_kind === "thought") {
          entry.mesh.rotation.y += 0.009;
        } else if (entry.node.memory_type === "procedural" && entry.node.node_kind === "memory") {
          entry.mesh.rotation.y += 0.003;
        } else if (entry.node.lifecycle_status === "contradicted") {
          const ring = entry.mesh.getObjectByName("alertRing");
          if (ring) ring.scale.setScalar(pulse);
        }
      }

      for (const lk of refs.linkEntries) {
        const s = refs.meshMap.get(lk.sourceId);
        const dst = refs.meshMap.get(lk.targetId);
        if (!s || !dst) continue;
        const attr = lk.line.geometry.getAttribute("position") as THREE.BufferAttribute;
        attr.setXYZ(0, s.mesh.position.x, s.mesh.position.y, s.mesh.position.z);
        attr.setXYZ(1, dst.mesh.position.x, dst.mesh.position.y, dst.mesh.position.z);
        attr.needsUpdate = true;
      }

      // Keep selected edge glowing beacon synced with moving nodes
      if (refs.selectedEdgeMesh) {
        const s = refs.meshMap.get(refs.selectedEdgeMesh.sourceId);
        const dst = refs.meshMap.get(refs.selectedEdgeMesh.targetId);
        if (s && dst) {
          const mid = new THREE.Vector3().addVectors(s.mesh.position, dst.mesh.position).multiplyScalar(0.5);
          refs.selectedEdgeMesh.beacon.position.copy(mid);
          refs.selectedEdgeMesh.beacon.scale.setScalar(pulse);
        }
      }

      renderer.render(scene, camera);
    };
    rafId = requestAnimationFrame(animate);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("resize", onResize);
      renderer.domElement.removeEventListener("pointerdown", onPointerDown);
      renderer.domElement.removeEventListener("wheel", onWheel);
      renderer.domElement.removeEventListener("contextmenu", onContextMenu);
      Object.values(sharedGeos).forEach((g) => g.dispose());
      renderer.dispose();
      if (renderer.domElement.parentNode === el) el.removeChild(renderer.domElement);
      sceneRefs.current = null;
    };
  }, []);

  // Reset camera when signaled
  useEffect(() => {
    const st = cameraStateRef.current;
    st.theta = 0.65;
    st.phi = 1.08;
    st.desiredRadius = 460;
    st.desiredTarget.set(0, 0, 0);
  }, [resetSignal]);

  // Rebuild meshes & links when graph data or visual mode changes
  useEffect(() => {
    const refs = sceneRefs.current;
    if (!refs) return;
    refs.strataGroup.visible = layout === "strata";

    const prevPos = new Map<string, THREE.Vector3>();
    for (const [id, entry] of refs.meshMap.entries()) {
      prevPos.set(id, entry.mesh.position.clone());
    }

    // Dispose transient materials and line/tube geometries before clearing groups
    const sharedSet = new Set(Object.values(refs.sharedGeos));
    const disposeGroup = (grp: THREE.Group) => {
      grp.traverse((obj) => {
        const asAny = obj as { geometry?: THREE.BufferGeometry; material?: THREE.Material | THREE.Material[] };
        if (asAny.geometry && !sharedSet.has(asAny.geometry)) {
          asAny.geometry.dispose();
        }
        if (asAny.material) {
          if (Array.isArray(asAny.material)) asAny.material.forEach((m) => m.dispose());
          else asAny.material.dispose();
        }
      });
      while (grp.children.length > 0) grp.remove(grp.children[0]);
    };
    disposeGroup(refs.nodeGroup);
    disposeGroup(refs.linkGroup);
    disposeGroup(refs.highlightGroup);
    refs.meshMap.clear();
    refs.linkEntries = [];
    refs.selectedEdgeMesh = null;

    const q = searchQuery.trim().toLowerCase();
    const titleById = new Map<string, string>();
    const pathSet = new Set(highlightedPathIds || []);
    const hasPath = pathSet.size > 0;
    const maxPR = nodeMetrics
      ? Math.max(0.001, ...Object.values(nodeMetrics).map((m) => m.pageRank))
      : 0.05;

    for (const node of nodes) {
      titleById.set(node.id, node.title);
      const m = nodeMetrics?.[node.id];
      const col = resolveNodeColor(node, colorMode, m, maxPR);
      const isSelected = node.id === selectedId;
      const inPath = hasPath && pathSet.has(node.id);
      const matchesSearch =
        !q ||
        node.title.toLowerCase().includes(q) ||
        node.content.toLowerCase().includes(q) ||
        (node.scope || "").toLowerCase().includes(q) ||
        (node.did || "").toLowerCase().includes(q);
      const opacity =
        node.lifecycle_status === "forgotten"
          ? 0.25
          : inPath
            ? 1
            : hasPath
              ? 0.22
              : matchesSearch
                ? 0.96
                : 0.2;

      const group = new THREE.Group();
      group.userData = { node };

      const mat = new THREE.MeshStandardMaterial({
        color: inPath ? 0x22d3ee : col,
        emissive: inPath ? 0x22d3ee : col,
        emissiveIntensity: isSelected ? 0.9 : inPath ? 0.85 : node.node_kind === "shared_hub" ? 0.55 : 0.26,
        roughness: 0.28,
        metalness: 0.28,
        transparent: opacity < 0.95,
        opacity,
      });

      // UNIQUE 3D GEOMETRY PER ONTOLOGY CATEGORY (pooled GPU geometries, scaled per node)
      const shapeKey = shapeKeyForNode(node);
      const geom = refs.sharedGeos[shapeKey] || refs.sharedGeos.semantic;
      const coreMesh = new THREE.Mesh(geom, mat);
      coreMesh.scale.setScalar(node.size);
      coreMesh.userData = { node };
      group.add(coreMesh);

      // Crisp wireframe outline on untrusted OTel cubes so they visually separate from curated memories
      if (shapeKey === "telemetry") {
        const edgeWire = new THREE.LineSegments(
          refs.sharedGeos.telemetry_wire,
          new THREE.LineBasicMaterial({ color: 0xfde68a, transparent: true, opacity: 0.55 })
        );
        edgeWire.scale.setScalar(node.size);
        group.add(edgeWire);
      }

      if (shapeKey === "shared_hub") {
        const ring = new THREE.Mesh(
          refs.sharedGeos.ring_thin,
          new THREE.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.58 })
        );
        ring.scale.setScalar(node.size * 1.02);
        ring.rotation.x = Math.PI / 2.2;
        group.add(ring);
      } else if (shapeKey === "agent_hub") {
        const ringColor = node.erc8004_verified ? 0x10b981 : node.did_class === "LegacyKeyId" ? 0xf59e0b : 0x2dd4bf;
        const ring = new THREE.Mesh(
          refs.sharedGeos.ring_thin,
          new THREE.MeshBasicMaterial({ color: ringColor, transparent: true, opacity: 0.75 })
        );
        ring.scale.setScalar(node.size);
        ring.rotation.x = Math.PI / 2;
        group.add(ring);
      } else if (node.lifecycle_status === "contradicted") {
        const alertRing = new THREE.Mesh(
          refs.sharedGeos.alert_ring,
          new THREE.MeshBasicMaterial({
            color: 0xef4444,
            side: THREE.DoubleSide,
            transparent: true,
            opacity: 0.88,
          })
        );
        alertRing.scale.setScalar(node.size);
        alertRing.name = "alertRing";
        group.add(alertRing);
      } else if (node.lifecycle_status === "quarantined") {
        const warnRing = new THREE.Mesh(
          refs.sharedGeos.ring_thin,
          new THREE.MeshBasicMaterial({ color: 0xf59e0b, wireframe: true, transparent: true, opacity: 0.8 })
        );
        warnRing.scale.setScalar(node.size);
        group.add(warnRing);
      } else if (node.epistemic_class === "goal" && node.node_kind === "memory") {
        const goalHalo = new THREE.Mesh(
          refs.sharedGeos.ring_thin,
          new THREE.MeshBasicMaterial({ color: 0xfbbf24, transparent: true, opacity: 0.78 })
        );
        goalHalo.scale.setScalar(node.size);
        goalHalo.rotation.x = Math.PI / 2;
        group.add(goalHalo);
      }

      if (isSelected) {
        const selMesh = new THREE.Mesh(
          refs.sharedGeos.sel_sphere,
          new THREE.MeshBasicMaterial({ color: 0x38bdf8, wireframe: true, transparent: true, opacity: 0.7 })
        );
        selMesh.scale.setScalar(node.size);
        group.add(selMesh);
      } else if (hasPath && pathSet.has(node.id)) {
        const pathRing = new THREE.Mesh(
          refs.sharedGeos.sel_sphere,
          new THREE.MeshBasicMaterial({ color: 0x22d3ee, wireframe: true, transparent: true, opacity: 0.8 })
        );
        pathRing.scale.setScalar(node.size * 0.92);
        group.add(pathRing);
      }

      const tgt = targetPos(node, layout, manifoldCoords);
      const start = prevPos.get(node.id) ?? tgt;
      group.position.copy(start);
      refs.nodeGroup.add(group);
      refs.meshMap.set(node.id, { mesh: group, node, baseColor: col, target: tgt });
    }

    const pathEdgeKeys = new Set<string>();
    if (highlightedPathIds && highlightedPathIds.length > 1) {
      for (let i = 0; i < highlightedPathIds.length - 1; i++) {
        pathEdgeKeys.add(`${highlightedPathIds[i]}|${highlightedPathIds[i + 1]}`);
        pathEdgeKeys.add(`${highlightedPathIds[i + 1]}|${highlightedPathIds[i]}`);
      }
    }

    for (const lk of links) {
      const s = refs.meshMap.get(lk.source);
      const dst = refs.meshMap.get(lk.target);
      if (!s || !dst) continue;
      const eKey = edgeKeyFor(lk);
      const isEdgeSelected = selectedEdgeKey === eKey;
      const isPathEdge = pathEdgeKeys.has(`${lk.source}|${lk.target}`);
      const isNodeHighlighted = selectedId && (lk.source === selectedId || lk.target === selectedId);
      const col = EDGE_COLOR_HEX[lk.edge_type] ?? 0x475569;
      const geo = new THREE.BufferGeometry().setFromPoints([s.mesh.position.clone(), dst.mesh.position.clone()]);
      const mat = new THREE.LineBasicMaterial({
        color: isEdgeSelected || isPathEdge ? 0x22d3ee : isNodeHighlighted ? 0x38bdf8 : col,
        transparent: true,
        opacity: isEdgeSelected || isPathEdge ? 1 : hasPath ? 0.14 : isNodeHighlighted ? 0.9 : lk.edge_type === "inNamespace" ? 0.2 : 0.46,
      });
      const line = new THREE.Line(geo, mat);
      line.userData = {
        link: lk,
        edgeKey: eKey,
        sourceTitle: titleById.get(lk.source) || lk.source,
        targetTitle: titleById.get(lk.target) || lk.target,
      };
      refs.linkGroup.add(line);
      refs.linkEntries.push({ line, link: lk, edgeKey: eKey, sourceId: lk.source, targetId: lk.target });

      // Glowing 3D tube + midpoint beacon when this edge is selected or part of a highlighted path
      if (isEdgeSelected || isPathEdge) {
        const curve = new THREE.LineCurve3(s.target.clone(), dst.target.clone());
        const tube = new THREE.Mesh(
          new THREE.TubeGeometry(curve, 1, isEdgeSelected ? 1.35 : 0.95, 8, false),
          new THREE.MeshBasicMaterial({ color: isEdgeSelected ? 0x22d3ee : 0x38bdf8, transparent: true, opacity: 0.9 })
        );
        refs.highlightGroup.add(tube);
        if (isEdgeSelected) {
          const beacon = new THREE.Mesh(
            new THREE.OctahedronGeometry(3.2, 0),
            new THREE.MeshBasicMaterial({ color: 0xf8fafc })
          );
          const mid = new THREE.Vector3().addVectors(s.target, dst.target).multiplyScalar(0.5);
          beacon.position.copy(mid);
          refs.highlightGroup.add(beacon);
          refs.selectedEdgeMesh = { tube, beacon, sourceId: lk.source, targetId: lk.target };
        }
      }
    }
  }, [nodes, links, layout, colorMode, selectedId, selectedEdgeKey, searchQuery, manifoldCoords, nodeMetrics, highlightedPathIds]);

  // Smooth fly-to when selecting a node
  useEffect(() => {
    const refs = sceneRefs.current;
    if (!refs || !selectedId) return;
    const entry = refs.meshMap.get(selectedId);
    if (!entry) return;
    cameraStateRef.current.desiredTarget.copy(entry.target);
    cameraStateRef.current.desiredRadius = Math.min(cameraStateRef.current.desiredRadius, 240);
  }, [selectedId]);

  // Smooth pan toward midpoint when selecting an edge
  useEffect(() => {
    const refs = sceneRefs.current;
    if (!refs || !selectedEdgeKey) return;
    const lkEntry = refs.linkEntries.find((e) => e.edgeKey === selectedEdgeKey);
    if (!lkEntry) return;
    const s = refs.meshMap.get(lkEntry.sourceId);
    const dst = refs.meshMap.get(lkEntry.targetId);
    if (!s || !dst) return;
    const mid = new THREE.Vector3().addVectors(s.target, dst.target).multiplyScalar(0.5);
    cameraStateRef.current.desiredTarget.copy(mid);
    cameraStateRef.current.desiredRadius = Math.min(cameraStateRef.current.desiredRadius, 310);
  }, [selectedEdgeKey]);

  if (webglError) {
    return (
      <div
        style={{
          height: "100%",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: 32,
          color: "var(--text-muted)",
          textAlign: "center",
        }}
      >
        <div className="panel" style={{ padding: 24, maxWidth: 420 }}>
          <div style={{ fontWeight: 600, color: "var(--text-primary)", marginBottom: 8 }}>3D Canvas Unavailable</div>
          <div>{webglError}</div>
        </div>
      </div>
    );
  }

  return (
    <div ref={containerRef} style={{ width: "100%", height: "100%", position: "relative" }}>
      {hovered && hovered.kind === "node" && (
        <div
          className="glass-panel"
          style={{
            position: "absolute",
            left: Math.min(hovered.x + 14, (containerRef.current?.clientWidth || 800) - 270),
            top: Math.max(12, hovered.y - 10),
            padding: "8px 10px",
            pointerEvents: "none",
            zIndex: 20,
            maxWidth: 270,
          }}
        >
          <div style={{ fontWeight: 600, fontSize: 12, color: "var(--text-primary)", marginBottom: 4 }}>
            {hovered.node.title}
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
            <span className="badge badge-info">{SHAPE_LABEL_MAP[shapeKeyForNode(hovered.node)]}</span>
            <span className="badge">{hovered.node.ontology_class}</span>
            {hovered.node.para_category && <span className="badge">{hovered.node.para_category.toUpperCase()}</span>}
            {hovered.node.is_telemetry && <span className="badge badge-untrusted">untrusted OTel</span>}
            {hovered.node.lifecycle_status !== "active" && (
              <span className="badge badge-warn">{hovered.node.lifecycle_status}</span>
            )}
          </div>
        </div>
      )}

      {hovered && hovered.kind === "edge" && (
        <div
          className="glass-panel"
          style={{
            position: "absolute",
            left: Math.min(hovered.x + 14, (containerRef.current?.clientWidth || 800) - 290),
            top: Math.max(12, hovered.y - 10),
            padding: "8px 10px",
            pointerEvents: "none",
            zIndex: 20,
            maxWidth: 290,
          }}
        >
          <div style={{ fontSize: 10, color: "var(--accent)", fontWeight: 700, letterSpacing: "0.06em" }}>
            EDGE · {hovered.link.edge_type}
          </div>
          <div className="mono" style={{ fontSize: 11, color: "var(--text-primary)", margin: "3px 0" }}>
            {hovered.sourceTitle.slice(0, 26)} → <strong>{hovered.link.predicate}</strong> → {hovered.targetTitle.slice(0, 26)}
          </div>
          <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>
            Confidence: {Math.round((hovered.link.confidence ?? 0.9) * 100)}% · Click to inspect
          </div>
        </div>
      )}
    </div>
  );
}
