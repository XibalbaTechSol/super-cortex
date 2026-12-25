// Types aligned with super-cortex MongoDB schema & xibalba-ontology v0.7.0

export type MemoryType = "semantic" | "episodic" | "procedural" | "taxonomic" | "thought";
export type EpistemicClass =
  | "fact"
  | "inference"
  | "assumption"
  | "belief"
  | "goal"
  | "observation"
  | "rule"
  | "decision";
export type LifecycleStatus =
  | "active"
  | "superseded"
  | "contradicted"
  | "quarantined"
  | "forgotten";
export type VisibilityScope = "private" | "namespace" | "tenant" | "shared" | "public";
export type ParaCategory = "project" | "area" | "resource" | "archive";
export type StepKind =
  | "llm"
  | "tool"
  | "memory"
  | "guardrail"
  | "policy"
  | "a2a"
  | "graph"
  | "human_review";

export interface SopTriple {
  subject: string;
  predicate: string;
  object: string;
  confidence?: number;
}

export interface ProviderInfo {
  id: string;
  name: string;
  provider_type: string;
  masked_key?: string;
  has_key: boolean;
  base_url?: string;
  default_model?: string;
  is_active?: boolean;
}

export interface ThoughtItem {
  exchange_id: string;
  session_id: string;
  agent_id: string;
  scope: string;
  prompt_text: string;
  thinking_text: string;
  response_text: string;
  tool_calls: Array<{ name?: string; status?: string; latency_ms?: number }>;
  turn_hash: string;
  para_category: ParaCategory;
  created_at: string;
  ontology_class: "xb:Thought";
  memory_type: "thought";
  epistemic_class: "inference";
  visibility: "private";
}

export interface BitemporalInterval {
  valid_from: string | null;
  valid_until: string | null;
  tx_from: string | null;
  tx_to: string | null;
}

export interface Erc8004Credential {
  registry: string;
  chain_id: number;
  token_id: string;
  binding_state: "BindingVerified" | "BindingPending" | "BindingRevoked";
  binding_status?: string | null;
  verified_at?: string | null;
  nft_owner?: string | null;
  agent_wallet?: string | null;
  source?: string;
}

export interface FleetAgent {
  agent_id: string;
  name: string;
  handle: string;
  did: string | null;
  did_class: "SubjectId" | "LegacyKeyId" | null;
  tenant_id: string;
  deployment_scope: string;
  agent_role: string;
  harness: string;
  liveness_state: "active" | "idle" | "enforcing" | "quarantined" | "unknown";
  asserted_by: string;
  erc8004_identities: Erc8004Credential[];
  memories: number;
  sessions: number;
  last_seen_at?: string | null;
  ontology_version?: string;
}

export interface GraphNode {
  id: string;
  title: string;
  ontology_class: string;
  node_kind: "shared_hub" | "agent_hub" | "scope_hub" | "memory" | "thought" | "telemetry";
  memory_type: MemoryType;
  epistemic_class: EpistemicClass;
  lifecycle_status: LifecycleStatus;
  visibility: VisibilityScope;
  namespace_scope: string;
  scope: string;
  para_category?: ParaCategory;
  para?: { category?: string; confidence?: number; scores?: Record<string, number> };
  triples?: SopTriple[];
  prompt_text?: string;
  thinking_text?: string;
  response_text?: string;
  tool_calls?: Array<{ name?: string; status?: string; latency_ms?: number }>;
  turn_hash?: string;
  exchange_id?: string;
  agent_id?: string | null;
  did?: string | null;
  did_class?: "SubjectId" | "LegacyKeyId" | null;
  erc8004_identities?: Erc8004Credential[];
  erc8004_verified?: boolean;
  liveness_state?: string;
  asserted_by?: string;
  deployment_scope?: string;
  agent_role?: string;
  is_telemetry: boolean;
  untrusted_telemetry?: boolean;
  color: number;
  size: number;
  posConstellation: [number, number, number];
  posStrata: [number, number, number];
  posBitemporal: [number, number, number];
  content: string;
  bitemporal: BitemporalInterval;
  bitemporal_state?: string;
  supersedes_id?: string | null;
  salience?: number | null;
  reinforcement_count?: number;
  content_hash?: string;
  source_origin?: string;
  redaction_status?: string;
  redaction_count?: number;
  trace_id?: string | null;
  span_id?: string | null;
  step_kind?: StepKind | null;
  session_id?: string | null;
  created_at?: string;
}

export interface GraphLink {
  source: string;
  target: string;
  predicate: string;
  edge_type: string;
  confidence: number;
}

export interface GraphV4Response {
  nodes: GraphNode[];
  links: GraphLink[];
  ontology_summary: {
    version: string;
    axes: Record<string, Record<string, number>>;
    para_counts?: Record<string, number>;
    thought_count?: number;
    sop_triple_count?: number;
    total_nodes: number;
    total_links: number;
    telemetry_nodes: number;
    memory_nodes: number;
  };
  agents: FleetAgent[];
  scopes: Array<{ scope_id: string; name: string; scope_type?: string; description?: string }>;
  bounds: {
    valid_min: string | null;
    valid_max: string | null;
    tx_min: string | null;
    tx_max: string | null;
  };
}

export interface OtelTraceSummary {
  trace_id: string;
  root_span_name: string;
  service_name: string;
  agent_id: string;
  scope: string;
  start_time: string;
  end_time: string;
  duration_ms: number;
  span_count: number;
  error_count: number;
  status: "ok" | "error" | "unset";
  step_kinds: Record<string, number>;
  models: string[];
  tokens_in: number;
  tokens_out: number;
  policy_verdict: string;
  telemetry_span_count: number;
  correlated_execution_span_count: number;
  linked_memory_ids: string[];
  has_redaction: boolean;
}

export interface OtelTracesResponse {
  traces: OtelTraceSummary[];
  summary: {
    total_traces: number;
    total_spans: number;
    error_spans: number;
    avg_duration_ms: number;
    step_kind_counts: Record<string, number>;
    linked_memories: number;
  };
  ontology_version: string;
}

export interface OtelSpan {
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  name: string;
  span_name: string;
  service_name: string;
  agent_id: string;
  scope: string;
  session_id: string | null;
  step_kind: StepKind;
  role: string;
  status: "ok" | "error" | "unset";
  start_time: string;
  end_time: string | null;
  start_offset_ms?: number;
  duration_ms: number;
  model: string;
  tokens_in: number;
  tokens_out: number;
  linked_memory_id: string | null;
  correlated_execution_span_id: string | null;
  policy_verdict: string;
  telemetry_class: string;
  untrusted_telemetry: boolean;
  attributes: Record<string, unknown>;
  redacted: boolean;
  source: string;
}

export interface OtelTraceDetailResponse {
  trace_id: string;
  start_time: string;
  duration_ms: number;
  span_count: number;
  spans: OtelSpan[];
  linked_memories: Array<{
    id: string;
    text: string;
    epistemic_class: EpistemicClass;
    memory_type: MemoryType;
    lifecycle_status: LifecycleStatus;
    content_hash: string;
  }>;
  telemetry_notice: string;
  ontology_version: string;
}

export interface OtelLogEntry {
  id: string;
  timestamp: string;
  severity: string;
  service_name: string;
  scope: string;
  trace_id: string;
  body: string;
  attributes: Record<string, unknown>;
  telemetry_class: string;
  untrusted_telemetry: boolean;
  redacted: boolean;
}

export interface TimelineMemoryItem {
  id: string;
  title: string;
  text: string;
  memory_type: MemoryType;
  epistemic_class: EpistemicClass;
  lifecycle_status: LifecycleStatus;
  visibility: VisibilityScope;
  para_category?: ParaCategory;
  scope: string;
  agent_id: string | null;
  content_hash: string;
  supersedes_id: string | null;
  trace_id: string | null;
  source_origin: string;
  is_telemetry: boolean;
  bitemporal: BitemporalInterval;
  bitemporal_state: string;
  created_at: string;
}

export interface TimelineSessionItem {
  session_id: string;
  agent_id?: string;
  scope_id?: string;
  turn_count: number;
  merkle_root?: string;
  first_at?: string;
  last_at?: string;
  started_at?: string;
}

export interface LedgerEventItem {
  id: number;
  event_id?: string;
  prior_hash: string;
  event_hash: string;
  actor?: string;
  transition: string;
  timestamp: string;
}

export interface DensityBucket {
  index: number;
  start: string;
  memories: number;
  sessions: number;
  events: number;
  traces: number;
}

export interface TimelineFeedResponse {
  memories: TimelineMemoryItem[];
  thoughts?: ThoughtItem[];
  sessions: TimelineSessionItem[];
  ledger_events: LedgerEventItem[];
  chain: {
    valid: boolean;
    event_count: number;
    head_hash: string | null;
  };
  strata: {
    namespaces?: Array<{
      namespace: string;
      chain_seq: number;
      chain_head_hash: string;
      merkle_state_root: string;
    }>;
    counts?: Record<string, number>;
  };
  otel_traces: OtelTraceSummary[];
  density_buckets: DensityBucket[];
  bounds: { min_ts: string; max_ts: string };
  ontology_version: string;
}

export interface OntologyOverviewResponse {
  version: string;
  para_counts?: Record<string, number>;
  thought_count?: number;
  sop_relation_count?: number;
  active_provider?: ProviderInfo | null;
  axes: {
    memory_type: Record<string, number>;
    epistemic_class: Record<string, number>;
    lifecycle_status: Record<string, number>;
    visibility: Record<string, number>;
  };
  containment: {
    namespaces: Array<{
      namespace_id: string;
      name: string;
      scope: string;
      bound_agent_id?: string | null;
      workspace_id?: string | null;
    }>;
    memory_shares: Array<{
      shared_memory_id: string | null;
      namespace_id: string | null;
      recipient_id: string;
      recipient_kind: string;
      purpose: string;
      expires_at: string;
      revoked_at?: string | null;
    }>;
    publication_records: unknown[];
  };
  identity: {
    agent_count: number;
    did_class_counts: Record<string, number>;
    erc8004_binding_states: Record<string, number>;
    deployment_scope_counts: Record<string, number>;
    liveness_state_counts: Record<string, number>;
    authority_grant_count: number;
    identity_record_count: number;
    agents: FleetAgent[];
  };
  evidence_vs_telemetry: {
    memory_records: number;
    untrusted_otel_memories: number;
    otel_spans_collection: number;
    signed_ledger_events: number;
    chain_valid: boolean;
  };
}

export interface StatusResponse {
  status: string;
  chain_valid: boolean;
  event_count: number;
  head_hash: string | null;
  actor_did: string;
  scope_count: number;
  agent_count: number;
  profile_id: string;
  memories: number;
  sessions: number;
  entities: number;
  relations: number;
}

export interface AuthState {
  authenticated: boolean;
  tenant_id?: string;
  email?: string;
  display_name?: string;
  auth_required?: boolean;
}

export const MEMORY_TYPES: MemoryType[] = [
  "semantic",
  "episodic",
  "procedural",
  "taxonomic",
  "thought",
];

export const EPISTEMIC_CLASSES: EpistemicClass[] = [
  "fact",
  "inference",
  "assumption",
  "belief",
  "goal",
  "observation",
  "rule",
  "decision",
];

export const LIFECYCLE_STATUSES: LifecycleStatus[] = [
  "active",
  "superseded",
  "contradicted",
  "quarantined",
  "forgotten",
];

export const VISIBILITY_SCOPES: VisibilityScope[] = [
  "private",
  "namespace",
  "tenant",
  "shared",
  "public",
];

export const STEP_KINDS: StepKind[] = [
  "llm",
  "tool",
  "memory",
  "guardrail",
  "policy",
  "a2a",
  "graph",
  "human_review",
];

export const MEMORY_TYPE_COLORS: Record<MemoryType, string> = {
  semantic: "#38bdf8",
  episodic: "#34d399",
  procedural: "#f59e0b",
  taxonomic: "#a78bfa",
  thought: "#f472b6",
};

export const STEP_KIND_COLORS: Record<StepKind, string> = {
  llm: "#a78bfa",
  tool: "#f59e0b",
  memory: "#38bdf8",
  guardrail: "#f43f5e",
  policy: "#2dd4bf",
  a2a: "#818cf8",
  graph: "#64748b",
  human_review: "#fb7185",
};

export const PARA_CATEGORIES: ParaCategory[] = ["project", "area", "resource", "archive"];

export const PARA_COLORS: Record<ParaCategory, string> = {
  project: "#38bdf8",
  area: "#34d399",
  resource: "#a78bfa",
  archive: "#64748b",
};
