import type {
  FleetAgent,
  GraphV4Response,
  OntologyOverviewResponse,
  OtelLogEntry,
  OtelTraceDetailResponse,
  OtelTracesResponse,
  ProviderInfo,
  SopTriple,
  StatusResponse,
  TimelineFeedResponse,
} from "./types";

export class AuthRequiredError extends Error {
  constructor(message = "Authentication required") {
    super(message);
    this.name = "AuthRequiredError";
  }
}

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
  });
  if (res.status === 401) {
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
  me: () => req<Record<string, unknown>>("/api/managed/me"),
  oauthProviders: () =>
    req<{ providers?: Array<{ id?: string; name?: string; authorize_url?: string }> }>(
      "/api/managed/oauth/providers"
    ),
  passwordLogin: (email: string, password: string) =>
    req<Record<string, unknown>>("/api/managed/auth/password/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  logout: () => req<Record<string, unknown>>("/api/managed/logout", { method: "POST" }),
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
  }) => req<{ logs: OtelLogEntry[]; count: number }>(`/api/otel/logs${qs(params)}`),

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
};
