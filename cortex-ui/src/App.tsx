import { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Bot,
  Brain,
  ChevronsLeft,
  ChevronsRight,
  Clock,
  LayoutGrid,
  LogIn,
  LogOut,
  Map as MapIcon,
  Orbit,
  PanelRight,
  Plug,
  Plus,
  Radio,
  RotateCcw,
  Search,
  Settings,
  ShieldCheck,
  Sigma,
  Sparkles,
  Table2,
  X,
} from "lucide-react";
import { api, AuthRequiredError } from "./lib/api";
import { useRealtimeEvents } from "./lib/realtime";
import type { GraphLink, GraphV4Response, OtelTraceSummary, StatusResponse } from "./lib/types";
import { AuthGate } from "./components/AuthGate";
import { CommandPalette, type AppView, type ToolDrawer } from "./components/CommandPalette";
import { RememberModal } from "./components/RememberModal";
import { Graph3DView } from "./views/Graph3DView";
import { SpreadsheetView, type SheetTab } from "./views/SpreadsheetView";
import { OtelView } from "./views/OtelView";
import { TimelineView } from "./views/TimelineView";
import { OntologyMemoryView } from "./views/OntologyMemoryView";
import { InferenceView } from "./views/InferenceView";
import { ConnectorsView } from "./views/ConnectorsView";
import { GovernanceView } from "./views/GovernanceView";
import { SettingsView } from "./views/SettingsView";

const DRAWER_META: Record<ToolDrawer, { title: string; subtitle: string; icon: typeof Bot }> = {
  ontology: { title: "Agents, Memories & v0.7 Ontology", subtitle: "xb:Subject identities, five-axis memories, xb:Thought & PARA", icon: Bot },
  inference: { title: "Inference Studio", subtitle: "Providers, SOP/PARA, GraphRAG, synthesis, link discovery & chat", icon: Sparkles },
  connectors: { title: "Connectors & Ingestion Hub", subtitle: "URLs, CSV, SOP triples, GitHub, Workspace & Literature", icon: Plug },
  governance: { title: "Governance, Audit & Analytics", subtitle: "Mechanistic workflows, HITL sign-off, SHA-256 audit, ZKP & exports", icon: ShieldCheck },
  settings: { title: "Global Cortex Settings & MCP", subtitle: "Engine settings, layout physics, canvas profile, keys & workspace", icon: Settings },
};

function parseHash(): { view: AppView; drawer: ToolDrawer | null } {
  const h = (window.location.hash || "").replace(/^#\/?/, "").toLowerCase();
  if (h === "sheet" || h === "table" || h === "spreadsheet") return { view: "sheet", drawer: null };
  if (h === "timeline") return { view: "timeline", drawer: null };
  if (h === "otel" || h === "traces") return { view: "otel", drawer: null };
  if (h === "ontology" || h === "agents" || h === "memories") return { view: "graph", drawer: "ontology" };
  if (h === "inference" || h === "sop" || h === "para") return { view: "graph", drawer: "inference" };
  if (h === "connectors" || h === "ingest") return { view: "graph", drawer: "connectors" };
  if (h === "governance" || h === "audit" || h === "workflows" || h === "analytics") return { view: "graph", drawer: "governance" };
  if (h === "settings" || h === "mcp" || h === "keys") return { view: "graph", drawer: "settings" };
  return { view: "graph", drawer: null };
}

function isAuthPath(): boolean {
  const p = (window.location.pathname || "/").replace(/\/+$/, "") || "/";
  return p === "/auth" || p === "/next/auth";
}

function hasOAuthReturnParams(): boolean {
  const params = new URLSearchParams(window.location.search);
  return (
    params.get("auth0") === "complete" ||
    Boolean(params.get("auth0_error") || params.get("oauth_error")) ||
    Boolean(params.get("code") && params.get("state"))
  );
}

export function App() {
  const initial = parseHash();
  const [view, setView] = useState<AppView>(initial.view);
  const [drawer, setDrawer] = useState<ToolDrawer | null>(initial.drawer);
  const [authRequired, setAuthRequired] = useState(false);
  const [showAuthScreen, setShowAuthScreen] = useState<boolean>(() => isAuthPath() || hasOAuthReturnParams());
  const [userLabel, setUserLabel] = useState<string>("");
  const [isSignedIn, setIsSignedIn] = useState<boolean>(false);
  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [scope, setScope] = useState<string>("all");
  const [graphData, setGraphData] = useState<GraphV4Response | null>(null);
  const [arbitraryData, setArbitraryData] = useState<GraphV4Response | null>(null);
  const [traces, setTraces] = useState<OtelTraceSummary[]>([]);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<GraphLink | null>(null);
  const [highlightedPathIds, setHighlightedPathIds] = useState<string[]>([]);
  const [sheetTabHint, setSheetTabHint] = useState<SheetTab | null>(null);
  const [selectedTraceId, setSelectedTraceId] = useState<string | null>(null);
  const [liveEnabled, setLiveEnabled] = useState(true);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [createMode, setCreateMode] = useState<"memory" | "thought">("memory");
  const [syncing, setSyncing] = useState(false);
  const [legendToggleSignal, setLegendToggleSignal] = useState(0);
  const [projectionToggleSignal, setProjectionToggleSignal] = useState(0);
  const [orbitToggleSignal, setOrbitToggleSignal] = useState(0);
  const [fitCameraSignal, setFitCameraSignal] = useState(0);
  const [navExpanded, setNavExpanded] = useState(false);

  const sseTimerRef = useRef<number | null>(null);
  const inFlightRef = useRef(false);
  const graphSigRef = useRef<string>("");

  const navigateView = useCallback((next: AppView) => {
    setView(next);
    setDrawer(null);
    window.location.hash = `#/${next}`;
  }, []);

  const toggleDrawer = useCallback(
    (target: ToolDrawer) => {
      setDrawer((cur) => {
        const next = cur === target ? null : target;
        window.location.hash = next ? `#/${next}` : `#/${view}`;
        return next;
      });
    },
    [view]
  );

  useEffect(() => {
    const onHash = () => {
      const parsed = parseHash();
      setView(parsed.view);
      setDrawer(parsed.drawer);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const typing = target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
      } else if (e.key === "Escape") {
        if (paletteOpen) setPaletteOpen(false);
        else if (createOpen) setCreateOpen(false);
        else if (drawer) setDrawer(null);
      } else if (!typing && !e.metaKey && !e.ctrlKey && !e.altKey) {
        if (e.key === "1") navigateView("graph");
        else if (e.key === "2") navigateView("sheet");
        else if (e.key === "3") navigateView("timeline");
        else if (e.key === "4") navigateView("otel");
        else if (e.key.toLowerCase() === "l" && view === "graph") setLegendToggleSignal((n) => n + 1);
        else if (e.key.toLowerCase() === "d" && view === "graph") setProjectionToggleSignal((n) => n + 1);
        else if (e.key === "[") setNavExpanded((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [paletteOpen, createOpen, drawer, navigateView, view]);

  const loadAll = useCallback(async (background = false) => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    if (!background) setSyncing(true);
    try {
      const meRes = await api.me().catch(() => null);
      if (meRes && meRes.authenticated === false && meRes.require_auth) {
        setAuthRequired(true);
        setIsSignedIn(false);
        setUserLabel("");
        return;
      }
      const [stRes, gRes, trRes] = await Promise.all([
        api.status(),
        api.graphV4({ scope, include_telemetry: true, include_thoughts: true, limit: 350 }),
        api.otelTraces({ scope: scope === "all" ? undefined : scope, limit: 50 }).catch(() => ({ traces: [] })),
      ]);
      setAuthRequired(false);
      if (meRes && typeof meRes === "object") {
        const acct = (meRes.account as Record<string, unknown> | undefined) || null;
        setIsSignedIn(Boolean(meRes.authenticated));
        setUserLabel(String(acct?.email || acct?.display_name || stRes.profile_id || ""));
      } else {
        setIsSignedIn(false);
        setUserLabel(stRes.profile_id || "local");
      }
      setStatus(stRes);
      const nodesArr = gRes.nodes || [];
      const linksArr = gRes.links || [];
      const sig = `${scope}|${nodesArr.length}|${linksArr.length}|${nodesArr[0]?.id || ""}|${nodesArr[nodesArr.length - 1]?.id || ""}`;
      if (!background || sig !== graphSigRef.current) {
        graphSigRef.current = sig;
        setGraphData(gRes);
      }
      setTraces(trRes.traces || []);
    } catch (err) {
      if (err instanceof AuthRequiredError) {
        setAuthRequired(true);
      }
    } finally {
      inFlightRef.current = false;
      setSyncing(false);
    }
  }, [scope]);

  useEffect(() => {
    loadAll(false);
  }, [loadAll]);

  useEffect(() => {
    return () => {
      if (sseTimerRef.current !== null) window.clearTimeout(sseTimerRef.current);
    };
  }, []);

  const { connected, events } = useRealtimeEvents(
    liveEnabled && !authRequired && !showAuthScreen && status !== null,
    (ev) => {
    if (["memory_created", "memory_deleted", "otlp_telemetry", "thought_recorded", "relations_updated"].includes(ev.type)) {
      if (sseTimerRef.current !== null) window.clearTimeout(sseTimerRef.current);
      sseTimerRef.current = window.setTimeout(() => {
        sseTimerRef.current = null;
        loadAll(true);
      }, 2500);
    }
  });

  if (authRequired || showAuthScreen) {
    return (
      <AuthGate
        onAuthenticated={() => {
          setAuthRequired(false);
          setShowAuthScreen(false);
          if (isAuthPath()) {
            window.history.replaceState(null, "", "/");
          }
          loadAll();
        }}
        onCancel={
          !authRequired && showAuthScreen
            ? () => {
                setShowAuthScreen(false);
                if (isAuthPath()) {
                  window.history.replaceState(null, "", "/");
                }
              }
            : undefined
        }
      />
    );
  }

  const scopes = graphData?.scopes || [];
  const activeDrawerMeta = drawer ? DRAWER_META[drawer] : null;
  const ActiveDrawerIcon = activeDrawerMeta?.icon;

  return (
    <div className={`app-shell-dominant ${navExpanded ? "nav-expanded" : ""}`}>
      {/* Top Command Bar — Compact Icon-Driven Noir Header */}
      <header className="topbar">
        <div className="topbar-left">
          <div className="rail-brand" style={{ marginBottom: 0, width: 22, height: 22, borderRadius: 0 }} title="Super-Cortex Observatory · v0.7">
            <Brain size={13} color="#38bdf8" />
          </div>
          <div className="brand-title">
            <span className="mono" style={{ letterSpacing: "0.08em", fontSize: 11.5 }}>CORTEX</span>
            <span className="badge badge-info">v0.7</span>
          </div>
        </div>

        {/* Center Hero Switcher: Icon + Hotkey [1]–[4] */}
        <div className="hero-switcher" role="tablist" aria-label="Primary views">
          <button
            role="tab"
            aria-selected={view === "graph"}
            aria-label="Graph 3D/2D [1]"
            title="Graph 3D/2D [1]"
            className={`hero-tab ${view === "graph" ? "active" : ""}`}
            onClick={() => navigateView("graph")}
          >
            <Brain size={14} />
            <span className="hero-kbd">1</span>
          </button>
          <button
            role="tab"
            aria-selected={view === "sheet"}
            aria-label="Spreadsheet [2]"
            title="Spreadsheet [2]"
            className={`hero-tab ${view === "sheet" ? "active" : ""}`}
            onClick={() => navigateView("sheet")}
          >
            <Table2 size={14} />
            <span className="hero-kbd">2</span>
          </button>
          <button
            role="tab"
            aria-selected={view === "timeline"}
            aria-label="Timeline [3]"
            title="Timeline [3]"
            className={`hero-tab ${view === "timeline" ? "active" : ""}`}
            onClick={() => navigateView("timeline")}
          >
            <Clock size={14} />
            <span className="hero-kbd">3</span>
          </button>
          <button
            role="tab"
            aria-selected={view === "otel"}
            aria-label="OTEL Observatory [4]"
            title="OTEL Observatory [4]"
            className={`hero-tab ${view === "otel" ? "active" : ""}`}
            onClick={() => navigateView("otel")}
          >
            <Activity size={14} />
            <span className="hero-kbd">4</span>
          </button>
        </div>

        <div className="topbar-right">
          <select className="select" style={{ maxWidth: 112, padding: "2px 6px", fontSize: 11 }} value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Filter scope">
            <option value="all">All</option>
            <option value="shared">shared</option>
            {scopes
              .filter((s) => s.scope_id !== "shared")
              .map((s) => (
                <option key={s.scope_id} value={s.scope_id}>
                  {s.name || s.scope_id}
                </option>
              ))}
          </select>

          <button
            className="cmd-trigger"
            style={{ minWidth: 0, padding: "3px 7px" }}
            onClick={() => setPaletteOpen(true)}
            title="Search / Command Palette (⌘K)"
            aria-label="Search"
          >
            <Search size={13} />
            <span className="kbd">⌘K</span>
          </button>

          {syncing && <span className="badge badge-info" title="Syncing with MongoDB…">…</span>}

          <button
            className="btn btn-sm"
            style={{ padding: "3px 6px", gap: 4 }}
            onClick={() => setLiveEnabled((v) => !v)}
            title={connected ? "Live SSE connected (click to pause)" : liveEnabled ? "SSE syncing (click to pause)" : "Live updates paused (click to resume)"}
            aria-label="Toggle live updates"
          >
            <span className={`live-dot ${liveEnabled && connected ? "" : "paused"}`} />
            <Radio size={12} />
          </button>

          <button
            className="btn btn-icon btn-primary"
            title="Remember memory / record thought"
            aria-label="Remember"
            onClick={() => {
              setCreateMode("memory");
              setCreateOpen(true);
            }}
          >
            <Plus size={14} />
          </button>

          {isSignedIn && userLabel && userLabel !== "local" && userLabel !== "tenant_xibalba_core" ? (
            <button
              className="btn btn-ghost btn-sm"
              style={{ gap: 4, padding: "3px 6px" }}
              title={`Sign out (${userLabel})`}
              aria-label="Sign out"
              onClick={async () => {
                await api.logout().catch(() => {});
                setIsSignedIn(false);
                loadAll();
              }}
            >
              <LogOut size={13} />
            </button>
          ) : (
            <button
              className="btn btn-ghost btn-sm"
              style={{ gap: 4, padding: "3px 6px" }}
              title="Sign in with Auth0 (Google / GitHub / Email)"
              aria-label="Sign in"
              onClick={() => setShowAuthScreen(true)}
            >
              <LogIn size={13} />
            </button>
          )}
        </div>
      </header>

      {/* Main Dominant Stage */}
      <main className="main-stage">
        {view === "graph" && (
          <Graph3DView
            data={graphData}
            arbitraryData={arbitraryData}
            onSetArbitraryData={setArbitraryData}
            scope={scope}
            selectedId={selectedNodeId}
            selectedEdge={selectedEdge}
            onSelectId={setSelectedNodeId}
            onSelectEdge={setSelectedEdge}
            onRefresh={loadAll}
            onOpenTrace={(tid) => {
              setSelectedTraceId(tid);
              navigateView("otel");
            }}
            onOpenTimeline={() => navigateView("timeline")}
            onOpenSheet={() => {
              setSheetTabHint(null);
              navigateView("sheet");
            }}
            onOpenMathSheet={() => {
              setSheetTabHint("math");
              navigateView("sheet");
            }}
            highlightedPathIds={highlightedPathIds}
            onSetHighlightedPathIds={setHighlightedPathIds}
            onFocusScope={(sc) => setScope(sc)}
            legendToggleSignal={legendToggleSignal}
            projectionToggleSignal={projectionToggleSignal}
            orbitToggleSignal={orbitToggleSignal}
            fitCameraSignal={fitCameraSignal}
          />
        )}
        {view === "sheet" && (
          <SpreadsheetView
            data={graphData}
            arbitraryData={arbitraryData}
            onSetArbitraryData={setArbitraryData}
            initialSheet={sheetTabHint || undefined}
            traces={traces}
            scope={scope}
            selectedId={selectedNodeId}
            selectedEdge={selectedEdge}
            onSelectId={setSelectedNodeId}
            onSelectEdge={setSelectedEdge}
            onRefresh={loadAll}
            onFocusInGraph={(target) => {
              if (target?.nodeId) {
                setSelectedEdge(null);
                setSelectedNodeId(target.nodeId);
              } else if (target?.edge) {
                setSelectedNodeId(null);
                setSelectedEdge(target.edge);
              }
              navigateView("graph");
            }}
            onHighlightPathIn3D={(ids) => {
              setHighlightedPathIds(ids);
              if (ids[0]) {
                setSelectedEdge(null);
                setSelectedNodeId(ids[0]);
              }
              navigateView("graph");
            }}
            onOpenTrace={(tid) => {
              setSelectedTraceId(tid);
              navigateView("otel");
            }}
            onOpenTimeline={() => navigateView("timeline")}
            onFocusScope={(sc) => setScope(sc)}
            onOpenCreate={(mode) => {
              setCreateMode(mode);
              setCreateOpen(true);
            }}
          />
        )}
        {view === "timeline" && (
          <div className="timeline-stage-wrap">
            <TimelineView
              scope={scope}
              onOpenNodeInGraph={(nid) => {
                setSelectedNodeId(nid);
                navigateView("graph");
              }}
              onOpenTrace={(tid) => {
                setSelectedTraceId(tid);
                navigateView("otel");
              }}
            />
          </div>
        )}
        {view === "otel" && (
          <div className="timeline-stage-wrap">
            <OtelView
              scope={scope}
              initialTraceId={selectedTraceId}
              liveEvents={events}
              onOpenMemoryInGraph={(mid) => {
                setSelectedNodeId(mid);
                navigateView("graph");
              }}
            />
          </div>
        )}
      </main>

      {/* Collapsible Left Navigation Bar (38px icon margin ↔ 204px labeled rail) */}
      <aside className="left-nav" aria-label="Primary navigation">
        <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}>
          <div className="left-nav-head">
            {navExpanded && (
              <span className="mono" style={{ fontSize: 9.5, fontWeight: 700, letterSpacing: "0.08em", color: "var(--text-secondary)", paddingLeft: 4 }}>
                NAV
              </span>
            )}
            <button
              className="left-nav-btn"
              style={{ width: 28, height: 24, padding: 0, borderLeft: "none", marginLeft: navExpanded ? "auto" : "auto", marginRight: navExpanded ? 0 : "auto" }}
              onClick={() => setNavExpanded((v) => !v)}
              title={navExpanded ? "Collapse navigation ([)" : "Expand navigation ([)"}
              aria-label="Toggle navigation bar"
              aria-expanded={navExpanded}
            >
              {navExpanded ? <ChevronsLeft size={14} /> : <ChevronsRight size={14} />}
            </button>
          </div>

          <div className="left-nav-list">
            <button
              className="left-nav-btn"
              style={{ background: "rgba(56, 189, 248, 0.12)", border: "1px solid rgba(56, 189, 248, 0.32)", color: "#7dd3fc", marginBottom: 4 }}
              onClick={() => { setCreateMode("memory"); setCreateOpen(true); }}
              title="Remember memory / thought"
              aria-label="New memory"
            >
              <Plus size={14} />
              {navExpanded && <span>Remember</span>}
            </button>

            {navExpanded && <div className="left-nav-section">Surfaces</div>}
            {(
              [
                { id: "graph" as const, label: "3D / 2D Graph", kbd: "1", icon: Brain },
                { id: "sheet" as const, label: "Spreadsheet & Math", kbd: "2", icon: Table2 },
                { id: "timeline" as const, label: "Timeline", kbd: "3", icon: Clock },
                { id: "otel" as const, label: "OTEL Traces", kbd: "4", icon: Activity },
              ]
            ).map((s) => (
              <button
                key={s.id}
                className={`left-nav-btn ${view === s.id && !drawer ? "active" : ""}`}
                onClick={() => navigateView(s.id)}
                title={`${s.label} [${s.kbd}]`}
                aria-label={s.label}
              >
                <s.icon size={14} />
                {navExpanded && (
                  <>
                    <span>{s.label}</span>
                    <span className="left-nav-kbd">{s.kbd}</span>
                  </>
                )}
              </button>
            ))}

            <div className="dock-sep" style={{ width: "100%", margin: "4px 0" }} />

            {navExpanded && <div className="left-nav-section">Workbench</div>}
            {(
              [
                { id: "ontology", label: "Ontology & Agents", icon: Bot },
                { id: "inference", label: "Inference Studio", icon: Sparkles },
                { id: "connectors", label: "Connectors Hub", icon: Plug },
                { id: "governance", label: "Governance & Audit", icon: ShieldCheck },
                { id: "settings", label: "Settings & MCP", icon: Settings },
              ] as const
            ).map((item) => (
              <button
                key={item.id}
                className={`left-nav-btn ${drawer === item.id ? "active" : ""}`}
                onClick={() => toggleDrawer(item.id)}
                title={DRAWER_META[item.id].title}
                aria-label={DRAWER_META[item.id].title}
                aria-pressed={drawer === item.id}
              >
                <item.icon size={14} />
                {navExpanded && <span>{item.label}</span>}
              </button>
            ))}
          </div>
        </div>

        <div className="left-nav-foot">
          <button
            className="left-nav-btn"
            onClick={() => setShowAuthScreen(true)}
            title={isSignedIn && userLabel ? `Account (${userLabel})` : "Sign in (Auth0 OAuth)"}
            aria-label="Account and Sign in"
          >
            <LogIn size={13} />
            {navExpanded && <span>{isSignedIn && userLabel ? userLabel.slice(0, 18) : "Sign In"}</span>}
          </button>
        </div>
      </aside>

      {/* Slim Right Icon Margin Rail (quick graph & inspector controls) */}
      <aside className="right-rail" aria-label="Quick tools rail">
        <div className="right-rail-group">
          <button
            className={`right-rail-btn ${selectedNodeId || selectedEdge ? "active" : ""}`}
            onClick={() => {
              if (selectedNodeId || selectedEdge) {
                setSelectedNodeId(null);
                setSelectedEdge(null);
              } else {
                navigateView("graph");
              }
            }}
            title={selectedNodeId || selectedEdge ? "Close property drawer" : "Inspector (click any node or edge)"}
            aria-label="Inspector"
          >
            <PanelRight size={14} />
            {(selectedNodeId || selectedEdge) && <span className="right-rail-dot" />}
          </button>

          <button
            className="right-rail-btn"
            onClick={() => {
              if (view !== "graph") navigateView("graph");
              setLegendToggleSignal((n) => n + 1);
            }}
            title="Toggle Legend (L)"
            aria-label="Quick Legend"
          >
            <MapIcon size={14} />
          </button>

          <button
            className="right-rail-btn"
            onClick={() => {
              if (view !== "graph") navigateView("graph");
              setProjectionToggleSignal((n) => n + 1);
            }}
            title="Toggle 3D / 2D Clusters (D)"
            aria-label="Quick Projection"
          >
            <LayoutGrid size={14} />
          </button>

          <button
            className={`right-rail-btn ${view === "sheet" && sheetTabHint === "math" ? "active" : ""}`}
            onClick={() => {
              setSheetTabHint("math");
              navigateView("sheet");
            }}
            title="Open Graph Mathematics Sheet (Σ)"
            aria-label="Quick Graph Math"
          >
            <Sigma size={14} />
          </button>

          <button
            className="right-rail-btn"
            onClick={() => {
              if (view !== "graph") navigateView("graph");
              setOrbitToggleSignal((n) => n + 1);
            }}
            title="Toggle 3D auto-orbit"
            aria-label="Quick Auto-Orbit"
          >
            <Orbit size={14} />
          </button>

          <button
            className="right-rail-btn"
            onClick={() => {
              if (view !== "graph") navigateView("graph");
              setFitCameraSignal((n) => n + 1);
            }}
            title="Fit / reset camera"
            aria-label="Quick Fit Camera"
          >
            <RotateCcw size={13} />
          </button>

          <div className="dock-sep" />

          <button
            className="right-rail-btn"
            onClick={() => setPaletteOpen(true)}
            title="Command Palette (⌘K)"
            aria-label="Quick Search"
          >
            <Search size={13} />
          </button>

          <button
            className={`right-rail-btn ${drawer === "inference" ? "active" : ""}`}
            onClick={() => toggleDrawer("inference")}
            title="Inference Studio"
            aria-label="Quick Inference"
          >
            <Sparkles size={13} />
            {drawer === "inference" && <span className="right-rail-dot" />}
          </button>
        </div>

        <div className="right-rail-group">
          <button
            className={`right-rail-btn ${drawer === "settings" ? "active" : ""}`}
            onClick={() => toggleDrawer("settings")}
            title="Global Settings & MCP"
            aria-label="Quick Settings"
          >
            <Settings size={14} />
            {drawer === "settings" && <span className="right-rail-dot" />}
          </button>
        </div>
      </aside>

      {/* Slide-Over Workbench Drawer */}
      {drawer && activeDrawerMeta && (
        <div
          className="drawer-backdrop"
          onClick={() => {
            setDrawer(null);
            window.location.hash = `#/${view}`;
          }}
        >
          <section className="workbench-drawer" onClick={(e) => e.stopPropagation()} aria-label={activeDrawerMeta.title}>
            <div className="workbench-drawer-head">
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                {ActiveDrawerIcon && <ActiveDrawerIcon size={17} color="var(--accent)" />}
                <div>
                  <div style={{ fontWeight: 660, fontSize: 13.5 }}>{activeDrawerMeta.title}</div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{activeDrawerMeta.subtitle}</div>
                </div>
              </div>
              <button
                className="btn btn-ghost btn-sm"
                onClick={() => {
                  setDrawer(null);
                  window.location.hash = `#/${view}`;
                }}
                aria-label="Close drawer"
              >
                <X size={15} /> Esc
              </button>
            </div>
            <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}>
              {drawer === "ontology" && (
                <OntologyMemoryView
                  graphData={graphData}
                  onRefresh={loadAll}
                  onOpenNodeInGraph={(nid) => {
                    setSelectedNodeId(nid);
                    navigateView("graph");
                  }}
                  onOpenCreate={(mode) => {
                    setCreateMode(mode);
                    setCreateOpen(true);
                  }}
                />
              )}
              {drawer === "inference" && <InferenceView scope={scope} onGraphChanged={loadAll} />}
              {drawer === "connectors" && <ConnectorsView scope={scope} onDataChanged={loadAll} />}
              {drawer === "governance" && <GovernanceView scope={scope} />}
              {drawer === "settings" && <SettingsView onDataChanged={loadAll} />}
            </div>
          </section>
        </div>
      )}

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        nodes={graphData?.nodes || []}
        agents={graphData?.agents || []}
        traces={traces}
        onNavigateView={navigateView}
        onOpenDrawer={(d) => setDrawer(d)}
        onSelectNode={(id) => setSelectedNodeId(id)}
        onSelectTrace={(tid) => {
          setSelectedTraceId(tid);
          navigateView("otel");
        }}
      />

      <RememberModal
        open={createOpen}
        defaultScope={scope}
        initialMode={createMode}
        onClose={() => setCreateOpen(false)}
        onSaved={loadAll}
      />
    </div>
  );
}
