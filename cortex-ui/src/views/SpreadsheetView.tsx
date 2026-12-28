import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  ArrowDown,
  ArrowUp,
  Bot,
  Brain,
  Columns3,
  Copy,
  Database,
  Download,
  FileSpreadsheet,
  GitFork,
  Pin,
  Plus,
  PlusSquare,
  Redo2,
  Replace,
  Search,
  Sigma,
  Sparkles,
  Trash2,
  Undo2,
  Upload,
} from "lucide-react";
import { api } from "../lib/api";
import { computeGraphMetrics, computeShortestPath } from "../lib/graphMath";
import {
  colIndexToLetter,
  computeRangeStats,
  evaluateFormula,
  formatCellRef,
  formatRangeRef,
  formatTsv,
  parseCsvOrTsv,
  parseTsv,
  type CellCoord,
} from "../lib/spreadsheetEngine";
import {
  EPISTEMIC_CLASSES,
  LIFECYCLE_STATUSES,
  MEMORY_TYPES,
  MEMORY_TYPE_COLORS,
  PARA_CATEGORIES,
  PARA_COLORS,
  edgeKeyFor,
  normalizeArbitraryGraph,
  shapeKeyForNode,
  type FleetAgent,
  type GraphLink,
  type GraphNode,
  type GraphV4Response,
  type OtelTraceSummary,
  type ParaCategory,
} from "../lib/types";
import { ShapeGlyph } from "../components/GraphLegend";
import { PropertyDrawer } from "../components/PropertyDrawer";

export type SheetTab = "memories" | "thoughts" | "edges" | "agents" | "otel" | "math" | "all";

interface Props {
  data: GraphV4Response | null;
  arbitraryData: GraphV4Response | null;
  onSetArbitraryData: (next: GraphV4Response | null) => void;
  initialSheet?: SheetTab;
  traces: OtelTraceSummary[];
  scope: string;
  selectedId: string | null;
  selectedEdge: GraphLink | null;
  onSelectId: (id: string | null) => void;
  onSelectEdge: (link: GraphLink | null) => void;
  onRefresh: () => void;
  onFocusInGraph: (target?: { nodeId?: string; edge?: GraphLink }) => void;
  onHighlightPathIn3D?: (pathIds: string[]) => void;
  onOpenTrace: (traceId: string) => void;
  onOpenTimeline: () => void;
  onFocusScope: (scope: string) => void;
  onOpenCreate: (mode: "memory" | "thought") => void;
}

type SortDir = "asc" | "desc";

interface ColDef {
  id: string;
  label: string;
  defaultVisible: boolean;
  isCustom?: boolean;
  isCalc?: boolean;
  defaultWidth?: number;
}

interface OverrideDelta {
  key: string;
  prev: string | undefined;
  next: string | undefined;
}

const NODE_BASE_COLS: ColDef[] = [
  { id: "title", label: "Title / Shape", defaultVisible: true, defaultWidth: 220 },
  { id: "ontology_class", label: "Ontology Class", defaultVisible: true, defaultWidth: 145 },
  { id: "memory_type", label: "Axis A · Type", defaultVisible: true, defaultWidth: 105 },
  { id: "epistemic_class", label: "Axis B · Warrant", defaultVisible: true, defaultWidth: 110 },
  { id: "lifecycle_status", label: "Axis C · Lifecycle", defaultVisible: true, defaultWidth: 110 },
  { id: "visibility", label: "Axis D · Visibility", defaultVisible: false, defaultWidth: 110 },
  { id: "para_category", label: "PARA", defaultVisible: true, defaultWidth: 92 },
  { id: "scope", label: "Scope", defaultVisible: true, defaultWidth: 110 },
  { id: "agent_id", label: "Agent", defaultVisible: false, defaultWidth: 120 },
  { id: "triples_count", label: "Triples", defaultVisible: true, defaultWidth: 74 },
  { id: "created_at", label: "Created", defaultVisible: true, defaultWidth: 132 },
  { id: "content", label: "Content Preview", defaultVisible: false, defaultWidth: 220 },
];

const THOUGHT_EXTRA_COLS: ColDef[] = [
  { id: "title", label: "Thought / Shape", defaultVisible: true, defaultWidth: 210 },
  { id: "prompt_text", label: "Prompt", defaultVisible: true, defaultWidth: 190 },
  { id: "thinking_text", label: "Thinking / CoT", defaultVisible: true, defaultWidth: 220 },
  { id: "response_text", label: "Response", defaultVisible: false, defaultWidth: 190 },
  { id: "agent_id", label: "Agent", defaultVisible: true, defaultWidth: 120 },
  { id: "scope", label: "Scope", defaultVisible: true, defaultWidth: 110 },
  { id: "para_category", label: "PARA", defaultVisible: true, defaultWidth: 92 },
  { id: "created_at", label: "Created", defaultVisible: true, defaultWidth: 132 },
];

const EDGE_COLS: ColDef[] = [
  { id: "source_title", label: "Source", defaultVisible: true, defaultWidth: 200 },
  { id: "predicate", label: "Predicate", defaultVisible: true, defaultWidth: 145 },
  { id: "target_title", label: "Target", defaultVisible: true, defaultWidth: 200 },
  { id: "edge_type", label: "Edge Type", defaultVisible: true, defaultWidth: 120 },
  { id: "confidence", label: "Confidence", defaultVisible: true, defaultWidth: 95 },
  { id: "evidence_count", label: "Evidence", defaultVisible: true, defaultWidth: 86 },
  { id: "relation_id", label: "Relation ID", defaultVisible: false, defaultWidth: 140 },
];

const AGENT_COLS: ColDef[] = [
  { id: "name", label: "Agent Name", defaultVisible: true, defaultWidth: 180 },
  { id: "did_class", label: "DID Class (v0.7)", defaultVisible: true, defaultWidth: 125 },
  { id: "did", label: "DID / Subject ID", defaultVisible: true, defaultWidth: 220 },
  { id: "liveness_state", label: "Liveness", defaultVisible: true, defaultWidth: 100 },
  { id: "deployment_scope", label: "Deployment Scope", defaultVisible: true, defaultWidth: 135 },
  { id: "erc8004_count", label: "ERC-8004", defaultVisible: true, defaultWidth: 88 },
  { id: "memories", label: "Memories", defaultVisible: true, defaultWidth: 88 },
  { id: "sessions", label: "Sessions", defaultVisible: true, defaultWidth: 88 },
  { id: "asserted_by", label: "Asserted By", defaultVisible: false, defaultWidth: 130 },
];

const MATH_COLS: ColDef[] = [
  { id: "title", label: "Node", defaultVisible: true, defaultWidth: 210 },
  { id: "degree", label: "Degree", defaultVisible: true, defaultWidth: 74 },
  { id: "inDegree", label: "In", defaultVisible: true, defaultWidth: 62 },
  { id: "outDegree", label: "Out", defaultVisible: true, defaultWidth: 64 },
  { id: "pageRank", label: "PageRank", defaultVisible: true, defaultWidth: 96 },
  { id: "betweenness", label: "Betweenness", defaultVisible: true, defaultWidth: 102 },
  { id: "closeness", label: "Closeness", defaultVisible: true, defaultWidth: 94 },
  { id: "eigenvector", label: "Eigenvector", defaultVisible: true, defaultWidth: 96 },
  { id: "clustering", label: "Clustering", defaultVisible: true, defaultWidth: 92 },
  { id: "kCore", label: "k-Core", defaultVisible: true, defaultWidth: 74 },
  { id: "community", label: "Community", defaultVisible: true, defaultWidth: 92 },
  { id: "component", label: "Component", defaultVisible: true, defaultWidth: 92 },
];

const GRAPH_MATH_OPTIONAL_COLS: ColDef[] = [
  { id: "gm:degree", label: "gm:Degree", defaultVisible: false, isCustom: true, defaultWidth: 86 },
  { id: "gm:pageRank", label: "gm:PageRank", defaultVisible: false, isCustom: true, defaultWidth: 98 },
  { id: "gm:betweenness", label: "gm:Betweenness", defaultVisible: false, isCustom: true, defaultWidth: 108 },
  { id: "gm:community", label: "gm:Community", defaultVisible: false, isCustom: true, defaultWidth: 98 },
  { id: "gm:kCore", label: "gm:kCore", defaultVisible: false, isCustom: true, defaultWidth: 82 },
];

const OTEL_COLS: ColDef[] = [
  { id: "root_span_name", label: "Root Span", defaultVisible: true, defaultWidth: 220 },
  { id: "service_name", label: "Service", defaultVisible: true, defaultWidth: 150 },
  { id: "status", label: "Status", defaultVisible: true, defaultWidth: 84 },
  { id: "duration_ms", label: "Duration (ms)", defaultVisible: true, defaultWidth: 108 },
  { id: "span_count", label: "Spans", defaultVisible: true, defaultWidth: 74 },
  { id: "tokens", label: "Tokens", defaultVisible: true, defaultWidth: 96 },
  { id: "policy_verdict", label: "Policy Verdict", defaultVisible: true, defaultWidth: 120 },
  { id: "linked_memories", label: "Linked Mems", defaultVisible: true, defaultWidth: 98 },
  { id: "start_time", label: "Start Time", defaultVisible: true, defaultWidth: 136 },
];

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

const SAMPLE_CSV = `id,title,group,score,latency_ms,status
row_1,Alpha Core,semantic,95,12,active
row_2,Beta Rule,procedural,88,24,active
row_3,Gamma Note,episodic,72,31,review
row_4,Delta Schema,taxonomic,99,9,active`;

function csvCell(val: unknown): string {
  const s = val === null || val === undefined ? "" : typeof val === "object" ? JSON.stringify(val) : String(val);
  return `"${s.replace(/"/g, '""')}"`;
}

function downloadCsv(filename: string, headers: string[], rows: unknown[][]) {
  const lines = [headers.map(csvCell).join(","), ...rows.map((r) => r.map(csvCell).join(","))];
  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function compareValues(a: unknown, b: unknown, dir: SortDir): number {
  const mult = dir === "asc" ? 1 : -1;
  if (a === b) return 0;
  if (a === null || a === undefined || a === "") return 1;
  if (b === null || b === undefined || b === "") return -1;
  if (typeof a === "number" && typeof b === "number") return (a - b) * mult;
  const na = Number(a);
  const nb = Number(b);
  if (!Number.isNaN(na) && !Number.isNaN(nb) && a !== "" && b !== "") return (na - nb) * mult;
  return String(a).localeCompare(String(b)) * mult;
}

function formatShortDate(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
  return d.toISOString().replace("T", " ").slice(0, 16);
}

function formatCellValue(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (Array.isArray(v)) return v.join(", ");
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

function fmtStat(n: number): string {
  return Number.isInteger(n) ? String(n) : n.toFixed(2);
}

export function SpreadsheetView({
  data,
  arbitraryData,
  onSetArbitraryData,
  initialSheet,
  traces,
  selectedId,
  selectedEdge,
  onSelectId,
  onSelectEdge,
  onRefresh,
  onFocusInGraph,
  onHighlightPathIn3D,
  onOpenTrace,
  onOpenTimeline,
  onFocusScope,
  onOpenCreate,
}: Props) {
  const [sheet, setSheet] = useState<SheetTab>(() => initialSheet || (arbitraryData ? "all" : "memories"));
  const [search, setSearch] = useState("");
  const [memTypeFilter, setMemTypeFilter] = useState("");
  const [epistemicFilter, setEpistemicFilter] = useState("");
  const [lifecycleFilter, setLifecycleFilter] = useState("");
  const [paraFilter, setParaFilter] = useState("");
  const [groupFilter, setGroupFilter] = useState("");
  const [sortCol, setSortCol] = useState<string>("created_at");
  const [sortDir, setSortDir] = useState<SortDir>("desc");
  const [checkedIds, setCheckedIds] = useState<Set<string>>(new Set());
  const [bulkBusy, setBulkBusy] = useState(false);
  const [colPickerOpen, setColPickerOpen] = useState(false);
  const [hiddenColsBySheet, setHiddenColsBySheet] = useState<Record<string, Record<string, boolean>>>({});

  // Excel parity state
  const [activeCell, setActiveCell] = useState<CellCoord | null>({ row: 0, col: 0 });
  const [selectionEnd, setSelectionEnd] = useState<CellCoord | null>({ row: 0, col: 0 });
  const [editingCell, setEditingCell] = useState<CellCoord | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const [formulaDraft, setFormulaDraft] = useState("");
  const [formulaFocused, setFormulaFocused] = useState(false);
  const [cellOverrides, setCellOverrides] = useState<Record<string, string>>({});
  const [undoStack, setUndoStack] = useState<OverrideDelta[][]>([]);
  const [redoStack, setRedoStack] = useState<OverrideDelta[][]>([]);
  const [customCalcColsBySheet, setCustomCalcColsBySheet] = useState<Record<string, ColDef[]>>({});
  const [colWidths, setColWidths] = useState<Record<string, number>>({});
  const [freezeColA, setFreezeColA] = useState(true);
  const [findOpen, setFindOpen] = useState(false);
  const [findQuery, setFindQuery] = useState("");
  const [replaceText, setReplaceText] = useState("");
  const [csvImportOpen, setCsvImportOpen] = useState(false);
  const [csvImportText, setCsvImportText] = useState(SAMPLE_CSV);
  const [csvImportErr, setCsvImportErr] = useState<string | null>(null);
  const [mathRibbonOpen, setMathRibbonOpen] = useState(false);
  const [pathSrcId, setPathSrcId] = useState("");
  const [pathDstId, setPathDstId] = useState("");
  const [backendAnalyticsOut, setBackendAnalyticsOut] = useState<string | null>(null);
  const [backendAnalyticsBusy, setBackendAnalyticsBusy] = useState(false);

  // Drag selection & column resize refs
  const draggingRangeRef = useRef(false);
  const resizingRef = useRef<{ colId: string; startX: number; startW: number } | null>(null);
  const tableWrapRef = useRef<HTMLDivElement | null>(null);

  // Inline + Add Relation form (Edges sheet)
  const [addRelOpen, setAddRelOpen] = useState(false);
  const [relSub, setRelSub] = useState("");
  const [relPred, setRelPred] = useState("relates_to");
  const [relObj, setRelObj] = useState("");
  const [relConf, setRelConf] = useState("0.9");
  const [relBusy, setRelBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  // Import arbitrary JSON popover
  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState(SAMPLE_ARBITRARY_JSON);
  const [importErr, setImportErr] = useState<string | null>(null);

  const activeData = arbitraryData || data;
  const allNodes = useMemo(() => activeData?.nodes || [], [activeData]);
  const allLinks = useMemo(() => activeData?.links || [], [activeData]);
  const allAgents = useMemo(() => activeData?.agents || [], [activeData]);
  const nodeById = useMemo(() => new Map(allNodes.map((n) => [n.id, n])), [allNodes]);
  const graphMath = useMemo(() => computeGraphMetrics(allNodes, allLinks), [allNodes, allLinks]);

  const nodeTitleLookup = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of allNodes) {
      map.set(n.id.toLowerCase(), n.id);
      if (n.title) map.set(n.title.toLowerCase(), n.id);
    }
    return map;
  }, [allNodes]);

  useEffect(() => {
    if (allNodes.length >= 2) {
      if (!pathSrcId || !nodeById.has(pathSrcId)) setPathSrcId(allNodes[0].id);
      if (!pathDstId || !nodeById.has(pathDstId)) setPathDstId(allNodes[allNodes.length - 1].id);
    }
  }, [allNodes, nodeById, pathSrcId, pathDstId]);

  const shortestPath = useMemo(() => {
    if (!pathSrcId || !pathDstId) return null;
    return computeShortestPath(allNodes, allLinks, pathSrcId, pathDstId);
  }, [allNodes, allLinks, pathSrcId, pathDstId]);

  const graphFormulaFns = useMemo(() => {
    const lookupMetric = (raw: unknown) => {
      const key = String(raw ?? "").trim().toLowerCase();
      const id = nodeTitleLookup.get(key) || String(raw ?? "").trim();
      return graphMath.byNodeId[id];
    };
    const resolveId = (raw: unknown) => {
      const key = String(raw ?? "").trim().toLowerCase();
      return nodeTitleLookup.get(key) || String(raw ?? "").trim();
    };
    return {
      DEGREE: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.degree ?? 0,
      INDEGREE: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.inDegree ?? 0,
      OUTDEGREE: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.outDegree ?? 0,
      PAGERANK: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.pageRank ?? 0,
      BETWEENNESS: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.betweenness ?? 0,
      CLOSENESS: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.closeness ?? 0,
      EIGENVECTOR: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.eigenvector ?? 0,
      CLUSTERING: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.clustering ?? 0,
      KCORE: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.kCore ?? 0,
      COMMUNITY: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.community ?? 0,
      COMPONENT: (a: Array<string | number | boolean>) => lookupMetric(a[0])?.component ?? 0,
      SHORTESTPATH: (a: Array<string | number | boolean>) => {
        const res = computeShortestPath(allNodes, allLinks, resolveId(a[0]), resolveId(a[1]));
        return res.found ? res.distance : -1;
      },
      DENSITY: () => graphMath.global.density,
      DIAMETER: () => graphMath.global.diameter,
      COMPONENTS: () => graphMath.global.components,
      FIEDLER: () => graphMath.global.fiedlerApprox,
    };
  }, [allNodes, allLinks, graphMath, nodeTitleLookup]);

  useEffect(() => {
    const onUp = () => {
      draggingRangeRef.current = false;
      resizingRef.current = null;
    };
    const onMove = (e: MouseEvent) => {
      const r = resizingRef.current;
      if (!r) return;
      const nextW = Math.max(58, Math.min(540, r.startW + (e.clientX - r.startX)));
      setColWidths((prev) => ({ ...prev, [r.colId]: nextW }));
    };
    window.addEventListener("mouseup", onUp);
    window.addEventListener("mousemove", onMove);
    return () => {
      window.removeEventListener("mouseup", onUp);
      window.removeEventListener("mousemove", onMove);
    };
  }, []);

  // Reset row selection & pick sensible default sort when switching sheets
  useEffect(() => {
    setCheckedIds(new Set());
    setEditingCell(null);
    setActiveCell({ row: 0, col: 0 });
    setSelectionEnd({ row: 0, col: 0 });
    if (sheet === "edges") {
      setSortCol("confidence");
      setSortDir("desc");
    } else if (sheet === "agents") {
      setSortCol("memories");
      setSortDir("desc");
    } else if (sheet === "otel") {
      setSortCol("start_time");
      setSortDir("desc");
    } else if (sheet === "math") {
      setSortCol("pageRank");
      setSortDir("desc");
    } else {
      setSortCol("created_at");
      setSortDir("desc");
    }
  }, [sheet]);

  // Discover dynamic custom keys from node.properties
  const customPropKeys = useMemo(() => {
    const keys = new Set<string>();
    for (const n of allNodes) {
      if (n.properties) {
        for (const k of Object.keys(n.properties)) {
          if (
            ![
              "title",
              "label",
              "name",
              "id",
              "content",
              "memory_type",
              "epistemic_class",
              "lifecycle_status",
              "visibility",
              "para_category",
              "scope",
              "agent_id",
              "ontology_class",
            ].includes(k)
          ) {
            keys.add(k);
          }
        }
      }
    }
    return Array.from(keys).sort().slice(0, 18);
  }, [allNodes]);

  const discoveredGroups = useMemo(() => {
    const s = new Set<string>();
    for (const n of allNodes) {
      if (n.scope) s.add(n.scope);
    }
    return Array.from(s).sort();
  }, [allNodes]);

  const availableColumns = useMemo<ColDef[]>(() => {
    const extraCalc = customCalcColsBySheet[sheet] || [];
    if (sheet === "thoughts") return [...THOUGHT_EXTRA_COLS, ...extraCalc];
    if (sheet === "edges") return [...EDGE_COLS, ...extraCalc];
    if (sheet === "agents") return [...AGENT_COLS, ...extraCalc];
    if (sheet === "otel") return [...OTEL_COLS, ...extraCalc];
    if (sheet === "math") return [...MATH_COLS, ...extraCalc];
    if (sheet === "all") {
      const autoLimit = arbitraryData ? 8 : 3;
      const customCols: ColDef[] = customPropKeys.map((k, idx) => ({
        id: `prop:${k}`,
        label: k,
        defaultVisible: idx < autoLimit,
        isCustom: true,
        defaultWidth: 120,
      }));
      return [...NODE_BASE_COLS, ...GRAPH_MATH_OPTIONAL_COLS, ...customCols, ...extraCalc];
    }
    const customCols: ColDef[] = customPropKeys.map((k) => ({
      id: `prop:${k}`,
      label: k,
      defaultVisible: false,
      isCustom: true,
      defaultWidth: 120,
    }));
    return [...NODE_BASE_COLS, ...GRAPH_MATH_OPTIONAL_COLS, ...customCols, ...extraCalc];
  }, [sheet, customPropKeys, arbitraryData, customCalcColsBySheet]);

  const visibleColumns = useMemo(() => {
    const overrides = hiddenColsBySheet[sheet] || {};
    return availableColumns.filter((c) => (c.id in overrides ? !overrides[c.id] : c.defaultVisible));
  }, [availableColumns, hiddenColsBySheet, sheet]);

  const toggleColumn = (colId: string) => {
    setHiddenColsBySheet((prev) => {
      const cur = prev[sheet] || {};
      const col = availableColumns.find((c) => c.id === colId);
      const isCurrentlyVisible = colId in cur ? !cur[colId] : Boolean(col?.defaultVisible);
      return { ...prev, [sheet]: { ...cur, [colId]: isCurrentlyVisible } };
    });
  };

  const getNodeField = (n: GraphNode, colId: string): unknown => {
    if (colId.startsWith("prop:")) return n.properties?.[colId.slice(5)];
    if (colId.startsWith("gm:")) {
      const m = graphMath.byNodeId[n.id];
      return m ? (m as unknown as Record<string, unknown>)[colId.slice(3)] : "";
    }
    if (colId.startsWith("calc_")) return "";
    if (colId === "triples_count") return n.triples?.length || 0;
    return (n as unknown as Record<string, unknown>)[colId];
  };

  const getEdgeField = (lk: GraphLink, colId: string): unknown => {
    if (colId.startsWith("calc_")) return "";
    if (colId === "source_title") return nodeById.get(lk.source)?.title || lk.source;
    if (colId === "target_title") return nodeById.get(lk.target)?.title || lk.target;
    if (colId === "evidence_count") return lk.evidence_links?.length || 0;
    return (lk as unknown as Record<string, unknown>)[colId];
  };

  const getAgentField = (a: FleetAgent, colId: string): unknown => {
    if (colId.startsWith("calc_")) return "";
    if (colId === "erc8004_count") return a.erc8004_identities?.length || 0;
    return (a as unknown as Record<string, unknown>)[colId];
  };

  const getOtelField = (t: OtelTraceSummary, colId: string): unknown => {
    if (colId.startsWith("calc_")) return "";
    if (colId === "tokens") return (t.tokens_in || 0) + (t.tokens_out || 0);
    if (colId === "linked_memories") return t.linked_memory_ids?.length || 0;
    return (t as unknown as Record<string, unknown>)[colId];
  };

  const q = search.trim().toLowerCase();

  const nodeRows = useMemo(() => {
    if (sheet !== "memories" && sheet !== "thoughts" && sheet !== "all") return [];
    const base =
      sheet === "memories"
        ? allNodes.filter((n) => n.node_kind === "memory")
        : sheet === "thoughts"
          ? allNodes.filter((n) => n.node_kind === "thought")
          : allNodes;
    return base
      .filter((n) => {
        if (memTypeFilter && n.memory_type !== memTypeFilter) return false;
        if (epistemicFilter && n.epistemic_class !== epistemicFilter) return false;
        if (lifecycleFilter && n.lifecycle_status !== lifecycleFilter) return false;
        if (paraFilter && n.para_category !== paraFilter) return false;
        if (groupFilter && n.scope !== groupFilter) return false;
        if (q) {
          const hay = [
            n.id,
            n.title,
            n.content,
            n.ontology_class,
            n.scope,
            n.agent_id,
            n.prompt_text,
            n.thinking_text,
            n.properties ? JSON.stringify(n.properties) : "",
          ]
            .filter(Boolean)
            .join(" ")
            .toLowerCase();
          if (!hay.includes(q)) return false;
        }
        return true;
      })
      .sort((a, b) => compareValues(getNodeField(a, sortCol), getNodeField(b, sortCol), sortDir));
  }, [sheet, allNodes, memTypeFilter, epistemicFilter, lifecycleFilter, paraFilter, groupFilter, q, sortCol, sortDir]);

  const edgeRows = useMemo(() => {
    if (sheet !== "edges") return [];
    return allLinks
      .filter((lk) => {
        if (!q) return true;
        const srcT = nodeById.get(lk.source)?.title || lk.source;
        const dstT = nodeById.get(lk.target)?.title || lk.target;
        return `${srcT} ${lk.predicate} ${dstT} ${lk.edge_type} ${lk.relation_id || ""}`.toLowerCase().includes(q);
      })
      .sort((a, b) => compareValues(getEdgeField(a, sortCol), getEdgeField(b, sortCol), sortDir));
  }, [sheet, allLinks, nodeById, q, sortCol, sortDir]);

  const agentRows = useMemo(() => {
    if (sheet !== "agents") return [];
    return allAgents
      .filter((a) => {
        if (!q) return true;
        return `${a.name} ${a.handle} ${a.did || ""} ${a.did_class || ""} ${a.liveness_state} ${a.deployment_scope}`
          .toLowerCase()
          .includes(q);
      })
      .sort((a, b) => compareValues(getAgentField(a, sortCol), getAgentField(b, sortCol), sortDir));
  }, [sheet, allAgents, q, sortCol, sortDir]);

  const otelRows = useMemo(() => {
    if (sheet !== "otel") return [];
    return traces
      .filter((t) => {
        if (!q) return true;
        return `${t.root_span_name} ${t.trace_id} ${t.service_name} ${t.agent_id} ${t.policy_verdict} ${t.status}`
          .toLowerCase()
          .includes(q);
      })
      .sort((a, b) => compareValues(getOtelField(a, sortCol), getOtelField(b, sortCol), sortDir));
  }, [sheet, traces, q, sortCol, sortDir]);

  const mathRows = useMemo(() => {
    if (sheet !== "math") return [];
    return graphMath.rows
      .filter((m) => {
        if (!q) return true;
        return `${m.title} ${m.id} c${m.community}`.toLowerCase().includes(q);
      })
      .sort((a, b) =>
        compareValues(
          (a as unknown as Record<string, unknown>)[sortCol],
          (b as unknown as Record<string, unknown>)[sortCol],
          sortDir
        )
      );
  }, [sheet, graphMath.rows, q, sortCol, sortDir]);

  const isNodeSheet = sheet === "memories" || sheet === "thoughts" || sheet === "all";
  const activeRowCount = isNodeSheet
    ? nodeRows.length
    : sheet === "edges"
      ? edgeRows.length
      : sheet === "agents"
        ? agentRows.length
        : sheet === "math"
          ? mathRows.length
          : otelRows.length;

  const getRowIdAt = useCallback(
    (rIdx: number): string | null => {
      if (rIdx < 0) return null;
      if (isNodeSheet) return nodeRows[rIdx]?.id ?? null;
      if (sheet === "edges") return edgeRows[rIdx] ? edgeKeyFor(edgeRows[rIdx]) : null;
      if (sheet === "agents") return agentRows[rIdx]?.agent_id ?? null;
      if (sheet === "math") return mathRows[rIdx]?.id ?? null;
      return otelRows[rIdx]?.trace_id ?? null;
    },
    [isNodeSheet, nodeRows, sheet, edgeRows, agentRows, mathRows, otelRows]
  );

  const getBaseCellValue = useCallback(
    (rIdx: number, cIdx: number): unknown => {
      const col = visibleColumns[cIdx];
      if (!col) return "";
      if (isNodeSheet) {
        const n = nodeRows[rIdx];
        return n ? getNodeField(n, col.id) : "";
      }
      if (sheet === "edges") {
        const lk = edgeRows[rIdx];
        return lk ? getEdgeField(lk, col.id) : "";
      }
      if (sheet === "agents") {
        const a = agentRows[rIdx];
        return a ? getAgentField(a, col.id) : "";
      }
      if (sheet === "math") {
        const m = mathRows[rIdx];
        return m ? (m as unknown as Record<string, unknown>)[col.id] ?? "" : "";
      }
      const t = otelRows[rIdx];
      return t ? getOtelField(t, col.id) : "";
    },
    [visibleColumns, isNodeSheet, nodeRows, sheet, edgeRows, agentRows, mathRows, otelRows, nodeById, graphMath.byNodeId]
  );

  const cellKey = useCallback(
    (rowId: string, colId: string) => `${sheet}:${rowId}:${colId}`,
    [sheet]
  );

  const getRawCellString = useCallback(
    (rIdx: number, cIdx: number): string => {
      const rowId = getRowIdAt(rIdx);
      const col = visibleColumns[cIdx];
      if (!rowId || !col) return "";
      const k = cellKey(rowId, col.id);
      if (k in cellOverrides) return cellOverrides[k];
      const base = getBaseCellValue(rIdx, cIdx);
      if (base === null || base === undefined) return "";
      if (col.id === "created_at" || col.id === "start_time") return formatShortDate(String(base));
      if (col.id === "confidence" && typeof base === "number") return `${Math.round(base * 100)}%`;
      if (Array.isArray(base)) return base.join(", ");
      if (typeof base === "object") return JSON.stringify(base);
      return String(base);
    },
    [getRowIdAt, visibleColumns, cellKey, cellOverrides, getBaseCellValue]
  );

  const getEvaluatedCellValue = useCallback(
    (rIdx: number, cIdx: number): string | number => {
      const raw = getRawCellString(rIdx, cIdx);
      if (raw.startsWith("=")) {
        return evaluateFormula(
          raw,
          (rr, cc) => {
            if (rr < 0 || cc < 0 || rr >= activeRowCount || cc >= visibleColumns.length) return "";
            const innerRaw = getRawCellString(rr, cc);
            if (innerRaw.startsWith("=")) return innerRaw;
            const num = Number(innerRaw.replace(/,/g, ""));
            if (innerRaw.trim() !== "" && /^-?\d+(\.\d+)?$/.test(innerRaw.trim()) && Number.isFinite(num)) {
              return num;
            }
            return innerRaw;
          },
          0,
          graphFormulaFns
        );
      }
      return raw;
    },
    [getRawCellString, activeRowCount, visibleColumns.length, graphFormulaFns]
  );

  // Sync formula bar whenever activeCell or overrides change (unless actively typing in formula bar)
  useEffect(() => {
    if (formulaFocused) return;
    if (!activeCell || activeCell.row >= activeRowCount || activeCell.col >= visibleColumns.length) {
      setFormulaDraft("");
      return;
    }
    setFormulaDraft(getRawCellString(activeCell.row, activeCell.col));
  }, [activeCell, activeRowCount, visibleColumns.length, getRawCellString, formulaFocused]);

  // Apply override deltas with Undo/Redo
  const applyDeltas = useCallback((deltas: OverrideDelta[], recordUndo = true) => {
    if (deltas.length === 0) return;
    setCellOverrides((prev) => {
      const next = { ...prev };
      for (const d of deltas) {
        if (d.next === undefined) delete next[d.key];
        else next[d.key] = d.next;
      }
      return next;
    });
    if (recordUndo) {
      setUndoStack((s) => [...s.slice(-99), deltas]);
      setRedoStack([]);
    }
  }, []);

  const commitCellValue = useCallback(
    async (coord: CellCoord, rawValue: string) => {
      const rowId = getRowIdAt(coord.row);
      const col = visibleColumns[coord.col];
      if (!rowId || !col) return;
      const k = cellKey(rowId, col.id);
      const prev = k in cellOverrides ? cellOverrides[k] : undefined;
      if (prev === rawValue) return;
      applyDeltas([{ key: k, prev, next: rawValue }], true);

      // Persist live edits to MongoDB Memory nodes when editing title/content without formula
      if (
        !arbitraryData &&
        isNodeSheet &&
        !rawValue.startsWith("=") &&
        (col.id === "title" || col.id === "content")
      ) {
        const node = nodeRows[coord.row];
        if (node && node.node_kind === "memory") {
          try {
            await api.updateNode(node.id, { [col.id]: rawValue });
            setStatusMsg(`Saved ${formatCellRef(coord.row, coord.col)} (${col.id})`);
          } catch (e) {
            setStatusMsg(`Save failed: ${String(e)}`);
          }
          return;
        }
      }
      setStatusMsg(`Updated ${formatCellRef(coord.row, coord.col)}`);
    },
    [getRowIdAt, visibleColumns, cellKey, cellOverrides, applyDeltas, arbitraryData, isNodeSheet, nodeRows]
  );

  const handleUndo = useCallback(() => {
    if (undoStack.length === 0) return;
    const last = undoStack[undoStack.length - 1];
    setUndoStack((s) => s.slice(0, -1));
    setRedoStack((s) => [...s, last]);
    setCellOverrides((prev) => {
      const next = { ...prev };
      for (const d of last) {
        if (d.prev === undefined) delete next[d.key];
        else next[d.key] = d.prev;
      }
      return next;
    });
    setStatusMsg("Undo");
  }, [undoStack]);

  const handleRedo = useCallback(() => {
    if (redoStack.length === 0) return;
    const last = redoStack[redoStack.length - 1];
    setRedoStack((s) => s.slice(0, -1));
    setUndoStack((s) => [...s, last]);
    setCellOverrides((prev) => {
      const next = { ...prev };
      for (const d of last) {
        if (d.next === undefined) delete next[d.key];
        else next[d.key] = d.next;
      }
      return next;
    });
    setStatusMsg("Redo");
  }, [redoStack]);

  const selectionBounds = useMemo(() => {
    if (!activeCell) return null;
    const end = selectionEnd || activeCell;
    return {
      minR: Math.min(activeCell.row, end.row),
      maxR: Math.max(activeCell.row, end.row),
      minC: Math.min(activeCell.col, end.col),
      maxC: Math.max(activeCell.col, end.col),
    };
  }, [activeCell, selectionEnd]);

  const activeRangeRef = selectionBounds
    ? formatRangeRef(selectionBounds.minR, selectionBounds.minC, selectionBounds.maxR, selectionBounds.maxC)
    : "—";

  const rangeStats = useMemo(() => {
    if (!selectionBounds || activeRowCount === 0 || visibleColumns.length === 0) {
      return computeRangeStats([]);
    }
    const vals: unknown[] = [];
    for (let r = selectionBounds.minR; r <= Math.min(selectionBounds.maxR, activeRowCount - 1); r++) {
      for (let c = selectionBounds.minC; c <= Math.min(selectionBounds.maxC, visibleColumns.length - 1); c++) {
        vals.push(getEvaluatedCellValue(r, c));
      }
    }
    return computeRangeStats(vals);
  }, [selectionBounds, activeRowCount, visibleColumns.length, getEvaluatedCellValue]);

  const isInRange = (r: number, c: number) => {
    if (!selectionBounds) return false;
    return r >= selectionBounds.minR && r <= selectionBounds.maxR && c >= selectionBounds.minC && c <= selectionBounds.maxC;
  };

  const syncRowToDrawer = useCallback(
    (rIdx: number) => {
      if (isNodeSheet && nodeRows[rIdx]) {
        onSelectEdge(null);
        onSelectId(nodeRows[rIdx].id);
      } else if (sheet === "edges" && edgeRows[rIdx]) {
        onSelectId(null);
        onSelectEdge(edgeRows[rIdx]);
      } else if (sheet === "math" && mathRows[rIdx]) {
        onSelectEdge(null);
        onSelectId(mathRows[rIdx].id);
      } else if (sheet === "agents" && agentRows[rIdx]) {
        const a = agentRows[rIdx];
        const hub = allNodes.find((n) => n.node_kind === "agent_hub" && (n.agent_id === a.agent_id || n.scope === a.agent_id));
        if (hub) {
          onSelectEdge(null);
          onSelectId(hub.id);
        }
      }
    },
    [isNodeSheet, nodeRows, sheet, edgeRows, mathRows, agentRows, allNodes, onSelectEdge, onSelectId]
  );

  const handleCopyTsv = useCallback(async () => {
    if (!selectionBounds) return;
    const matrix: string[][] = [];
    for (let r = selectionBounds.minR; r <= Math.min(selectionBounds.maxR, activeRowCount - 1); r++) {
      const rowVals: string[] = [];
      for (let c = selectionBounds.minC; c <= Math.min(selectionBounds.maxC, visibleColumns.length - 1); c++) {
        rowVals.push(String(getEvaluatedCellValue(r, c) ?? ""));
      }
      matrix.push(rowVals);
    }
    const tsv = formatTsv(matrix);
    try {
      await navigator.clipboard.writeText(tsv);
      setStatusMsg(`Copied ${activeRangeRef} (${matrix.length}×${matrix[0]?.length || 0} TSV)`);
    } catch {
      setStatusMsg("Clipboard copy unavailable");
    }
  }, [selectionBounds, activeRowCount, visibleColumns.length, getEvaluatedCellValue, activeRangeRef]);

  const handlePasteTsv = useCallback(
    (tsvText: string) => {
      if (!activeCell) return;
      const matrix = parseTsv(tsvText);
      const deltas: OverrideDelta[] = [];
      matrix.forEach((rowVals, dr) => {
        rowVals.forEach((val, dc) => {
          const r = activeCell.row + dr;
          const c = activeCell.col + dc;
          const rowId = getRowIdAt(r);
          const col = visibleColumns[c];
          if (!rowId || !col) return;
          const k = cellKey(rowId, col.id);
          const prev = k in cellOverrides ? cellOverrides[k] : undefined;
          if (prev !== val) deltas.push({ key: k, prev, next: val });
        });
      });
      if (deltas.length > 0) {
        applyDeltas(deltas, true);
        setStatusMsg(`Pasted ${deltas.length} cell(s) at ${formatCellRef(activeCell.row, activeCell.col)}`);
      }
    },
    [activeCell, getRowIdAt, visibleColumns, cellKey, cellOverrides, applyDeltas]
  );

  const handleGridKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null;
    const inInput = target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
    if (editingCell) return;
    if (inInput) return;

    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === "z" && !e.shiftKey) {
      e.preventDefault();
      handleUndo();
      return;
    }
    if ((mod && e.key.toLowerCase() === "y") || (mod && e.shiftKey && e.key.toLowerCase() === "z")) {
      e.preventDefault();
      handleRedo();
      return;
    }
    if (mod && e.key.toLowerCase() === "c") {
      e.preventDefault();
      handleCopyTsv();
      return;
    }
    if (mod && e.key.toLowerCase() === "f") {
      e.preventDefault();
      setFindOpen((v) => !v);
      return;
    }

    if (!activeCell || activeRowCount === 0 || visibleColumns.length === 0) return;

    const move = (dr: number, dc: number, extend: boolean) => {
      const base = extend ? selectionEnd || activeCell : activeCell;
      const nextR = Math.max(0, Math.min(activeRowCount - 1, base.row + dr));
      const nextC = Math.max(0, Math.min(visibleColumns.length - 1, base.col + dc));
      if (extend) {
        setSelectionEnd({ row: nextR, col: nextC });
      } else {
        setActiveCell({ row: nextR, col: nextC });
        setSelectionEnd({ row: nextR, col: nextC });
        syncRowToDrawer(nextR);
      }
    };

    if (e.key === "ArrowUp") {
      e.preventDefault();
      move(-1, 0, e.shiftKey);
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      move(1, 0, e.shiftKey);
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      move(0, -1, e.shiftKey);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      move(0, 1, e.shiftKey);
    } else if (e.key === "Tab") {
      e.preventDefault();
      move(0, e.shiftKey ? -1 : 1, false);
    } else if (e.key === "Enter" || e.key === "F2") {
      e.preventDefault();
      setEditDraft(getRawCellString(activeCell.row, activeCell.col));
      setEditingCell(activeCell);
    } else if (e.key === "Escape") {
      setSelectionEnd(activeCell);
    } else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      if (!selectionBounds) return;
      const deltas: OverrideDelta[] = [];
      for (let r = selectionBounds.minR; r <= Math.min(selectionBounds.maxR, activeRowCount - 1); r++) {
        for (let c = selectionBounds.minC; c <= Math.min(selectionBounds.maxC, visibleColumns.length - 1); c++) {
          const rowId = getRowIdAt(r);
          const col = visibleColumns[c];
          if (!rowId || !col) continue;
          const k = cellKey(rowId, col.id);
          const prev = k in cellOverrides ? cellOverrides[k] : undefined;
          deltas.push({ key: k, prev, next: "" });
        }
      }
      applyDeltas(deltas, true);
      setStatusMsg(`Cleared ${deltas.length} cell(s)`);
    } else if (e.key.length === 1 && !mod && !e.altKey) {
      // Quick type-to-edit (like Excel!)
      setEditDraft(e.key);
      setEditingCell(activeCell);
    }
  };

  const handleAddCalcColumn = () => {
    const existing = customCalcColsBySheet[sheet] || [];
    const num = existing.length + 1;
    const newCol: ColDef = {
      id: `calc_${num}`,
      label: `Calc ${num}`,
      defaultVisible: true,
      isCustom: true,
      isCalc: true,
      defaultWidth: 130,
    };
    setCustomCalcColsBySheet((prev) => ({
      ...prev,
      [sheet]: [...(prev[sheet] || []), newCol],
    }));
    const newColIdx = visibleColumns.length;
    setActiveCell({ row: Math.min(activeCell?.row ?? 0, Math.max(activeRowCount - 1, 0)), col: newColIdx });
    setSelectionEnd({ row: Math.min(activeCell?.row ?? 0, Math.max(activeRowCount - 1, 0)), col: newColIdx });
    setStatusMsg(`Added formula column ${colIndexToLetter(newColIdx)} (Calc ${num})`);
  };

  const handleFindNext = () => {
    const fq = findQuery.trim().toLowerCase();
    if (!fq || activeRowCount === 0 || visibleColumns.length === 0) return;
    const startR = activeCell?.row ?? 0;
    const startC = activeCell ? activeCell.col + 1 : 0;
    const total = activeRowCount * visibleColumns.length;
    for (let step = 0; step < total; step++) {
      const flat = (startR * visibleColumns.length + startC + step) % total;
      const r = Math.floor(flat / visibleColumns.length);
      const c = flat % visibleColumns.length;
      const val = String(getEvaluatedCellValue(r, c)).toLowerCase();
      if (val.includes(fq)) {
        setActiveCell({ row: r, col: c });
        setSelectionEnd({ row: r, col: c });
        syncRowToDrawer(r);
        setStatusMsg(`Found at ${formatCellRef(r, c)}`);
        return;
      }
    }
    setStatusMsg(`No match for "${findQuery}"`);
  };

  const handleReplaceAll = () => {
    const fq = findQuery;
    if (!fq) return;
    const deltas: OverrideDelta[] = [];
    for (let r = 0; r < activeRowCount; r++) {
      for (let c = 0; c < visibleColumns.length; c++) {
        const raw = getRawCellString(r, c);
        if (raw.includes(fq)) {
          const rowId = getRowIdAt(r);
          const col = visibleColumns[c];
          if (!rowId || !col) continue;
          const k = cellKey(rowId, col.id);
          const prev = k in cellOverrides ? cellOverrides[k] : undefined;
          const next = raw.split(fq).join(replaceText);
          deltas.push({ key: k, prev, next });
        }
      }
    }
    applyDeltas(deltas, true);
    setStatusMsg(`Replaced ${deltas.length} cell(s)`);
  };

  const handleCsvImport = () => {
    setCsvImportErr(null);
    const rows = parseCsvOrTsv(csvImportText);
    if (rows.length < 2) {
      setCsvImportErr("Need at least 1 header row and 1 data row.");
      return;
    }
    const headers = rows[0].map((h, i) => h.trim() || `col_${i + 1}`);
    const nodes = rows.slice(1).map((r, idx) => {
      const rec: Record<string, unknown> = { id: `csv_row_${idx + 1}` };
      headers.forEach((h, ci) => {
        const raw = r[ci] ?? "";
        const num = Number(raw);
        rec[h] = raw !== "" && Number.isFinite(num) && /^-?\d+(\.\d+)?$/.test(raw) ? num : raw;
      });
      if (!rec.title && rec.name) rec.title = rec.name;
      if (!rec.title) rec.title = String(rec.id);
      return rec;
    });
    const norm = normalizeArbitraryGraph({ nodes, links: [] });
    onSetArbitraryData(norm);
    setCsvImportOpen(false);
    setSheet("all");
    setStatusMsg(`Imported ${norm.nodes.length} CSV/TSV rows`);
  };

  const handleSort = (colId: string) => {
    if (sortCol === colId) {
      setSortDir((d) => (d === "asc" ? "desc" : "asc"));
    } else {
      setSortCol(colId);
      setSortDir("asc");
    }
  };

  const renderSortIcon = (colId: string) => {
    if (sortCol !== colId) return null;
    return sortDir === "asc" ? <ArrowUp size={10} /> : <ArrowDown size={10} />;
  };

  const counts = useMemo(
    () => ({
      memories: allNodes.filter((n) => n.node_kind === "memory").length,
      thoughts: allNodes.filter((n) => n.node_kind === "thought").length,
      edges: allLinks.length,
      agents: allAgents.length,
      otel: traces.length,
      math: allNodes.length,
      all: allNodes.length,
    }),
    [allNodes, allLinks, allAgents, traces]
  );

  const selectedNode: GraphNode | null = useMemo(() => {
    if (!selectedId) return null;
    return allNodes.find((n) => n.id === selectedId) || null;
  }, [allNodes, selectedId]);

  const selectedEdgeKey = selectedEdge ? edgeKeyFor(selectedEdge) : null;
  const allVisibleChecked = isNodeSheet && nodeRows.length > 0 && nodeRows.every((n) => checkedIds.has(n.id));

  const toggleAllVisible = () => {
    if (allVisibleChecked) setCheckedIds(new Set());
    else setCheckedIds(new Set(nodeRows.map((n) => n.id)));
  };

  const toggleOneChecked = (id: string) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleBulkForget = async () => {
    if (checkedIds.size === 0 || arbitraryData) return;
    setBulkBusy(true);
    setStatusMsg(null);
    let ok = 0;
    for (const id of Array.from(checkedIds)) {
      try {
        await api.forgetMemory(id);
        ok += 1;
      } catch {
        // continue with remaining rows
      }
    }
    setCheckedIds(new Set());
    setBulkBusy(false);
    setStatusMsg(`Forgot ${ok} record(s)`);
    onRefresh();
  };

  const handleExportCsv = () => {
    const headers = visibleColumns.map((c) => c.label);
    const rows: unknown[][] = [];
    for (let r = 0; r < activeRowCount; r++) {
      rows.push(visibleColumns.map((_, c) => getEvaluatedCellValue(r, c)));
    }
    downloadCsv(`cortex-${sheet}.csv`, headers, rows);
    setStatusMsg(`Exported ${rows.length} rows`);
  };

  const handleAddRelation = async () => {
    if (!relSub.trim() || !relObj.trim()) return;
    setRelBusy(true);
    setStatusMsg(null);
    try {
      await api.createRelation({
        subject: relSub.trim(),
        predicate: relPred.trim() || "relates_to",
        object: relObj.trim(),
        confidence: Math.min(1, Math.max(0, Number(relConf) || 0.9)),
      });
      setRelSub("");
      setRelObj("");
      setAddRelOpen(false);
      setStatusMsg("Relation created");
      onRefresh();
    } catch (e) {
      setStatusMsg(`Relation error: ${String(e)}`);
    } finally {
      setRelBusy(false);
    }
  };

  const handleDeleteRelationRow = async (relationId?: string | null) => {
    if (!relationId) return;
    setStatusMsg(null);
    try {
      await api.deleteRelation(relationId);
      setStatusMsg("Relation deleted");
      onRefresh();
    } catch (e) {
      setStatusMsg(`Delete failed: ${String(e)}`);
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
      setSheet("all");
      onSelectId(null);
      onSelectEdge(null);
      setStatusMsg(`Loaded ${norm.nodes.length} nodes · ${norm.links.length} links`);
    } catch (e) {
      setImportErr(e instanceof Error ? e.message : "Invalid JSON");
    }
  };

  const startColResize = (e: React.MouseEvent, colId: string, fallbackW: number) => {
    e.preventDefault();
    e.stopPropagation();
    resizingRef.current = {
      colId,
      startX: e.clientX,
      startW: colWidths[colId] ?? fallbackW,
    };
  };

  const renderCellDisplay = (rIdx: number, cIdx: number, col: ColDef) => {
    const rowId = getRowIdAt(rIdx);
    const hasOverride = Boolean(rowId && cellKey(rowId, col.id) in cellOverrides);
    const rawStr = rowId ? cellOverrides[cellKey(rowId, col.id)] : undefined;
    const isFormula = Boolean(rawStr && rawStr.startsWith("="));
    const evalVal = getEvaluatedCellValue(rIdx, cIdx);
    const isFormulaErr = typeof evalVal === "string" && /^#(ERR|REF|DIV\/0|VALUE|NAME|NUM)[!?]$/.test(evalVal);

    if (isFormula || hasOverride) {
      return (
        <span
          className={`sheet-ellipsis mono ${isFormulaErr ? "sheet-err-cell" : isFormula ? "sheet-formula-cell" : ""}`}
          title={isFormula ? `Formula: ${rawStr}` : undefined}
        >
          {String(evalVal) || "—"}
        </span>
      );
    }

    if (isNodeSheet) {
      const n = nodeRows[rIdx];
      if (!n) return "—";
      if (col.id === "title") {
        return (
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6, color: "var(--text-primary)", fontWeight: 540 }}>
            <ShapeGlyph shape={shapeKeyForNode(n)} color={`#${n.color.toString(16).padStart(6, "0")}`} size={13} />
            <span className="sheet-ellipsis">{n.title}</span>
          </span>
        );
      }
      if (col.id === "ontology_class") {
        return (
          <span className={`badge ${n.is_telemetry ? "badge-untrusted" : n.node_kind === "thought" ? "badge-pink" : ""}`}>
            {n.ontology_class}
          </span>
        );
      }
      if (col.id === "memory_type") {
        return <span style={{ color: MEMORY_TYPE_COLORS[n.memory_type], fontWeight: 550 }}>{n.memory_type}</span>;
      }
      if (col.id === "para_category") {
        return n.para_category ? (
          <span className="badge" style={{ borderColor: PARA_COLORS[n.para_category as ParaCategory] }}>
            {n.para_category}
          </span>
        ) : (
          "—"
        );
      }
      if (col.id === "created_at") return <span className="mono">{formatShortDate(n.created_at)}</span>;
      if (col.id === "triples_count") return <span className="mono">{n.triples?.length || 0}</span>;
      return <span className="sheet-ellipsis mono">{formatCellValue(getNodeField(n, col.id))}</span>;
    }

    if (sheet === "edges") {
      const lk = edgeRows[rIdx];
      if (!lk) return "—";
      if (col.id === "predicate") return <span className="mono" style={{ color: "var(--accent)", fontWeight: 600 }}>{lk.predicate}</span>;
      if (col.id === "confidence") return <span className="mono">{Math.round((lk.confidence ?? 0.9) * 100)}%</span>;
      if (col.id === "edge_type") return <span className="badge">{lk.edge_type}</span>;
      return <span className="sheet-ellipsis">{formatCellValue(getEdgeField(lk, col.id))}</span>;
    }

    if (sheet === "agents") {
      const a = agentRows[rIdx];
      if (!a) return "—";
      if (col.id === "name") {
        return (
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6, color: "var(--text-primary)", fontWeight: 560 }}>
            <Bot size={12} color="#2dd4bf" /> {a.name}
          </span>
        );
      }
      if (col.id === "did_class") {
        return <span className={`badge ${a.did_class === "SubjectId" ? "badge-ok" : "badge-warn"}`}>{a.did_class || "unclassified"}</span>;
      }
      if (col.id === "liveness_state") return <span className="badge">{a.liveness_state || "unknown"}</span>;
      return <span className="sheet-ellipsis mono">{formatCellValue(getAgentField(a, col.id))}</span>;
    }

    if (sheet === "math") {
      const m = mathRows[rIdx];
      if (!m) return "—";
      if (col.id === "title") {
        const node = nodeById.get(m.id);
        return (
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6, color: "var(--text-primary)", fontWeight: 540 }}>
            {node && <ShapeGlyph shape={shapeKeyForNode(node)} color={`#${node.color.toString(16).padStart(6, "0")}`} size={13} />}
            <span className="sheet-ellipsis">{m.title}</span>
          </span>
        );
      }
      if (col.id === "community") return <span className="badge badge-violet mono">C{m.community}</span>;
      if (col.id === "component") return <span className="badge mono">#{m.component}</span>;
      const val = (m as unknown as Record<string, unknown>)[col.id];
      return <span className="mono" style={col.id === "pageRank" ? { color: "#7dd3fc" } : undefined}>{String(val ?? "—")}</span>;
    }

    const t = otelRows[rIdx];
    if (!t) return "—";
    if (col.id === "root_span_name") {
      return (
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, color: "var(--text-primary)", fontWeight: 540 }}>
          <Activity size={12} color="#94a3b8" />
          <span className="sheet-ellipsis">{t.root_span_name}</span>
        </span>
      );
    }
    if (col.id === "status") {
      return <span className={`badge ${t.status === "error" ? "badge-err" : t.status === "ok" ? "badge-ok" : ""}`}>{t.status}</span>;
    }
    if (col.id === "tokens") return <span className="mono">{t.tokens_in || 0}/{t.tokens_out || 0}</span>;
    if (col.id === "start_time") return <span className="mono">{formatShortDate(t.start_time)}</span>;
    return <span className="mono">{formatCellValue(getOtelField(t, col.id))}</span>;
  };

  return (
    <div className="sheet-stage">
      {/* Top Sheet Toolbar */}
      <div className="sheet-toolbar">
        <div className="tabs-bar sheet-tabs" role="tablist" aria-label="Spreadsheet sheets">
          {(
            [
              ["memories", "Memories", counts.memories],
              ["thoughts", "Thoughts", counts.thoughts],
              ["edges", "Edges", counts.edges],
              ["agents", "Agents", counts.agents],
              ["otel", "OTEL", counts.otel],
              ["math", "Math", counts.math],
              ["all", arbitraryData ? "Arbitrary" : "All", counts.all],
            ] as const
          ).map(([id, label, count]) => (
            <button
              key={id}
              role="tab"
              aria-selected={sheet === id}
              className={`tab-btn ${sheet === id ? "active" : ""}`}
              onClick={() => setSheet(id)}
            >
              <span>{label}</span>
              <span className="sheet-tab-count mono">{count}</span>
            </button>
          ))}
        </div>

        <div style={{ flex: 1 }} />

        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 3 }}>
          {(selectedNode || selectedEdge) && (
            <button
              className="btn btn-icon btn-primary"
              onClick={() => onFocusInGraph({ nodeId: selectedNode?.id, edge: selectedEdge || undefined })}
              title="Focus in 3D Graph [1]"
              aria-label="Focus in 3D"
            >
              <Brain size={13} />
            </button>
          )}
          <button className="btn btn-icon" disabled={undoStack.length === 0} onClick={handleUndo} title="Undo (Ctrl+Z)" aria-label="Undo">
            <Undo2 size={13} />
          </button>
          <button className="btn btn-icon" disabled={redoStack.length === 0} onClick={handleRedo} title="Redo (Ctrl+Y)" aria-label="Redo">
            <Redo2 size={13} />
          </button>
          <button className="btn btn-icon" onClick={handleAddCalcColumn} title="Add custom / formula column" aria-label="Add Column">
            <PlusSquare size={13} />
          </button>
          <button
            className={`btn btn-icon ${mathRibbonOpen || sheet === "math" ? "btn-primary" : ""}`}
            onClick={() => setMathRibbonOpen((v) => !v)}
            title="Toggle Graph Math Ribbon (Density, Fiedler λ₂, Shortest Path, Legacy Analytics)"
            aria-label="Graph Math Ribbon"
          >
            <Sigma size={13} />
          </button>
          <button
            className={`btn btn-icon ${freezeColA ? "btn-primary" : ""}`}
            onClick={() => setFreezeColA((v) => !v)}
            title={freezeColA ? "Unfreeze Column A" : "Freeze Column A"}
            aria-label="Freeze Column A"
          >
            <Pin size={12} />
          </button>
          <button
            className={`btn btn-icon ${findOpen ? "btn-primary" : ""}`}
            onClick={() => setFindOpen((v) => !v)}
            title="Find & Replace (Ctrl+F)"
            aria-label="Find and Replace"
          >
            <Replace size={12} />
          </button>
          <button className="btn btn-icon" onClick={handleCopyTsv} title="Copy selection as TSV (Ctrl+C)" aria-label="Copy TSV">
            <Copy size={12} />
          </button>
          <button
            className={`btn btn-icon ${csvImportOpen ? "btn-primary" : ""}`}
            onClick={() => setCsvImportOpen((v) => !v)}
            title="Import CSV / TSV"
            aria-label="Import CSV/TSV"
          >
            <FileSpreadsheet size={13} />
          </button>
          <button className="btn btn-icon" onClick={() => onOpenCreate("memory")} title="Remember memory" aria-label="Remember">
            <Plus size={13} />
          </button>
          <button className="btn btn-icon" onClick={() => onOpenCreate("thought")} title="Record thought (xb:Thought)" aria-label="Record thought">
            <Sparkles size={13} />
          </button>
          {sheet === "edges" && !arbitraryData && (
            <button
              className={`btn btn-icon ${addRelOpen ? "btn-primary" : ""}`}
              onClick={() => setAddRelOpen((v) => !v)}
              title="Add SOP Relation"
              aria-label="Add Relation"
            >
              <GitFork size={13} />
            </button>
          )}
          <button
            className={`btn btn-icon ${importOpen || arbitraryData ? "btn-primary" : ""}`}
            onClick={() => setImportOpen((v) => !v)}
            title={arbitraryData ? "Arbitrary JSON loaded (click to edit)" : "Import Arbitrary JSON"}
            aria-label="Import JSON"
          >
            <Upload size={13} />
          </button>
          {arbitraryData && (
            <button
              className="btn btn-icon"
              title="Back to MongoDB dataset"
              aria-label="Back to MongoDB"
              onClick={() => {
                onSetArbitraryData(null);
                setStatusMsg("Returned to MongoDB dataset");
              }}
            >
              <Database size={13} />
            </button>
          )}
          <button className="btn btn-icon" onClick={handleExportCsv} title="Export visible sheet as CSV" aria-label="Export CSV">
            <Download size={13} />
          </button>
          <div style={{ position: "relative" }}>
            <button
              className={`btn btn-icon ${colPickerOpen ? "btn-primary" : ""}`}
              onClick={() => setColPickerOpen((v) => !v)}
              title={`Visible columns (${visibleColumns.length})`}
              aria-label={`Visible columns (${visibleColumns.length})`}
            >
              <Columns3 size={13} />
            </button>
            {colPickerOpen && (
              <div className="glass-panel sheet-col-picker">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6 }}>
                  <span className="section-label">Visible Columns</span>
                  <button className="btn btn-ghost btn-sm" onClick={() => setColPickerOpen(false)}>✕</button>
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 280, overflowY: "auto" }}>
                  {availableColumns.map((col) => {
                    const overrides = hiddenColsBySheet[sheet] || {};
                    const checked = col.id in overrides ? !overrides[col.id] : col.defaultVisible;
                    return (
                      <label key={col.id} className="sheet-col-option">
                        <input type="checkbox" checked={checked} onChange={() => toggleColumn(col.id)} />
                        <span>{col.label}</span>
                        {col.isCalc && <span className="badge badge-info" style={{ marginLeft: "auto", fontSize: 9 }}>fx</span>}
                        {col.isCustom && !col.isCalc && <span className="badge" style={{ marginLeft: "auto", fontSize: 9 }}>custom</span>}
                      </label>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Filter & Bulk Action Bar */}
      <div className="sheet-filter-bar">
        <div style={{ display: "flex", alignItems: "center", gap: 5 }}>
          <Search size={12} color="var(--text-dim)" />
          <input
            className="input"
            style={{ width: 190, padding: "2px 6px", fontSize: 11 }}
            placeholder={`Filter ${activeRowCount} rows…`}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>

        {isNodeSheet && (
          <>
            <select className="select" style={{ fontSize: 11, padding: "2px 5px" }} value={memTypeFilter} onChange={(e) => setMemTypeFilter(e.target.value)}>
              <option value="">Type</option>
              {MEMORY_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <select className="select" style={{ fontSize: 11, padding: "2px 5px" }} value={epistemicFilter} onChange={(e) => setEpistemicFilter(e.target.value)}>
              <option value="">Warrant</option>
              {EPISTEMIC_CLASSES.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <select className="select" style={{ fontSize: 11, padding: "2px 5px" }} value={lifecycleFilter} onChange={(e) => setLifecycleFilter(e.target.value)}>
              <option value="">Lifecycle</option>
              {LIFECYCLE_STATUSES.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <select className="select" style={{ fontSize: 11, padding: "2px 5px" }} value={paraFilter} onChange={(e) => setParaFilter(e.target.value)}>
              <option value="">PARA</option>
              {PARA_CATEGORIES.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
            <select className="select" style={{ fontSize: 11, padding: "2px 5px" }} value={groupFilter} onChange={(e) => setGroupFilter(e.target.value)}>
              <option value="">Scope</option>
              {discoveredGroups.map((g) => <option key={g} value={g}>{g}</option>)}
            </select>
          </>
        )}

        {(search || memTypeFilter || epistemicFilter || lifecycleFilter || paraFilter || groupFilter) && (
          <button
            className="btn btn-sm btn-ghost"
            onClick={() => {
              setSearch("");
              setMemTypeFilter("");
              setEpistemicFilter("");
              setLifecycleFilter("");
              setParaFilter("");
              setGroupFilter("");
            }}
          >
            Clear
          </button>
        )}

        <div style={{ flex: 1 }} />

        {statusMsg && <span className="badge badge-info">{statusMsg}</span>}

        <span className="badge mono">{activeRowCount}R × {visibleColumns.length}C</span>

        {isNodeSheet && checkedIds.size > 0 && (
          <div className="sheet-bulk-bar">
            <span className="mono" style={{ fontSize: 11 }}>{checkedIds.size} sel</span>
            {!arbitraryData && (
              <button className="btn btn-sm btn-danger" disabled={bulkBusy} onClick={handleBulkForget}>
                <Trash2 size={11} /> {bulkBusy ? "…" : "Forget"}
              </button>
            )}
            <button className="btn btn-sm btn-ghost" onClick={() => setCheckedIds(new Set())}>✕</button>
          </div>
        )}
      </div>

      {/* Excel Formula Bar (Name Box + fx + formula input) */}
      <div className="sheet-formula-bar" aria-label="Formula bar">
        <div className="sheet-name-box mono" title="Active cell / range reference">
          {activeRangeRef}
        </div>
        <div className="sheet-fx-tag mono" title="Formula expression (supports =SUM, =AVG, =COUNT, =COUNTA, =MIN, =MAX, =IF, =UPPER, =LOWER, =LEN, =TRIM, =CONCAT, =ROUND, =ABS)">
          fx
        </div>
        <input
          className="sheet-formula-input mono"
          aria-label="Formula input"
          placeholder="Select a cell or enter value / formula (e.g. =SUM(A1:A5), =UPPER(A1), =10+25*2)"
          value={formulaDraft}
          onFocus={() => setFormulaFocused(true)}
          onBlur={() => setFormulaFocused(false)}
          onChange={(e) => setFormulaDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && activeCell) {
              e.preventDefault();
              commitCellValue(activeCell, formulaDraft);
              setFormulaFocused(false);
              tableWrapRef.current?.focus();
            } else if (e.key === "Escape") {
              e.preventDefault();
              if (activeCell) setFormulaDraft(getRawCellString(activeCell.row, activeCell.col));
              setFormulaFocused(false);
              tableWrapRef.current?.focus();
            }
          }}
        />
      </div>

      {/* Inline Graph Mathematics Ribbon (shown on Math sheet or toggled via Σ) */}
      {(sheet === "math" || mathRibbonOpen) && (
        <>
          <div className="sheet-math-ribbon" aria-label="Graph Mathematics Ribbon">
            <span className="badge badge-info mono">ρ={graphMath.global.density}</span>
            <span className="badge mono">avgDeg={graphMath.global.avgDegree}</span>
            <span className="badge mono">avgClust={graphMath.global.avgClustering}</span>
            <span className="badge mono">comp={graphMath.global.components}</span>
            <span className="badge mono">diam={graphMath.global.diameter}</span>
            <span className="badge mono">maxK={graphMath.global.maxKCore}</span>
            <span className="badge badge-violet mono">λ₂≈{graphMath.global.fiedlerApprox}</span>

            <span style={{ color: "var(--border-strong)" }}>|</span>

            <select className="select" style={{ fontSize: 10.5, padding: "2px 4px", maxWidth: 130 }} value={pathSrcId} onChange={(e) => setPathSrcId(e.target.value)} aria-label="Shortest path source">
              {allNodes.slice(0, 120).map((n) => (
                <option key={n.id} value={n.id}>{n.title}</option>
              ))}
            </select>
            <span className="mono" style={{ fontSize: 10.5, color: "var(--text-dim)" }}>→</span>
            <select className="select" style={{ fontSize: 10.5, padding: "2px 4px", maxWidth: 130 }} value={pathDstId} onChange={(e) => setPathDstId(e.target.value)} aria-label="Shortest path target">
              {allNodes.slice(0, 120).map((n) => (
                <option key={n.id} value={n.id}>{n.title}</option>
              ))}
            </select>
            {shortestPath && (
              <span className={`badge mono ${shortestPath.found ? "badge-ok" : "badge-err"}`} title={shortestPath.pathTitles.join(" → ")}>
                {shortestPath.found ? `${shortestPath.distance} hops` : "disconnected"}
              </span>
            )}
            {shortestPath?.found && onHighlightPathIn3D && (
              <button
                className="btn btn-sm btn-primary"
                onClick={() => onHighlightPathIn3D(shortestPath.pathIds)}
              >
                Highlight in 3D
              </button>
            )}

            <div style={{ flex: 1 }} />

            <button
              className="btn btn-sm"
              disabled={backendAnalyticsBusy}
              onClick={async () => {
                setBackendAnalyticsBusy(true);
                try {
                  const res = await Promise.race([
                    api.analyticsCentrality(),
                    new Promise<never>((_, rej) => setTimeout(() => rej(new Error("Timed out (12s) — use instant client-side metrics above")), 12000)),
                  ]);
                  setBackendAnalyticsOut(JSON.stringify(res, null, 2).slice(0, 1200));
                } catch (e) {
                  setBackendAnalyticsOut(String(e));
                } finally {
                  setBackendAnalyticsBusy(false);
                }
              }}
            >
              Centrality API
            </button>
            <button
              className="btn btn-sm"
              disabled={backendAnalyticsBusy}
              onClick={async () => {
                setBackendAnalyticsBusy(true);
                try {
                  const res = await Promise.race([
                    api.analyticsSpectral(),
                    new Promise<never>((_, rej) => setTimeout(() => rej(new Error("Timed out (12s) — use instant client-side λ₂ above")), 12000)),
                  ]);
                  setBackendAnalyticsOut(JSON.stringify(res, null, 2).slice(0, 1200));
                } catch (e) {
                  setBackendAnalyticsOut(String(e));
                } finally {
                  setBackendAnalyticsBusy(false);
                }
              }}
            >
              Spectral API
            </button>
            <button
              className="btn btn-sm"
              disabled={backendAnalyticsBusy}
              onClick={async () => {
                setBackendAnalyticsBusy(true);
                try {
                  const res = await Promise.race([
                    api.causalChains(8),
                    new Promise<never>((_, rej) => setTimeout(() => rej(new Error("Timed out (12s)")), 12000)),
                  ]);
                  setBackendAnalyticsOut(JSON.stringify(res, null, 2).slice(0, 1200));
                } catch (e) {
                  setBackendAnalyticsOut(String(e));
                } finally {
                  setBackendAnalyticsBusy(false);
                }
              }}
            >
              Causal Chains
            </button>
            <button
              className="btn btn-sm"
              disabled={backendAnalyticsBusy}
              onClick={async () => {
                setBackendAnalyticsBusy(true);
                try {
                  const res = await Promise.race([
                    api.graphragCommunities(),
                    new Promise<never>((_, rej) => setTimeout(() => rej(new Error("Timed out (12s)")), 12000)),
                  ]);
                  setBackendAnalyticsOut(JSON.stringify(res, null, 2).slice(0, 1200));
                } catch (e) {
                  setBackendAnalyticsOut(String(e));
                } finally {
                  setBackendAnalyticsBusy(false);
                }
              }}
            >
              GraphRAG
            </button>
          </div>
          {backendAnalyticsOut && (
            <div style={{ position: "relative" }}>
              <pre className="sheet-math-output mono">{backendAnalyticsOut}</pre>
              <button
                className="btn btn-ghost btn-sm"
                style={{ position: "absolute", top: 4, right: 6 }}
                onClick={() => setBackendAnalyticsOut(null)}
              >
                ✕
              </button>
            </div>
          )}
        </>
      )}

      {/* Inline Find & Replace Bar */}
      {findOpen && (
        <div className="sheet-find-bar">
          <span className="section-label">Find</span>
          <input
            className="input"
            style={{ width: 150, padding: "2px 6px", fontSize: 11 }}
            placeholder="Find text…"
            value={findQuery}
            onChange={(e) => setFindQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") handleFindNext(); }}
          />
          <span className="section-label">Replace</span>
          <input
            className="input"
            style={{ width: 150, padding: "2px 6px", fontSize: 11 }}
            placeholder="Replace with…"
            value={replaceText}
            onChange={(e) => setReplaceText(e.target.value)}
          />
          <button className="btn btn-sm" onClick={handleFindNext}>Find Next</button>
          <button className="btn btn-sm btn-primary" onClick={handleReplaceAll}>Replace All</button>
          <button className="btn btn-sm btn-ghost" onClick={() => setFindOpen(false)}>✕</button>
        </div>
      )}

      {/* Inline Add Relation bar */}
      {addRelOpen && sheet === "edges" && (
        <div className="glass-panel" style={{ margin: "4px 10px", padding: 8, display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
          <span className="section-label">New SOP Relation</span>
          <input className="input" style={{ width: 160 }} placeholder="Subject" value={relSub} onChange={(e) => setRelSub(e.target.value)} />
          <input className="input" style={{ width: 130 }} placeholder="Predicate" value={relPred} onChange={(e) => setRelPred(e.target.value)} />
          <input className="input" style={{ width: 160 }} placeholder="Object" value={relObj} onChange={(e) => setRelObj(e.target.value)} />
          <input className="input mono" style={{ width: 64 }} placeholder="0.9" value={relConf} onChange={(e) => setRelConf(e.target.value)} />
          <button className="btn btn-sm btn-primary" disabled={relBusy || !relSub.trim() || !relObj.trim()} onClick={handleAddRelation}>
            Save
          </button>
          <button className="btn btn-sm btn-ghost" onClick={() => setAddRelOpen(false)}>✕</button>
        </div>
      )}

      {/* Arbitrary JSON Import Popover */}
      {importOpen && (
        <div className="glass-panel" style={{ position: "absolute", top: 38, right: 8, width: 420, padding: 10, zIndex: 30, display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Load Arbitrary Graph JSON (Shared with 3D / 2D)</span>
            <button className="btn btn-ghost btn-sm" onClick={() => setImportOpen(false)}>✕</button>
          </div>
          <textarea
            className="textarea mono"
            style={{ minHeight: 180, fontSize: 10.5 }}
            value={importText}
            onChange={(e) => setImportText(e.target.value)}
          />
          {importErr && <div className="badge badge-err">{importErr}</div>}
          <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
            <button className="btn btn-sm" onClick={() => setImportText(SAMPLE_ARBITRARY_JSON)}>Reset Sample</button>
            <button className="btn btn-sm btn-primary" onClick={applyArbitraryImport}>Load into Sheet &amp; Graph</button>
          </div>
        </div>
      )}

      {/* CSV / TSV Import Popover */}
      {csvImportOpen && (
        <div className="glass-panel" style={{ position: "absolute", top: 38, right: 8, width: 420, padding: 10, zIndex: 30, display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Paste CSV / TSV Rows</span>
            <button className="btn btn-ghost btn-sm" onClick={() => setCsvImportOpen(false)}>✕</button>
          </div>
          <textarea
            className="textarea mono"
            style={{ minHeight: 150, fontSize: 10.5 }}
            value={csvImportText}
            onChange={(e) => setCsvImportText(e.target.value)}
          />
          {csvImportErr && <div className="badge badge-err">{csvImportErr}</div>}
          <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
            <button className="btn btn-sm" onClick={() => setCsvImportText(SAMPLE_CSV)}>Reset Sample</button>
            <button className="btn btn-sm btn-primary" onClick={handleCsvImport}>Import Rows</button>
          </div>
        </div>
      )}

      {/* Main Split: Sticky Excel Grid + Synced PropertyDrawer */}
      <div className="sheet-body">
        <div
          ref={tableWrapRef}
          className="sheet-table-wrap"
          tabIndex={0}
          onKeyDown={handleGridKeyDown}
          onPaste={(e) => {
            const target = e.target as HTMLElement | null;
            if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
            const text = e.clipboardData.getData("text/plain");
            if (text) {
              e.preventDefault();
              handlePasteTsv(text);
            }
          }}
        >
          <table className="data-table sheet-table">
            <thead>
              <tr>
                <th className="sheet-row-num-head mono">#</th>
                {isNodeSheet && (
                  <th style={{ width: 28, textAlign: "center", padding: "4px 2px" }}>
                    <input
                      type="checkbox"
                      aria-label="Select all visible rows"
                      checked={allVisibleChecked}
                      onChange={toggleAllVisible}
                    />
                  </th>
                )}
                {visibleColumns.map((col, cIdx) => {
                  const w = colWidths[col.id] ?? col.defaultWidth ?? 120;
                  const frozen = freezeColA && cIdx === 0;
                  return (
                    <th
                      key={col.id}
                      className={`sheet-col-head ${frozen ? "sheet-frozen-col sheet-frozen-head" : ""}`}
                      style={{
                        width: w,
                        minWidth: w,
                        maxWidth: w,
                        left: frozen ? (isNodeSheet ? 66 : 38) : undefined,
                      }}
                    >
                      <div className="sheet-col-letter mono">{colIndexToLetter(cIdx)}</div>
                      <button className="sheet-sort-btn" onClick={() => handleSort(col.id)}>
                        <span className="sheet-ellipsis">{col.label}</span>
                        {renderSortIcon(col.id)}
                      </button>
                      <div
                        className="sheet-col-resizer"
                        onMouseDown={(e) => startColResize(e, col.id, w)}
                        title="Drag to resize column"
                      />
                    </th>
                  );
                })}
                <th style={{ width: 64, textAlign: "right" }}>Act</th>
              </tr>
            </thead>
            <tbody key={sheet}>
              {Array.from({ length: activeRowCount }).map((_, rIdx) => {
                const rowId = getRowIdAt(rIdx) || `row_${rIdx}`;
                const isRowSel =
                  (isNodeSheet && selectedId === rowId) ||
                  (sheet === "edges" && selectedEdgeKey === rowId);
                return (
                  <tr
                    key={`${sheet}:${rowId}:${rIdx}`}
                    className={isRowSel ? "sheet-row-active" : ""}
                  >
                    <td
                      className="sheet-row-num mono"
                      title={`Select row ${rIdx + 1}`}
                      onClick={() => {
                        setActiveCell({ row: rIdx, col: 0 });
                        setSelectionEnd({ row: rIdx, col: Math.max(0, visibleColumns.length - 1) });
                        syncRowToDrawer(rIdx);
                      }}
                    >
                      {rIdx + 1}
                    </td>

                    {isNodeSheet && (
                      <td style={{ textAlign: "center", padding: "4px 2px" }} onClick={(e) => e.stopPropagation()}>
                        <input
                          type="checkbox"
                          aria-label={`Select row ${rIdx + 1}`}
                          checked={checkedIds.has(rowId)}
                          onChange={() => toggleOneChecked(rowId)}
                        />
                      </td>
                    )}

                    {visibleColumns.map((col, cIdx) => {
                      const isActive = activeCell?.row === rIdx && activeCell?.col === cIdx;
                      const inRange = isInRange(rIdx, cIdx);
                      const isEditing = editingCell?.row === rIdx && editingCell?.col === cIdx;
                      const w = colWidths[col.id] ?? col.defaultWidth ?? 120;
                      const frozen = freezeColA && cIdx === 0;
                      return (
                        <td
                          key={col.id}
                          className={`sheet-cell ${isActive ? "sheet-cell-active" : inRange ? "sheet-cell-in-range" : ""} ${frozen ? "sheet-frozen-col" : ""}`}
                          style={{
                            width: w,
                            minWidth: w,
                            maxWidth: w,
                            left: frozen ? (isNodeSheet ? 66 : 38) : undefined,
                          }}
                          data-cell-ref={formatCellRef(rIdx, cIdx)}
                          onMouseDown={(e) => {
                            if (e.button !== 0 || isEditing) return;
                            if (e.shiftKey && activeCell) {
                              setSelectionEnd({ row: rIdx, col: cIdx });
                            } else {
                              setActiveCell({ row: rIdx, col: cIdx });
                              setSelectionEnd({ row: rIdx, col: cIdx });
                              draggingRangeRef.current = true;
                              syncRowToDrawer(rIdx);
                            }
                            tableWrapRef.current?.focus();
                          }}
                          onMouseEnter={() => {
                            if (draggingRangeRef.current) {
                              setSelectionEnd({ row: rIdx, col: cIdx });
                            }
                          }}
                          onDoubleClick={() => {
                            setActiveCell({ row: rIdx, col: cIdx });
                            setSelectionEnd({ row: rIdx, col: cIdx });
                            setEditDraft(getRawCellString(rIdx, cIdx));
                            setEditingCell({ row: rIdx, col: cIdx });
                          }}
                        >
                          {isEditing ? (
                            <input
                              autoFocus
                              className="sheet-cell-input mono"
                              value={editDraft}
                              onChange={(e) => setEditDraft(e.target.value)}
                              onBlur={() => {
                                commitCellValue({ row: rIdx, col: cIdx }, editDraft);
                                setEditingCell(null);
                              }}
                              onKeyDown={(e) => {
                                e.stopPropagation();
                                if (e.key === "Enter") {
                                  e.preventDefault();
                                  commitCellValue({ row: rIdx, col: cIdx }, editDraft);
                                  setEditingCell(null);
                                  const nextR = Math.min(activeRowCount - 1, rIdx + 1);
                                  setActiveCell({ row: nextR, col: cIdx });
                                  setSelectionEnd({ row: nextR, col: cIdx });
                                  tableWrapRef.current?.focus();
                                } else if (e.key === "Tab") {
                                  e.preventDefault();
                                  commitCellValue({ row: rIdx, col: cIdx }, editDraft);
                                  setEditingCell(null);
                                  const nextC = Math.max(0, Math.min(visibleColumns.length - 1, cIdx + (e.shiftKey ? -1 : 1)));
                                  setActiveCell({ row: rIdx, col: nextC });
                                  setSelectionEnd({ row: rIdx, col: nextC });
                                  tableWrapRef.current?.focus();
                                } else if (e.key === "Escape") {
                                  e.preventDefault();
                                  setEditingCell(null);
                                  tableWrapRef.current?.focus();
                                }
                              }}
                            />
                          ) : (
                            renderCellDisplay(rIdx, cIdx, col)
                          )}
                        </td>
                      );
                    })}

                    <td style={{ textAlign: "right", whiteSpace: "nowrap", padding: "3px 6px" }} onClick={(e) => e.stopPropagation()}>
                      {(isNodeSheet || sheet === "math") && (
                        <button
                          className="btn btn-ghost btn-sm"
                          style={{ padding: "2px 4px" }}
                          title="Focus in 3D Graph"
                          onClick={() => {
                            const id = sheet === "math" ? mathRows[rIdx]?.id : nodeRows[rIdx]?.id;
                            if (id) onFocusInGraph({ nodeId: id });
                          }}
                        >
                          <Brain size={11} />
                        </button>
                      )}
                      {sheet === "edges" && edgeRows[rIdx] && (
                        <>
                          <button className="btn btn-ghost btn-sm" style={{ padding: "2px 4px" }} title="Focus Edge in 3D" onClick={() => onFocusInGraph({ edge: edgeRows[rIdx] })}>
                            <Brain size={11} />
                          </button>
                          {edgeRows[rIdx].relation_id && !arbitraryData && (
                            <button className="btn btn-ghost btn-sm" style={{ padding: "2px 4px" }} title="Delete relation" onClick={() => handleDeleteRelationRow(edgeRows[rIdx].relation_id)}>
                              <Trash2 size={11} color="#f87171" />
                            </button>
                          )}
                        </>
                      )}
                      {sheet === "agents" && agentRows[rIdx] && (
                        <button className="btn btn-ghost btn-sm" style={{ padding: "2px 4px" }} title="Focus Agent Scope" onClick={() => onFocusScope(agentRows[rIdx].agent_id)}>
                          Scope
                        </button>
                      )}
                      {sheet === "otel" && otelRows[rIdx] && (
                        <button className="btn btn-ghost btn-sm" style={{ padding: "2px 4px" }} title="Open OTEL Waterfall" onClick={() => onOpenTrace(otelRows[rIdx].trace_id)}>
                          Trace
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}

              {activeRowCount === 0 && (
                <tr>
                  <td colSpan={visibleColumns.length + (isNodeSheet ? 3 : 2)} style={{ textAlign: "center", padding: 36, color: "var(--text-dim)" }}>
                    No matching rows in this sheet.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        {(selectedNode || selectedEdge) && (
          <div className="sheet-drawer-slot">
            <PropertyDrawer
              selectedNode={selectedNode}
              selectedEdge={selectedEdge}
              allNodes={allNodes}
              allLinks={allLinks}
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
          </div>
        )}
      </div>

      {/* Excel Status Bar — Live Range Aggregations */}
      <div className="sheet-status-bar mono" aria-label="Spreadsheet status bar">
        <span style={{ color: "var(--accent)" }}>Ref: {activeRangeRef}</span>
        <span>Count: {rangeStats.count}</span>
        <span>Non-Empty: {rangeStats.nonEmpty}</span>
        {rangeStats.numericCount > 0 && (
          <>
            <span>Sum: {fmtStat(rangeStats.sum)}</span>
            <span>Avg: {fmtStat(rangeStats.avg)}</span>
            <span>Min: {fmtStat(rangeStats.min)}</span>
            <span>Max: {fmtStat(rangeStats.max)}</span>
          </>
        )}
        <div style={{ flex: 1 }} />
        <span className="sheet-status-hint">
          Arrows/Tab · F2 edit · Shift+Click range · Ctrl+Z/Y · Ctrl+C/V TSV
        </span>
      </div>
    </div>
  );
}
