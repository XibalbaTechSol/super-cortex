# Hosted agent protocols: MCP + A2A

The managed deployment (e.g. `https://cortex-managed-pilot.onrender.com`)
exposes agent data over three authenticated surfaces: REST, OTLP
(`/v1/traces`, `/v1/logs`), and the two protocol endpoints below. The local
stdio MCP server remains the full 44-tool single-operator surface; hosted MCP
is a deliberately small tenant-scoped subset.

## Auth (all surfaces)

Hosted default-deny: tenant API key (`Authorization: Bearer sc_live_...` or
`x-api-key`, scopes `memory:read` / `memory:write`), managed session, or
Auth0/Supabase JWT. Tenant identity comes from the credential, never from
client-supplied fields. Unauthenticated `/mcp` and `/a2a` return 401.
Ingest rate limiting applies to both endpoints.

## MCP — `POST /mcp` (Streamable HTTP, stateless)

JSON-RPC 2.0; protocol versions `2025-03-26`, `2025-06-18`, `2025-11-25`.
Methods: `initialize`, `notifications/initialized` (202), `ping`,
`tools/list`, `tools/call`. No server-initiated SSE stream (`GET /mcp` → 405
when authenticated).

Tools: `memory_remember`, `memory_recall`, `memory_search`,
`thought_record`, `otel_ingest_traces`, `cortex_status`, `receipt_verify`.
Read/write scope is enforced per tool for API keys. Results carry both text
content and `structuredContent`.

## A2A — agent card + `POST /a2a`

- `GET /.well-known/agent-card.json` — public card: skills (`memory`,
  `thought`, `otel`), auth schemes, receipt signer DID/public key. No secrets.
- `POST /a2a` JSON-RPC: `message/send`, `tasks/get`, `tasks/cancel`.
  `message/send` takes a data part `{skill, arguments}` (skill = `memory`,
  `thought`, `otel`, or a tool name) or a plain text part (stored as a
  memory). Returns a completed/failed Task with the tool result as a data
  artifact. Tasks are held in memory (bounded, tenant-scoped) — `tasks/get`
  does not survive restarts. No streaming/push.

## Integrity Protocol consumption

- Pass `agent_did` (`did:integrity:...`) in tool arguments or A2A metadata;
  it is recorded in memory metadata and as the actor on the hash-chained
  provenance event.
- A2A senders may sign the envelope:
  `params.metadata.integrity = {did, public_key_multibase, signature_hex,
  timestamp}` where the signature is Ed25519-family (multibase key) over
  `super-cortex.a2a.envelope.v1\0 || canonical_json({params (without
  integrity), did, timestamp})`. Verified when present (DID fingerprint must
  match the key, ±300s freshness); invalid envelopes are rejected.
- Every write returns a receipt: hash-chained into the provenance event
  ledger (`event_hash`/`prior_hash`) and Ed25519-signed by the server
  receipt key. Verify offline against the agent card's
  `integrity.receipt_signer_public_key_multibase`, or via the
  `receipt_verify` tool.

Receipt signing key: `SUPER_CORTEX_RECEIPT_SIGNING_KEY` (32-byte seed, hex
or base64), else derived from `SUPER_CORTEX_SECRET_KEY`. Hosted with neither
set uses an ephemeral per-process key (flagged in the card) — set one for
durable receipts.
