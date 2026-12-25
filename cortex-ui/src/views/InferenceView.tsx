import { useCallback, useEffect, useState } from "react";
import { Check, Cpu, Link2, RefreshCw, Sparkles, Terminal } from "lucide-react";
import { api } from "../lib/api";
import type { ProviderInfo, SopTriple } from "../lib/types";

interface Props {
  scope: string;
  onGraphChanged: () => void;
}

export function InferenceView({ scope, onGraphChanged }: Props) {
  const [providers, setProviders] = useState<ProviderInfo[]>([]);
  const [selectedPid, setSelectedPid] = useState<string>("");
  const [provStatus, setProvStatus] = useState<string | null>(null);

  // SOP & PARA extractor
  const [extractText, setExtractText] = useState(
    "Super-Cortex enforces v0.7 ontology invariants using SHACL validation and stores agent memories in MongoDB."
  );
  const [triples, setTriples] = useState<SopTriple[]>([]);
  const [extractMs, setExtractMs] = useState<number | null>(null);
  const [backfillMsg, setBackfillMsg] = useState<string | null>(null);

  // GraphRAG / Synthesis / Link Discovery
  const [query, setQuery] = useState("What rules govern agent identity and memory visibility?");
  const [ragResult, setRagResult] = useState<string>("");
  const [synthFocus, setSynthFocus] = useState("v0.7 ontology, SOP triples, and PARA categories");
  const [synthResult, setSynthResult] = useState<string>("");
  const [discovered, setDiscovered] = useState<SopTriple[]>([]);
  const [checkedLinks, setCheckedLinks] = useState<Record<number, boolean>>({});
  const [busy, setBusy] = useState<string | null>(null);

  // Context Injection preview
  const [contextMd, setContextMd] = useState<string>("");
  const [contextStats, setContextStats] = useState<{ elapsed_ms: number; estimated_tokens: number; rules_count: number; triples_count: number } | null>(null);

  const loadProviders = useCallback(async () => {
    try {
      const res = await api.providers();
      const list = res.providers || [];
      setProviders(list);
      const act = list.find((p) => p.is_active);
      if (act && !selectedPid) setSelectedPid(act.id);
    } catch {
      setProviders([]);
    }
  }, [selectedPid]);

  const loadContextPreview = useCallback(async () => {
    try {
      const res = await api.contextInject(scope === "all" ? "shared" : scope, query);
      setContextMd(res.context_markdown || "");
      setContextStats({
        elapsed_ms: res.elapsed_ms,
        estimated_tokens: res.estimated_tokens,
        rules_count: res.rules_count,
        triples_count: res.triples_count,
      });
    } catch {
      setContextMd("");
    }
  }, [scope, query]);

  useEffect(() => {
    loadProviders();
    loadContextPreview();
  }, [loadProviders, loadContextPreview]);

  const activate = async (pid: string) => {
    setBusy("activate");
    setProvStatus(null);
    try {
      await api.activateProvider(pid);
      setSelectedPid(pid);
      setProvStatus(`Activated provider '${pid}'.`);
      await loadProviders();
    } catch (e) {
      setProvStatus(e instanceof Error ? e.message : "Failed to activate provider");
    } finally {
      setBusy(null);
    }
  };

  const testProv = async (pid: string) => {
    setBusy("test");
    setProvStatus(null);
    try {
      const res = await api.testProvider({ provider_id: pid });
      setProvStatus(`Test result for ${pid}: ${String(res.status || res.ok || "ok")}`);
    } catch (e) {
      setProvStatus(e instanceof Error ? e.message : "Provider test failed");
    } finally {
      setBusy(null);
    }
  };

  const runExtract = async () => {
    setBusy("extract");
    try {
      const res = await api.extractTriples(extractText);
      setTriples(res.triples || []);
      setExtractMs(res.elapsed_ms);
    } finally {
      setBusy(null);
    }
  };

  const runBackfill = async () => {
    setBusy("backfill");
    setBackfillMsg(null);
    try {
      const res = await api.backfillTriples();
      setBackfillMsg(`Backfilled ${res.updated_memories} memories (+${res.new_relations} SOP relations).`);
      onGraphChanged();
    } catch (e) {
      setBackfillMsg(e instanceof Error ? e.message : "Backfill failed");
    } finally {
      setBusy(null);
    }
  };

  const runQuery = async () => {
    setBusy("query");
    try {
      const res = await api.graphQuery(query, scope, selectedPid || undefined);
      setRagResult(typeof res.answer === "string" ? res.answer : JSON.stringify(res, null, 2));
    } catch (e) {
      setRagResult(e instanceof Error ? e.message : "GraphRAG query failed");
    } finally {
      setBusy(null);
    }
  };

  const runSynthesize = async () => {
    setBusy("synth");
    try {
      const res = await api.graphSynthesize(scope, synthFocus, selectedPid || undefined);
      setSynthResult(typeof res.synthesis === "string" ? res.synthesis : JSON.stringify(res, null, 2));
    } catch (e) {
      setSynthResult(e instanceof Error ? e.message : "Synthesis failed");
    } finally {
      setBusy(null);
    }
  };

  const runDiscoverLinks = async () => {
    setBusy("discover");
    try {
      const res = await api.graphDiscoverLinks(scope, selectedPid || undefined);
      const list = res.suggested_links || res.links || [];
      setDiscovered(list);
      const init: Record<number, boolean> = {};
      list.forEach((_, idx) => { init[idx] = true; });
      setCheckedLinks(init);
    } catch (e) {
      setSynthResult(e instanceof Error ? e.message : "Link discovery failed");
    } finally {
      setBusy(null);
    }
  };

  const commitSelectedLinks = async () => {
    const selected = discovered.filter((_, idx) => checkedLinks[idx]);
    if (selected.length === 0) return;
    setBusy("commit");
    try {
      const res = await api.graphCommitLinks(selected);
      setBackfillMsg(`Committed ${res.created_relations} new SOP relation(s) to the 3D graph.`);
      setDiscovered([]);
      onGraphChanged();
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="view-scroll">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 660 }}>Inference Studio</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Cortex inference across SOP triples, PARA classification, GraphRAG, synthesis, AI link discovery, deterministic context injection &amp; LLM providers
          </div>
        </div>
        <button className="btn btn-sm" onClick={() => { loadProviders(); loadContextPreview(); }}>
          <RefreshCw size={12} /> Refresh
        </button>
      </div>

      {/* Provider Control Strip */}
      <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <span className="section-label" style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <Cpu size={13} /> LLM Providers ({providers.length})
          </span>
          {provStatus && <span className="badge badge-info">{provStatus}</span>}
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 8 }}>
          {providers.map((p) => (
            <div
              key={p.id}
              className="panel"
              style={{
                padding: 10,
                borderColor: p.is_active ? "var(--accent)" : undefined,
                display: "flex",
                flexDirection: "column",
                gap: 6,
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <span style={{ fontWeight: 600 }}>{p.name}</span>
                {p.is_active ? (
                  <span className="badge badge-ok">active</span>
                ) : (
                  <span className={`badge ${p.has_key ? "badge-info" : ""}`}>{p.has_key ? "key set" : "no key"}</span>
                )}
              </div>
              <div className="mono" style={{ fontSize: 10.5, color: "var(--text-dim)" }}>
                {p.provider_type} · {p.default_model || "default"}
              </div>
              <div style={{ display: "flex", gap: 6 }}>
                {!p.is_active && (
                  <button className="btn btn-sm" disabled={busy !== null} onClick={() => activate(p.id)}>
                    Activate
                  </button>
                )}
                <button className="btn btn-sm" disabled={busy !== null} onClick={() => testProv(p.id)}>
                  Test
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>

      {backfillMsg && (
        <div className="badge badge-ok" style={{ width: "fit-content", padding: "6px 10px" }}>{backfillMsg}</div>
      )}

      {/* SOP & PARA Extractor + Deterministic Context Injection */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">SOP Triple Extractor &amp; Backfill</span>
            {extractMs !== null && <span className="badge mono">{extractMs}ms</span>}
          </div>
          <textarea className="textarea" value={extractText} onChange={(e) => setExtractText(e.target.value)} />
          <div style={{ display: "flex", gap: 8 }}>
            <button className="btn btn-sm btn-primary" disabled={busy !== null} onClick={runExtract}>
              <Sparkles size={12} /> Extract SOP Triples
            </button>
            <button className="btn btn-sm" disabled={busy !== null} onClick={runBackfill}>
              Backfill All Memories
            </button>
          </div>
          {triples.length > 0 && (
            <div className="panel" style={{ padding: 9, display: "flex", flexDirection: "column", gap: 5 }}>
              {triples.map((tr, i) => (
                <div key={i} className="mono" style={{ fontSize: 11 }}>
                  <span style={{ color: "var(--mt-semantic)" }}>{tr.subject}</span>
                  {" → "}
                  <span style={{ color: "var(--mt-procedural)" }}>{tr.predicate}</span>
                  {" → "}
                  <span style={{ color: "var(--mt-episodic)" }}>{tr.object}</span>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label" style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <Terminal size={12} /> Zero-Inference Context Injection
            </span>
            {contextStats && (
              <span className="badge mono">
                {contextStats.elapsed_ms}ms · ~{contextStats.estimated_tokens} tok
              </span>
            )}
          </div>
          <pre
            className="mono panel"
            style={{
              margin: 0,
              padding: 10,
              fontSize: 10.5,
              maxHeight: 210,
              overflowY: "auto",
              whiteSpace: "pre-wrap",
              background: "rgba(4,7,13,0.85)",
              color: "var(--text-secondary)",
            }}
          >
            {contextMd || "No context assembled yet."}
          </pre>
        </div>
      </div>

      {/* GraphRAG Query, Synthesis & Link Discovery */}
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
          <span className="section-label">GraphRAG Query &amp; Synthesis</span>
          <input className="input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Ask the knowledge graph…" />
          <div style={{ display: "flex", gap: 8 }}>
            <button className="btn btn-sm btn-primary" disabled={busy !== null} onClick={runQuery}>
              {busy === "query" ? "Querying…" : "Run GraphRAG Query"}
            </button>
          </div>
          {ragResult && (
            <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 11, whiteSpace: "pre-wrap", maxHeight: 200, overflowY: "auto" }}>
              {ragResult}
            </pre>
          )}
          <input className="input" value={synthFocus} onChange={(e) => setSynthFocus(e.target.value)} placeholder="Synthesis focus…" />
          <button className="btn btn-sm" disabled={busy !== null} onClick={runSynthesize}>
            {busy === "synth" ? "Synthesizing…" : "Synthesize Scope Knowledge"}
          </button>
          {synthResult && (
            <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 11, whiteSpace: "pre-wrap", maxHeight: 200, overflowY: "auto" }}>
              {synthResult}
            </pre>
          )}
        </div>

        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 10 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label" style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <Link2 size={12} /> AI Link Discovery → 3D Graph
            </span>
            <button className="btn btn-sm btn-primary" disabled={busy !== null} onClick={runDiscoverLinks}>
              {busy === "discover" ? "Discovering…" : "Discover Links"}
            </button>
          </div>

          {discovered.length === 0 ? (
            <div style={{ color: "var(--text-muted)", fontSize: 12, padding: 14 }}>
              Run link discovery to propose new Subject → predicate → Object edges across your active scope, review them, and commit directly into MongoDB.
            </div>
          ) : (
            <>
              <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 260, overflowY: "auto" }}>
                {discovered.map((lk, idx) => (
                  <label key={idx} className="panel" style={{ padding: 8, display: "flex", alignItems: "center", gap: 8, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={!!checkedLinks[idx]}
                      onChange={(e) => setCheckedLinks((prev) => ({ ...prev, [idx]: e.target.checked }))}
                    />
                    <span className="mono" style={{ fontSize: 11 }}>
                      <span style={{ color: "var(--mt-semantic)" }}>{lk.subject}</span>
                      {" → "}
                      <span style={{ color: "var(--mt-procedural)" }}>{lk.predicate}</span>
                      {" → "}
                      <span style={{ color: "var(--mt-episodic)" }}>{lk.object}</span>
                    </span>
                  </label>
                ))}
              </div>
              <button className="btn btn-sm btn-primary" disabled={busy !== null} onClick={commitSelectedLinks}>
                <Check size={12} /> Commit Selected to Graph
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
