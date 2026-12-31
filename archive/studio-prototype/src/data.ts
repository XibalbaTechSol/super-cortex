import type {
  AgentSession,
  AuditEvent,
  Dataset,
  GraphEdge,
  GraphNode,
  LogRecord,
  MetricSeries,
  Span,
  TraceSummary,
} from './types';

// Deterministic fixture generator (seeded PRNG) — same graph every load,
// shaped like the Mongo collections in src/super_cortex/mongo/schema.py.
// Scenario coverage: clean agent run, tool-error retry loop, superseded +
// contradicted memories, LLM spans with token/cost accounting.

function mulberry32(seed: number) {
  return () => {
    seed |= 0;
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const rng = mulberry32(20261225);
const pick = <T,>(arr: readonly T[]) => arr[Math.floor(rng() * arr.length)];
const ri = (min: number, max: number) => Math.floor(rng() * (max - min + 1)) + min;
const hash = (i: number) =>
  Array.from({ length: 64 }, () => '0123456789abcdef'[Math.floor(rng() * 16)]).join('') || String(i);
const isoDay = (daysFrom2025: number) => {
  const d = new Date(Date.UTC(2025, 0, 1) + daysFrom2025 * 86400000);
  return d.toISOString().slice(0, 10);
};

export const NAMESPACES = [
  'shared',
  'agent:claude',
  'agent:agy',
  'agent:hermes',
  'agent:codex',
  'xibalba',
] as const;

const AGENTS = ['agent:claude', 'agent:agy', 'agent:hermes', 'agent:codex'] as const;

const ENTITY_SEED: Array<{ label: string; kind: 'entity' | 'agent' | 'tool' | 'model'; type: string }> = [
  { label: 'Jacob Vickers', kind: 'entity', type: 'person' },
  { label: 'Nurse Rachel', kind: 'entity', type: 'person' },
  { label: 'Integrity Protocol', kind: 'entity', type: 'project' },
  { label: 'Xibalba Shield', kind: 'entity', type: 'project' },
  { label: 'Super-Cortex', kind: 'entity', type: 'project' },
  { label: 'MongoDB Atlas', kind: 'entity', type: 'service' },
  { label: 'Render', kind: 'entity', type: 'service' },
  { label: 'Auth0', kind: 'entity', type: 'service' },
  { label: 'StateSMT', kind: 'entity', type: 'concept' },
  { label: 'Bitemporal SOP Graph', kind: 'entity', type: 'concept' },
  { label: 'OTLP Ingestion', kind: 'entity', type: 'concept' },
  { label: 'Policies on Paths', kind: 'entity', type: 'concept' },
  { label: 'provenance.db', kind: 'entity', type: 'file' },
  { label: 'viewer/index.html', kind: 'entity', type: 'file' },
  { label: 'redaction_and_otlp.py', kind: 'entity', type: 'file' },
  { label: 'schema.py', kind: 'entity', type: 'file' },
  { label: 'api.py', kind: 'entity', type: 'file' },
  { label: 'Wisconsin Ops', kind: 'entity', type: 'org' },
  { label: 'agent:claude', kind: 'agent', type: 'agent' },
  { label: 'agent:agy', kind: 'agent', type: 'agent' },
  { label: 'agent:hermes', kind: 'agent', type: 'agent' },
  { label: 'agent:codex', kind: 'agent', type: 'agent' },
  { label: 'shell', kind: 'tool', type: 'tool' },
  { label: 'apply_patch', kind: 'tool', type: 'tool' },
  { label: 'web_search', kind: 'tool', type: 'tool' },
  { label: 'read_file', kind: 'tool', type: 'tool' },
  { label: 'muse-ember-1.1', kind: 'model', type: 'model' },
  { label: 'claude-sonnet-4.5', kind: 'model', type: 'model' },
  { label: 'gemini-2.5-pro', kind: 'model', type: 'model' },
];

const MEMORY_TEMPLATES: Array<{ text: string; type: GraphNode extends never ? never : string }> = [
  { text: 'decided {a} is the only storage backend; SQLite cutover completed 2026-12-24', type: 'decision' },
  { text: '{a} validates every OTLP span against GenAI semantic conventions before ingestion', type: 'fact' },
  { text: '{a} supersedes the legacy viewer once parity checks pass on the deployed host', type: 'decision' },
  { text: 'session extraction must quote the source verbatim or the memory is rejected', type: 'fact' },
  { text: '{a} connects to {b} over OTLP/HTTP with tenant-scoped auth headers', type: 'procedural' },
  { text: 'contradiction invalidation uses valid-time intervals, not wall-clock delete', type: 'fact' },
  { text: '{a} prefers zero-CDN vendored assets for the offline studio build', type: 'preference' },
  { text: 'agent trace ingest from {b} produced a verified causal chain', type: 'episodic' },
  { text: 'every remember event extends the SHA-256 hash chain for its namespace', type: 'fact' },
  { text: '{a} redacts secrets before any span text reaches persistent storage', type: 'procedural' },
  { text: '{\u00a0a} rollout reached the managed pilot deployment without downtime', type: 'episodic' },
  { text: 'salience above 0.8 memories are pinned into prompt context injection', type: 'fact' },
];

function buildGraph(extraMemories = 0): { nodes: GraphNode[]; edges: GraphEdge[] } {
  const nodes: GraphNode[] = [];
  const edges: GraphEdge[] = [];
  const entityIds: string[] = [];

  ENTITY_SEED.forEach((e, i) => {
    const id = `ent-${i}`;
    entityIds.push(id);
    nodes.push({
      id,
      kind: e.kind,
      label: e.label,
      scope: e.kind === 'agent' ? e.label : pick(NAMESPACES),
      entityType: e.type,
      salience: +(0.35 + rng() * 0.65).toFixed(2),
      validFrom: isoDay(ri(0, 300)),
      validTo: null,
      supersededBy: null,
      quote: `"${e.label}" first asserted in a verified session transcript.`,
      createdAt: isoDay(ri(300, 680)),
      contentHash: hash(i),
    });
  });

  const memoryCount = 54 + extraMemories;
  const memoryIds: string[] = [];
  for (let i = 0; i < memoryCount; i++) {
    const id = `mem-${i}`;
    memoryIds.push(id);
    const tpl = pick(MEMORY_TEMPLATES);
    const a = pick(ENTITY_SEED).label;
    const b = pick(ENTITY_SEED).label;
    const text = tpl.text.replace('{a}', a).replace('{b}', b).replace('{\u00a0a}', a);
    const validFrom = isoDay(ri(0, 640));
    const superseded = i > 6 && rng() < 0.14;
    const contradicted = !superseded && rng() < 0.08;
    nodes.push({
      id,
      kind: 'memory',
      label: text.length > 72 ? `${text.slice(0, 72)}…` : text,
      scope: rng() < 0.55 ? 'shared' : pick(NAMESPACES),
      memoryType: tpl.type as GraphNode extends never ? never : 'fact',
      epistemicClass: pick(['confirmed', 'confirmed', 'reported', 'inferred'] as const),
      lifecycleStatus: superseded ? 'superseded' : contradicted ? 'contradicted' : 'active',
      salience: +(0.2 + rng() * 0.8).toFixed(2),
      validFrom,
      validTo: superseded ? isoDay(ri(650, 720)) : null,
      supersededBy: superseded ? `mem-${i + 1}` : null,
      quote: `"${text}" — verbatim quote required by session extraction.`,
      createdAt: isoDay(ri(640, 730)),
      contentHash: hash(1000 + i),
    } as unknown as GraphNode);

    // mentions edges to 2 entities
    const e1 = pick(entityIds);
    edges.push({ id: `e-${edges.length}`, source: id, target: e1, label: 'mentions', kind: 'mentions' });
    const e2 = pick(entityIds);
    if (e2 !== e1) edges.push({ id: `e-${edges.length}`, source: id, target: e2, label: 'mentions', kind: 'mentions' });
    if (superseded) edges.push({ id: `e-${edges.length}`, source: `mem-${i + 1}`, target: id, label: 'supersedes', kind: 'supersedes' });
    if (contradicted) edges.push({ id: `e-${edges.length}`, source: id, target: pick(memoryIds.slice(0, -1).length ? memoryIds : [id]) === id ? id : `mem-${ri(0, Math.max(0, i - 1))}`, label: 'contradicts', kind: 'contradicts' });
  }
  // fix memoryType typing collapse: values already from templates; cast through unknown safely
  (nodes as unknown as Array<Record<string, unknown>>).forEach((n) => {
    if (n.kind === 'memory' && !['fact', 'decision', 'episodic', 'procedural', 'preference'].includes(String(n.memoryType))) {
      n.memoryType = 'fact';
    }
  });

  // agent -> tool calls, entity relations
  const agentIds = entityIds.filter((id) => nodes.find((n) => n.id === id)?.kind === 'agent');
  const toolIds = entityIds.filter((id) => nodes.find((n) => n.id === id)?.kind === 'tool');
  agentIds.forEach((a) => {
    toolIds.slice(0, 3).forEach((t) => {
      if (rng() < 0.75) edges.push({ id: `e-${edges.length}`, source: a, target: t, label: 'invokes', kind: 'calls' });
    });
  });
  for (let i = 0; i < 10; i++) {
    const s = pick(entityIds);
    const t = pick(entityIds);
    if (s !== t) edges.push({ id: `e-${edges.length}`, source: s, target: t, label: 'depends_on', kind: 'relates' });
  }
  // drop self contradicted edges where source==target
  return { nodes, edges: edges.filter((e) => e.source !== e.target) };
}

// ---------- traces ----------

function span(
  partial: Omit<Span, 'attributes' | 'memoryIds'> & Partial<Pick<Span, 'attributes' | 'memoryIds'>>,
): Span {
  return { attributes: {}, memoryIds: [], ...partial };
}

function buildTraces(): TraceSummary[] {
  const traces: TraceSummary[] = [];
  const mk = (t: TraceSummary) => traces.push(t);

  // 1 · clean agent run
  const t1 = 'a3f9c1e07b2d4a6f8c1e07b2d4a6f01';
  mk({
    id: t1, rootName: 'agent.run — migrate managed control to Mongo', agent: 'agent:claude',
    service: 'super-cortex-mcp', startedAt: '09:41:07', durationMs: 48200, spanCount: 7, errorCount: 0,
    tokensIn: 18420, tokensOut: 3920, costUsd: 0.186,
    spans: [
      span({ id: 's11', traceId: t1, parentId: null, name: 'invoke_agent', kind: 'agent', service: 'super-cortex-mcp', startOffsetMs: 0, durationMs: 48200, status: 'ok', attributes: { 'gen_ai.operation.name': 'invoke_agent', 'agent.id': 'agent:claude' } }),
      span({ id: 's12', traceId: t1, parentId: 's11', name: 'chat claude-sonnet-4.5', kind: 'llm', service: 'super-cortex-mcp', startOffsetMs: 400, durationMs: 9100, status: 'ok', model: 'claude-sonnet-4.5', tokensIn: 12400, tokensOut: 2100, costUsd: 0.108, memoryIds: ['mem-2'], attributes: { 'gen_ai.request.model': 'claude-sonnet-4.5', 'gen_ai.usage.input_tokens': '12400', 'gen_ai.usage.output_tokens': '2100' } }),
      span({ id: 's13', traceId: t1, parentId: 's11', name: 'tool.apply_patch', kind: 'tool', service: 'super-cortex-mcp', startOffsetMs: 9800, durationMs: 620, status: 'ok', toolName: 'apply_patch', memoryIds: ['mem-0'], attributes: { 'gen_ai.tool.name': 'apply_patch', 'tool.target': 'src/super_cortex/mongo/schema.py' } }),
      span({ id: 's14', traceId: t1, parentId: 's11', name: 'tool.shell', kind: 'tool', service: 'super-cortex-mcp', startOffsetMs: 10600, durationMs: 18300, status: 'ok', toolName: 'shell', attributes: { 'gen_ai.tool.name': 'shell', 'tool.target': 'uv run pytest -q' } }),
      span({ id: 's15', traceId: t1, parentId: 's11', name: 'retrieval.hybrid_search', kind: 'retrieval', service: 'super-cortex-mcp', startOffsetMs: 29200, durationMs: 840, status: 'ok', memoryIds: ['mem-5', 'mem-9'], attributes: { 'retrieval.query': 'mongodb validator indexes', 'retrieval.top_k': '8' } }),
      span({ id: 's16', traceId: t1, parentId: 's11', name: 'chat claude-sonnet-4.5', kind: 'llm', service: 'super-cortex-mcp', startOffsetMs: 30200, durationMs: 11200, status: 'ok', model: 'claude-sonnet-4.5', tokensIn: 6020, tokensOut: 1820, costUsd: 0.078, attributes: { 'gen_ai.request.model': 'claude-sonnet-4.5' } }),
      span({ id: 's17', traceId: t1, parentId: 's11', name: 'memory.remember', kind: 'internal', service: 'super-cortex-mcp', startOffsetMs: 41600, durationMs: 310, status: 'ok', memoryIds: ['mem-0', 'mem-2'], attributes: { 'memory.namespace': 'shared', 'memory.chain': 'verified' } }),
    ],
  });

  // 2 · tool-error retry loop (cyclic flow scenario)
  const t2 = 'b7d2e5a91c3f4b6d8a2e5c91f3b6d402';
  mk({
    id: t2, rootName: 'agent.run — fix render healthcheck', agent: 'agent:agy',
    service: 'super-cortex-mcp', startedAt: '10:17:52', durationMs: 96700, spanCount: 6, errorCount: 2,
    tokensIn: 22100, tokensOut: 4105, costUsd: 0.214,
    spans: [
      span({ id: 's21', traceId: t2, parentId: null, name: 'invoke_agent', kind: 'agent', service: 'super-cortex-mcp', startOffsetMs: 0, durationMs: 96700, status: 'ok', attributes: { 'agent.id': 'agent:agy' } }),
      span({ id: 's22', traceId: t2, parentId: 's21', name: 'tool.shell', kind: 'tool', service: 'super-cortex-mcp', startOffsetMs: 1200, durationMs: 42000, status: 'error', toolName: 'shell', attributes: { 'gen_ai.tool.name': 'shell', 'error.type': 'exit_code_1', 'tool.target': 'xb-wt push' } }),
      span({ id: 's23', traceId: t2, parentId: 's22', name: 'chat gemini-2.5-pro', kind: 'llm', service: 'super-cortex-mcp', startOffsetMs: 44000, durationMs: 9800, status: 'ok', model: 'gemini-2.5-pro', tokensIn: 15100, tokensOut: 2400, costUsd: 0.132, attributes: { 'gen_ai.request.model': 'gemini-2.5-pro' } }),
      span({ id: 's24', traceId: t2, parentId: 's21', name: 'tool.shell', kind: 'tool', service: 'super-cortex-mcp', startOffsetMs: 54500, durationMs: 38000, status: 'error', toolName: 'shell', attributes: { 'gen_ai.tool.name': 'shell', 'error.type': 'exit_code_1', 'tool.target': 'xb-wt push' } }),
      span({ id: 's25', traceId: t2, parentId: 's21', name: 'chat gemini-2.5-pro', kind: 'llm', service: 'super-cortex-mcp', startOffsetMs: 93200, durationMs: 2900, status: 'ok', model: 'gemini-2.5-pro', tokensIn: 7000, tokensOut: 1705, costUsd: 0.082, memoryIds: ['mem-7'], attributes: { 'gen_ai.request.model': 'gemini-2.5-pro', 'loop.detected': 'retry_cycle x2' } }),
      span({ id: 's26', traceId: t2, parentId: 's21', name: 'memory.remember', kind: 'internal', service: 'super-cortex-mcp', startOffsetMs: 96300, durationMs: 260, status: 'ok', memoryIds: ['mem-7'], attributes: { 'memory.namespace': 'agent:agy' } }),
    ],
  });

  // 3 · short hermes quant run
  const t3 = 'c91e4b7d2a5f8c0e3b7d2a5f8c0e3b05';
  mk({
    id: t3, rootName: 'agent.run — overnight regime scan', agent: 'agent:hermes',
    service: 'quant-daemon', startedAt: '02:03:11', durationMs: 15800, spanCount: 5, errorCount: 0,
    tokensIn: 9310, tokensOut: 1640, costUsd: 0.041,
    spans: [
      span({ id: 's31', traceId: t3, parentId: null, name: 'invoke_agent', kind: 'agent', service: 'quant-daemon', startOffsetMs: 0, durationMs: 15800, status: 'ok', attributes: { 'agent.id': 'agent:hermes' } }),
      span({ id: 's32', traceId: t3, parentId: 's31', name: 'retrieval.hybrid_search', kind: 'retrieval', service: 'quant-daemon', startOffsetMs: 300, durationMs: 620, status: 'ok', memoryIds: ['mem-12'], attributes: { 'retrieval.query': 'regime PID grid bounds' } }),
      span({ id: 's33', traceId: t3, parentId: 's31', name: 'chat muse-ember-1.1', kind: 'llm', service: 'quant-daemon', startOffsetMs: 1100, durationMs: 6800, status: 'ok', model: 'muse-ember-1.1', tokensIn: 9310, tokensOut: 1640, costUsd: 0.041, attributes: { 'gen_ai.request.model': 'muse-ember-1.1' } }),
      span({ id: 's34', traceId: t3, parentId: 's31', name: 'tool.shell', kind: 'tool', service: 'quant-daemon', startOffsetMs: 8100, durationMs: 5400, status: 'ok', toolName: 'shell', attributes: { 'tool.target': 'backtest --force' } }),
      span({ id: 's35', traceId: t3, parentId: 's31', name: 'memory.remember', kind: 'internal', service: 'quant-daemon', startOffsetMs: 15100, durationMs: 190, status: 'ok', memoryIds: ['mem-12'], attributes: { 'memory.namespace': 'agent:hermes' } }),
    ],
  });

  // 4 · codex web research
  const t4 = 'd5a8c2f74b9e1d6a4c7f2b9e1d6a4c08';
  mk({
    id: t4, rootName: 'agent.run — survey OTLP GenAI conventions', agent: 'agent:codex',
    service: 'super-cortex-mcp', startedAt: '08:05:40', durationMs: 33400, spanCount: 5, errorCount: 0,
    tokensIn: 11880, tokensOut: 2210, costUsd: 0.096,
    spans: [
      span({ id: 's41', traceId: t4, parentId: null, name: 'invoke_agent', kind: 'agent', service: 'super-cortex-mcp', startOffsetMs: 0, durationMs: 33400, status: 'ok', attributes: { 'agent.id': 'agent:codex' } }),
      span({ id: 's42', traceId: t4, parentId: 's41', name: 'tool.web_search', kind: 'tool', service: 'super-cortex-mcp', startOffsetMs: 600, durationMs: 4200, status: 'ok', toolName: 'web_search', attributes: { 'gen_ai.tool.name': 'web_search' } }),
      span({ id: 's43', traceId: t4, parentId: 's41', name: 'chat claude-sonnet-4.5', kind: 'llm', service: 'super-cortex-mcp', startOffsetMs: 5100, durationMs: 12400, status: 'ok', model: 'claude-sonnet-4.5', tokensIn: 11880, tokensOut: 2210, costUsd: 0.096, memoryIds: ['mem-1'], attributes: { 'gen_ai.request.model': 'claude-sonnet-4.5' } }),
      span({ id: 's44', traceId: t4, parentId: 's41', name: 'tool.read_file', kind: 'tool', service: 'super-cortex-mcp', startOffsetMs: 17800, durationMs: 900, status: 'ok', toolName: 'read_file', attributes: { 'tool.target': 'src/super_cortex/redaction_and_otlp.py' } }),
      span({ id: 's45', traceId: t4, parentId: 's41', name: 'memory.remember', kind: 'internal', service: 'super-cortex-mcp', startOffsetMs: 19000, durationMs: 240, status: 'ok', memoryIds: ['mem-1', 'mem-9'], attributes: { 'memory.namespace': 'shared' } }),
    ],
  });
  return traces;
}

function buildLogs(traces: TraceSummary[]): LogRecord[] {
  const out: LogRecord[] = [];
  traces.forEach((t) => {
    out.push({ id: `log-${out.length}`, ts: t.startedAt, level: 'info', service: t.service, message: `${t.rootName} started`, traceId: t.id, spanId: t.spans[0].id });
    t.spans.filter((s) => s.status === 'error').forEach((s) => {
      out.push({ id: `log-${out.length}`, ts: t.startedAt, level: 'error', service: s.service, message: `${s.name} failed — ${s.attributes['error.type'] ?? 'error'}`, traceId: t.id, spanId: s.id });
    });
    out.push({ id: `log-${out.length}`, ts: t.startedAt, level: 'info', service: t.service, message: `trace complete · ${t.spanCount} spans · $${t.costUsd.toFixed(3)}`, traceId: t.id, spanId: t.spans[t.spans.length - 1].id });
  });
  out.push(
    { id: `log-${out.length}`, ts: '10:31:02', level: 'warn', service: 'super-cortex-api', message: 'OTLP payload truncated at 20,000-span cap (1 group rejected)', traceId: traces[1].id, spanId: 's22' },
    { id: `log-${out.length}`, ts: '10:31:19', level: 'debug', service: 'super-cortex-api', message: 'redactor: 3 secret-shaped attributes pseudonymized', traceId: traces[0].id, spanId: 's17' },
  );
  return out;
}

function buildMetrics(): MetricSeries[] {
  const series = (base: number, amp: number, trend: number) =>
    Array.from({ length: 48 }, (_, i) => Math.max(0, base + Math.sin(i / 5) * amp + i * trend + rng() * amp * 0.35));
  return [
    { id: 'm1', label: 'Spans ingested', unit: '/min', points: series(142, 38, 0.7), current: '178/min', deltaPct: 12.4 },
    { id: 'm2', label: 'Trace latency p95', unit: 's', points: series(31, 9, -0.08), current: '27.4s', deltaPct: -6.1 },
    { id: 'm3', label: 'Error rate', unit: '%', points: series(1.4, 0.9, 0.01), current: '1.9%', deltaPct: 0.4 },
    { id: 'm4', label: 'LLM tokens', unit: '/min', points: series(9200, 2600, 42), current: '11.8k/min', deltaPct: 21.0 },
    { id: 'm5', label: 'Est. LLM cost', unit: '$/hr', points: series(2.1, 0.6, 0.02), current: '$3.04/hr', deltaPct: 8.2 },
    { id: 'm6', label: 'Tool calls', unit: '/min', points: series(64, 18, 0.3), current: '79/min', deltaPct: 5.7 },
  ];
}

function buildSessions(traces: TraceSummary[]): AgentSession[] {
  return [
    {
      id: 'sess-8841', agent: 'agent:claude', title: 'Migrate managed control plane to MongoDB', startedAt: '09:41', durationMin: 41, traceId: traces[0].id,
      turns: [
        { index: 0, role: 'user', text: 'Migrate managed_control.sqlite3 to the Mongo control plane and keep parity tests green.', offsetMin: 0, memoryIds: [], spanIds: ['s11'] },
        { index: 1, role: 'assistant', text: 'Plan: repository parity first, then idempotent script, then delete SQLite path behind flag.', offsetMin: 1, memoryIds: ['mem-2'], spanIds: ['s12'] },
        { index: 2, role: 'tool', text: 'apply_patch → mongo/schema.py (+validators, +indexes)', offsetMin: 3, memoryIds: ['mem-0'], spanIds: ['s13'] },
        { index: 3, role: 'tool', text: 'shell → uv run pytest -q · 412 passed', offsetMin: 9, memoryIds: [], spanIds: ['s14'] },
        { index: 4, role: 'assistant', text: 'Committed migration; remembered decision that Mongo Atlas is the only backend.', offsetMin: 14, memoryIds: ['mem-0', 'mem-2'], spanIds: ['s17'] },
      ],
    },
    {
      id: 'sess-8847', agent: 'agent:agy', title: 'Fix Render healthcheck retry loop', startedAt: '10:17', durationMin: 18, traceId: traces[1].id,
      turns: [
        { index: 0, role: 'user', text: 'Deployed service keeps failing health checks — diagnose.', offsetMin: 0, memoryIds: [], spanIds: ['s21'] },
        { index: 1, role: 'tool', text: 'shell → xb-wt push · exit 1 (origin did not move)', offsetMin: 2, memoryIds: [], spanIds: ['s22'] },
        { index: 2, role: 'assistant', text: 'Retrying push with explicit refspec after verifying remote head.', offsetMin: 7, memoryIds: ['mem-7'], spanIds: ['s23', 's25'] },
        { index: 3, role: 'tool', text: 'shell → xb-wt push · exit 1 again — loop detected', offsetMin: 11, memoryIds: [], spanIds: ['s24'] },
        { index: 4, role: 'assistant', text: 'Root cause: branch tracked origin/main. Re-created with --no-track; push verified.', offsetMin: 16, memoryIds: ['mem-7'], spanIds: ['s26'] },
      ],
    },
    {
      id: 'sess-8830', agent: 'agent:hermes', title: 'Overnight regime scan', startedAt: '02:03', durationMin: 6, traceId: traces[2].id,
      turns: [
        { index: 0, role: 'user', text: 'Run the overnight regime scan within PID grid bounds.', offsetMin: 0, memoryIds: ['mem-12'], spanIds: ['s32'] },
        { index: 1, role: 'assistant', text: 'Low-vol regime; grid bounds hold. Backtest queued.', offsetMin: 1, memoryIds: ['mem-12'], spanIds: ['s33', 's34'] },
      ],
    },
  ];
}

function buildAudit(): AuditEvent[] {
  const types: AuditEvent['type'][] = ['remember', 'remember', 'supersede', 'otlp_ingest', 'contradict', 'remember', 'link_entities', 'otlp_ingest', 'forget'];
  return types.map((type, i) => ({
    seq: 12040 + i,
    namespace: pick(NAMESPACES),
    type,
    actor: pick(AGENTS),
    time: `10:${String(12 + i).padStart(2, '0')}:0${i % 10}`,
    eventHash: hash(5000 + i),
    verified: i !== 4,
  }));
}

export function buildDataset(): Dataset {
  const standard = buildGraph(0);
  const traces = buildTraces();
  return {
    nodes: standard.nodes,
    edges: standard.edges,
    traces,
    logs: buildLogs(traces),
    metrics: buildMetrics(),
    sessions: buildSessions(traces),
    auditEvents: buildAudit(),
    namespaces: [...NAMESPACES],
    agents: [...AGENTS],
  };
}

/** Larger graph for the Graph view stress toggle (~540 nodes). */
export function buildStressGraph(): { nodes: GraphNode[]; edges: GraphEdge[] } {
  return buildGraph(450);
}
