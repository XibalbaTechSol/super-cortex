import { useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Lock, Mail, ShieldCheck } from "lucide-react";
import { api, type OAuthProvidersResponse } from "../lib/api";

interface Props {
  onAuthenticated: () => void;
  onCancel?: () => void;
}

export function AuthGate({ onAuthenticated, onCancel }: Props) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showLocalForm, setShowLocalForm] = useState(false);
  const [oauthState, setOauthState] = useState<OAuthProvidersResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.oauthProviders()
      .then((res) => setOauthState(res))
      .catch(() => setOauthState(null));
  }, []);

  useEffect(() => {
    // Auth0 callback completion (mirrors integrity-console/console/src/pages/AuthPage.tsx):
    // backend sets the HttpOnly session cookie server-side and redirects back with ?auth0=complete.
    // On cross-site deployments (*.onrender.com PSL boundary), the backend also returns the
    // session token in the URL fragment; store it in memory only and strip it from the URL.
    const params = new URLSearchParams(window.location.search);
    const fragmentToken = new URLSearchParams(window.location.hash.slice(1)).get("token");
    const hasComplete = params.get("auth0") === "complete";
    const hasError = Boolean(params.get("auth0_error") || params.get("oauth_error") || params.get("error"));
    const code = params.get("code");
    const state = params.get("state");

    if (!hasComplete && !hasError && !(code && state) && !fragmentToken) return;

    if (fragmentToken) {
      api.acceptSessionToken(fragmentToken);
    }

    window.history.replaceState(null, "", window.location.pathname || "/");

    if (hasError) {
      setError("Auth0 sign-in did not complete. Please try again.");
      return;
    }

    if (code && state) {
      setBusy(true);
      setError(null);
      api.completeAuth0Code(code, state)
        .then(() => onAuthenticated())
        .catch((err) => setError(err instanceof Error ? err.message : "Auth0 code exchange failed."))
        .finally(() => setBusy(false));
      return;
    }

    if (hasComplete) {
      setBusy(true);
      setError(null);
      api.me()
        .then((me) => {
          if (me.authenticated) {
            onAuthenticated();
          } else {
            setError(
              "Auth0 sign-in completed, but the session cookie was not accepted. Check deployment SameSite/CORS cookie settings."
            );
          }
        })
        .catch(() => {
          setError("Unable to verify session after Auth0 redirect. Please try again.");
        })
        .finally(() => setBusy(false));
    }
  }, [onAuthenticated]);

  const startOAuth = (provider: "google" | "github" | "auth0") => {
    setError(null);
    setBusy(true);
    window.location.href = api.auth0AuthorizeUrl(provider, "/auth");
  };

  const submitLocal = async (e: React.FormEvent) => {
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

  const auth0Configured = oauthState === null ? true : oauthState.auth0 !== false;
  const googleEnabled = oauthState === null ? true : oauthState.google !== false;
  const githubEnabled = oauthState === null ? true : oauthState.github !== false;

  return (
    <div
      style={{
        width: "100vw",
        height: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        background:
          "radial-gradient(circle at 50% 30%, rgba(14,165,233,0.14), transparent 55%), #020408",
        padding: 20,
      }}
    >
      <div
        className="glass-panel"
        style={{
          width: "min(420px, 100%)",
          padding: 26,
          display: "flex",
          flexDirection: "column",
          gap: 14,
          borderRadius: 0,
          border: "1px solid rgba(56, 189, 248, 0.28)",
          background: "#04070c",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div className="rail-brand" style={{ marginBottom: 0, borderRadius: 0 }}>
              <ShieldCheck size={18} color="#38bdf8" />
            </div>
            <div>
              <div className="mono" style={{ fontSize: 13.5, fontWeight: 700, letterSpacing: "0.06em" }}>
                SUPER-CORTEX
              </div>
              <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                Sign in with Auth0 Universal Login · v0.7 Observatory
              </div>
            </div>
          </div>
          {onCancel && (
            <button type="button" className="btn btn-ghost btn-sm" onClick={onCancel}>
              Back
            </button>
          )}
        </div>

        {/* Standard OAuth / Auth0 Universal Login (exact parity with integrity-console AuthPage) */}
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {googleEnabled && (
            <button
              type="button"
              className="btn"
              disabled={busy}
              onClick={() => startOAuth("google")}
              style={{
                width: "100%",
                justifyContent: "center",
                gap: 8,
                padding: "9px 12px",
                borderRadius: 0,
                fontWeight: 600,
              }}
            >
              <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true">
                <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" />
                <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" />
                <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.06H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.94l2.85-2.22.81-.63z" />
                <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.06l3.66 2.84c.87-2.6 3.3-4.52 6.16-4.52z" />
              </svg>
              <span>Continue with Google</span>
            </button>
          )}

          {githubEnabled && (
            <button
              type="button"
              className="btn"
              disabled={busy}
              onClick={() => startOAuth("github")}
              style={{
                width: "100%",
                justifyContent: "center",
                gap: 8,
                padding: "9px 12px",
                borderRadius: 0,
                fontWeight: 600,
              }}
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                <path
                  fillRule="evenodd"
                  clipRule="evenodd"
                  d="M12 2C6.477 2 2 6.484 2 12.017c0 4.425 2.865 8.18 6.839 9.504.5.092.682-.217.682-.483 0-.237-.008-.868-.013-1.703-2.782.605-3.369-1.343-3.369-1.343-.454-1.158-1.11-1.466-1.11-1.466-.908-.62.069-.608.069-.608 1.003.07 1.53 1.032 1.53 1.032.892 1.53 2.341 1.088 2.91.832.092-.647.35-1.088.636-1.338-2.22-.253-4.555-1.113-4.555-4.951 0-1.093.39-1.988 1.029-2.688-.103-.253-.446-1.272.098-2.65 0 0 .84-.27 2.75 1.026A9.564 9.564 0 0112 6.844c.85.004 1.705.115 2.504.337 1.909-1.296 2.747-1.027 2.747-1.027.546 1.379.202 2.398.1 2.651.64.7 1.028 1.595 1.028 2.688 0 3.848-2.339 4.695-4.566 4.943.359.309.678.92.678 1.855 0 1.338-.012 2.419-.012 2.747 0 .268.18.58.688.482A10.019 10.019 0 0022 12.017C22 6.484 17.522 2 12 2z"
                />
              </svg>
              <span>Continue with GitHub</span>
            </button>
          )}

          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            onClick={() => startOAuth("auth0")}
            style={{
              width: "100%",
              justifyContent: "center",
              gap: 8,
              padding: "9px 12px",
              borderRadius: 0,
              fontWeight: 600,
            }}
          >
            <Mail size={14} />
            <span>Continue with Email</span>
          </button>
        </div>

        {!auth0Configured && (
          <div className="badge badge-warn" style={{ whiteSpace: "normal", padding: "6px 8px", fontSize: 11 }}>
            <Lock size={12} /> Auth0 is not configured on this local server. Use local operator sign-in below.
          </div>
        )}

        {error && (
          <div
            role="alert"
            style={{
              color: "#fca5a5",
              fontSize: 11.5,
              padding: "7px 9px",
              border: "1px solid rgba(239,68,68,0.45)",
              background: "rgba(127,29,29,0.22)",
            }}
          >
            {error}
          </div>
        )}

        {/* OR divider + collapsible local operator email/password fallback */}
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <div style={{ flex: 1, height: 1, background: "var(--border-subtle)" }} />
          <span className="mono" style={{ fontSize: 10, color: "var(--text-dim)" }}>OR</span>
          <div style={{ flex: 1, height: 1, background: "var(--border-subtle)" }} />
        </div>

        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={() => setShowLocalForm((v) => !v)}
          style={{ justifyContent: "center", fontSize: 11, color: "var(--text-muted)" }}
        >
          {showLocalForm ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          Local operator email/password
        </button>

        {showLocalForm && (
          <form onSubmit={submitLocal} style={{ display: "flex", flexDirection: "column", gap: 9 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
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
            <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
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
            <button className="btn btn-sm" type="submit" disabled={busy} style={{ padding: "8px 12px" }}>
              {busy ? "Signing in…" : "Sign In (Local)"}
            </button>
          </form>
        )}

        <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", textAlign: "center" }}>
          Authorization-Code + PKCE · HttpOnly session cookie
        </div>
      </div>
    </div>
  );
}
