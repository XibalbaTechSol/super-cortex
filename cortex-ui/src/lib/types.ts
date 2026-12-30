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
  pos2D?: [number, number, number];
  cluster_id?: string;
  node_type?: string;
  tags?: string[];
  properties?: Record<string, unknown>;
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
  relation_id?: string | null;
  evidence_links?: string[];
}

export function edgeKeyFor(link: Pick<GraphLink, "source" | "predicate" | "target">): string {
  return `${link.source}::${link.predicate}::${link.target}`;
}

export type ShapeKey =
  | "shared_hub"
  | "agent_hub"
  | "scope_hub"
  | "semantic"
  | "episodic"
  | "procedural"
  | "taxonomic"
  | "thought"
  | "telemetry";

export interface ShapeCatalogEntry {
  key: ShapeKey;
  label: string;
  ontologyClass: string;
  geometry: string;
  color: string;
  description: string;
}

export const SHAPE_CATALOG: ShapeCatalogEntry[] = [
  { key: "shared_hub", label: "Shared Fabric", ontologyClass: "xb:MemoryNamespace", geometry: "Icosahedron + Ring", color: "#22d3ee", description: "Central shared knowledge core" },
  { key: "agent_hub", label: "Agent Subject", ontologyClass: "xb:Agent", geometry: "Orb + Identity Ring", color: "#2dd4bf", description: "Durable actor (emerald=ERC-8004, amber=LegacyKey)" },
  { key: "scope_hub", label: "Namespace", ontologyClass: "xb:MemoryNamespace", geometry: "Hex Prism", color: "#6366f1", description: "Scoped containment enclave" },
  { key: "semantic", label: "Semantic", ontologyClass: "xb:SemanticMemory", geometry: "Sphere", color: "#38bdf8", description: "Durable factual knowledge" },
  { key: "episodic", label: "Episodic", ontologyClass: "xb:EpisodicMemory", geometry: "Capsule", color: "#34d399", description: "Events, observations & decisions" },
  { key: "procedural", label: "Procedural", ontologyClass: "xb:ProceduralMemory", geometry: "Pyramid", color: "#f59e0b", description: "Reusable workflows & rules" },
  { key: "taxonomic", label: "Taxonomic", ontologyClass: "xb:TaxonomicMemory", geometry: "Dodecahedron", color: "#a78bfa", description: "Domain terms & schema definitions" },
  { key: "thought", label: "Thought", ontologyClass: "xb:Thought", geometry: "Diamond", color: "#f472b6", description: "Reasoning artifact (not a fact)" },
  { key: "telemetry", label: "OTel Span", ontologyClass: "xb:OtelSpan", geometry: "Wire Cube", color: "#94a3b8", description: "Untrusted telemetry span" },
];

export interface EdgeStyleEntry {
  edgeType: string;
  label: string;
  color: string;
  note: string;
}

export const EDGE_STYLE_CATALOG: EdgeStyleEntry[] = [
  { edgeType: "relation", label: "SOP Relation", color: "#6366f1", note: "Extracted Subject → predicate → Object knowledge triple" },
  { edgeType: "deliberation", label: "Deliberation", color: "#f472b6", note: "Agent reasoning link to xb:Thought artifact" },
  { edgeType: "causal", label: "Causal Chain", color: "#c084fc", note: "Sequential reasoning or event progression" },
  { edgeType: "supersedes", label: "Supersedes", color: "#ef4444", note: "Newer record replaces an older record (history preserved)" },
  { edgeType: "action_sequence", label: "Action Sequence", color: "#38bdf8", note: "Ordered tool invocation sequence within a trace" },
  { edgeType: "correlatesWith", label: "Correlates With", color: "#f59e0b", note: "Links telemetry to signed execution span (correlation != equivalence)" },
  { edgeType: "memoryShare", label: "Memory Share", color: "#10b981", note: "Active expiring xb:MemoryShare cross-tenant grant" },
  { edgeType: "derivedFrom", label: "Derived From", color: "#64748b", note: "Provenance link back to raw source or OTel span" },
  { edgeType: "inNamespace", label: "In Namespace", color: "#475569", note: "Containment membership inside a namespace hub" },
];

export function shapeKeyForNode(node: GraphNode): ShapeKey {
  if (node.node_kind === "shared_hub") return "shared_hub";
  if (node.node_kind === "agent_hub") return "agent_hub";
  if (node.node_kind === "scope_hub") return "scope_hub";
  if (node.node_kind === "thought") return "thought";
  if (node.is_telemetry) return "telemetry";
  if (node.memory_type === "episodic") return "episodic";
  if (node.memory_type === "procedural") return "procedural";
  if (node.memory_type === "taxonomic") return "taxonomic";
  return "semantic";
}

/**
 * Normalize ANY arbitrary JSON graph (`{ nodes/vertices, links/edges/relations }`)
 * into a full GraphV4Response with deterministic 3D + Supermemory-style 2D cluster coords,
 * unique category shapes, and every arbitrary property preserved under `node.properties`.
 */
export function normalizeArbitraryGraph(raw: unknown): GraphV4Response {
  const obj = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const rawNodes = (Array.isArray(obj.nodes)
    ? obj.nodes
    : Array.isArray(obj.vertices)
      ? obj.vertices
      : []) as Array<Record<string, unknown>>;
  const rawLinks = (Array.isArray(obj.links)
    ? obj.links
    : Array.isArray(obj.edges)
      ? obj.edges
      : Array.isArray(obj.relations)
        ? obj.relations
        : []) as Array<Record<string, unknown>>;

  const golden = 2.399963229728653;
  const mtCycle: MemoryType[] = ["semantic", "episodic", "procedural", "taxonomic", "thought"];
  const mtColors: Record<MemoryType, number> = {
    semantic: 0x38bdf8,
    episodic: 0x34d399,
    procedural: 0xf59e0b,
    taxonomic: 0xa78bfa,
    thought: 0xf472b6,
  };
  const strataY: Record<MemoryType, number> = {
    semantic: 95,
    episodic: 45,
    procedural: -5,
    taxonomic: -55,
    thought: -105,
  };

  // Group into arbitrary categories for 2D clusters
  const groups = new Map<string, GraphNode[]>();
  const nodes: GraphNode[] = rawNodes.map((rn, idx) => {
    const id = String(rn.id ?? rn.node_id ?? rn.key ?? `node_${idx}`);
    const title = String(rn.title ?? rn.label ?? rn.name ?? id);
    const groupKey = String(rn.group ?? rn.category ?? rn.memory_type ?? rn.type ?? rn.node_type ?? rn.scope ?? "general").toLowerCase();
    let memType: MemoryType = mtCycle[idx % mtCycle.length];
    if (groupKey.includes("sem") || groupKey.includes("fact")) memType = "semantic";
    else if (groupKey.includes("epi") || groupKey.includes("event")) memType = "episodic";
    else if (groupKey.includes("proc") || groupKey.includes("rule") || groupKey.includes("tool")) memType = "procedural";
    else if (groupKey.includes("tax") || groupKey.includes("hub") || groupKey.includes("org") || groupKey.includes("class")) memType = "taxonomic";
    else if (groupKey.includes("th") || groupKey.includes("reason") || groupKey.includes("cot")) memType = "thought";

    const isTel = Boolean(rn.is_telemetry || groupKey.includes("otel") || groupKey.includes("span") || groupKey.includes("log"));
    const isThought = !isTel && memType === "thought";
    const nodeKind: GraphNode["node_kind"] = isTel
      ? "telemetry"
      : isThought
        ? "thought"
        : groupKey === "hub" || groupKey === "root"
          ? "shared_hub"
          : groupKey.includes("agent")
            ? "agent_hub"
            : groupKey.includes("namespace") || groupKey.includes("scope")
              ? "scope_hub"
              : "memory";

    const phi = idx * golden;
    const rad = 110 + Math.sqrt(idx + 1) * 34;
    const cx = Number((Math.cos(phi) * rad).toFixed(1));
    const cy = Number((Math.sin(idx * 1.4) * 75).toFixed(1));
    const cz = Number((Math.sin(phi) * rad).toFixed(1));

    const props: Record<string, unknown> = {
      ...(typeof rn.properties === "object" && rn.properties ? (rn.properties as Record<string, unknown>) : {}),
    };
    for (const [k, v] of Object.entries(rn)) {
      if (!["id", "title", "label", "name", "content", "properties", "posConstellation", "posStrata", "posBitemporal", "pos2D"].includes(k)) {
        props[k] = v;
      }
    }

    const node: GraphNode = {
      id,
      title,
      ontology_class: String(rn.ontology_class ?? (isTel ? "xb:OtelSpan" : isThought ? "xb:Thought" : `custom:${groupKey}`)),
      node_kind: nodeKind,
      memory_type: memType,
      epistemic_class: (String(rn.epistemic_class ?? "fact") as EpistemicClass),
      lifecycle_status: (String(rn.lifecycle_status ?? "active") as LifecycleStatus),
      visibility: (String(rn.visibility ?? "tenant") as VisibilityScope),
      namespace_scope: String(rn.namespace_scope ?? groupKey),
      scope: String(rn.scope ?? groupKey),
      node_type: String(rn.node_type ?? rn.type ?? groupKey),
      para_category: (["project", "area", "resource", "archive"].includes(String(rn.para_category))
        ? String(rn.para_category)
        : "resource") as ParaCategory,
      tags: Array.isArray(rn.tags) ? rn.tags.map(String) : [],
      properties: props,
      is_telemetry: isTel,
      color: typeof rn.color === "number" ? rn.color : mtColors[memType],
      size: typeof rn.size === "number" ? rn.size : nodeKind === "shared_hub" ? 14 : 7.5,
      posConstellation: Array.isArray(rn.posConstellation) && rn.posConstellation.length === 3 ? (rn.posConstellation as [number, number, number]) : [cx, cy, cz],
      posStrata: Array.isArray(rn.posStrata) && rn.posStrata.length === 3 ? (rn.posStrata as [number, number, number]) : [cx * 0.8, strataY[memType], cz * 0.8],
      posBitemporal: Array.isArray(rn.posBitemporal) && rn.posBitemporal.length === 3 ? (rn.posBitemporal as [number, number, number]) : [cx * 0.7, cy, (idx / Math.max(rawNodes.length, 1) - 0.5) * 240],
      content: String(rn.content ?? rn.description ?? rn.text ?? JSON.stringify(props)),
      bitemporal: { valid_from: null, valid_until: null, tx_from: null, tx_to: null },
    };
    const arr = groups.get(groupKey) || [];
    arr.push(node);
    groups.set(groupKey, arr);
    return node;
  });

  // Compute non-overlapping circular 2D cluster layout
  const clusters: GraphCluster[] = [];
  const gEntries = Array.from(groups.entries());
  const palette = [0x38bdf8, 0x34d399, 0xf59e0b, 0xa78bfa, 0xf472b6, 0x22d3ee, 0x818cf8];
  const ringR = gEntries.length <= 1 ? 0 : 210 + gEntries.length * 42;
  gEntries.forEach(([gName, members], gi) => {
    const angle = (2 * Math.PI * gi) / Math.max(gEntries.length, 1);
    const gx = Number((Math.cos(angle) * ringR).toFixed(1));
    const gy = Number((Math.sin(angle) * ringR).toFixed(1));
    const radius = Math.max(70, 38 + Math.sqrt(members.length) * 30);
    const color = palette[gi % palette.length];
    members.forEach((m, mi) => {
      const mp = mi * golden;
      const mr = members.length === 1 ? 0 : 18 + Math.sqrt(mi + 1) * 22;
      m.pos2D = [Number((gx + Math.cos(mp) * mr).toFixed(1)), Number((gy + Math.sin(mp) * mr).toFixed(1)), 0];
      m.cluster_id = `cluster_${gName}`;
    });
    clusters.push({
      id: `cluster_${gName}`,
      title: gName.toUpperCase(),
      scope: gName,
      color,
      center: [gx, gy],
      radius,
      count: members.length,
    });
  });

  const ids = new Set(nodes.map((n) => n.id));
  const links: GraphLink[] = rawLinks
    .map((rl) => {
      const src = String(rl.source ?? rl.from ?? rl.subject ?? "");
      const dst = String(rl.target ?? rl.to ?? rl.object ?? "");
      const pred = String(rl.predicate ?? rl.label ?? rl.type ?? "relates_to");
      return {
        source: src,
        target: dst,
        predicate: pred,
        edge_type: String(rl.edge_type ?? (pred === "supersedes" ? "supersedes" : "relation")),
        confidence: typeof rl.confidence === "number" ? rl.confidence : 0.9,
        relation_id: rl.relation_id ? String(rl.relation_id) : undefined,
        evidence_links: Array.isArray(rl.evidence_links) ? rl.evidence_links.map(String) : undefined,
      };
    })
    .filter((lk) => ids.has(lk.source) && ids.has(lk.target) && lk.source !== lk.target);

  return {
    nodes,
    links,
    clusters,
    ontology_summary: {
      version: "arbitrary",
      axes: {},
      total_nodes: nodes.length,
      total_links: links.length,
      telemetry_nodes: nodes.filter((n) => n.is_telemetry).length,
      memory_nodes: nodes.filter((n) => n.node_kind === "memory").length,
    },
    agents: [],
    scopes: gEntries.map(([g]) => ({ scope_id: g, name: g })),
    bounds: { valid_min: null, valid_max: null, tx_min: null, tx_max: null },
  };
}

export interface GraphCluster {
  id: string;
  title: string;
  scope: string;
  color: number | string;
  center: [number, number];
  radius: number;
  count: number;
}

export interface GraphV4Response {
  nodes: GraphNode[];
  links: GraphLink[];
  clusters?: GraphCluster[];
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

export interface OtelServiceStat {
  service_name: string;
  span_count: number;
  latest_at: string;
}

export interface OtelTracesResponse {
  traces: OtelTraceSummary[];
  services?: OtelServiceStat[];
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
