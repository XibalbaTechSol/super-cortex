import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import type { GraphLink, GraphNode, ParaCategory } from "../lib/types";
import { MEMORY_TYPE_COLORS, PARA_COLORS } from "../lib/types";

export type GraphLayoutMode = "constellation" | "strata" | "bitemporal" | "manifold";
export type GraphColorMode = "memory_type" | "para" | "lifecycle" | "visibility";

interface Props {
  nodes: GraphNode[];
  links: GraphLink[];
  layout: GraphLayoutMode;
  colorMode: GraphColorMode;
  selectedId: string | null;
  searchQuery: string;
  autoRotate: boolean;
  manifoldCoords: Record<string, [number, number, number]>;
  resetSignal: number;
  onSelect: (node: GraphNode | null) => void;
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

function hexFromCss(css: string, fallback: number): number {
  const clean = css.replace("#", "");
  const n = parseInt(clean, 16);
  return Number.isFinite(n) ? n : fallback;
}

function resolveNodeColor(node: GraphNode, colorMode: GraphColorMode): number {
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

export function ThreeGraphCanvas({
  nodes,
  links,
  layout,
  colorMode,
  selectedId,
  searchQuery,
  autoRotate,
  manifoldCoords,
  resetSignal,
  onSelect,
}: Props) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [webglError, setWebglError] = useState<string | null>(null);
  const [hovered, setHovered] = useState<{ node: GraphNode; x: number; y: number } | null>(null);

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

  const sceneRefs = useRef<{
    scene: THREE.Scene;
    renderer: THREE.WebGLRenderer;
    camera: THREE.PerspectiveCamera;
    nodeGroup: THREE.Group;
    linkGroup: THREE.Group;
    strataGroup: THREE.Group;
    meshMap: Map<string, { mesh: THREE.Object3D; node: GraphNode; baseColor: number; target: THREE.Vector3 }>;
    linkEntries: Array<{ line: THREE.Line; sourceId: string; targetId: string }>;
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
    scene.fog = new THREE.FogExp2(0x04070d, 0.00075);

    const camera = new THREE.PerspectiveCamera(48, Math.max(1, el.clientWidth) / Math.max(1, el.clientHeight), 1, 3200);

    // Subtle lighting
    scene.add(new THREE.AmbientLight(0x94a3b8, 0.72));
    const keyLight = new THREE.DirectionalLight(0xe0f2fe, 1.15);
    keyLight.position.set(220, 340, 260);
    scene.add(keyLight);
    const rimLight = new THREE.DirectionalLight(0xa78bfa, 0.65);
    rimLight.position.set(-280, -160, -220);
    scene.add(rimLight);
    const coreLight = new THREE.PointLight(0x22d3ee, 1.8, 420);
    scene.add(coreLight);

    // Deep space subtle starfield
    const starCount = 700;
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
    gridMat.opacity = 0.28;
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
        opacity: 0.045,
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
    const nodeGroup = new THREE.Group();
    scene.add(linkGroup);
    scene.add(nodeGroup);

    sceneRefs.current = {
      scene,
      renderer,
      camera,
      nodeGroup,
      linkGroup,
      strataGroup,
      meshMap: new Map(),
      linkEntries: [],
    };

    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();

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
      const rect = renderer.domElement.getBoundingClientRect();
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
      pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
      raycaster.setFromCamera(pointer, camera);
      const targets = nodeGroup.children.filter((c) => c.userData?.node);
      const hits = raycaster.intersectObjects(targets, true);
      if (hits.length > 0) {
        let obj: THREE.Object3D | null = hits[0].object;
        while (obj && !obj.userData?.node) obj = obj.parent;
        if (obj?.userData?.node) {
          renderer.domElement.style.cursor = "pointer";
          setHovered({ node: obj.userData.node as GraphNode, x: e.clientX - rect.left, y: e.clientY - rect.top });
          return;
        }
      }
      renderer.domElement.style.cursor = "grab";
      setHovered(null);
    };

    const onPointerUp = (e: PointerEvent) => {
      const st = cameraStateRef.current;
      const wasClick = st.dragging && !st.moved;
      st.dragging = false;
      st.panning = false;
      if (wasClick) {
        const rect = renderer.domElement.getBoundingClientRect();
        pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
        pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
        raycaster.setFromCamera(pointer, camera);
        const targets = nodeGroup.children.filter((c) => c.userData?.node);
        const hits = raycaster.intersectObjects(targets, true);
        if (hits.length > 0) {
          let obj: THREE.Object3D | null = hits[0].object;
          while (obj && !obj.userData?.node) obj = obj.parent;
          if (obj?.userData?.node) {
            onSelectRef.current(obj.userData.node as GraphNode);
            return;
          }
        }
        onSelectRef.current(null);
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

      // Smoothly interpolate node positions across layout transitions
      const pulse = 1 + Math.sin(t * 0.004) * 0.14;
      for (const entry of refs.meshMap.values()) {
        entry.mesh.position.lerp(entry.target, 0.09);
        if (entry.node.node_kind === "shared_hub") {
          entry.mesh.rotation.y += 0.004;
          entry.mesh.rotation.x += 0.0015;
        } else if (entry.node.node_kind === "thought") {
          entry.mesh.rotation.y += 0.009;
        } else if (entry.node.lifecycle_status === "contradicted") {
          const ring = entry.mesh.getObjectByName("alertRing");
          if (ring) ring.scale.setScalar(pulse);
        }
      }

      // Keep links attached during layout interpolation
      for (const lk of refs.linkEntries) {
        const s = refs.meshMap.get(lk.sourceId);
        const dst = refs.meshMap.get(lk.targetId);
        if (!s || !dst) continue;
        const attr = lk.line.geometry.getAttribute("position") as THREE.BufferAttribute;
        attr.setXYZ(0, s.mesh.position.x, s.mesh.position.y, s.mesh.position.z);
        attr.setXYZ(1, dst.mesh.position.x, dst.mesh.position.y, dst.mesh.position.z);
        attr.needsUpdate = true;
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

  // Rebuild meshes & links when graph data or color/layout changes
  useEffect(() => {
    const refs = sceneRefs.current;
    if (!refs) return;
    refs.strataGroup.visible = layout === "strata";

    // Preserve previous positions for smooth layout morphing
    const prevPos = new Map<string, THREE.Vector3>();
    for (const [id, entry] of refs.meshMap.entries()) {
      prevPos.set(id, entry.mesh.position.clone());
    }

    // Clear old groups
    while (refs.nodeGroup.children.length > 0) {
      const child = refs.nodeGroup.children[0];
      refs.nodeGroup.remove(child);
    }
    while (refs.linkGroup.children.length > 0) {
      const child = refs.linkGroup.children[0];
      refs.linkGroup.remove(child);
    }
    refs.meshMap.clear();
    refs.linkEntries = [];

    const q = searchQuery.trim().toLowerCase();

    for (const node of nodes) {
      const col = resolveNodeColor(node, colorMode);
      const isSelected = node.id === selectedId;
      const matchesSearch =
        !q ||
        node.title.toLowerCase().includes(q) ||
        node.content.toLowerCase().includes(q) ||
        (node.scope || "").toLowerCase().includes(q) ||
        (node.did || "").toLowerCase().includes(q);
      const opacity = node.lifecycle_status === "forgotten" ? 0.28 : matchesSearch ? 0.96 : 0.2;

      const group = new THREE.Group();
      group.userData = { node };

      const mat = new THREE.MeshStandardMaterial({
        color: col,
        emissive: col,
        emissiveIntensity: isSelected ? 0.85 : node.node_kind === "shared_hub" ? 0.55 : 0.28,
        roughness: 0.3,
        metalness: 0.25,
        transparent: opacity < 0.95,
        opacity,
      });

      let geom: THREE.BufferGeometry;
      if (node.node_kind === "shared_hub") {
        geom = new THREE.IcosahedronGeometry(node.size, 1);
      } else if (node.node_kind === "agent_hub") {
        geom = new THREE.SphereGeometry(node.size, 24, 18);
      } else if (node.node_kind === "scope_hub") {
        geom = new THREE.CylinderGeometry(node.size, node.size, node.size * 0.65, 6);
      } else if (node.node_kind === "thought") {
        geom = new THREE.OctahedronGeometry(node.size * 1.1, 0);
      } else if (node.is_telemetry) {
        geom = new THREE.BoxGeometry(node.size * 1.35, node.size * 1.35, node.size * 1.35);
      } else {
        geom = new THREE.SphereGeometry(node.size, 16, 12);
      }

      const coreMesh = new THREE.Mesh(geom, mat);
      coreMesh.userData = { node };
      group.add(coreMesh);

      if (node.node_kind === "shared_hub") {
        const ringGeo = new THREE.TorusGeometry(node.size + 6.5, 0.7, 10, 48);
        const ringMat = new THREE.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.55 });
        const ring = new THREE.Mesh(ringGeo, ringMat);
        ring.rotation.x = Math.PI / 2.2;
        group.add(ring);
      } else if (node.node_kind === "agent_hub") {
        const ringGeo = new THREE.TorusGeometry(node.size + 4.2, 0.55, 8, 36);
        const ringColor = node.erc8004_verified ? 0x10b981 : node.did_class === "LegacyKeyId" ? 0xf59e0b : 0x2dd4bf;
        const ringMat = new THREE.MeshBasicMaterial({ color: ringColor, transparent: true, opacity: 0.72 });
        const ring = new THREE.Mesh(ringGeo, ringMat);
        ring.rotation.x = Math.PI / 2;
        group.add(ring);
      } else if (node.lifecycle_status === "contradicted") {
        const alertGeo = new THREE.RingGeometry(node.size + 3, node.size + 4.5, 24);
        const alertMat = new THREE.MeshBasicMaterial({
          color: 0xef4444,
          side: THREE.DoubleSide,
          transparent: true,
          opacity: 0.85,
        });
        const alertRing = new THREE.Mesh(alertGeo, alertMat);
        alertRing.name = "alertRing";
        group.add(alertRing);
      }

      if (isSelected) {
        const selGeo = new THREE.SphereGeometry(node.size + 5.5, 16, 12);
        const selMat = new THREE.MeshBasicMaterial({
          color: 0x38bdf8,
          wireframe: true,
          transparent: true,
          opacity: 0.65,
        });
        group.add(new THREE.Mesh(selGeo, selMat));
      }

      const tgt = targetPos(node, layout, manifoldCoords);
      const start = prevPos.get(node.id) ?? tgt;
      group.position.copy(start);
      refs.nodeGroup.add(group);
      refs.meshMap.set(node.id, { mesh: group, node, baseColor: col, target: tgt });
    }

    const edgeColor: Record<string, number> = {
      inNamespace: 0x334155,
      derivedFrom: 0x475569,
      supersedes: 0xef4444,
      correlatesWith: 0xf59e0b,
      deliberation: 0xf472b6,
      causal: 0xc084fc,
      action_sequence: 0x38bdf8,
      memoryShare: 0x10b981,
      relation: 0x6366f1,
    };

    for (const lk of links) {
      const s = refs.meshMap.get(lk.source);
      const dst = refs.meshMap.get(lk.target);
      if (!s || !dst) continue;
      const isHighlighted = selectedId && (lk.source === selectedId || lk.target === selectedId);
      const geo = new THREE.BufferGeometry().setFromPoints([s.mesh.position.clone(), dst.mesh.position.clone()]);
      const mat = new THREE.LineBasicMaterial({
        color: isHighlighted ? 0x38bdf8 : (edgeColor[lk.edge_type] ?? 0x334155),
        transparent: true,
        opacity: isHighlighted ? 0.88 : lk.edge_type === "inNamespace" ? 0.18 : 0.42,
      });
      const line = new THREE.Line(geo, mat);
      refs.linkGroup.add(line);
      refs.linkEntries.push({ line, sourceId: lk.source, targetId: lk.target });
    }
  }, [nodes, links, layout, colorMode, selectedId, searchQuery, manifoldCoords]);

  // Smooth fly-to when selecting a node
  useEffect(() => {
    const refs = sceneRefs.current;
    if (!refs || !selectedId) return;
    const entry = refs.meshMap.get(selectedId);
    if (!entry) return;
    cameraStateRef.current.desiredTarget.copy(entry.target);
    cameraStateRef.current.desiredRadius = Math.min(cameraStateRef.current.desiredRadius, 240);
  }, [selectedId]);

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
      {hovered && (
        <div
          className="glass-panel"
          style={{
            position: "absolute",
            left: Math.min(hovered.x + 14, (containerRef.current?.clientWidth || 800) - 250),
            top: Math.max(12, hovered.y - 10),
            padding: "8px 10px",
            pointerEvents: "none",
            zIndex: 20,
            maxWidth: 260,
          }}
        >
          <div style={{ fontWeight: 600, fontSize: 12, color: "var(--text-primary)", marginBottom: 3 }}>
            {hovered.node.title}
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
            <span className="badge">{hovered.node.ontology_class}</span>
            {hovered.node.para_category && <span className="badge">{hovered.node.para_category.toUpperCase()}</span>}
            {hovered.node.is_telemetry && <span className="badge badge-untrusted">untrusted OTel</span>}
            {hovered.node.lifecycle_status !== "active" && (
              <span className="badge badge-warn">{hovered.node.lifecycle_status}</span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
