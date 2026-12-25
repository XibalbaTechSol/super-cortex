import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  Bot,
  Brain,
  Clock,
  ExternalLink,
  LogOut,
  Plug,
  Plus,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
} from "lucide-react";
import { api, AuthRequiredError } from "./lib/api";
import { useRealtimeEvents } from "./lib/realtime";
import type { GraphV4Response, OtelTraceSummary, StatusResponse } from "./lib/types";
import { AuthGate } from "./components/AuthGate";
import { CommandPalette, type AppView } from "./components/CommandPalette";
import { RememberModal } from "./components/RememberModal";
import { Graph3DView } from "./views/Graph3DView";
import { OtelView } from "./views/OtelView";
import { TimelineView } from "./views/TimelineView";
import { OntologyMemoryView } from "./views/OntologyMemoryView";
import { InferenceView } from "./views/InferenceView";
import { ConnectorsView } from "./views/ConnectorsView";
import { GovernanceView } from "./views/GovernanceView";
import { SettingsView } from "./views/SettingsView";

function readHashView(): AppView {
  const h = (window.location.hash || "").replace(/^#\/?/, "").toLowerCase();
  if (h === "otel" || h === "traces") return "otel";
  if (h === "timeline") return "timeline";
  if (h === "ontology" || h === "agents" || h === "memories") return "ontology";
  if (h === "inference" || h === "sop" || h === "para") return "inference";
  if (h === "connectors" || h === "ingest") return "connectors";
  if (h === "governance" || h === "audit" || h === "workflows" || h === "analytics") return "governance";
  if (h === "settings" || h === "mcp" || h === "keys") return "settings";
  return "graph";
}

export function App() {
  const [view, setView] = useState<AppView>(readHashView);
  const [authRequired, setAuthRequired] = useState(false);
  const [userLabel, setUserLabel] = useState<string>("");
  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [scope, setScope] = useState<string>("all");
  const [graphData, setGraphData] = useState<GraphV4Response | null>(null);
  const [traces, setTraces] = useState<OtelTraceSummary[]>([]);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedTraceId, setSelectedTraceId] = useState<string | null>(null);
  const [liveEnabled, setLiveEnabled] = useState(true);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [createMode, setCreateMode] = useState<"memory" | "thought">("memory");
  const [syncing, setSyncing] = useState(false);

  const navigate = useCallback((next: AppView) => {
    setView(next);
    window.location.hash = `#/${next}`;
  }, []);

  useEffect(() => {
    const onHash = () => setView(readHashView());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((v) => !v);
      } else if (e.key === "Escape") {
        setPaletteOpen(false);
        setCreateOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const loadAll = useCallback(async () => {
    setSyncing(true);
    try {
      const [meRes, stRes, gRes, trRes] = await Promise.all([
        api.me().catch(() => null),
        api.status(),
        api.graphV4({ scope, include_telemetry: true, include_thoughts: true, limit: 350 }),
        api.otelTraces({ scope: scope === "all" ? undefined : scope, limit: 50 }).catch(() => ({ traces: [] })),
      ]);
      setAuthRequired(false);
      if (meRes && typeof meRes === "object") {
        const acct = (meRes.account as Record<string, unknown> | undefined) || meRes;
        setUserLabel(String(acct.email || acct.display_name || stRes.profile_id || ""));
      } else {
        setUserLabel(stRes.profile_id || "local");
      }
      setStatus(stRes);
      setGraphData(gRes);
      setTraces(trRes.traces || []);
    } catch (err) {
      if (err instanceof AuthRequiredError) {
        setAuthRequired(true);
      }
    } finally {
      setSyncing(false);
    }
  }, [scope]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const { connected, events } = useRealtimeEvents(liveEnabled && !authRequired, (ev) => {
    if (["memory_created", "memory_deleted", "otlp_telemetry", "thought_recorded", "relations_updated"].includes(ev.type)) {
      loadAll();
    }
  });

  if (authRequired) {
    return <AuthGate onAuthenticated={() => { setAuthRequired(false); loadAll(); }} />;
  }

  const scopes = graphData?.scopes || [];

  return (
    <div className="app-shell">
      {/* Left navigation rail */}
      <nav className="nav-rail" aria-label="Primary navigation">
        <div className="rail-brand" title="Super-Cortex Observatory · v0.7">
          <Brain size={20} color="#38bdf8" />
        </div>

        {(
          [
            { id: "graph", label: "3D Graph", icon: Brain },
            { id: "otel", label: "OTEL", icon: Activity },
            { id: "timeline", label: "Timeline", icon: Clock },
            { id: "ontology", label: "Ontology", icon: Bot },
            { id: "inference", label: "Inference", icon: Sparkles },
            { id: "connectors", label: "Ingest", icon: Plug },
            { id: "governance", label: "Govern", icon: ShieldCheck },
            { id: "settings", label: "Settings", icon: Settings },
          ] as const
        ).map((item) => (
          <button
            key={item.id}
            className={`rail-btn ${view === item.id ? "active" : ""}`}
            onClick={() => navigate(item.id)}
            aria-current={view === item.id ? "page" : undefined}
          >
            <item.icon size={18} />
            <span>{item.label}</span>
          </button>
        ))}

        <div className="rail-spacer" />

        <a href="/" className="rail-btn" title="Open classic viewer (/)" aria-label="Classic viewer">
          <ExternalLink size={16} />
          <span>Classic</span>
        </a>
      </nav>

      {/* Top bar */}
      <header className="topbar">
        <div className="topbar-left">
          <div className="brand-title">
            <span>Super-Cortex</span>
            <span className="badge badge-info">v0.7</span>
            <span className="badge">MongoDB</span>
          </div>

          <select
            className="select"
            style={{ minWidth: 140 }}
            value={scope}
            onChange={(e) => setScope(e.target.value)}
            aria-label="Filter scope"
          >
            <option value="all">Scope: All</option>
            <option value="shared">shared</option>
            {scopes
              .filter((s) => s.scope_id !== "shared")
              .map((s) => (
                <option key={s.scope_id} value={s.scope_id}>
                  {s.name || s.scope_id}
                </option>
              ))}
          </select>

          <button className="cmd-trigger" onClick={() => setPaletteOpen(true)}>
            <Search size={13} />
            <span className="label-txt">Jump to memory, trace…</span>
            <span className="kbd">⌘K</span>
          </button>
        </div>

        <div className="topbar-right">
          {syncing && <span className="badge badge-info">Syncing…</span>}
          <button
            className="btn btn-sm"
            onClick={() => setLiveEnabled((v) => !v)}
            title={connected ? "Live SSE connected" : "Toggle live updates"}
          >
            <span className={`live-dot ${liveEnabled && connected ? "" : "paused"}`} />
            {liveEnabled ? (connected ? "Live" : "Sync") : "Paused"}
          </button>

          <button
            className="btn btn-sm btn-primary"
            onClick={() => {
              setCreateMode("memory");
              setCreateOpen(true);
            }}
          >
            <Plus size={13} /> Remember
          </button>

          {userLabel && (
            <span className="badge mono" title={status?.actor_did || ""}>
              {userLabel.length > 20 ? `${userLabel.slice(0, 18)}…` : userLabel}
            </span>
          )}

          {userLabel && userLabel !== "local" && userLabel !== "tenant_xibalba_core" && (
            <button
              className="btn btn-ghost btn-sm"
              title="Sign out"
              onClick={async () => {
                await api.logout().catch(() => {});
                loadAll();
              }}
            >
              <LogOut size={13} />
            </button>
          )}
        </div>
      </header>

      {/* Main workspace stage */}
      <main className="main-stage">
        {view === "graph" && (
          <Graph3DView
            data={graphData}
            scope={scope}
            selectedId={selectedNodeId}
            onSelectId={setSelectedNodeId}
            onRefresh={loadAll}
            onOpenTrace={(tid) => {
              setSelectedTraceId(tid);
              navigate("otel");
            }}
            onOpenTimeline={() => navigate("timeline")}
            onFocusScope={(sc) => setScope(sc)}
          />
        )}
        {view === "otel" && (
          <OtelView
            scope={scope}
            initialTraceId={selectedTraceId}
            liveEvents={events}
            onOpenMemoryInGraph={(mid) => {
              setSelectedNodeId(mid);
              navigate("graph");
            }}
          />
        )}
        {view === "timeline" && (
          <TimelineView
            scope={scope}
            onOpenNodeInGraph={(nid) => {
              setSelectedNodeId(nid);
              navigate("graph");
            }}
            onOpenTrace={(tid) => {
              setSelectedTraceId(tid);
              navigate("otel");
            }}
          />
        )}
        {view === "ontology" && (
          <OntologyMemoryView
            graphData={graphData}
            onRefresh={loadAll}
            onOpenNodeInGraph={(nid) => {
              setSelectedNodeId(nid);
              navigate("graph");
            }}
            onOpenCreate={(mode) => {
              setCreateMode(mode);
              setCreateOpen(true);
            }}
          />
        )}
        {view === "inference" && (
          <InferenceView scope={scope} onGraphChanged={loadAll} />
        )}
        {view === "connectors" && (
          <ConnectorsView scope={scope} onDataChanged={loadAll} />
        )}
        {view === "governance" && (
          <GovernanceView scope={scope} />
        )}
        {view === "settings" && (
          <SettingsView onDataChanged={loadAll} />
        )}
      </main>

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        nodes={graphData?.nodes || []}
        agents={graphData?.agents || []}
        traces={traces}
        onNavigate={navigate}
        onSelectNode={(id) => setSelectedNodeId(id)}
        onSelectTrace={(tid) => setSelectedTraceId(tid)}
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
