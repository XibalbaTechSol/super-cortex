# Design note: per-namespace principals in the SuperCortex engine

Status: IMPLEMENTED on `feat/engine-principals` (2026-12-12). This note is the reviewed design
record; the normative description lives in [`docs/ENGINE.md`](../ENGINE.md) §"Authorization".
Scope: `src/super_cortex/engine/app.py`, a new `src/super_cortex/engine/principals.py`,
engine tests, deployment of the live engine at `127.0.0.1:6769`.

## 1. Why

The engine currently authenticates *transport* and nothing else. Verified 2026-12-12:

- `src/super_cortex/engine/app.py:39-48` — one global bearer key
  (`SUPER_CORTEX_ENGINE_API_KEY`), compared with `hmac.compare_digest`. Any holder of
  that key is indistinguishable from any other holder.
- `src/super_cortex/engine/app.py:50-64` — `guard()` validates the namespace *syntax*
  (`_NAMESPACE` regex) and then hands the string to the handler. There is no ownership
  or subject check anywhere in the request path.
- Every harness on this host holds that single key and only differs by a default
  namespace it puts in its own config:
  `~/.gemini/settings.json:29-34` (`agent-agy`), `~/.claude.json:5462-5467`
  (`agent-claude`), `~/.hermes/config.yaml` `mcp_servers.super_cortex`
  (`agent-xibalba`). The engine therefore cannot tell an agy read from a claude read.
- Live data at risk: `~/.super-cortex/engine.db` holds 24 namespaces; the largest are
  `agent-agy` (1759 memories, 14177 documents) and `agent-codex` (538 memories,
  550 documents).
- `src/super_cortex/scope.py` (merged in `main`, d269b7d) does check a subject, but it
  runs inside the MCP server process, which the calling agent controls. It confines
  cooperative clients and produces an audit record; it is explicitly not a boundary.

So today: any process that can read one shared secret reads every agent's corpus,
and no request says who asked.

## 2. What changes

### 2.1 A principals file is the authority

`SUPER_CORTEX_ENGINE_PRINCIPALS` (default `~/.super-cortex/principals.json`):

```json
{
  "version": 1,
  "principals": [
    {"id": "agy",     "role": "agent",    "subject": "did:integrity:agent:...",
     "token_sha256": "<64 hex>", "namespaces": ["agent-agy", "shared"], "note": "..."},
    {"id": "claude",  "role": "agent",    "subject": "did:integrity:agent:...",
     "token_sha256": "<64 hex>", "namespaces": ["agent-claude", "shared"]},
    {"id": "operator","role": "operator", "subject": null,
     "token_sha256": "<64 hex>", "namespaces": ["*"], "note": "sync/mirror worker"}
  ]
}
```

Rules, all enforced at load:

- Tokens are stored **hashed** (sha256 hex); the plaintext token exists only in the
  client's own environment file and is never written by the engine.
- `agent` principals: `namespaces` is an explicit list; `*` is rejected.
- A namespace may be claimed by **at most one** `agent` principal. Two agents listing
  the same namespace is a load error, not a silent first-wins. `operator` may overlap.
- Every `agent` principal must name a subject. `operator` may not.
- Unknown keys, wrong types, duplicate `id`, duplicate `token_sha256`, and an empty
  namespace list all fail the load.
- The file is re-read on mtime change, so adding a principal does not require a restart.

A principal's token is matched by hashing the presented bearer value and
`hmac.compare_digest`-ing the hex digest. Comparison of raw secrets is avoided.

### 2.2 Authorization is per request, and the decision is written down

Every guarded route resolves a `Principal` and then a decision for the namespace it is
about to touch:

| Caller | Same namespace | Foreign namespace | `/namespaces` |
|---|---|---|---|
| `agent` | allowed | **403**, attempted namespace named | filtered to its own list |
| `operator` | allowed, logged `role=operator` | allowed, logged `role=operator` | all |
| unknown token | 401 | 401 | 401 |

`/healthz` stays unauthenticated (it is a liveness probe) but reports only
`auth: {mode, principals}` — never a principal list, token, or digest.

`POST /extraction/claims/{claim_id}/submit` and `.../release` carry no namespace in the
path, so the guard resolves the claim row first and applies the same rule against the
claim's namespace. Without this, a scoped principal that learned a claim id could read
from or write into a foreign namespace, which would leave the hole open on exactly the
route that writes memory.

Every decision appends one JSON line to `SUPER_CORTEX_ENGINE_ACCESS_LOG`
(default `~/.super-cortex/engine-access.log`):
`ts, principal, role, subject, method, path, namespace, decision, reason`.
No token material, no content, no hashes of content.

### 2.3 Bootstrapping without breaking the stack

If no principals file exists, the engine keeps working exactly as today: the env key is
accepted as principal `engine-operator`, `role=operator`, `namespaces=["*"]`, and
`/healthz` reports `auth.mode="legacy-single-key"`. This means a restart alone changes
no behavior, and the switch is flipping the file in, which is a separate, observable
step.

## 3. Deployment (this is the part that can break the machine)

1. Install the merged commit into `~/.local/share/super-cortex-engine/venv` (it is a
   pinned VCS install, currently commit `8cd852c`), restart
   `super-cortex-engine.service`, verify `/healthz` still reports `legacy-single-key`
   and a known-good read still returns 200. Nothing else has changed yet.
2. Generate one token per principal, write `~/.super-cortex/principals.json` (mode
   0600): `operator` keeps the existing env key hash for the sync worker;
   `agy`, `claude`, `hermes`, `codex`, `cursor`, `shield` get fresh tokens with their
   own namespaces. Verify the file loads (a bad file must produce 401s, which is the
   safe direction, but it is a self-inflicted outage, so verify before relying on it).
3. Update each harness config with its own token, back up each file first, restart the
   affected harness/MCP processes.
4. Verify live: own namespace 200, foreign namespace 403, unknown token 401,
   `/namespaces` filtered per token, and an audit line for each.

Rollback: delete `principals.json` and restore the harness config backups; the engine
returns to legacy mode on the next request (no restart needed).

## 4. Residual boundaries (must be stated wherever this is described)

- The engine runs as the same UID as every agent on this host. An agent that can
  execute code can read `principals.json`, the operator token, and the engine database
  directly. **This is enforcement against accidental and parameter-level cross-reads,
  plus an audit trail. It is not an isolation boundary.** Real isolation requires a
  distinct UID for the engine (systemd user/`DynamicUser` with the state dir and
  principals file mode 0600 owned by it) so that an agent can present only its own
  scoped token. That is the next step, not this one.
- A compromised harness still holds its own token, so this limits blast radius to that
  principal's namespaces, not to zero.
- Audit lines are best-effort. An unwritable log increments a failure counter exposed
  on `/healthz` and does not fail the request; the alternative (denying all memory
  traffic when a log line cannot be written) trades a silent audit gap for an outage.

## 5. Tests

New `tests/test_engine_principals.py` plus additions to the existing engine suite:

1. no principals file → legacy operator behavior unchanged (regression guard)
2. unknown token → 401; missing header → 401
3. scoped principal reads own namespace → 200
4. scoped principal reads foreign namespace → 403, body names the attempted namespace
5. scoped principal `/namespaces` → filtered to its own list only
6. operator → any namespace 200, and the audit line says `role=operator`
7. duplicate namespace across two agent principals → load error, all guarded routes 401
8. corrupt principals JSON → load error, all guarded routes 401 (fail closed)
9. claim submit/release by a principal that does not own the claim's namespace → 403
10. audit line written for allow and deny, and contains no token material
11. namespace syntax validation still 400s before any authorization decision

Full `pytest tests/` must stay green.

## 6. What the implementation changed after review

Four decisions differ from §2 as first written, each because the review or the tests found the
first version wrong:

1. **A declared `shared` list.** The first draft refused any namespace listed by two agent
   principals. That is right for `agent-agy` and wrong for the shared fabric, which several agents
   are supposed to write. Overlap is now allowed only for namespaces named in the top-level
   `shared` list; undeclared overlap is still a load error. A subject's derived namespace may not
   be granted to another principal at all.
2. **A bad principals file is 503, not 401.** Returning 401 for "the authority file is corrupt"
   tells an operator their token is wrong when the truth is that nobody can be authorized. 503 with
   the failing rule in the body keeps the fail-closed behaviour and makes the cause diagnosable.
3. **A claim that is not live is 409, not 404.** The handler already answered 409 for an expired or
   already-submitted claim, and the guard must not change an existing contract while adding a check
   in front of it.
4. **`NAMESPACE_RE.fullmatch`.** The original `^...$` regex accepted `agent-agy\n`: a trailing
   newline produced a separate namespace that renders identically in a listing and compares
   unequal in an allowlist.

Also fixed while in there: `EngineStore.list_namespaces` scanned `documents` only, so
`agent-shield.cloud` — which has memories and no documents on the live database — never appeared in
`/namespaces` at all. It now unions `documents` and `memories`.

Measured on this branch: `293 passed` (`pytest tests/`, 25 of them new in
`tests/test_engine_principals.py`).

Still true, and the reason no document may call this isolation: the daemon runs as the same Unix
user as the agents, so a process that can read the principals file bypasses the check. The
follow-up is a distinct UID for the daemon owning `principals.json` at mode 0600.

