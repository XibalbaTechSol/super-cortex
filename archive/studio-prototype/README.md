# Super-Cortex Studio — Prototype

A fresh React + TypeScript + Vite prototype for the next Super-Cortex Studio:
graph-based agent memory with a full OpenTelemetry ingester console.

**This does not replace the existing Studio.** `viewer/index.html` is untouched
and remains the served UI. This prototype runs standalone on fixture data so
the design can be reviewed before any backend wiring.

## Run

```bash
cd studio
npm install
npm run dev        # http://127.0.0.1:5174
npm run build      # type-check + production build to dist/
npm run preview    # serve the production build
```

## What's inside

| View | Purpose |
|---|---|
| Overview | Memory/span/error/cost indicators, live ingest feed, cost-by-model, tool concentration |
| Graph Memory | 2D force graph (canvas) with pan/zoom/minimap, lens switcher (`hub · waves · neurology · policy · alt_route · layers`), bitemporal "valid at" scrubber, node inspector (provenance quote, validity timeline, linked spans, raw JSON). `alt_route` lens is the Fiedler 3D action-manifold projection — drag to orbit. "Stress ×6" loads ~540 nodes. "List view" is the accessible text alternative to the canvas |
| Traces | OTLP trace search/filter, waterfall with GenAI span kinds (agent/LLM/tool/retrieval), span drawer with attributes, tokens, cost, linked memories |
| Timeline | Temporal Command Deck: one time brush (drag or play) driving three synced lanes — bitemporal graph validity at the brush date, session playback, and hash-chain ledger replay — over a per-month asserted-facts density strip |
| Logs & Metrics | Log stream correlated by `trace_id` into waterfalls; metric charts (throughput, p95, error rate, tokens, cost, tool calls) |
| Sessions | Turn timelines linked to spans and memories, Merkle proof affordance |
| OTEL Ingester | Endpoint cards (`/v1/traces`, `/v1/logs`, `/v1/metrics`, `/api/otel/ingest`), SDK snippets (Python/TypeScript/Go) + Collector YAML, auth-header builder, payload redaction inspector, recent-ingest outcomes, simulated live feed |
| Audit | Per-namespace SHA-256 hash-chain status, contradiction scanner, verify-replay summary |

Global: `⌘K` palette (native `<dialog>`), live/pause simulation toggle, hash routing (`#/graph`, `#/traces`, …), responsive rail/table layouts, keyboard-visible focus.

## Fixture → real data mapping (wiring phase)

Types in `src/types.ts` mirror `src/super_cortex/mongo/schema.py` collections.
Nothing in this prototype touches MongoDB or the network.

| Prototype fixture | Wired source |
|---|---|
| `MemoryNode` / `EntityNode` | Mongo `memories`, `entities` via existing `/api/graph`, `/api/nodes`, `/api/v3/graph/lens` |
| `GraphEdge` | Mongo `relations` via `/api/relations` |
| `TraceSummary` / `Span` | Mongo `spans` — **new read APIs**: `GET /api/traces`, `GET /api/traces/{id}` |
| `LogRecord` | OTLP `/v1/logs` (exists) — span events |
| `MetricSeries` | **New backend**: `POST /v1/metrics` + aggregation read API |
| `AgentSession` | Mongo `agent_sessions`/`turns` via existing `/api/sessions` |
| `AuditEvent` | Mongo `events`/`namespace_heads` via `/api/v2/strata` |
| Live feed | Existing `otlp_telemetry` WebSocket broadcast |

## Wiring phase (separate change, after design approval)

1. Add the read APIs above + `POST /v1/metrics` (same redaction/caps/auth path as traces/logs).
2. Serve `dist/` from Starlette alongside — not replacing — `viewer/`.
3. Validate deployed-first against `cortex-managed-pilot.onrender.com`.
4. Only then retire the old viewer, in its own PR.
