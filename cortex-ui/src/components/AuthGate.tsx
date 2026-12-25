import { useEffect, useState } from "react";
import { Lock, ShieldCheck } from "lucide-react";
import { api } from "../lib/api";

interface Props {
  onAuthenticated: () => void;
}

export function AuthGate({ onAuthenticated }: Props) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [providers, setProviders] = useState<Array<{ id?: string; name?: string; authorize_url?: string }>>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.oauthProviders()
      .then((res) => setProviders(res.providers || []))
      .catch(() => setProviders([]));
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.passwordLogin(email, password);
      onAuthenticated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      style={{
        width: "100vw",
        height: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background:
          "radial-gradient(circle at 50% 35%, rgba(14,165,233,0.16), transparent 55%), var(--bg-void)",
        padding: 20,
      }}
    >
      <div className="glass-panel" style={{ width: "min(400px, 100%)", padding: 28, display: "flex", flexDirection: "column", gap: 16 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <div className="rail-brand" style={{ marginBottom: 0 }}>
            <ShieldCheck size={20} color="#38bdf8" />
          </div>
          <div>
            <div style={{ fontSize: 16, fontWeight: 680 }}>Super-Cortex Observatory</div>
            <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Tenant-isolated v0.7 memory & telemetry</div>
          </div>
        </div>

        {providers.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {providers.map((p, idx) => (
              <a
                key={p.id || idx}
                className="btn"
                href={p.authorize_url || `/api/managed/oauth/${p.id || "auth0"}/authorize`}
                style={{ justifyContent: "center", padding: "9px 12px" }}
              >
                <Lock size={13} /> Continue with {p.name || p.id || "SSO"}
              </a>
            ))}
          </div>
        )}

        <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span className="section-label">Email</span>
            <input
              className="input"
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>
          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span className="section-label">Password</span>
            <input
              className="input"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          {error && <div style={{ color: "#fca5a5", fontSize: 12 }}>{error}</div>}
          <button className="btn btn-primary" type="submit" disabled={busy} style={{ padding: "9px 12px" }}>
            {busy ? "Signing in…" : "Sign In"}
          </button>
        </form>

        <div style={{ fontSize: 11, color: "var(--text-dim)", textAlign: "center" }}>
          Or return to <a href="/">classic viewer</a>
        </div>
      </div>
    </div>
  );
}
