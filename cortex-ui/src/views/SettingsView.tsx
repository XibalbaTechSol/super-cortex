import { useCallback, useEffect, useState } from "react";
import { Copy, Key, RefreshCw, Server, Sparkles, Users } from "lucide-react";
import { api } from "../lib/api";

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
  const [settings, setSettings] = useState<Record<string, unknown> | null>(null);
  const [namespaces, setNamespaces] = useState<Record<string, unknown> | null>(null);
  const [plans, setPlans] = useState<Record<string, unknown> | null>(null);
  const [pairResult, setPairResult] = useState<string>("");
  const [msg, setMsg] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    const [m, k, w, s, ns, pl] = await Promise.all([
      api.mcpConfig().catch(() => null),
      api.tenantKeys().catch(() => ({ keys: [] })),
      api.workspaceMembers().catch(() => ({ members: [] })),
      api.settings().catch(() => null),
      api.namespaces().catch(() => null),
      api.managedPlans().catch(() => null),
    ]);
    setMcp(m);
    setKeys(((k as Record<string, unknown>).keys || []) as Array<Record<string, unknown>>);
    setMembers(((w as Record<string, unknown>).members || []) as Array<Record<string, unknown>>);
    setSettings(s);
    setNamespaces(ns);
    setPlans(pl);
  }, []);

  useEffect(() => {
    load();
  }, [load]);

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
          <h2 style={{ margin: 0, fontSize: 18, fontWeight: 660 }}>Settings, MCP &amp; Workspace</h2>
          <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
            MCP config, tenant API keys, workspace members, namespaces, plans, device pairing &amp; demo seed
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

      {msg && <div className="badge badge-info" style={{ width: "fit-content", padding: "6px 10px" }}>{msg}</div>}

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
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
          <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 10.5, maxHeight: 220, overflowY: "auto" }}>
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
          <div style={{ display: "flex", flexDirection: "column", gap: 5, maxHeight: 160, overflowY: "auto" }}>
            {keys.map((k) => {
              const kid = String(k.id || k.key_id || "");
              return (
                <div key={kid} className="panel" style={{ padding: 7, fontSize: 11, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span className="mono">{String(k.label || kid)}</span>
                  <button
                    className="btn btn-sm btn-danger"
                    onClick={async () => {
                      await api.revokeTenantKey(kid).catch(() => {});
                      load();
                    }}
                  >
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

        {/* System Settings, Namespaces & Plans */}
        <div className="panel" style={{ padding: 14, display: "flex", flexDirection: "column", gap: 8 }}>
          <span className="section-label">System Settings, Namespaces &amp; Plans</span>
          <pre className="mono panel" style={{ margin: 0, padding: 10, fontSize: 10.5, maxHeight: 240, overflowY: "auto" }}>
            {JSON.stringify({ settings, namespaces, plans }, null, 2).slice(0, 2200)}
          </pre>
        </div>
      </div>
    </div>
  );
}
