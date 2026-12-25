import { useCallback, useEffect, useState } from "react";
import { BarChart3, CheckCircle2, Download, Play, RefreshCw, ShieldCheck, Workflow } from "lucide-react";
import { api } from "../lib/api";

interface Props {
  scope: string;
}

export function GovernanceView({ scope }: Props) {
  const [tab, setTab] = useState<"workflows" | "audit" | "analytics">("workflows");
  const [catalog, setCatalog] = useState<Array<Record<string, unknown>>>([]);
  const [runs, setRuns] = useState<Array<Record<string, unknown>>>([]);
  const [runOutput, setRunOutput] = useState<string>("");
  const [hitlNote, setHitlNote] = useState("Verified in Observatory vNext UI");
  const [hitlReviewer, setHitlReviewer] = useState("operator");

  // Audit / Legal Holds / Crypto
  const [auditReport, setAuditReport] = useState<Record<string, unknown> | null>(null);
  const [legalHolds, setLegalHolds] = useState<Array<Record<string, unknown>>>([]);
  const [holdNs, setHoldNs] = useState(scope === "all" ? "shared" : scope);
  const [holdReason, setHoldReason] = useState("Compliance audit retention");
  const [cryptoSuites, setCryptoSuites] = useState<Record<string, unknown> | null>(null);
  const [spotResult, setSpotResult] = useState<string>("");
  const [zkpResult, setZkpResult] = useState<string>("");

  // Analytics
  const [analytics, setAnalytics] = useState<Record<string, unknown> | null>(null);
  const [communities, setCommunities] = useState<Record<string, unknown> | null>(null);
  const [centrality, setCentrality] = useState<Record<string, unknown> | null>(null);
  const [spectral, setSpectral] = useState<Record<string, unknown> | null>(null);

  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const loadWorkflows = useCallback(async () => {
    try {
      const [cat, r] = await Promise.all([
        api.workflowsCatalog(),
        api.workflowsRuns(scope === "all" ? undefined : scope, 25),
      ]);
      setCatalog((cat.workflows || cat.catalog || []) as Array<Record<string, unknown>>);
      setRuns((r.runs || []) as Array<Record<string, unknown>>);
    } catch {
      setCatalog([]);
    }
  }, [scope]);

  const loadAudit = useCallback(async () => {
    try {
      const [a, lh, cs] = await Promise.all([
        api.audit(),
        api.legalHolds().catch(() => ({ legal_holds: [], holds: [] })),
        api.cryptoSuites().catch(() => null),
      ]);
      setAuditReport(a);
      setLegalHolds(((lh as Record<string, unknown>).legal_holds || (lh as Record<string, unknown>).holds || []) as Array<Record<string, unknown>>);
      setCryptoSuites(cs);
    } catch {
      setAuditReport(null);
    }
  }, []);

  const loadAnalytics = useCallback(async () => {
    try {
      const [sum, com, cen, sp] = await Promise.all([
        api.analyticsSummary(),
        api.analyticsCommunities().catch(() => null),
        api.analyticsCentrality().catch(() => null),
        api.analyticsSpectral().catch(() => null),
      ]);
      setAnalytics(sum);
      setCommunities(com);
      setCentrality(cen);
      setSpectral(sp);
    } catch {
      setAnalytics(null);
    }
  }, []);

  useEffect(() => {
    if (tab === "workflows") loadWorkflows();
    if (tab === "audit") loadAudit();
    if (tab === "analytics") loadAnalytics();
  }, [tab, loadWorkflows, loadAudit, loadAnalytics]);

  const runWf = async (wfId: string) => {
    setBusy(wfId);
    try {
      const res = await api.workflowsRun(wfId, scope);
      setRunOutput(JSON.stringify(res, null, 2).slice(0, 1800));
      await loadWorkflows();
    } catch (e) {
      setRunOutput(e instanceof Error ? e.message : "Workflow run failed");
    } finally {
      setBusy(null);
    }
  };

  const signOff = async (runId: string, verdict: string) => {
    setBusy(`sign:${runId}`);
    setMsg(null);
    try {
      await api.submitHitlFeedback({ run_id: runId, verdict, reviewer: hitlReviewer, note: hitlNote });
      setMsg(`Signed off run ${runId} as ${verdict}.`);
      await loadWorkflows();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "HITL sign-off failed");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="view-scroll">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 660 }}>Governance, Audit &amp; Analytics</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Mechanistic workflows, HITL sign-off, SHA-256 audit, legal holds, ZKP/crypto agility &amp; Data Science exports
          </div>
        </div>
        <div className="tabs-bar">
          <button className={`tab-btn ${tab === "workflows" ? "active" : ""}`} onClick={() => setTab("workflows")}>
            <Workflow size={12} /> Workflows
          </button>
          <button className={`tab-btn ${tab === "audit" ? "active" : ""}`} onClick={() => setTab("audit")}>
            <ShieldCheck size={12} /> Audit &amp; ZKP
          </button>
          <button className={`tab-btn ${tab === "analytics" ? "active" : ""}`} onClick={() => setTab("analytics")}>
            <BarChart3 size={12} /> Data Science &amp; Export
          </button>
        </div>
      </div>

      {msg && <div className="badge badge-ok" style={{ width: "fit-content", padding: "6px 10px" }}>{msg}</div>}

      {tab === "workflows" && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span className="section-label">Mechanistic Workflow Catalog ({catalog.length})</span>
              <button className="btn btn-sm" onClick={loadWorkflows}><RefreshCw size={11} /></button>
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 460, overflowY: "auto" }}>
              {catalog.map((wf) => {
                const wfId = String(wf.workflow_id || wf.id || "");
                return (
                  <div key={wfId} className="panel" style={{ padding: 10, display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <span style={{ fontWeight: 600 }}>{String(wf.name || wfId)}</span>
                      <button className="btn btn-sm btn-primary" disabled={busy !== null} onClick={() => runWf(wfId)}>
                        <Play size={11} /> {busy === wfId ? "Running…" : "Run"}
                      </button>
                    </div>
                    <div style={{ fontSize: 11.5, color: "var(--text-muted)" }}>{String(wf.description || "")}</div>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
            <span className="section-label">Recent Runs &amp; HITL Sign-Off ({runs.length})</span>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
              <input className="input" value={hitlReviewer} onChange={(e) => setHitlReviewer(e.target.value)} placeholder="Reviewer" />
              <input className="input" value={hitlNote} onChange={(e) => setHitlNote(e.target.value)} placeholder="Sign-off note" />
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 260, overflowY: "auto" }}>
              {runs.map((r, idx) => {
                const rid = String(r.run_id || idx);
                return (
                  <div key={rid} className="panel" style={{ padding: 8, fontSize: 11, display: "flex", flexDirection: "column", gap: 5 }}>
                    <div style={{ display: "flex", justifyContent: "space-between" }}>
                      <span className="mono">{String(r.workflow_id || rid)}</span>
                      <span className="badge">{String(r.verdict || r.status || "ok")}</span>
                    </div>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button className="btn btn-sm" disabled={busy !== null} onClick={() => signOff(rid, "Approved")}>Approve</button>
                      <button className="btn btn-sm btn-danger" disabled={busy !== null} onClick={() => signOff(rid, "Flagged")}>Flag</button>
                    </div>
                  </div>
                );
              })}
            </div>
            {runOutput && (
              <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5, maxHeight: 160, overflowY: "auto" }}>
                {runOutput}
              </pre>
            )}
          </div>
        </div>
      )}

      {tab === "audit" && (
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
          <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span className="section-label">Cryptographic Provenance Audit</span>
              <span className={`badge ${auditReport?.chain_valid ? "badge-ok" : "badge-warn"}`}>
                <CheckCircle2 size={11} /> {auditReport?.chain_valid ? "valid" : "check"}
              </span>
            </div>
            <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 10.5, maxHeight: 240, overflowY: "auto" }}>
              {JSON.stringify(auditReport || {}, null, 2)}
            </pre>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
              <button
                className="btn btn-sm"
                onClick={async () => {
                  const res = await api.spotCheck({ scope: scope === "all" ? "shared" : scope }).catch((e) => ({ error: String(e) }));
                  setSpotResult(JSON.stringify(res, null, 2));
                }}
              >
                Run Spot-Check
              </button>
              <a className="btn btn-sm btn-primary" href="/api/compliance/export" target="_blank" rel="noreferrer">
                <Download size={12} /> Compliance Bundle
              </a>
            </div>
            {spotResult && <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5 }}>{spotResult}</pre>}
          </div>

          <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
            <span className="section-label">Legal Holds &amp; Crypto Agility / ZKP</span>
            <div style={{ display: "flex", gap: 6 }}>
              <input className="input" style={{ width: 130 }} value={holdNs} onChange={(e) => setHoldNs(e.target.value)} placeholder="Namespace" />
              <input className="input" style={{ flex: 1 }} value={holdReason} onChange={(e) => setHoldReason(e.target.value)} placeholder="Reason" />
              <button
                className="btn btn-sm"
                onClick={async () => {
                  await api.createLegalHold({ namespace: holdNs, reason: holdReason }).catch(() => {});
                  loadAudit();
                }}
              >
                Hold
              </button>
            </div>
            <div className="badge mono">Active Holds: {legalHolds.length}</div>
            {cryptoSuites && (
              <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5, maxHeight: 130, overflowY: "auto" }}>
                {JSON.stringify(cryptoSuites, null, 2)}
              </pre>
            )}
            <button
              className="btn btn-sm"
              onClick={async () => {
                const res = await api.zkpCreateProof({ statement: "memory_chain_integrity", scope: scope === "all" ? "shared" : scope }).catch((e) => ({ error: String(e) }));
                setZkpResult(JSON.stringify(res, null, 2).slice(0, 800));
              }}
            >
              Generate ZKP Invariant Proof
            </button>
            {zkpResult && <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5, maxHeight: 120, overflowY: "auto" }}>{zkpResult}</pre>}
          </div>
        </div>
      )}

      {tab === "analytics" && (
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <div className="panel" style={{ padding: 14, display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
            <span className="section-label" style={{ marginRight: 6 }}>One-Click Exports</span>
            {[
              ["NetworkX JSON", "/api/export/networkx"],
              ["DataFrame JSON", "/api/export/dataframe"],
              ["PyTorch Geometric", "/api/export/pyg"],
              ["Trajectories", "/api/export/trajectories"],
              ["Jupyter Notebook", "/api/export/notebook"],
            ].map(([label, href]) => (
              <a key={href} className="btn btn-sm" href={href} target="_blank" rel="noreferrer">
                <Download size={12} /> {label}
              </a>
            ))}
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            <div className="panel" style={{ padding: 14 }}>
              <div className="section-label" style={{ marginBottom: 6 }}>Analytics Summary</div>
              <pre className="mono" style={{ margin: 0, fontSize: 10.5, maxHeight: 220, overflowY: "auto" }}>
                {JSON.stringify(analytics || {}, null, 2)}
              </pre>
            </div>
            <div className="panel" style={{ padding: 14 }}>
              <div className="section-label" style={{ marginBottom: 6 }}>Communities &amp; Centrality</div>
              <pre className="mono" style={{ margin: 0, fontSize: 10.5, maxHeight: 220, overflowY: "auto" }}>
                {JSON.stringify({ communities, centrality, spectral }, null, 2).slice(0, 2200)}
              </pre>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
