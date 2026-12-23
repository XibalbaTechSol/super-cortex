# Moving Super-Cortex to MongoDB Atlas

Super-Cortex keeps SQLite as its default. MongoDB is selected by configuration,
so the cutover is a deployment step, not a code change.

## 1. Configure the backend

```bash
export MONGODB_URI='mongodb+srv://user:pass@cluster.example.mongodb.net/?retryWrites=true&w=majority'
export MONGODB_DB_NAME=super_cortex
# Optional: pin the tenant identity this install writes as.
export CORTEX_TENANT_ID=default
export CORTEX_NAMESPACES=xibalba,xibalba-solutions
export CORTEX_DEFAULT_NAMESPACE=xibalba
# Optional: force a backend even when MONGODB_URI is set.
# export CORTEX_STORAGE_BACKEND=sqlite
```

`MONGODB_URI` alone selects MongoDB (`CORTEX_STORAGE_BACKEND` defaults to
`mongo` when the URI is present). Every storage plane - the v1 store, the v2
bitemporal ledger and the tiered vector index - is opened through
`super_cortex.storage_backend`.

## 2. Create collections, validators and indexes

```bash
super-cortex mongo-init
```

On an existing deployment whose validators changed:

```bash
super-cortex mongo-init --update-validators
```

Atlas Search and Vector Search indexes are created by the Atlas API, not by
the driver, so they are a separate, explicit step (it needs a real Atlas
cluster and the embedding registry to hold the active models):

```bash
super-cortex mongo-init --atlas-indexes
```

## 3. Migrate the existing data

Take a backup of the SQLite files first (`provenance.db`, `provenance.db-wal`,
`managed_control.sqlite3`).

With `MONGODB_URI` set, the following reads the SQLite v1 rows and writes the v2
ledger into MongoDB:

```bash
super-cortex migrate-v2 --db ~/.super-cortex/provenance.db
```

It is idempotent: facts whose deterministic `fact_id` already exists are
skipped, so it is safe to re-run after an interruption. Without `--db` it uses
the configured `SuperCortex` store (MongoDB when the backend is Mongo).

The v1 data plane (memories, relations, entities, scopes, agents) is copied
separately with the same backend:

```bash
super-cortex migrate-mongo --db ~/.super-cortex/provenance.db
```

It derives the tenant namespace scope from the source memories, preserves ids,
hashes and timestamps, and is also idempotent. The v1 event chain is not copied:
it is a single global chain (no namespace or seq column) that cannot be replayed
into the per-namespace MongoDB chain without changing historical hashes; keep the
SQLite file as its archive.

## 4. Verify before switching traffic

- `super-cortex migrate-v2 ...` reports `memories_skipped` equal to the number
  of already-migrated memories on a second run.
- Each namespace's chain verifies: `super-cortex verify-replay` or the
  `/api/v2/strata` snapshot's `namespaces[].chain_verified`.
- The memory counts match the SQLite source (`/api/status`, or the strata
  snapshot's `counts`).
- A quick `/api/contradictions` call returns the same `count` as before.

## 5. Cut over and roll back

Restart the services with `MONGODB_URI` set. Rolling back is unsetting the URI
(or setting `CORTEX_STORAGE_BACKEND=sqlite`): the SQLite files are untouched by
the migration, which only writes to the v2 ledger destination.

## Notes

- One tenant per install by default. Hosted requests resolve their tenant from
  the authenticated identity; the contextvar value wins over `CORTEX_TENANT_ID`.
- The MongoDB client is cached per process; do not create one per request.
- Legal holds, tombstones and vector tombstones live in the ledger collections,
  and the vector index reads the same tombstone documents, so an erasure hides
  the vector immediately.
