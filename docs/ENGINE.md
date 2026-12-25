# SuperCortex engine

The SuperCortex engine (`super_cortex.engine`) is Super-Cortex's own optional HTTP memory backend.
It is **not** the default: clients default to `native_local` (in-process `LocalCortexClient` over
MongoDB Atlas; `MONGODB_URI` is required — see [MONGODB_DEPLOYMENT.md](MONGODB_DEPLOYMENT.md)). Setting `SUPERMEMORY_URL` (or
`SUPER_CORTEX_ENGINE_MODE=external_http`) switches the MCP server, studio and CLI to an HTTP
backend — this engine or Supermemory Local, which serve the same HTTP API. Session extraction
requires the HTTP backend.

| | Supermemory Local | SuperCortex engine |
|---|---|---|
| Default address | `127.0.0.1:6767` | `127.0.0.1:6768` (`SUPER_CORTEX_ENGINE_PORT`) |
| API | `/namespaces`, `/ns/{ns}/document`, `/ns/{ns}/search`, `/ns/{ns}/profile`, … | Same paths and payloads, plus the additions below |
| Search | Vector | Hybrid (BM25 + vector), or `memories`, `combined`, `lexical`, `vector` |
| Learned memories | Opaque | Extracted by "dreaming", every memory grounded in a verbatim quote |
| Extraction model | Hosted | AMD TokenLab (`DeepSeek-V4.1-Flash`), or the calling agent's own model (session extraction) |
| Retention | Fixed | Per-namespace policy: `audit`, `standard`, `research` |

## Running it

```bash
uv pip install "super-cortex[engine-local]"      # adds fastembed (BAAI/bge-small-en-v1.5)
export SUPER_CORTEX_ENGINE_API_KEY=...           # required; requests use "Authorization: Bearer <key>"
python -c "from super_cortex.engine.app import main; main()"
```

| Variable | Default | Meaning |
|---|---|---|
| `SUPER_CORTEX_ENGINE_API_KEY` | (required unless a principals file exists) | Legacy single-key bearer key |
| `SUPER_CORTEX_ENGINE_PRINCIPALS` | `~/.super-cortex/principals.json` | Per-namespace principal definitions; presence switches the engine to scoped authorization |
| `SUPER_CORTEX_ENGINE_ACCESS_LOG` | `~/.super-cortex/engine-access.log` | One JSON line per authorization decision |
| `SUPER_CORTEX_ENGINE_DB` | `~/.super-cortex/engine.db` | Ignored (MongoDB backend); retained for compatibility |
| `SUPER_CORTEX_ENGINE_HOST` / `_PORT` | `127.0.0.1` / `6768` | Bind address |
| `SUPER_CORTEX_EMBEDDER` / `SUPER_CORTEX_EMBED_MODEL` | – / `BAAI/bge-small-en-v1.5` | `fastembed` for local embeddings |
| `SUPER_CORTEX_DEFAULT_RETENTION` | `standard` | Preset for namespaces without a policy |
| `SUPER_CORTEX_DREAMING` | `off` | `on` starts the extraction worker |
| `SUPER_CORTEX_DREAM_MODEL` | `DeepSeek-V4.1-Flash` | Extractor model (AMD TokenLab; key in `AMD_TOKENLAB_API_KEY`) |
| `SUPER_CORTEX_DREAM_INTERVAL` | `300` | Seconds between passes |
| `SUPER_CORTEX_DREAM_RPM` / `_DAILY_BUDGET` / `_MAX_REQUESTS_PER_PASS` | `12` / `200` / `30` | Extractor rate limits |

## Authorization: one token, one set of namespaces

The engine originally authenticated *transport* and nothing else: one global bearer key, and
whatever namespace string the caller put in the URL path. Every harness on a host therefore held
the same credential and differed only by a default namespace in its own config, so any process
that could read one shared secret could read every agent's corpus, and no request said who asked.

Now a token identifies a **principal**, and a principal carries a fixed namespace list:

```json
{"version": 1,
 "shared": ["shared"],
 "principals": [
   {"id": "agy", "role": "agent", "subject": "did:integrity:agent:...",
    "token_sha256": "<64 hex>", "namespaces": ["agent-agy", "shared"]},
   {"id": "operator", "role": "operator", "token_sha256": "<64 hex>", "namespaces": ["*"]}
 ]}
```

| Caller | Its own namespaces | Another principal's namespace | `/namespaces` |
|---|---|---|---|
| `agent` | allowed | **403**, with the attempted namespace named | filtered to its own |
| `operator` | allowed, recorded as `operator` | allowed, recorded as `operator` | all |
| unknown or missing token | 401 | 401 | 401 |

- **Tokens are stored hashed** (`sha256`), compared with `hmac.compare_digest`. The plaintext token
  exists only in the client's own environment.
- **One namespace belongs to one agent principal.** Namespaces named in the top-level `shared` list
  may be listed by several agents; everything else has exactly one owner, and a second claim is a
  load error rather than a silent pooling of two corpora.
- **A subject principal implicitly owns the namespace derived from its subject**
  (`subject-<sha256(subject)[:32]>`, the same rule `super_cortex.scope` uses).
- **The path may say `self`**, which the engine resolves from the authenticated principal. This is
  how a client asks for its own memory without being able to name anyone else's: there is no
  namespace argument to mistype or copy.
- **The extraction claim routes are claim-scoped.** `POST /extraction/claims/{id}/submit` and
  `.../release` carry no namespace in the path, so the engine reads the claim row and applies the
  same rule to the namespace it names. A claim that is not live is refused with 409 before any
  authorization question arises.
- **A missing, corrupt, or contradictory principals file denies everything** (503 with the failing
  rule in the body) rather than falling back to allow.
- **Every decision appends one line** to the access log: `ts, principal, role, subject, method,
  path, namespace, decision, reason, status`. No tokens, no content, no content hashes. The log is
  best effort: an unwritable log increments `auth.audit_failures` on `/healthz` and does not fail
  the request, because denying all memory traffic when a log line cannot be written trades a
  visible audit gap for an outage.
- **A namespace is one path segment**, matched with `fullmatch`. With `match` and a `$` anchor,
  `agent-agy\n` was accepted as a namespace — a name that looks identical in a listing and compares
  unequal in an allowlist.

### What this is not

The engine runs as the same Unix user as the agents it serves, and the principals file, the access
log and the database are readable by that user. **This enforces scope on the wire and produces an
audit trail; it is not an isolation boundary.** An agent that can execute code can read its host's
tokens. Isolation requires running the engine as a different user that owns the principals file at
mode 0600, so a client process can present only its own token — that is a separate deployment step.

## Dreaming: how memories are learned

Documents are queued when their namespace policy has `dreaming: auto` and their `taskType` is
`memory`. The worker batches queued documents to the extractor, which must return, for each
memory, a verbatim `quote` from its source, a `kind`, an `inference` flag and a `certainty`.
`apply_proposals` then decides what is kept, in this order:

1. **Grounding**: the quote must appear in the source document, or the proposal is rejected (`ungrounded`).
2. **Secret filter**: anything that looks like a credential is rejected.
3. **Dedup / merge / supersede**: near-duplicates of an existing memory attach as extra evidence; a
   contradicting memory supersedes the old one, never silently overwriting it.
4. **Confidence floors**: certainty labels map to scores, and low scores are stored as
   `candidate` (kept, not served).

| `certainty` | Score | Served when not an inference? | Served when an inference? |
|---|---|---|---|
| `certain` | 0.95 | yes | yes |
| `likely` | 0.75 | yes (floor 0.6) | no, candidate (floor 0.8) |
| `uncertain` | 0.4 | no, candidate | no, candidate |

Models asked for a numeric confidence returned 1.0 for everything, which made the floors
meaningless. The extractor now picks a label, and the engine owns the numbers. A numeric
`confidence` is still accepted from extractors that do not send a label.

Memory kinds: `fact`, `preference`, `goal`, `decision`, `rule`, `event` (unknown kinds become `fact`).

### Excluding a namespace from extraction

Set its policy to `dreaming: off`. Its documents are then stored as `skipped` and are never sent to
the extractor, whichever path wrote them:

```bash
curl -X PUT -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"preset":"standard","settings":{"dreaming":"off"}}' http://127.0.0.1:6768/ns/<ns>/policy
```

Do this *before* any client writes a sensitive namespace directly to the engine. A filter in a
sync script only covers the sync path.

### One-time backfill with another extractor

`apply_proposals(store, namespace, docs, related, proposals, extractor_label, stats)` is
extractor-agnostic. A backlog can be extracted by any model (or reviewed by hand) by producing
proposals in the same shape, `{"doc": "D1", "memory", "quote", "kind", "certainty", "inference"}`,
and applying them with `store.mark_dreamed(...)`. Grounding, secret filtering, dedup and the
floors still apply. Label the run (`extractor_label`) so each memory's `generator` records what
produced it.

## Bring your own model: session extraction

Any agent session can do the extraction on its own model instead of the worker calling Gemini:

| Endpoint | Body | Returns |
|---|---|---|
| `POST /ns/{ns}/extraction/claim` | `{"limit": 5, "leaseSeconds": 900}` | `claimId`, `expiresAt`, `instructions`, `prompt`, `responseSchema`, `documents` (`D` labels), `related` (`M` labels); `claimId: null` when nothing is pending |
| `POST /extraction/claims/{id}/submit` | `{"model": "...", "documents": [{"doc": "D1", "memories": [...]}]}` or `{"model", "proposals": [...]}` | the same stats as a worker pass, plus `extractor` and `skipped` |
| `POST /extraction/claims/{id}/release` | none | `{"released": n}`; documents return to the queue without using an attempt |

- A claim leases its documents (`limit` at most 10, lease 60 to 3600 seconds). The worker leases
  its batches too, so a session and the worker never extract the same document.
- Submissions go through `apply_proposals`: grounding, secret filter, dedup, supersede, certainty
  floors. Nothing about acceptance depends on which model answered.
- A document edited after the claim loses its lease and is skipped (`skipped`). Labels are
  renumbered on submit, so `D2` or `M1` can never point at a different document or memory.
- An expired or already-submitted claim is refused with 409. An expired claim's documents are
  back in the queue.
- Memories are stored with `extractor`/`generator` `session:<model>`.
- `dreaming: off` namespaces are never claimable. This is checked against the namespace's
  *current* policy, so documents queued before the policy changed are covered too.

The MCP tools `memory_extraction_claim`/`_submit`/`_release` and the CLI
`super-cortex extract run --with "<agent command>"` wrap these endpoints.

## Profile

`POST /ns/{ns}/profile` returns Supermemory's shape:

- `static`: standing context, meaning current `preference` and `rule` memories.
- `dynamic`: the most recent current memories of every kind, newest first, prefixed
  `[YYYY-MM-DD]`. Each item carries `observedAt`.
- `buckets`: requested kinds (`preferences`, `rules`, `goals`, `decisions`, `events`, `facts`);
  unknown bucket names are listed under `unsupportedBuckets`.

`observedAt` is when the newest attached source was **recorded**, not when extraction ran. It is
taken from the document's `metadata.recordCreatedAt`, then `metadata.createdAt`, if the value is
a date; otherwise it is when the engine received the document. Without this, a backfill would
date months-old facts to the day it ran.

## Moving clients from Supermemory to the engine

In HTTP mode the client reads `SUPERMEMORY_URL` and `SUPERMEMORY_API_KEY` (unset = native_local default). Moving a client to the engine means pointing both at it:

1. Run the engine alongside Supermemory, and mirror existing memories into it (for example by
   re-ingesting documents from the MongoDB v1 store, keeping each memory's `id` as the document
   id so later direct writes upsert the same document).
2. Set `dreaming: off` on every namespace that must never reach the extractor (see above).
3. In each client's environment (MCP server entries in agent configs, the studio service), set
   `SUPERMEMORY_URL=http://127.0.0.1:<engine port>` and `SUPERMEMORY_API_KEY=<engine key>`.
   For a systemd unit, use a drop-in `EnvironmentFile=`, which overrides the unit's inline `Environment=`.
4. Verify with the real client: `ping`, `list_namespaces`, `search`, `get_profile`, and an
   ingest/get/delete round-trip on a scratch namespace.
5. Keep Supermemory running until results have been compared on real traffic. To roll back,
   restore the previous `SUPERMEMORY_URL`/`SUPERMEMORY_API_KEY`.

Long-running processes (for example an agent gateway that spawns MCP servers) read their config
at start and need a restart to switch.

## Comparing backends

`super_cortex.retrieval_eval` runs identical queries against both servers (recall@k, MRR), and
`POST /ns/{ns}/profile` can be called on both for a side-by-side profile. On the Phase 2 evaluation
set, engine chunk recall@10 was 0.873 against Supermemory's 0.740, and memory recall@10 was 0.580
against 0.393. (Phase 2 evaluation-set results, not a current performance guarantee.)
