import { useCallback, useEffect, useState } from "react";
import { BookOpen, Database, FolderGit2, Globe, History, Plug, RefreshCw, Search } from "lucide-react";
import { api } from "../lib/api";

interface Props {
  scope: string;
  onDataChanged: () => void;
}

export function ConnectorsView({ scope, onDataChanged }: Props) {
  const [tab, setTab] = useState<"url" | "structured" | "github" | "workspace" | "literature" | "history">("url");
  const targetScope = scope === "all" ? "shared" : scope;
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // URL ingest
  const [url, setUrl] = useState("");
  // Structured ingest
  const [csvText, setCsvText] = useState("subject,predicate,object\nsuper-cortex,validates,ontology-v0.7");
  const [triplesText, setTriplesText] = useState("Agent | adheres_to | v0.7 Ontology");
  // GitHub / Git tree
  const [repoPath, setRepoPath] = useState("/home/xibalba/Projects/super-cortex");
  const [ghRepo, setGhRepo] = useState("");
  const [ghRepos, setGhRepos] = useState<Array<Record<string, unknown>>>([]);
  // Google Workspace
  const [gwQuery, setGwQuery] = useState("");
  const [gwFiles, setGwFiles] = useState<Array<Record<string, unknown>>>([]);
  // Literature & public datasets
  const [litQuery, setLitQuery] = useState("knowledge graph agent memory");
  const [litResults, setLitResults] = useState<Array<Record<string, unknown>>>([]);
  const [catalog, setCatalog] = useState<Array<Record<string, unknown>>>([]);
  // History
  const [history, setHistory] = useState<Array<Record<string, unknown>>>([]);

  const showResult = (label: string, res: unknown) => {
    setErr(null);
    setMsg(`${label}: ${JSON.stringify(res).slice(0, 220)}`);
    onDataChanged();
  };

  const run = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await fn();
      showResult(label, res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : `${label} failed`);
    } finally {
      setBusy(false);
    }
  };

  const loadHistory = useCallback(async () => {
    try {
      const res = await api.connectorsHistory();
      const rows = (res.history || res.events || res.items || []) as Array<Record<string, unknown>>;
      setHistory(Array.isArray(rows) ? rows : []);
    } catch {
      setHistory([]);
    }
  }, []);

  const loadCatalog = useCallback(async () => {
    try {
      const res = await api.publicDatasetsCatalog();
      const ds = (res.datasets || res.catalog || []) as Array<Record<string, unknown>>;
      setCatalog(Array.isArray(ds) ? ds : []);
    } catch {
      setCatalog([]);
    }
  }, []);

  useEffect(() => {
    if (tab === "history") loadHistory();
    if (tab === "literature") loadCatalog();
  }, [tab, loadHistory, loadCatalog]);

  return (
    <div className="view-scroll">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 660 }}>Connectors &amp; Ingestion Hub</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Full parity ingestion into MongoDB scope <span className="mono">{targetScope}</span>: URLs, CSV/Triples/FHIR, GitHub, Google Workspace, Literature &amp; Public Datasets
          </div>
        </div>
        <div className="tabs-bar" style={{ flexWrap: "wrap" }}>
          <button className={`tab-btn ${tab === "url" ? "active" : ""}`} onClick={() => setTab("url")}><Globe size={12} /> Web URL</button>
          <button className={`tab-btn ${tab === "structured" ? "active" : ""}`} onClick={() => setTab("structured")}><Database size={12} /> CSV &amp; Triples</button>
          <button className={`tab-btn ${tab === "github" ? "active" : ""}`} onClick={() => setTab("github")}><FolderGit2 size={12} /> GitHub &amp; Git</button>
          <button className={`tab-btn ${tab === "workspace" ? "active" : ""}`} onClick={() => setTab("workspace")}><Plug size={12} /> Workspace</button>
          <button className={`tab-btn ${tab === "literature" ? "active" : ""}`} onClick={() => setTab("literature")}><BookOpen size={12} /> Literature</button>
          <button className={`tab-btn ${tab === "history" ? "active" : ""}`} onClick={() => setTab("history")}><History size={12} /> History</button>
        </div>
      </div>

      {msg && <div className="badge badge-ok" style={{ whiteSpace: "normal", padding: "6px 10px" }}>{msg}</div>}
      {err && <div className="badge badge-err" style={{ whiteSpace: "normal", padding: "6px 10px" }}>{err}</div>}

      {tab === "url" && (
        <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10, maxWidth: 680 }}>
          <span className="section-label">Ingest Web Page / Documentation URL</span>
          <input
            className="input"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://example.com/docs/spec.md"
          />
          <div>
            <button
              className="btn btn-primary"
              disabled={busy || !url.trim()}
              onClick={() => run("URL Ingest", () => api.ingestUrl(url.trim(), targetScope))}
            >
              Ingest URL into {targetScope}
            </button>
          </div>
        </div>
      )}

      {tab === "structured" && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
            <span className="section-label">CSV Connector</span>
            <textarea className="textarea mono" style={{ minHeight: 120 }} value={csvText} onChange={(e) => setCsvText(e.target.value)} />
            <button
              className="btn btn-primary btn-sm"
              disabled={busy}
              onClick={() => run("CSV Ingest", () => api.ingestCsv(csvText, targetScope))}
            >
              Ingest CSV
            </button>
          </div>
          <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
            <span className="section-label">Direct SOP Triples Connector</span>
            <textarea className="textarea mono" style={{ minHeight: 120 }} value={triplesText} onChange={(e) => setTriplesText(e.target.value)} />
            <button
              className="btn btn-primary btn-sm"
              disabled={busy}
              onClick={() => run("Triples Ingest", () => api.ingestTriples(triplesText, targetScope))}
            >
              Ingest Triples
            </button>
          </div>
        </div>
      )}

      {tab === "github" && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
            <span className="section-label">Local Git Tree Manifold Ingest</span>
            <input className="input mono" value={repoPath} onChange={(e) => setRepoPath(e.target.value)} />
            <button
              className="btn btn-primary btn-sm"
              disabled={busy || !repoPath.trim()}
              onClick={() => run("Git Tree Ingest", () => api.ingestGitTree(repoPath.trim(), targetScope))}
            >
              Ingest Git Tree
            </button>
          </div>
          <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span className="section-label">GitHub Repository Sync</span>
              <a className="btn btn-sm" href="/api/connectors/github/oauth-url">OAuth URL</a>
            </div>
            <input className="input mono" value={ghRepo} onChange={(e) => setGhRepo(e.target.value)} placeholder="owner/repo" />
            <div style={{ display: "flex", gap: 8 }}>
              <button
                className="btn btn-primary btn-sm"
                disabled={busy || !ghRepo.trim()}
                onClick={() => run("GitHub Sync", () => api.githubSync(ghRepo.trim(), targetScope))}
              >
                Sync Repo
              </button>
              <button
                className="btn btn-sm"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const r = await api.githubRepos();
                    setGhRepos((r.repos || []) as Array<Record<string, unknown>>);
                  } catch (e) {
                    setErr(e instanceof Error ? e.message : "Failed to list GitHub repos");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                List Repos
              </button>
            </div>
            {ghRepos.length > 0 && (
              <div style={{ maxHeight: 160, overflowY: "auto", display: "flex", flexDirection: "column", gap: 4 }}>
                {ghRepos.slice(0, 12).map((r, i) => (
                  <div key={i} className="panel" style={{ padding: 6, fontSize: 11 }}>
                    <span className="mono">{String(r.full_name || r.name || "")}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {tab === "workspace" && (
        <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10, maxWidth: 680 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Google Workspace (Drive / Gmail / Calendar)</span>
            <a className="btn btn-sm" href="/api/connectors/google-workspace/oauth-url">Connect Google</a>
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <input className="input" style={{ flex: 1 }} value={gwQuery} onChange={(e) => setGwQuery(e.target.value)} placeholder="Search Drive files…" />
            <button
              className="btn btn-primary btn-sm"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                setErr(null);
                try {
                  const res = await api.googleFiles(gwQuery);
                  setGwFiles((res.files || []) as Array<Record<string, unknown>>);
                } catch (e) {
                  setErr(e instanceof Error ? e.message : "Workspace query failed");
                } finally {
                  setBusy(false);
                }
              }}
            >
              <Search size={12} /> Search
            </button>
          </div>
          {gwFiles.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              {gwFiles.map((f, i) => (
                <div key={i} className="panel" style={{ padding: 8, fontSize: 11.5 }}>
                  {String(f.name || f.title || f.id || "")}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {tab === "literature" && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
            <span className="section-label">Biomedical / Literature Search</span>
            <div style={{ display: "flex", gap: 8 }}>
              <input className="input" style={{ flex: 1 }} value={litQuery} onChange={(e) => setLitQuery(e.target.value)} />
              <button
                className="btn btn-primary btn-sm"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setErr(null);
                  try {
                    const res = await api.literatureSearch(litQuery);
                    const rows = (res.results || res.papers || res.articles || []) as Array<Record<string, unknown>>;
                    setLitResults(Array.isArray(rows) ? rows : []);
                  } catch (e) {
                    setErr(e instanceof Error ? e.message : "Literature search failed");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Search
              </button>
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 280, overflowY: "auto" }}>
              {litResults.length === 0 ? (
                <div style={{ fontSize: 12, color: "var(--text-muted)" }}>Run a search to discover papers and link them to your memory graph.</div>
              ) : (
                litResults.slice(0, 10).map((p, i) => (
                  <div key={i} className="panel" style={{ padding: 8, fontSize: 11.5 }}>
                    <div style={{ fontWeight: 600, color: "var(--text-primary)" }}>{String(p.title || p.name || "Paper")}</div>
                    <div style={{ color: "var(--text-dim)" }} className="mono">{String(p.id || p.pmid || p.doi || "")}</div>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="panel" style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span className="section-label">Public Datasets Catalog ({catalog.length})</span>
              <button className="btn btn-sm" onClick={loadCatalog}><RefreshCw size={11} /></button>
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 300, overflowY: "auto" }}>
              {catalog.length === 0 ? (
                <div style={{ fontSize: 12, color: "var(--text-muted)" }}>No catalog datasets returned.</div>
              ) : (
                catalog.map((ds, i) => {
                  const id = String(ds.id || ds.dataset_id || i);
                  return (
                    <div key={id} className="panel" style={{ padding: 8, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <div>
                        <div style={{ fontWeight: 600, fontSize: 12 }}>{String(ds.name || ds.title || id)}</div>
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{String(ds.description || "").slice(0, 90)}</div>
                      </div>
                      <button
                        className="btn btn-sm"
                        disabled={busy}
                        onClick={() => run(`Ingest ${id}`, () => api.publicDatasetsIngest(id, targetScope))}
                      >
                        Ingest
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </div>
        </div>
      )}

      {tab === "history" && (
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Recent Connector Ingest History ({history.length})</span>
            <button className="btn btn-sm" onClick={loadHistory}><RefreshCw size={11} /></button>
          </div>
          {history.length === 0 ? (
            <div style={{ padding: 20, color: "var(--text-muted)", textAlign: "center" }}>No connector history entries yet.</div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {history.map((h, i) => (
                <div key={i} className="panel" style={{ padding: 8, fontSize: 11.5, display: "flex", justifyContent: "space-between" }}>
                  <span className="mono">{String(h.connector || h.source || h.type || "connector")} · {String(h.target || h.title || "")}</span>
                  <span className="mono" style={{ color: "var(--text-dim)" }}>{String(h.created_at || h.timestamp || "")}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
