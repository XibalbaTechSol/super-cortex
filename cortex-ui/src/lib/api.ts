import type {
  FleetAgent,
  GraphV4Response,
  OntologyOverviewResponse,
  OtelLogEntry,
  OtelServiceStat,
  OtelTraceDetailResponse,
  OtelTracesResponse,
  ProviderInfo,
  SopTriple,
  StatusResponse,
  TimelineFeedResponse,
} from "./types";
import { apiUrl, CORTEX_API_URL } from "./config";

export { CORTEX_API_URL, apiUrl } from "./config";

export interface MeResponse {
  authenticated?: boolean;
  require_auth?: boolean;
  tenant_id?: string;
  account?: Record<string, unknown> | null;
  entitlement?: Record<string, unknown>;
  usage?: Record<string, unknown>;
  csrf_token?: string;
  [key: string]: unknown;
}

export interface OAuthProvidersResponse {
  google?: boolean;
  github?: boolean;
  auth0?: boolean;
  providers?: Array<{ id?: string; name?: string; broker?: string; authorize_url?: string }>;
}

export class AuthRequiredError extends Error {
  constructor(message = "Authentication required") {
    super(message);
    this.name = "AuthRequiredError";
  }
}

// In-memory session token fallback for cross-site deployments where browsers
// reject third-party SameSite=None cookies (e.g. *.onrender.com hosts are
// separate sites under the PSL). Never persisted to web storage.
let memorySessionToken: string | null = null;

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const authHeader: Record<string, string> = memorySessionToken
    ? { Authorization: `Bearer ${memorySessionToken}` }
    : {};
  const res = await fetch(apiUrl(url), {
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...authHeader,
      ...(init?.headers ?? {}),
    },
    ...init,
  });
  if (res.status === 401) {
    memorySessionToken = null;
    throw new AuthRequiredError();
  }
  if (!res.ok) {
    const text = await res.text().catch(() => res.statusText);
    throw new Error(`HTTP ${res.status}: ${text.slice(0, 240)}`);
  }
  return (await res.json()) as T;
}

function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") {
      sp.set(k, String(v));
    }
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const api = {
  acceptSessionToken: (token: string | null) => {
    memorySessionToken = token && token.trim() ? token.trim() : null;
  },
  clearSessionToken: () => {
    memorySessionToken = null;
  },
  me: () => req<MeResponse>("/api/managed/me"),
  oauthProviders: () => req<OAuthProvidersResponse>("/api/managed/oauth/providers"),
  // Auth0 Universal Login (authorization-code + PKCE, backend-mediated; parity with integrity-console).
  auth0AuthorizeUrl: (provider: "google" | "github" | "auth0", returnPath = "/auth"): string => {
    const cleanReturn = returnPath.startsWith("/") ? returnPath : `/${returnPath}`;
    const redirectTo = encodeURIComponent(`${window.location.origin}${cleanReturn}`);
    return `${apiUrl(`/api/managed/oauth/${provider}/authorize`)}?redirect_to=${redirectTo}`;
  },
  completeAuth0Code: (code: string, state: string) =>
    req<MeResponse>("/api/managed/auth/auth0/session", {
      method: "POST",
      body: JSON.stringify({ code, state }),
    }),
  passwordLogin: (email: string, password: string) =>
    req<Record<string, unknown>>("/api/managed/auth/password/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  logout: async () => {
    memorySessionToken = null;
    return req<Record<string, unknown>>("/api/managed/logout", { method: "POST" });
  },
  status: () => req<StatusResponse>("/api/status"),
  scopes: () =>
    req<{ scopes: Array<{ scope_id: string; name: string; scope_type?: string }> }>("/api/scopes"),
  agents: () =>
    req<{ agents: FleetAgent[]; ontology_version?: string; tenant_id?: string }>("/api/agents"),

  graphV4: (params: {
    scope?: string;
    memory_type?: string;
    epistemic_class?: string;
    lifecycle_status?: string;
    visibility?: string;
    para?: string;
    valid_at?: string;
    tx_at?: string;
    include_telemetry?: boolean;
    include_thoughts?: boolean;
    limit?: number;
  }) => req<GraphV4Response>(`/api/v4/graph${qs(params)}`),

  actionManifold: (namespace?: string) =>
    req<{
      points?: Array<{ id?: string; node_id?: string; coords?: number[]; x?: number; y?: number; z?: number }>;
      nodes?: Array<{ id?: string; x?: number; y?: number; z?: number; pos3D?: number[] }>;
    }>(`/api/v3/action-manifold${qs({ namespace })}`),

  otelTraces: (params: {
    scope?: string;
    agent_id?: string;
    service?: string;
    step_kind?: string;
    status?: string;
    q?: string;
    limit?: number;
  }) => req<OtelTracesResponse>(`/api/otel/traces${qs(params)}`),

  otelTraceDetail: (traceId: string) =>
    req<OtelTraceDetailResponse>(`/api/otel/traces/${encodeURIComponent(traceId)}`),

  otelLogs: (params: {
    trace_id?: string;
    severity?: string;
    service?: string;
    scope?: string;
    q?: string;
    limit?: number;
  }) => req<{ logs: OtelLogEntry[]; count: number; services?: OtelServiceStat[] }>(`/api/otel/logs${qs(params)}`),

  sendSampleOtelTrace: async (scope = "shared") => {
    const nowNs = BigInt(Date.now()) * 1_000_000n;
    const randHex = (len: number) =>
      Array.from(crypto.getRandomValues(new Uint8Array(Math.ceil(len / 2))))
        .map((b) => b.toString(16).padStart(2, "0"))
        .join("")
        .slice(0, len);
    const traceId = randHex(32);
    const rootId = randHex(16);
    const llmId = randHex(16);
    const memId = randHex(16);
    const toolId = randHex(16);
    const polId = randHex(16);
    const s = (offsetMs: number) => String(nowNs + BigInt(offsetMs) * 1_000_000n);
    const payload = {
      resourceSpans: [
        {
          resource: {
            attributes: [
              { key: "service.name", value: { stringValue: "cortex-observatory-agent" } },
              { key: "cortex.scope", value: { stringValue: scope } },
            ],
          },
          scopeSpans: [
            {
              scope: { name: "super-cortex.sample" },
              spans: [
                {
                  traceId,
                  spanId: rootId,
                  name: "invoke_agent: synthesize_brief",
                  startTimeUnixNano: s(0),
                  endTimeUnixNano: s(820),
                  status: { code: 1, message: "OK" },
                  attributes: [
                    { key: "gen_ai.operation.name", value: { stringValue: "invoke_agent" } },
                    { key: "gen_ai.prompt.preview", value: { stringValue: "Summarize active v0.7 memory constraints" } },
                  ],
                },
                {
                  traceId,
                  spanId: llmId,
                  parentSpanId: rootId,
                  name: "chat: claude-sonnet-4",
                  startTimeUnixNano: s(40),
                  endTimeUnixNano: s(390),
                  status: { code: 1, message: "OK" },
                  attributes: [
                    { key: "gen_ai.operation.name", value: { stringValue: "chat" } },
                    { key: "gen_ai.request.model", value: { stringValue: "claude-sonnet-4" } },
                    { key: "gen_ai.usage.input_tokens", value: { intValue: 1280 } },
                    { key: "gen_ai.usage.output_tokens", value: { intValue: 342 } },
                  ],
                },
                {
                  traceId,
                  spanId: memId,
                  parentSpanId: rootId,
                  name: "memory.retrieve: v0.7 ontology",
                  startTimeUnixNano: s(405),
                  endTimeUnixNano: s(490),
                  status: { code: 1, message: "OK" },
                  attributes: [
                    { key: "cortex.step_kind", value: { stringValue: "memory" } },
                    { key: "memory.top_k", value: { intValue: 6 } },
                  ],
                },
                {
                  traceId,
                  spanId: toolId,
                  parentSpanId: rootId,
                  name: "tool.verify_shacl_shape",
                  startTimeUnixNano: s(510),
                  endTimeUnixNano: s(690),
                  status: { code: 1, message: "OK" },
                  attributes: [
                    { key: "gen_ai.operation.name", value: { stringValue: "execute_tool" } },
                    { key: "gen_ai.tool.name", value: { stringValue: "verify_shacl_shape" } },
                    { key: "tool.target", value: { stringValue: "memory-record.shacl.ttl" } },
                  ],
                },
                {
                  traceId,
                  spanId: polId,
                  parentSpanId: toolId,
                  name: "policy.evaluate_path",
                  startTimeUnixNano: s(700),
                  endTimeUnixNano: s(795),
                  status: { code: 1, message: "OK" },
                  attributes: [
                    { key: "cortex.step_kind", value: { stringValue: "policy" } },
                    { key: "cortex.policy_verdict", value: { stringValue: "ALLOW" } },
                  ],
                },
              ],
            },
          ],
        },
      ],
    };
    return req<Record<string, unknown>>("/v1/traces", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  timelineFeed: (params: {
    scope?: string;
    valid_at?: string;
    tx_at?: string;
    memory_type?: string;
    epistemic_class?: string;
    lifecycle_status?: string;
    limit?: number;
  }) => req<TimelineFeedResponse>(`/api/timeline/feed${qs(params)}`),

  sessionDetail: (sessionId: string) =>
    req<{
      session_id: string;
      merkle_root: string;
      turn_count: number;
      turns: Array<{
        turn_index?: number;
        exchange_id?: string;
        prompt_text?: string;
        thinking_text?: string;
        response_text?: string;
        tool_calls?: Array<{ name?: string; status?: string; latency_ms?: number }>;
        turn_hash?: string;
        created_at?: string;
      }>;
    }>(`/api/sessions/${encodeURIComponent(sessionId)}`),

  sessionProof: (sessionId: string, turnIndex = 0) =>
    req<Record<string, unknown>>(
      `/api/sessions/${encodeURIComponent(sessionId)}/proof${qs({ turn_index: turnIndex })}`
    ),

  ontologyOverview: () => req<OntologyOverviewResponse>("/api/ontology/overview"),

  memories: (params: { scope?: string; epistemic?: string; q?: string; limit?: number }) =>
    req<{ memories: Array<Record<string, unknown>>; count: number }>(`/api/memories${qs(params)}`),

  remember: (body: {
    text: string;
    scope: string;
    epistemic_class: string;
    memory_type: string;
    visibility: string;
    title?: string;
  }) =>
    req<Record<string, unknown>>("/api/remember", {
      method: "POST",
      body: JSON.stringify({
        text: body.text,
        scope: body.scope,
        epistemic_class: body.epistemic_class,
        metadata: {
          title: body.title || undefined,
          memory_type: body.memory_type,
          visibility: body.visibility,
        },
      }),
    }),

  forgetMemory: (memoryId: string) =>
    req<Record<string, unknown>>(`/api/memories/${encodeURIComponent(memoryId)}`, {
      method: "DELETE",
    }),

  contradictions: () =>
    req<{
      count: number;
      status: string;
      contradictions: Array<Record<string, unknown>>;
    }>("/api/contradictions?limit=50"),

  // Inference: Providers, SOP, PARA, GraphRAG, Synthesis, Link Discovery & Context Injection
  providers: () => req<{ providers: ProviderInfo[] }>("/api/providers"),
  saveProvider: (body: {
    id?: string;
    name: string;
    provider_type: string;
    api_key?: string;
    base_url?: string;
    default_model?: string;
    is_active?: boolean;
  }) => req<Record<string, unknown>>("/api/providers", { method: "POST", body: JSON.stringify(body) }),
  activateProvider: (providerId: string) =>
    req<Record<string, unknown>>(`/api/providers/${encodeURIComponent(providerId)}/activate`, {
      method: "POST",
    }),
  testProvider: (body: { provider_id?: string; api_key?: string; base_url?: string; provider_type?: string; model?: string }) =>
    req<Record<string, unknown>>("/api/providers/test", { method: "POST", body: JSON.stringify(body) }),

  extractTriples: (text: string) =>
    req<{ text: string; triples: SopTriple[]; count: number; elapsed_ms: number }>("/api/triples/extract", {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  backfillTriples: () =>
    req<{ status: string; updated_memories: number; new_relations: number }>("/api/triples/backfill", {
      method: "POST",
    }),

  graphSynthesize: (scope: string, focus = "", providerId?: string) =>
    req<Record<string, unknown>>("/api/graph/operations/synthesize", {
      method: "POST",
      body: JSON.stringify({ scope, focus, provider_id: providerId || undefined }),
    }),
  graphDiscoverLinks: (scope: string, providerId?: string) =>
    req<{
      suggested_links?: SopTriple[];
      links?: SopTriple[];
      summary?: string;
      error?: string;
    }>("/api/graph/operations/discover-links", {
      method: "POST",
      body: JSON.stringify({ scope, provider_id: providerId || undefined }),
    }),
  graphCommitLinks: (links: SopTriple[]) =>
    req<{ status: string; created_relations: number }>("/api/graph/operations/commit-links", {
      method: "POST",
      body: JSON.stringify({ links }),
    }),
  graphQuery: (query: string, scope = "all", providerId?: string) =>
    req<Record<string, unknown>>("/api/graph/operations/query", {
      method: "POST",
      body: JSON.stringify({ query, scope, provider_id: providerId || undefined }),
    }),
  graphAgentChat: (message: string, scope = "all", history: Array<{ role: string; content: string }> = []) =>
    req<Record<string, unknown>>("/api/graph/agent/chat", {
      method: "POST",
      body: JSON.stringify({ message, scope, history }),
    }),
  contextInject: (scope = "shared", q = "") =>
    req<{
      scope: string;
      elapsed_ms: number;
      rules_count: number;
      triples_count: number;
      memories_count: number;
      estimated_tokens: number;
      context_markdown: string;
    }>(`/api/context/inject${qs({ scope, q })}`),
  recordThought: (body: {
    thought_text: string;
    prompt_context?: string;
    agent_id?: string;
    session_id?: string;
    scope?: string;
  }) =>
    req<Record<string, unknown>>("/api/thoughts", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // --- Full Feature Parity Endpoints ---
  // Graph nodes, relations, lenses, causal chains & JTMS
  createNode: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/nodes", { method: "POST", body: JSON.stringify(body) }),
  updateNode: (nodeId: string, body: Record<string, unknown>) =>
    req<Record<string, unknown>>(`/api/nodes/${encodeURIComponent(nodeId)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  deleteNode: (nodeId: string) =>
    req<Record<string, unknown>>(`/api/nodes/${encodeURIComponent(nodeId)}`, { method: "DELETE" }),
  createRelation: (body: { subject: string; predicate: string; object: string; confidence?: number }) =>
    req<Record<string, unknown>>("/api/relations", { method: "POST", body: JSON.stringify(body) }),
  deleteRelation: (relationId: string) =>
    req<Record<string, unknown>>(`/api/relations/${encodeURIComponent(relationId)}`, { method: "DELETE" }),
  v3GraphLens: (lens: string, namespace = "shared", limit = 250) =>
    req<Record<string, unknown>>(`/api/v3/graph/lens${qs({ lens, namespace, limit })}`),
  causalChains: (limit = 12) =>
    req<Record<string, unknown>>(`/api/causal/chains${qs({ limit })}`),
  causalTrace: (body: { mode: string; source_id?: string; target_id?: string; max_depth?: number }) =>
    req<Record<string, unknown>>("/api/causal/trace", { method: "POST", body: JSON.stringify(body) }),
  tmsJustification: (memoryId: string) =>
    req<Record<string, unknown>>(`/api/tms/justification${qs({ memory_id: memoryId })}`),
  tmsInvalidate: (rootId: string, action = "contradicted", applyUpdates = false) =>
    req<Record<string, unknown>>("/api/tms/invalidate", {
      method: "POST",
      body: JSON.stringify({ root_id: rootId, action, apply_updates: applyUpdates }),
    }),

  // Timeline & Sessions parity
  actions: (params: { session_id?: string; scope_id?: string; limit?: number }) =>
    req<{ action_count: number; actions: Array<Record<string, unknown>> }>(`/api/actions${qs(params)}`),
  sessionRebuild: (sessionId: string) =>
    req<Record<string, unknown>>(`/api/sessions/${encodeURIComponent(sessionId)}/rebuild`),
  sessionCausal: (sessionId: string) =>
    req<Record<string, unknown>>(`/api/sessions/${encodeURIComponent(sessionId)}/causal`),
  importLocalSessions: () =>
    req<Record<string, unknown>>("/api/sessions/import", { method: "POST" }),

  // Ontology, Agents, Scopes, Profile, Contradictions & Demo
  registerAgent: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/agents", { method: "POST", body: JSON.stringify(body) }),
  createScope: (body: { scope_id: string; name: string; scope_type?: string; agent_id?: string; description?: string }) =>
    req<Record<string, unknown>>("/api/scopes", { method: "POST", body: JSON.stringify(body) }),
  profile: (namespace?: string) =>
    req<Record<string, unknown>>(`/api/profile${qs({ namespace })}`),
  resolveContradiction: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/contradictions/resolve", { method: "POST", body: JSON.stringify(body) }),
  demoSeed: () =>
    req<Record<string, unknown>>("/api/demo/seed", { method: "POST" }),

  // Providers, Chat, GraphRAG, Spectral, Zep & Path Governance
  deleteProvider: (providerId: string) =>
    req<Record<string, unknown>>(`/api/providers/${encodeURIComponent(providerId)}`, { method: "DELETE" }),
  chat: (message: string, scope = "all", history: Array<{ role: string; content: string }> = []) =>
    req<Record<string, unknown>>("/api/chat", {
      method: "POST",
      body: JSON.stringify({ message, scope, history }),
    }),
  graphAgentPatterns: (scope = "all", q = "") =>
    req<Record<string, unknown>>(`/api/graph/agent/patterns${qs({ scope, q })}`),
  graphragCommunities: () =>
    req<Record<string, unknown>>("/api/graphrag/communities"),
  graphragQuery: (query: string, scope = "all") =>
    req<Record<string, unknown>>("/api/graphrag/query", {
      method: "POST",
      body: JSON.stringify({ query, scope }),
    }),
  v3SpectralReason: (namespace = "shared") =>
    req<Record<string, unknown>>(`/api/v3/spectral/reason${qs({ namespace })}`),
  v3ZepSearch: (query: string, namespace = "shared", top_k = 10) =>
    req<Record<string, unknown>>("/api/v3/zep/search", {
      method: "POST",
      body: JSON.stringify({ query, namespace, top_k }),
    }),
  v3EvaluatePath: (body: { agent_id: string; partial_path: Array<Record<string, unknown>>; proposed_action: Record<string, unknown>; scope?: string }) =>
    req<Record<string, unknown>>("/api/v3/governance/evaluate-path", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  // Connectors Hub
  connectors: () => req<Record<string, unknown>>("/api/connectors"),
  connectorsHistory: () => req<Record<string, unknown>>("/api/connectors/history"),
  ingestUrl: (url: string, scope = "shared") =>
    req<Record<string, unknown>>("/api/connectors/url", {
      method: "POST",
      body: JSON.stringify({ url, scope }),
    }),
  ingestCsv: (csv_text: string, scope = "shared", title = "CSV Import") =>
    req<Record<string, unknown>>("/api/connectors/csv", {
      method: "POST",
      body: JSON.stringify({ csv_text, content: csv_text, scope, title }),
    }),
  ingestTriples: (triples_text: string, scope = "shared") =>
    req<Record<string, unknown>>("/api/connectors/triples", {
      method: "POST",
      body: JSON.stringify({ text: triples_text, triples_text, scope }),
    }),
  ingestFhir: (bundle: Record<string, unknown>, scope = "shared") =>
    req<Record<string, unknown>>("/api/connectors/fhir", {
      method: "POST",
      body: JSON.stringify({ bundle, scope }),
    }),
  ingestGitTree: (repo_path: string, scope = "shared") =>
    req<Record<string, unknown>>("/api/connectors/git-tree", {
      method: "POST",
      body: JSON.stringify({ repo_path, scope }),
    }),
  githubRepos: () => req<Record<string, unknown>>("/api/connectors/github/repos"),
  githubSync: (repo: string, scope = "shared") =>
    req<Record<string, unknown>>("/api/connectors/github/repo", {
      method: "POST",
      body: JSON.stringify({ repo, scope }),
    }),
  googleFiles: (q = "") =>
    req<Record<string, unknown>>(`/api/connectors/google-workspace/files${qs({ q })}`),
  literatureSearch: (q: string) =>
    req<Record<string, unknown>>(`/api/connectors/literature/search${qs({ q })}`),
  literatureIngest: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/connectors/literature", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  publicDatasetsCatalog: () => req<Record<string, unknown>>("/api/connectors/public-datasets/catalog"),
  publicDatasetsIngest: (dataset_id: string, scope = "shared") =>
    req<Record<string, unknown>>("/api/connectors/public-datasets/ingest", {
      method: "POST",
      body: JSON.stringify({ dataset_id, scope }),
    }),

  // Governance, Mechanistic Workflows, Audit, Legal Holds, ZKP & Analytics
  workflowsCatalog: () => req<Record<string, unknown>>("/api/workflows/catalog"),
  workflowsRun: (workflow_id: string, scope = "all", params: Record<string, unknown> = {}) =>
    req<Record<string, unknown>>("/api/workflows/run", {
      method: "POST",
      body: JSON.stringify({ workflow_id, scope, ...params }),
    }),
  workflowsAblate: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/workflows/ablate", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  workflowsRuns: (scope?: string, limit = 30) =>
    req<Record<string, unknown>>(`/api/workflows/runs${qs({ scope, limit })}`),
  workflowsSaveDef: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/workflows/definitions", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  workflowsDeleteDef: (workflowId: string) =>
    req<Record<string, unknown>>(`/api/workflows/definitions/${encodeURIComponent(workflowId)}`, {
      method: "DELETE",
    }),
  workflowsBind: (workflowId: string, bound_scopes: string[], enforcement_mode = "escalate") =>
    req<Record<string, unknown>>(`/api/workflows/definitions/${encodeURIComponent(workflowId)}/bind`, {
      method: "POST",
      body: JSON.stringify({ bound_scopes, enforcement_mode }),
    }),
  submitHitlFeedback: (body: { run_id: string; verdict: string; reviewer: string; note: string }) =>
    req<Record<string, unknown>>("/api/feedback", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  audit: () => req<Record<string, unknown>>("/api/audit"),
  legalHolds: (namespace?: string) =>
    req<Record<string, unknown>>(`/api/v2/legal-holds${qs({ namespace })}`),
  createLegalHold: (body: { namespace: string; reason: string; actor?: string }) =>
    req<Record<string, unknown>>("/api/v2/legal-holds", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  spotCheck: (body: { memory_id?: string; index?: number; nonce?: string; scope?: string }) =>
    req<Record<string, unknown>>("/api/spot-check", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  complianceExport: (scope?: string) =>
    req<Record<string, unknown>>(`/api/compliance/export${qs({ scope })}`),
  zkpCreateProof: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/zkp/proof", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  zkpVerifyProof: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/zkp/verify", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  cryptoSuites: () => req<Record<string, unknown>>("/api/crypto/suites"),
  analyticsSummary: () => req<Record<string, unknown>>("/api/analytics/summary"),
  analyticsCommunities: () => req<Record<string, unknown>>("/api/analytics/communities"),
  analyticsCentrality: () => req<Record<string, unknown>>("/api/analytics/centrality"),
  analyticsSpectral: () => req<Record<string, unknown>>("/api/analytics/spectral"),

  // Workspace, Tenant Keys, MCP, Settings & Pairing
  mcpConfig: () => req<Record<string, unknown>>("/api/mcp-config"),
  tenantKeys: () => req<Record<string, unknown>>("/api/tenants/keys"),
  createTenantKey: (body: { label: string; scopes: string[]; rate_limit_rpm?: number }) =>
    req<Record<string, unknown>>("/api/tenants/keys", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  revokeTenantKey: (keyId: string) =>
    req<Record<string, unknown>>(`/api/tenants/keys/${encodeURIComponent(keyId)}`, {
      method: "DELETE",
    }),
  workspaceMembers: () => req<Record<string, unknown>>("/api/workspace/members"),
  workspaceInvite: (email: string, role = "member") =>
    req<Record<string, unknown>>("/api/workspace/invite", {
      method: "POST",
      body: JSON.stringify({ email, role }),
    }),
  settings: () => req<Record<string, unknown>>("/api/settings"),
  saveSettings: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/settings", { method: "POST", body: JSON.stringify(body) }),
  layoutParams: () => req<{ config: Record<string, unknown> }>("/api/config/layout-params"),
  saveLayoutParams: (config: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/config/layout-params", {
      method: "POST",
      body: JSON.stringify({ config }),
    }),
  canvasProfile: () => req<Record<string, unknown>>("/api/config/canvas-profile"),
  saveCanvasProfile: (body: Record<string, unknown>) =>
    req<Record<string, unknown>>("/api/config/canvas-profile", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  namespaces: () => req<Record<string, unknown>>("/api/namespaces"),
  managedPlans: () => req<Record<string, unknown>>("/api/managed/plans"),
  devicePairRequest: (body: { device_name?: string; client_type?: string }) =>
    req<Record<string, unknown>>("/api/managed/device/pair/request", {
      method: "POST",
      body: JSON.stringify(body),
    }),
};
