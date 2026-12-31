import { useEffect, useState } from "react";
import { Plus, Sparkles, X } from "lucide-react";
import { api } from "../lib/api";
import {
  EPISTEMIC_CLASSES,
  MEMORY_TYPES,
  VISIBILITY_SCOPES,
  type EpistemicClass,
  type MemoryType,
  type SopTriple,
  type VisibilityScope,
} from "../lib/types";

interface Props {
  open: boolean;
  defaultScope: string;
  initialMode?: "memory" | "thought";
  onClose: () => void;
  onSaved: () => void;
}

export function RememberModal({ open, defaultScope, initialMode = "memory", onClose, onSaved }: Props) {
  const [mode, setMode] = useState<"memory" | "thought">(initialMode);
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [promptContext, setPromptContext] = useState("");
  const [scope, setScope] = useState(defaultScope === "all" ? "shared" : defaultScope);
  const [agentId, setAgentId] = useState("cortex-ui");
  const [memoryType, setMemoryType] = useState<MemoryType>("semantic");
  const [epistemic, setEpistemic] = useState<EpistemicClass>("fact");
  const [visibility, setVisibility] = useState<VisibilityScope>("private");
  const [previewTriples, setPreviewTriples] = useState<SopTriple[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setMode(initialMode);
      setScope(defaultScope === "all" ? "shared" : defaultScope);
      setError(null);
      setPreviewTriples([]);
    }
  }, [open, initialMode, defaultScope]);

  if (!open) return null;

  const runPreview = async () => {
    if (!text.trim()) return;
    try {
      const res = await api.extractTriples(text.trim());
      setPreviewTriples(res.triples || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : "SOP preview failed");
    }
  };

  const submit = async () => {
    if (!text.trim()) {
      setError("Content is required");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      if (mode === "thought") {
        await api.recordThought({
          thought_text: text.trim(),
          prompt_context: promptContext.trim() || "Operator deliberation",
          agent_id: agentId.trim() || "cortex-ui",
          scope,
        });
      } else {
        await api.remember({
          title: title.trim() || undefined,
          text: text.trim(),
          scope,
          epistemic_class: epistemic,
          memory_type: memoryType,
          visibility,
        });
      }
      setTitle("");
      setText("");
      setPromptContext("");
      setPreviewTriples([]);
      onSaved();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Save failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="glass-panel modal-card" style={{ padding: 18, gap: 12 }} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div className="tabs-bar">
              <button className={`tab-btn ${mode === "memory" ? "active" : ""}`} onClick={() => setMode("memory")}>
                xb:MemoryRecord
              </button>
              <button className={`tab-btn ${mode === "thought" ? "active" : ""}`} onClick={() => setMode("thought")}>
                xb:Thought
              </button>
            </div>
          </div>
          <button className="btn btn-ghost btn-sm" onClick={onClose}>
            <X size={14} />
          </button>
        </div>

        {mode === "memory" ? (
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="section-label">Title (optional)</span>
              <input className="input" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Short label…" />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="section-label">Namespace / Scope</span>
              <input className="input" value={scope} onChange={(e) => setScope(e.target.value)} placeholder="shared" />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="section-label">Axis A · Memory Type</span>
              <select className="select" value={memoryType} onChange={(e) => setMemoryType(e.target.value as MemoryType)}>
                {MEMORY_TYPES.map((t) => (
                  <option key={t} value={t}>{t}</option>
                ))}
              </select>
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="section-label">Axis B · Epistemic Class</span>
              <select className="select" value={epistemic} onChange={(e) => setEpistemic(e.target.value as EpistemicClass)}>
                {EPISTEMIC_CLASSES.map((t) => (
                  <option key={t} value={t}>{t}</option>
                ))}
              </select>
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4, gridColumn: "1 / -1" }}>
              <span className="section-label">Axis D · Visibility Scope (containment ceiling)</span>
              <select className="select" value={visibility} onChange={(e) => setVisibility(e.target.value as VisibilityScope)}>
                {VISIBILITY_SCOPES.map((t) => (
                  <option key={t} value={t}>{t}</option>
                ))}
              </select>
            </label>
          </div>
        ) : (
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="section-label">Agent ID</span>
              <input className="input" value={agentId} onChange={(e) => setAgentId(e.target.value)} />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="section-label">Scope</span>
              <input className="input" value={scope} onChange={(e) => setScope(e.target.value)} />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4, gridColumn: "1 / -1" }}>
              <span className="section-label">Prompt Context</span>
              <input className="input" value={promptContext} onChange={(e) => setPromptContext(e.target.value)} placeholder="What triggered this reasoning step?" />
            </label>
            <div className="badge badge-pink" style={{ gridColumn: "1 / -1", whiteSpace: "normal", padding: "6px 10px" }}>
              v0.7 invariant: xb:Thought is evidence of process — never a fact and never an authorization.
            </div>
          </div>
        )}

        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="section-label">{mode === "thought" ? "Chain-of-Thought Reasoning" : "Memory Content"}</span>
          <textarea
            className="textarea"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={
              mode === "thought"
                ? "Record intermediate reasoning or deliberation…"
                : "Example: Super-Cortex enforces v0.7 ontology invariants using SHACL validation…"
            }
          />
        </label>

        {previewTriples.length > 0 && (
          <div className="panel" style={{ padding: 10 }}>
            <div className="section-label" style={{ marginBottom: 6 }}>Extracted SOP Triples</div>
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              {previewTriples.map((tr, i) => (
                <div key={i} className="mono" style={{ fontSize: 11, color: "var(--text-secondary)" }}>
                  <span style={{ color: "var(--mt-semantic)" }}>{tr.subject}</span>
                  {" → "}
                  <span style={{ color: "var(--mt-procedural)" }}>{tr.predicate}</span>
                  {" → "}
                  <span style={{ color: "var(--mt-episodic)" }}>{tr.object}</span>
                </div>
              ))}
            </div>
          </div>
        )}

        {error && <div style={{ color: "#fca5a5", fontSize: 12 }}>{error}</div>}

        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <button className="btn btn-sm" onClick={runPreview} disabled={!text.trim()}>
            <Sparkles size={13} /> Preview SOP Triples
          </button>
          <div style={{ display: "flex", gap: 8 }}>
            <button className="btn" onClick={onClose}>Cancel</button>
            <button className="btn btn-primary" onClick={submit} disabled={busy}>
              <Plus size={14} /> {busy ? "Saving…" : mode === "thought" ? "Anchor Thought" : "Store Memory"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
