import { useEffect, useMemo, useState } from "react";
import {
  Activity,
  Box,
  Clock,
  Compass,
  Database,
  Filter,
  GitBranch,
  Layers,
  LayoutGrid,
  List,
  Map as MapIcon,
  Orbit,
  Pause,
  Play,
  Plus,
  RotateCcw,
  Search,
  Sigma,
  Sparkles,
  Table2,
  Upload,
} from "lucide-react";
import { api } from "../lib/api";
import { computeGraphMetrics } from "../lib/graphMath";
import {
  EPISTEMIC_CLASSES,
  LIFECYCLE_STATUSES,
  MEMORY_TYPES,
  PARA_CATEGORIES,
  PARA_COLORS,
  VISIBILITY_SCOPES,
  edgeKeyFor,
  normalizeArbitraryGraph,
  shapeKeyForNode,
  type GraphLink,
  type GraphNode,
  type GraphV4Response,
  type ParaCategory,
  type ShapeKey,
} from "../lib/types";
import {
  ThreeGraphCanvas,
  type GraphColorMode,
  type GraphLayoutMode,
} from "../components/ThreeGraphCanvas";
import { Supermemory2DCanvas } from "../components/Supermemory2DCanvas";
import { GraphLegend, ShapeGlyph } from "../components/GraphLegend";
import { PropertyDrawer } from "../components/PropertyDrawer";

interface Props {
  data: GraphV4Response | null;
  arbitraryData: GraphV4Response | null;
  onSetArbitraryData: (next: GraphV4Response | null) => void;
  scope: string;
  selectedId: string | null;
  selectedEdge: GraphLink | null;
  highlightedPathIds?: string[];
  onSetHighlightedPathIds?: (ids: string[]) => void;
  onSelectId: (id: string | null) => void;
  onSelectEdge: (link: GraphLink | null) => void;
  onRefresh: () => void;
  onOpenTrace: (traceId: string) => void;
  onOpenTimeline: () => void;
  onOpenSheet: () => void;
  onOpenMathSheet?: () => void;
  onFocusScope: (scope: string) => void;
  legendToggleSignal: number;
  projectionToggleSignal: number;
  orbitToggleSignal?: number;
  fitCameraSignal?: number;
}

const SAMPLE_ARBITRARY_JSON = JSON.stringify(
  {
    nodes: [
      { id: "org_xibalba", label: "Xibalba Protocol", group: "organization", tier: "core", score: 0.99 },
      { id: "agent_alpha", label: "Planner Agent", group: "agent", harness: "antigravity", status: "active" },
      { id: "mem_spec", label: "v0.7 Ontology Spec", group: "taxonomic", version: "0.7.0", priority: "high" },
      { id: "mem_rule", label: "Zero-CDN UI Policy", group: "procedural", owner: "platform", verified: true },
      { id: "mem_fact", label: "MongoDB Atlas Backend", group: "semantic", region: "us-east", latency_ms: 42 },
      { id: "th_plan", label: "Evaluate 2D clusters", group: "thought", confidence: 0.94 },
      { id: "sp_trace", label: "otlp.tool.verify", group: "otel_span", duration_ms: 118, status: "ok" },
    ],
    links: [
      { source: "org_xibalba", target: "agent_alpha", predicate: "governs", confidence: 1.0 },
      { source: "agent_alpha", target: "th_plan", predicate: "deliberates", confidence: 0.95 },
      { source: "th_plan", target: "mem_spec", predicate: "consults", confidence: 0.92 },
      { source: "mem_rule", target: "mem_spec", predicate: "enforces", confidence: 0.98 },
      { source: "agent_alpha", target: "mem_fact", predicate: "reads", confidence: 0.89 },
      { source: "sp_trace", target: "mem_rule", predicate: "correlatesWith", confidence: 0.78 },
    ],
  },
  null,
  2
);

export function Graph3DView({
  data,
  arbitraryData,
  onSetArbitraryData,
  scope,
  selectedId,
  selectedEdge,
  highlightedPathIds = [],
  onSetHighlightedPathIds,
  onSelectId,
  onSelectEdge,
  onRefresh,
  onOpenTrace,
  onOpenTimeline,
  onOpenSheet,
  onOpenMathSheet,
  onFocusScope,
  legendToggleSignal,
  projectionToggleSignal,
  orbitToggleSignal = 0,
  fitCameraSignal = 0,
}: Props) {
  const [projection, setProjection] = useState<"3d" | "2d" | "list">("3d");
  const [layout, setLayout] = useState<GraphLayoutMode>("constellation");
  const [colorMode, setColorMode] = useState<GraphColorMode>("memory_type");
  const [autoRotate, setAutoRotate] = useState(true);
  const [resetSignal, setResetSignal] = useState(0);
  const [search, setSearch] = useState("");
  const [showThoughts, setShowThoughts] = useState(true);
  const [showTelemetry, setShowTelemetry] = useState(true);
  const [memTypeFilter, setMemTypeFilter] = useState<string>("");
  const [epistemicFilter, setEpistemicFilter] = useState<string>("");
  const [lifecycleFilter, setLifecycleFilter] = useState<string>("");
  const [visibilityFilter, setVisibilityFilter] = useState<string>("");
  const [paraFilter, setParaFilter] = useState<string>("");
  const [shapeFilter, setShapeFilter] = useState<ShapeKey | "">("");
  const [edgeFilter, setEdgeFilter] = useState<string>("");
  const [predicateFilter, setPredicateFilter] = useState<string>("");
  const [minConfidence, setMinConfidence] = useState<number>(0);

  // Arbitrary graph import popover state (dataset lifted to App.tsx)
  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState(SAMPLE_ARBITRARY_JSON);
  const [importErr, setImportErr] = useState<string | null>(null);

  // Dynamic arbitrary property filter state
  const [propFilterOpen, setPropFilterOpen] = useState(false);
  const [propKey, setPropKey] = useState("");
  const [propOp, setPropOp] = useState<"contains" | "equals" | "not_equals" | "exists">("contains");
  const [propVal, setPropVal] = useState("");

  const [legendOpen, setLegendOpen] = useState<boolean>(() =>
    typeof window === "undefined" ? true : window.innerWidth >= 1220
  );
  const [manifoldCoords, setManifoldCoords] = useState<Record<string, [number, number, number]>>({});
  const [lens, setLens] = useState<string>("");
  const [lensInfo, setLensInfo] = useState<string | null>(null);
  const [chainsOpen, setChainsOpen] = useState(false);
  const [chainsData, setChainsData] = useState<Array<{ chain_id?: string; label?: string; node_ids?: string[]; nodes?: string[] }>>([]);
  const [chainsBusy, setChainsBusy] = useState(false);
  const [composerOpen, setComposerOpen] = useState(false);
  const [newNodeTitle, setNewNodeTitle] = useState("");
  const [relSub, setRelSub] = useState("");
  const [relPred, setRelPred] = useState("relates_to");
  const [relObj, setRelObj] = useState("");

  const activeData = arbitraryData || data;

  useEffect(() => {
    if (legendToggleSignal > 0) setLegendOpen((v) => !v);
  }, [legendToggleSignal]);

  useEffect(() => {
    if (projectionToggleSignal > 0) {
      setProjection((p) => (p === "3d" ? "2d" : "3d"));
    }
  }, [projectionToggleSignal]);

  useEffect(() => {
    if (orbitToggleSignal > 0) setAutoRotate((v) => !v);
  }, [orbitToggleSignal]);

  useEffect(() => {
    if (fitCameraSignal > 0) setResetSignal((n) => n + 1);
  }, [fitCameraSignal]);

  useEffect(() => {
    if (selectedId) onSelectEdge(null);
  }, [selectedId, onSelectEdge]);

  useEffect(() => {
    if (layout !== "manifold" || Object.keys(manifoldCoords).length > 0 || arbitraryData) return;
    api
      .actionManifold(scope === "all" ? "shared" : scope)
      .then((res) => {
        const next: Record<string, [number, number, number]> = {};
        for (const p of res.points || []) {
          const id = p.id || p.node_id;
          if (!id) continue;
          next[id] = [(p.coords?.[0] ?? p.x ?? 0) * 160, (p.coords?.[1] ?? p.y ?? 0) * 160, (p.coords?.[2] ?? p.z ?? 0) * 160];
        }
        for (const n of res.nodes || []) {
          if (!n.id) continue;
          next[n.id] = [(n.pos3D?.[0] ?? n.x ?? 0) * 1.1, (n.pos3D?.[1] ?? n.y ?? 0) * 1.1, (n.pos3D?.[2] ?? n.z ?? 0) * 1.1];
        }
        setManifoldCoords(next);
      })
      .catch(() => {});
  }, [layout, scope, manifoldCoords, arbitraryData]);

  // Discover all arbitrary property keys & edge predicates across the active dataset
  const { discoveredKeys, discoveredPredicates } = useMemo(() => {
    const keys = new Set<string>(["scope", "agent_id", "ontology_class", "node_type", "para_category", "tags"]);
    for (const n of activeData?.nodes || []) {
      if (n.properties) {
        for (const k of Object.keys(n.properties)) keys.add(k);
      }
    }
    const preds = new Set<string>();
    for (const lk of activeData?.links || []) preds.add(lk.predicate);
    return {
      discoveredKeys: Array.from(keys).sort(),
      discoveredPredicates: Array.from(preds).sort(),
    };
  }, [activeData]);

  const shapeCounts = useMemo(() => {
    const counts: Record<ShapeKey, number> = {
      shared_hub: 0,
      agent_hub: 0,
      scope_hub: 0,
      semantic: 0,
      episodic: 0,
      procedural: 0,
      taxonomic: 0,
      thought: 0,
      telemetry: 0,
    };
    for (const n of activeData?.nodes || []) {
      const k = shapeKeyForNode(n);
      counts[k] = (counts[k] ?? 0) + 1;
    }
    return counts;
  }, [activeData]);

  const edgeCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const lk of activeData?.links || []) {
      counts[lk.edge_type] = (counts[lk.edge_type] ?? 0) + 1;
    }
    return counts;
  }, [activeData]);

  const getNodePropValue = (n: GraphNode, key: string): unknown => {
    if (n.properties && key in n.properties) return n.properties[key];
    return (n as unknown as Record<string, unknown>)[key];
  };

  const { filteredNodes, filteredLinks } = useMemo(() => {
    const allNodes = activeData?.nodes || [];
    const allLinks = activeData?.links || [];
    const pv = propVal.trim().toLowerCase();

    const kept = allNodes.filter((n) => {
      const sk = shapeKeyForNode(n);
      if (shapeFilter) {
        if (sk !== shapeFilter && n.node_kind !== "shared_hub") return false;
      } else if (!arbitraryData && (n.node_kind === "shared_hub" || n.node_kind === "agent_hub" || n.node_kind === "scope_hub")) {
        // Always keep hubs visible when browsing live MongoDB graph unless filtered by property
        if (!propKey) return true;
      }
      if (n.node_kind === "thought" && !showThoughts) return false;
      if (n.is_telemetry && !showTelemetry) return false;
      if (memTypeFilter && n.memory_type !== memTypeFilter) return false;
      if (epistemicFilter && n.epistemic_class !== epistemicFilter) return false;
      if (lifecycleFilter && n.lifecycle_status !== lifecycleFilter) return false;
      if (visibilityFilter && n.visibility !== visibilityFilter) return false;
      if (paraFilter && n.para_category !== paraFilter) return false;

      if (propKey) {
        const rawV = getNodePropValue(n, propKey);
        const exists = rawV !== undefined && rawV !== null && rawV !== "";
        if (propOp === "exists") {
          if (!exists) return false;
        } else if (pv) {
          const strV = (Array.isArray(rawV) ? rawV.join(" ") : typeof rawV === "object" && rawV ? JSON.stringify(rawV) : String(rawV ?? "")).toLowerCase();
          if (propOp === "contains" && !strV.includes(pv)) return false;
          if (propOp === "equals" && strV !== pv) return false;
          if (propOp === "not_equals" && strV === pv) return false;
        }
      }
      return true;
    });

    const ids = new Set(kept.map((n) => n.id));
    const keptLinks = allLinks.filter(
      (l) =>
        ids.has(l.source) &&
        ids.has(l.target) &&
        (!edgeFilter || l.edge_type === edgeFilter) &&
        (!predicateFilter || l.predicate === predicateFilter) &&
        (l.confidence ?? 1) >= minConfidence
    );
    return { filteredNodes: kept, filteredLinks: keptLinks };
  }, [
    activeData,
    arbitraryData,
    showThoughts,
    showTelemetry,
    memTypeFilter,
    epistemicFilter,
    lifecycleFilter,
    visibilityFilter,
    paraFilter,
    shapeFilter,
    edgeFilter,
    predicateFilter,
    minConfidence,
    propKey,
    propOp,
    propVal,
  ]);

  const selectedNode: GraphNode | null = useMemo(() => {
    if (!selectedId || !activeData) return null;
    return activeData.nodes.find((n) => n.id === selectedId) || null;
  }, [activeData, selectedId]);

  const graphMath = useMemo(
    () => computeGraphMetrics(filteredNodes, filteredLinks),
    [filteredNodes, filteredLinks]
  );

  const toggleCausalChains = async () => {
    const next = !chainsOpen;
    setChainsOpen(next);
    if (next && chainsData.length === 0) {
      setChainsBusy(true);
      try {
        const res = await api.causalChains(10);
        const list = (res.chains as Array<{ chain_id?: string; label?: string; node_ids?: string[]; nodes?: string[] }>) || [];
        setChainsData(list);
      } catch {
        setChainsData([]);
      } finally {
        setChainsBusy(false);
      }
    }
  };

  const selectedEdgeKey = selectedEdge ? edgeKeyFor(selectedEdge) : null;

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
      setLensInfo(`Lens ${nextLens}: ${count} projected`);
    } catch {
      setLensInfo(`Lens ${nextLens} unavailable`);
    }
  };

  const applyArbitraryImport = () => {
    setImportErr(null);
    try {
      const parsed = JSON.parse(importText);
      const norm = normalizeArbitraryGraph(parsed);
      if (norm.nodes.length === 0) {
        setImportErr("No nodes found. Expected JSON with { nodes: [...], links: [...] }.");
        return;
      }
      onSetArbitraryData(norm);
      setImportOpen(false);
      setResetSignal((n) => n + 1);
      onSelectId(null);
      onSelectEdge(null);
    } catch (e) {
      setImportErr(e instanceof Error ? e.message : "Invalid JSON");
    }
  };

  return (
    <div className="graph-stage">
      {/* Floating top toolbar — Compact Sharp Icon Controls */}
      <div
        className="graph-toolbar"
        style={selectedNode || selectedEdge ? { maxWidth: "calc(100% - 332px)" } : undefined}
      >
        {/* Dominant Projection Switcher: 3D | 2D Clusters | List */}
        <div className="tabs-bar" aria-label="Projection mode">
          <button
            className={`tab-btn ${projection === "3d" ? "active" : ""}`}
            style={{ padding: "3px 6px" }}
            onClick={() => setProjection("3d")}
            title="3D WebGL Graph"
            aria-label="3D"
          >
            <Box size={13} />
          </button>
          <button
            className={`tab-btn ${projection === "2d" ? "active" : ""}`}
            style={{ padding: "3px 6px" }}
            onClick={() => setProjection("2d")}
            title="2D Supermemory Clusters (D)"
            aria-label="2D Clusters"
          >
            <LayoutGrid size={13} />
          </button>
          <button
            className={`tab-btn ${projection === "list" ? "active" : ""}`}
            style={{ padding: "3px 6px" }}
            onClick={() => setProjection("list")}
            title="Compact List View"
            aria-label="List"
          >
            <List size={13} />
          </button>
        </div>

        {projection === "3d" && (
          <div className="tabs-bar" aria-label="3D layout mode">
            {(
              [
                ["constellation", "Constellation", Orbit],
                ["strata", "Strata", Layers],
                ["bitemporal", "Bitemporal", Clock],
                ["manifold", "Manifold", Compass],
              ] as const
            ).map(([id, label, Icon]) => (
              <button
                key={id}
                className={`tab-btn ${layout === id ? "active" : ""}`}
                style={{ padding: "3px 6px" }}
                onClick={() => setLayout(id)}
                title={`Layout: ${label}`}
                aria-label={`Layout: ${label}`}
              >
                <Icon size={13} />
              </button>
            ))}
          </div>
        )}

        <select className="select" style={{ padding: "2px 6px", fontSize: 11 }} value={colorMode} onChange={(e) => setColorMode(e.target.value as GraphColorMode)} aria-label="Color mode" title="Color mode">
          <option value="memory_type">Type</option>
          <option value="para">PARA</option>
          <option value="lifecycle">Lifecycle</option>
          <option value="visibility">Visibility</option>
          <option value="community">Community</option>
          <option value="pagerank">PageRank</option>
        </select>

        {!arbitraryData && (
          <select className="select" style={{ padding: "2px 6px", fontSize: 11 }} value={lens} onChange={(e) => handleLensChange(e.target.value)} aria-label="v3 Graph Lens" title="v3 Graph Lens">
            <option value="">Lens</option>
            <option value="zep_sop">Zep SOP</option>
            <option value="sae_mechanistic">SAE</option>
            <option value="spectral_gsp">Spectral</option>
            <option value="path_governance">Path Gov</option>
            <option value="action_manifold">Manifold</option>
            <option value="union">Union</option>
          </select>
        )}

        {projection === "3d" && (
          <button
            className={`btn btn-icon ${autoRotate ? "btn-primary" : ""}`}
            onClick={() => setAutoRotate((v) => !v)}
            title={autoRotate ? "Pause auto-orbit" : "Resume auto-orbit"}
            aria-label={autoRotate ? "Pause auto-orbit" : "Resume auto-orbit"}
          >
            {autoRotate ? <Pause size={12} /> : <Play size={12} />}
          </button>
        )}

        <button className="btn btn-icon" onClick={() => setResetSignal((n) => n + 1)} title="Fit camera" aria-label="Fit camera">
          <RotateCcw size={12} />
        </button>

        <button
          className={`btn btn-icon ${legendOpen ? "btn-primary" : ""}`}
          onClick={() => setLegendOpen((v) => !v)}
          title="Toggle Legend (L)"
          aria-label="Toggle Legend"
        >
          <MapIcon size={12} />
        </button>

        <button
          className={`btn btn-icon ${composerOpen ? "btn-primary" : ""}`}
          onClick={() => setComposerOpen((v) => !v)}
          title="Create Node / Relation"
          aria-label="Create Node or Relation"
        >
          <Plus size={13} />
        </button>

        <button
          className={`btn btn-icon ${importOpen || arbitraryData ? "btn-primary" : ""}`}
          onClick={() => setImportOpen((v) => !v)}
          title={arbitraryData ? "Arbitrary JSON loaded (click to edit)" : "Import Arbitrary Graph JSON"}
          aria-label="Import JSON"
        >
          <Upload size={12} />
        </button>

        <button
          className="btn btn-icon"
          onClick={onOpenSheet}
          title="Open active dataset in Spreadsheet view (2)"
          aria-label="Open in Sheet"
        >
          <Table2 size={12} />
        </button>

        {onOpenMathSheet && (
          <button
            className="btn btn-icon"
            onClick={onOpenMathSheet}
            title="Open Graph Mathematics Sheet (Degree, PageRank, Betweenness, Shortest Path)"
            aria-label="Graph Math"
          >
            <Sigma size={12} />
          </button>
        )}

        {!arbitraryData && (
          <button
            className={`btn btn-icon ${chainsOpen ? "btn-primary" : ""}`}
            onClick={toggleCausalChains}
            title="Inspect Legacy Causal Chains"
            aria-label="Causal Chains"
          >
            <GitBranch size={12} />
          </button>
        )}

        {highlightedPathIds.length > 0 && (
          <button
            className="badge badge-info"
            style={{ cursor: "pointer" }}
            onClick={() => onSetHighlightedPathIds?.([])}
            title="Clear highlighted path"
          >
            Path: {highlightedPathIds.length} ✕
          </button>
        )}

        {arbitraryData && (
          <button
            className="btn btn-icon"
            title="Back to MongoDB graph"
            aria-label="Back to MongoDB"
            onClick={() => {
              onSetArbitraryData(null);
              setResetSignal((n) => n + 1);
            }}
          >
            <Database size={12} />
          </button>
        )}

        <span className="badge mono" title={`${filteredNodes.length} nodes · ${filteredLinks.length} links`}>
          {filteredNodes.length}N · {filteredLinks.length}E
        </span>
        {lensInfo && <span className="badge badge-violet">{lensInfo}</span>}
      </div>

      {/* Legacy Causal Chains Popover */}
      {chainsOpen && (
        <div className="glass-panel" style={{ position: "absolute", top: 36, left: 6, width: 320, maxHeight: 280, overflowY: "auto", padding: 10, zIndex: 23, display: "flex", flexDirection: "column", gap: 6 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Legacy Causal Chains</span>
            <button className="btn btn-ghost btn-sm" onClick={() => setChainsOpen(false)}>✕</button>
          </div>
          {chainsBusy && <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Loading causal chains…</div>}
          {!chainsBusy && chainsData.length === 0 && (
            <div style={{ fontSize: 11, color: "var(--text-dim)" }}>No causal chains returned.</div>
          )}
          {chainsData.map((ch, idx) => {
            const ids = ch.node_ids || ch.nodes || [];
            return (
              <button
                key={ch.chain_id || idx}
                className="btn btn-ghost"
                style={{ justifyContent: "space-between", padding: "5px 7px", border: "1px solid var(--border-subtle)", fontSize: 11 }}
                onClick={() => {
                  if (ids.length > 0 && onSetHighlightedPathIds) {
                    onSetHighlightedPathIds(ids);
                    onSelectId(ids[0]);
                  }
                }}
              >
                <span className="sheet-ellipsis">{ch.label || ch.chain_id || `Chain ${idx + 1}`}</span>
                <span className="badge mono">{ids.length}N</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Arbitrary Graph JSON Import Popover */}
      {importOpen && (
        <div className="glass-panel" style={{ position: "absolute", top: 36, left: 6, width: 420, padding: 10, zIndex: 24, display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Load Arbitrary Graph JSON (3D + 2D Clusters)</span>
            <button className="btn btn-ghost btn-sm" onClick={() => setImportOpen(false)}>✕</button>
          </div>
          <textarea
            className="textarea mono"
            style={{ minHeight: 190, fontSize: 10.5 }}
            value={importText}
            onChange={(e) => setImportText(e.target.value)}
          />
          {importErr && <div className="badge badge-err">{importErr}</div>}
          <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
            <button className="btn btn-sm" onClick={() => setImportText(SAMPLE_ARBITRARY_JSON)}>Reset Sample</button>
            <button className="btn btn-sm btn-primary" onClick={applyArbitraryImport}>Render Graph</button>
          </div>
        </div>
      )}

      {/* Create Node / Relation Popover */}
      {composerOpen && (
        <div className="glass-panel" style={{ position: "absolute", top: 36, left: 6, width: 320, padding: 10, zIndex: 22, display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Create Node / Relation</span>
            <button className="btn btn-ghost btn-sm" onClick={() => setComposerOpen(false)}>✕</button>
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

      {/* Projection Canvas: 3D WebGL, Supermemory 2D Clusters, or Accessible List */}
      {projection === "3d" && (
        <ThreeGraphCanvas
          nodes={filteredNodes}
          links={filteredLinks}
          layout={layout}
          colorMode={colorMode}
          selectedId={selectedId}
          selectedEdgeKey={selectedEdgeKey}
          searchQuery={search}
          autoRotate={autoRotate}
          manifoldCoords={manifoldCoords}
          resetSignal={resetSignal}
          nodeMetrics={graphMath.byNodeId}
          highlightedPathIds={highlightedPathIds}
          onSelect={(n) => {
            onSelectEdge(null);
            onSelectId(n?.id || null);
          }}
          onSelectEdge={(lk) => {
            onSelectId(null);
            onSelectEdge(lk);
          }}
        />
      )}

      {projection === "2d" && (
        <Supermemory2DCanvas
          nodes={filteredNodes}
          links={filteredLinks}
          clusters={activeData?.clusters || []}
          colorMode={colorMode}
          selectedId={selectedId}
          selectedEdgeKey={selectedEdgeKey}
          searchQuery={search}
          resetSignal={resetSignal}
          onSelect={(n) => {
            onSelectEdge(null);
            onSelectId(n?.id || null);
          }}
          onSelectEdge={(lk) => {
            onSelectId(null);
            onSelectEdge(lk);
          }}
        />
      )}

      {projection === "list" && (
        <div
          style={{
            position: "absolute",
            inset: `36px ${selectedNode || selectedEdge ? 332 : 6}px 40px 6px`,
            overflow: "auto",
          }}
        >
          <div className="data-table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Shape / Title</th>
                  <th>Ontology Class</th>
                  <th>Axes A / B / C / D</th>
                  <th>PARA</th>
                  <th>Triples</th>
                  <th>Scope</th>
                </tr>
              </thead>
              <tbody>
                {filteredNodes.map((n) => (
                  <tr
                    key={n.id}
                    style={{ cursor: "pointer" }}
                    onClick={() => {
                      onSelectEdge(null);
                      onSelectId(n.id);
                    }}
                  >
                    <td style={{ color: "var(--text-primary)", fontWeight: 500 }}>
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
                        <ShapeGlyph shape={shapeKeyForNode(n)} color={`#${n.color.toString(16).padStart(6, "0")}`} size={14} />
                        {n.title}
                      </span>
                    </td>
                    <td>
                      <span className={`badge ${n.is_telemetry ? "badge-untrusted" : n.node_kind === "thought" ? "badge-pink" : ""}`}>
                        {n.ontology_class}
                      </span>
                    </td>
                    <td className="mono" style={{ fontSize: 11 }}>
                      {n.memory_type} · {n.epistemic_class} · {n.lifecycle_status} · {n.visibility}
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

      {/* Interactive Shape + Color + Edge Legend HUD (visible in BOTH 3D and 2D!) */}
      {projection !== "list" && (
        <div style={propFilterOpen ? { position: "absolute", inset: 0, pointerEvents: "none", transform: "translateY(-40px)" } : undefined}>
          <div style={{ pointerEvents: "auto" }}>
            <GraphLegend
              open={legendOpen}
              colorMode={colorMode}
              shapeCounts={shapeCounts}
              edgeCounts={edgeCounts}
              activeShapeFilter={shapeFilter}
              activeEdgeFilter={edgeFilter}
              onToggleOpen={() => setLegendOpen((v) => !v)}
              onSelectShapeFilter={setShapeFilter}
              onSelectEdgeFilter={setEdgeFilter}
            />
          </div>
        </div>
      )}

      {/* Unified Clickable Node & Edge Property Drawer */}
      <PropertyDrawer
        selectedNode={selectedNode}
        selectedEdge={selectedEdge}
        allNodes={activeData?.nodes || []}
        allLinks={activeData?.links || []}
        onClose={() => {
          onSelectId(null);
          onSelectEdge(null);
        }}
        onSelectNode={(nid) => {
          onSelectEdge(null);
          onSelectId(nid);
        }}
        onSelectEdge={(lk) => {
          onSelectId(null);
          onSelectEdge(lk);
        }}
        onRefresh={onRefresh}
        onOpenTrace={onOpenTrace}
        onOpenTimeline={onOpenTimeline}
        onFocusScope={onFocusScope}
      />

      {/* Bottom floating v0.7 + Arbitrary Property Filter Dock */}
      <div className="glass-panel graph-filter-dock">
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <Search size={13} color="var(--text-dim)" />
          <input
            className="input"
            style={{ width: 135, padding: "3px 8px", fontSize: 11 }}
            placeholder="Highlight node…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        <select className="select" style={{ padding: "3px 6px", fontSize: 11 }} value={memTypeFilter} onChange={(e) => setMemTypeFilter(e.target.value)}>
          <option value="">Type: All</option>
          {MEMORY_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <select className="select" style={{ padding: "3px 6px", fontSize: 11 }} value={epistemicFilter} onChange={(e) => setEpistemicFilter(e.target.value)}>
          <option value="">Warrant: All</option>
          {EPISTEMIC_CLASSES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <select className="select" style={{ padding: "3px 6px", fontSize: 11 }} value={lifecycleFilter} onChange={(e) => setLifecycleFilter(e.target.value)}>
          <option value="">Lifecycle: All</option>
          {LIFECYCLE_STATUSES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <select className="select" style={{ padding: "3px 6px", fontSize: 11 }} value={visibilityFilter} onChange={(e) => setVisibilityFilter(e.target.value)}>
          <option value="">Visibility: All</option>
          {VISIBILITY_SCOPES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <select className="select" style={{ padding: "3px 6px", fontSize: 11 }} value={paraFilter} onChange={(e) => setParaFilter(e.target.value)}>
          <option value="">PARA: All</option>
          {PARA_CATEGORIES.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>

        <button
          className={`filter-pill ${propFilterOpen || propKey || predicateFilter || minConfidence > 0 ? "active" : ""}`}
          onClick={() => setPropFilterOpen((v) => !v)}
          title="Dynamic property & edge filter"
          aria-label="Property filter"
          style={{ padding: "3px 6px" }}
        >
          <Filter size={12} />
        </button>

        <button
          className={`filter-pill ${showThoughts ? "active" : ""}`}
          onClick={() => setShowThoughts((v) => !v)}
          title="Toggle xb:Thought reasoning nodes"
          aria-label="Toggle thoughts"
          style={{ padding: "3px 6px" }}
        >
          <span className="badge-dot" style={{ background: "#f472b6" }} />
          <Sparkles size={11} />
        </button>

        <button
          className={`filter-pill ${showTelemetry ? "active" : ""}`}
          onClick={() => setShowTelemetry((v) => !v)}
          title="Toggle untrusted xb:OtelSpan telemetry nodes"
          aria-label="Toggle telemetry"
          style={{ padding: "3px 6px" }}
        >
          <span className="badge-dot" style={{ background: "#94a3b8" }} />
          <Activity size={11} />
        </button>

        {propFilterOpen && (
          <div style={{ width: "100%", display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8, paddingTop: 6, borderTop: "1px solid var(--border-subtle)" }}>
            <select className="select" style={{ fontSize: 11 }} value={propKey} onChange={(e) => setPropKey(e.target.value)}>
              <option value="">Node Property Key…</option>
              {discoveredKeys.map((k) => <option key={k} value={k}>{k}</option>)}
            </select>
            <select className="select" style={{ fontSize: 11 }} value={propOp} onChange={(e) => setPropOp(e.target.value as typeof propOp)}>
              <option value="contains">contains</option>
              <option value="equals">equals</option>
              <option value="not_equals">not equals</option>
              <option value="exists">exists</option>
            </select>
            {propOp !== "exists" && (
              <input className="input" style={{ width: 140, padding: "3px 7px", fontSize: 11 }} placeholder="value…" value={propVal} onChange={(e) => setPropVal(e.target.value)} />
            )}
            <select className="select" style={{ fontSize: 11 }} value={predicateFilter} onChange={(e) => setPredicateFilter(e.target.value)}>
              <option value="">Edge Predicate: Any</option>
              {discoveredPredicates.map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 5, fontSize: 11, color: "var(--text-muted)" }}>
              Min Conf: <span className="mono">{Math.round(minConfidence * 100)}%</span>
              <input type="range" min={0} max={100} value={Math.round(minConfidence * 100)} onChange={(e) => setMinConfidence(Number(e.target.value) / 100)} />
            </label>
            <button
              className="btn btn-sm"
              onClick={() => {
                setPropKey("");
                setPropVal("");
                setPredicateFilter("");
                setMinConfidence(0);
                setShapeFilter("");
                setEdgeFilter("");
              }}
            >
              Reset All
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
