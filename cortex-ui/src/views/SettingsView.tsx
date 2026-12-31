import { useCallback, useEffect, useState } from "react";
import { Copy, Key, LogOut, RefreshCw, Save, Server, ShieldCheck, Sliders, Sparkles, Users } from "lucide-react";
import { api, type MeResponse, type OAuthProvidersResponse } from "../lib/api";

interface Props {
  onDataChanged: () => void;
}

export function SettingsView({ onDataChanged }: Props) {
  const [mcp, setMcp] = useState<Record<string, unknown> | null>(null);
  const [keys, setKeys] = useState<Array<Record<string, unknown>>>([]);
  const [newKeyLabel, setNewKeyLabel] = useState("Observatory Agent Key");
  const [revealedKey, setRevealedKey] = useState<string | null>(null);
  const [members, setMembers] = useState<Array<Record<string, unknown>>>([]);
  const [inviteEmail, setInviteEmail] = useState("");
  const [namespaces, setNamespaces] = useState<Record<string, unknown> | null>(null);
  const [plans, setPlans] = useState<Record<string, unknown> | null>(null);
  const [me, setMe] = useState<MeResponse | null>(null);
  const [oauthProviders, setOauthProviders] = useState<OAuthProvidersResponse | null>(null);
  const [pairResult, setPairResult] = useState<string>("");
  const [msg, setMsg] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  // Interactive Global Cortex Settings
  const [defaultNs, setDefaultNs] = useState("shared");
  const [supermemoryUrl, setSupermemoryUrl] = useState("");
  const [actorDid, setActorDid] = useState("");
  const [embeddingModel, setEmbeddingModel] = useState("Xenova/bge-base-en-v1.5");
  const [embeddingDim, setEmbeddingDim] = useState(768);
  const [autoSop, setAutoSop] = useState(true);
  const [autoPara, setAutoPara] = useState(true);
  const [retentionDays, setRetentionDays] = useState(365);

  // Layout params & Canvas profile
  const [layoutConfig, setLayoutConfig] = useState<Record<string, unknown>>({});
  const [activeProfile, setActiveProfile] = useState("deep_void");

  const load = useCallback(async () => {
    const [m, k, w, s, ns, pl, lp, cp, meRes, provRes] = await Promise.all([
      api.mcpConfig().catch(() => null),
      api.tenantKeys().catch(() => ({ keys: [] })),
      api.workspaceMembers().catch(() => ({ members: [] })),
      api.settings().catch(() => null),
      api.namespaces().catch(() => null),
      api.managedPlans().catch(() => null),
      api.layoutParams().catch(() => ({ config: {} })),
      api.canvasProfile().catch(() => ({ active_profile: "deep_void" })),
      api.me().catch(() => null),
      api.oauthProviders().catch(() => null),
    ]);
    setMcp(m);
    setKeys(((k as Record<string, unknown>).keys || []) as Array<Record<string, unknown>>);
    setMembers(((w as Record<string, unknown>).members || []) as Array<Record<string, unknown>>);
    setNamespaces(ns);
    setPlans(pl);
    setMe(meRes);
    setOauthProviders(provRes);
    if (s) {
      setDefaultNs(String(s.default_namespace || "shared"));
      setSupermemoryUrl(String(s.supermemory_url || ""));
      setActorDid(String(s.actor_did || ""));
      setEmbeddingModel(String(s.embedding_model || "Xenova/bge-base-en-v1.5"));
      setEmbeddingDim(Number(s.embedding_dimension || 768));
      setAutoSop(s.auto_extract_sop !== false);
      setAutoPara(s.auto_classify_para !== false);
      setRetentionDays(Number(s.retention_days || 365));
    }
    setLayoutConfig(lp?.config || {});
    setActiveProfile(String((cp as Record<string, unknown>).active_profile || "deep_void"));
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const saveGlobalSettings = async () => {
    setMsg(null);
    try {
      await api.saveSettings({
        default_namespace: defaultNs,
        supermemory_url: supermemoryUrl,
        actor_did: actorDid,
        embedding_model: embeddingModel,
        embedding_dimension: embeddingDim,
        auto_extract_sop: autoSop,
        auto_classify_para: autoPara,
        retention_days: retentionDays,
      });
      setMsg("Global Cortex settings saved.");
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Failed to save settings");
    }
  };

  const saveStudioPreferences = async () => {
    setMsg(null);
    try {
      await Promise.all([
        api.saveLayoutParams(layoutConfig),
        api.saveCanvasProfile({ active_profile: activeProfile }),
      ]);
      setMsg(`Saved layout params & canvas profile '${activeProfile}'.`);
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Failed to save studio preferences");
    }
  };

  const createKey = async () => {
    setMsg(null);
    setRevealedKey(null);
    try {
      const res = await api.createTenantKey({
        label: newKeyLabel.trim() || "Agent Key",
        scopes: ["read:graph", "read:memory", "write:memory", "exec:deterministic"],
      });
      setRevealedKey(String(res.raw_key || ""));
      await load();
    } catch (e) {
      setMsg(e instanceof Error ? e.message : "Failed to issue API key");
    }
  };

  return (
    <div className="view-scroll">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 660 }}>Global Cortex Settings &amp; MCP</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            Configure engine defaults, SOP/PARA automation, graph physics, canvas profile, MCP, API keys &amp; workspace
          </div>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          <button
            className="btn btn-sm"
            onClick={async () => {
              const res = await api.demoSeed().catch((e) => ({ error: String(e) }));
              setMsg(`Demo seed: ${JSON.stringify(res).slice(0, 140)}`);
              onDataChanged();
            }}
          >
            <Sparkles size={12} /> Seed Demo Data
          </button>
          <button className="btn btn-sm" onClick={load}><RefreshCw size={12} /></button>
        </div>
      </div>

      {msg && <div className="badge badge-ok" style={{ width: "fit-content", padding: "6px 10px" }}>{msg}</div>}

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
        {/* Account & Standard OAuth (Auth0 Universal Login) */}
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 9, gridColumn: "1 / -1" }}>
          <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <span className="section-label" style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <ShieldCheck size={12} /> Account &amp; Standard OAuth (Auth0 Universal Login)
            </span>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <span className={`badge ${oauthProviders?.auth0 ? "badge-ok" : "badge-warn"}`}>
                auth0: {oauthProviders?.auth0 ? "configured" : "local-only"}
              </span>
              <span className="badge">
                auth_mode: {me?.require_auth ? "required" : "local-dev"}
              </span>
              {me?.authenticated && (
                <button
                  className="btn btn-sm btn-danger"
                  onClick={async () => {
                    await api.logout().catch(() => {});
                    onDataChanged();
                    load();
                  }}
                >
                  <LogOut size={12} /> Sign Out
                </button>
              )}
            </div>
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
            <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
              Signed in as:{" "}
              <span className="mono" style={{ color: "var(--text-primary)" }}>
                {String((me?.account as Record<string, unknown> | null)?.email || (me?.authenticated ? "operator" : "signed out"))}
              </span>
              {me?.tenant_id ? (
                <>
                  {" · "}tenant: <span className="mono">{me.tenant_id}</span>
                </>
              ) : null}
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
              <a className="btn btn-sm" href={api.auth0AuthorizeUrl("google", "/auth")}>
                Continue with Google
              </a>
              <a className="btn btn-sm" href={api.auth0AuthorizeUrl("github", "/auth")}>
                Continue with GitHub
              </a>
              <a className="btn btn-sm btn-primary" href={api.auth0AuthorizeUrl("auth0", "/auth")}>
                Continue with Email (Auth0)
              </a>
            </div>
          </div>
        </div>

        {/* Global Engine Settings Editor */}
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 9 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label" style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <Sliders size={12} /> Global Engine Settings
            </span>
            <button className="btn btn-sm btn-primary" onClick={saveGlobalSettings}>
              <Save size={12} /> Save Settings
            </button>
          </div>
          <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
            <span className="section-label">Default Namespace</span>
            <input className="input mono" value={defaultNs} onChange={(e) => setDefaultNs(e.target.value)} />
          </label>
          <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
            <span className="section-label">Supermemory / Engine URL</span>
            <input className="input mono" value={supermemoryUrl} onChange={(e) => setSupermemoryUrl(e.target.value)} />
          </label>
          <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
            <span className="section-label">Actor DID</span>
            <input className="input mono" value={actorDid} onChange={(e) => setActorDid(e.target.value)} />
          </label>
          <div style={{ display: "grid", gridTemplateColumns: "1fr 100px", gap: 8 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
              <span className="section-label">Embedding Model</span>
              <input className="input mono" value={embeddingModel} onChange={(e) => setEmbeddingModel(e.target.value)} />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
              <span className="section-label">Dim</span>
              <input className="input mono" type="number" value={embeddingDim} onChange={(e) => setEmbeddingDim(Number(e.target.value))} />
            </label>
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 14, fontSize: 12, paddingTop: 2 }}>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <input type="checkbox" checked={autoSop} onChange={(e) => setAutoSop(e.target.checked)} />
              Auto-extract SOP triples
            </label>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <input type="checkbox" checked={autoPara} onChange={(e) => setAutoPara(e.target.checked)} />
              Auto-classify PARA
            </label>
            <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              Retention (days)
              <input className="input mono" style={{ width: 68, padding: "2px 6px" }} type="number" value={retentionDays} onChange={(e) => setRetentionDays(Number(e.target.value))} />
            </label>
          </div>
        </div>

        {/* Canvas Profile & Graph Layout Params */}
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 9 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label">Canvas Profile &amp; Layout Physics</span>
            <button className="btn btn-sm btn-primary" onClick={saveStudioPreferences}>
              <Save size={12} /> Save Studio
            </button>
          </div>
          <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
            <span className="section-label">Active Canvas Profile</span>
            <select className="select" value={activeProfile} onChange={(e) => setActiveProfile(e.target.value)}>
              <option value="deep_void">Deep Void (Default Obsidian)</option>
              <option value="nebula_observatory">Nebula Observatory</option>
              <option value="high_contrast_lab">High Contrast Lab</option>
            </select>
          </label>
          <div className="section-label">Layout &amp; Collision Config (JSON)</div>
          <textarea
            className="textarea mono"
            style={{ minHeight: 150, fontSize: 10.5 }}
            value={JSON.stringify(layoutConfig, null, 2)}
            onChange={(e) => {
              try {
                setLayoutConfig(JSON.parse(e.target.value));
              } catch {
                // ignore partial edits until valid JSON
              }
            }}
          />
        </div>

        {/* MCP Config */}
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span className="section-label" style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
              <Server size={12} /> MCP Config
            </span>
            <button
              className="btn btn-sm"
              onClick={() => {
                navigator.clipboard?.writeText(JSON.stringify(mcp || {}, null, 2)).catch(() => {});
                setCopied(true);
                setTimeout(() => setCopied(false), 1400);
              }}
            >
              <Copy size={11} /> {copied ? "Copied" : "Copy"}
            </button>
          </div>
          <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 10.5, maxHeight: 190, overflowY: "auto" }}>
            {JSON.stringify(mcp || {}, null, 2)}
          </pre>
        </div>

        {/* Tenant API Keys */}
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
          <span className="section-label" style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
            <Key size={12} /> Tenant API Keys ({keys.length})
          </span>
          <div style={{ display: "flex", gap: 6 }}>
            <input className="input" style={{ flex: 1 }} value={newKeyLabel} onChange={(e) => setNewKeyLabel(e.target.value)} />
            <button className="btn btn-sm btn-primary" onClick={createKey}>Issue Key</button>
          </div>
          {revealedKey && (
            <div className="badge badge-warn mono" style={{ whiteSpace: "normal", wordBreak: "break-all", padding: 8 }}>
              One-time key: {revealedKey}
            </div>
          )}
          <div style={{ display: "flex", flexDirection: "column", gap: 5, maxHeight: 140, overflowY: "auto" }}>
            {keys.map((k) => {
              const kid = String(k.id || k.key_id || "");
              return (
                <div key={kid} className="panel" style={{ padding: 7, fontSize: 11, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="mono">{String(k.label || kid)}</span>
                  <button className="btn btn-sm btn-danger" onClick={async () => { await api.revokeTenantKey(kid).catch(() => {}); load(); }}>
                    Revoke
                  </button>
                </div>
              );
            })}
          </div>
        </div>

        {/* Workspace Members & Device Pairing */}
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
          <span className="section-label" style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
            <Users size={12} /> Workspace Members ({members.length})
          </span>
          <div style={{ display: "flex", gap: 6 }}>
            <input className="input" style={{ flex: 1 }} type="email" placeholder="teammate@example.com" value={inviteEmail} onChange={(e) => setInviteEmail(e.target.value)} />
            <button
              className="btn btn-sm"
              disabled={!inviteEmail.trim()}
              onClick={async () => {
                const res = await api.workspaceInvite(inviteEmail.trim()).catch((e) => ({ error: String(e) }));
                setMsg(`Invite: ${JSON.stringify(res).slice(0, 120)}`);
                setInviteEmail("");
                load();
              }}
            >
              Invite
            </button>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            {members.map((m, i) => (
              <div key={i} className="panel" style={{ padding: 7, fontSize: 11 }}>
                {String(m.email || m.display_name || m.account_id || "")} · <span className="badge">{String(m.role || "member")}</span>
              </div>
            ))}
          </div>
          <button
            className="btn btn-sm"
            onClick={async () => {
              const res = await api.devicePairRequest({ device_name: "observatory-cli" }).catch((e) => ({ error: String(e) }));
              setPairResult(JSON.stringify(res, null, 2));
            }}
          >
            Request Device Pairing Code
          </button>
          {pairResult && <pre className="mono panel" style={{ margin: 0, padding: 8, fontSize: 10.5 }}>{pairResult}</pre>}
        </div>

        {/* Namespaces & Plans */}
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
          <span className="section-label">Namespaces &amp; Managed Plans</span>
          <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 10.5, maxHeight: 200, overflowY: "auto" }}>
            {JSON.stringify({ namespaces, plans }, null, 2).slice(0, 2000)}
          </pre>
        </div>
      </div>
    </div>
  );
}
