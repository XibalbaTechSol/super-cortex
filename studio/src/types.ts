// Fixture data contract for the Studio prototype.
//
// Every shape below mirrors a MongoDB collection declared in
// src/super_cortex/mongo/schema.py, so swapping fixtures for the real
// Starlette API later is a data-source change, not a UI rewrite.
// Collection mapping is documented per-type and in studio/README.md.

/** → Mongo collection `memories` (+ `memory_sources` for `quote`). */
export interface MemoryNode {
  id: string;
  kind: 'memory';
  label: string;
  scope: string; // namespace_id
  memoryType: 'fact' | 'decision' | 'episodic' | 'procedural' | 'preference';
  epistemicClass: 'confirmed' | 'reported' | 'inferred';
  lifecycleStatus: 'active' | 'superseded' | 'contradicted' | 'tombstoned';
  salience: number; // 0..1
  validFrom: string; // ISO date
  validTo: string | null;
  supersededBy: string | null;
  quote: string; // verbatim source quote (memory_sources.quote)
  createdAt: string;
  contentHash: string;
}

/** → Mongo collection `entities`. */
export interface EntityNode {
  id: string;
  kind: 'entity' | 'agent' | 'tool' | 'model';
  label: string;
  scope: string;
  entityType: string;
  salience: number;
  validFrom: string;
  validTo: string | null;
  supersededBy: null;
  quote: string;
  createdAt: string;
  contentHash: string;
  memoryType?: undefined;
  epistemicClass?: undefined;
  lifecycleStatus?: undefined;
}

export type GraphNode = MemoryNode | EntityNode;

/** → Mongo collection `relations`. */
export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  label: string;
  kind: 'mentions' | 'relates' | 'calls' | 'supersedes' | 'contradicts' | 'created';
}

/** Node plus layout/degree fields computed client-side for rendering. */
export type PositionedNode = GraphNode & {
  x: number;
  y: number;
  degree: number;
};

/** → Mongo collection `spans`. `kind` follows OTEL GenAI / OpenInference semantics. */
export type SpanKind = 'agent' | 'llm' | 'tool' | 'retrieval' | 'internal';

export interface Span {
  id: string;
  traceId: string;
  parentId: string | null;
  name: string;
  kind: SpanKind;
  service: string;
  startOffsetMs: number;
  durationMs: number;
  status: 'ok' | 'error';
  attributes: Record<string, string>;
  tokensIn?: number;
  tokensOut?: number;
  costUsd?: number;
  model?: string;
  toolName?: string;
  /** Memory ids this span created or consumed (span ↔ memory link). */
  memoryIds: string[];
}

/** Derived from `spans` grouped by trace_id (future: GET /api/traces). */
export interface TraceSummary {
  id: string;
  rootName: string;
  agent: string;
  service: string;
  startedAt: string;
  durationMs: number;
  spanCount: number;
  errorCount: number;
  tokensIn: number;
  tokensOut: number;
  costUsd: number;
  spans: Span[];
}

/** → OTLP log records ingested at POST /v1/logs (stored as span events / memories meta). */
export interface LogRecord {
  id: string;
  ts: string;
  level: 'info' | 'warn' | 'error' | 'debug';
  service: string;
  message: string;
  traceId: string;
  spanId: string;
}

/** → POST /v1/metrics (not yet a backend route — designed here, added in wiring phase). */
export interface MetricSeries {
  id: string;
  label: string;
  unit: string;
  points: number[];
  current: string;
  deltaPct: number;
}

/** → Mongo collections `agent_sessions` + `turns` / `exchanges`. */
export interface SessionTurn {
  index: number;
  role: 'user' | 'assistant' | 'tool';
  text: string;
  offsetMin: number;
  memoryIds: string[];
  spanIds: string[];
}

export interface AgentSession {
  id: string;
  agent: string;
  title: string;
  startedAt: string;
  durationMin: number;
  traceId: string;
  turns: SessionTurn[];
}

/** → Mongo collections `events` + `namespace_heads` (hash-chained ledger). */
export interface AuditEvent {
  seq: number;
  namespace: string;
  type: 'remember' | 'contradict' | 'supersede' | 'forget' | 'link_entities' | 'otlp_ingest';
  actor: string;
  time: string;
  eventHash: string;
  verified: boolean;
}

export interface Dataset {
  nodes: GraphNode[];
  edges: GraphEdge[];
  traces: TraceSummary[];
  logs: LogRecord[];
  metrics: MetricSeries[];
  sessions: AgentSession[];
  auditEvents: AuditEvent[];
  namespaces: string[];
  agents: string[];
}
