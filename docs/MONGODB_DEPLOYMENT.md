# Super-Cortex on MongoDB Atlas

MongoDB Atlas is the **only** storage backend. The SQLite stores
(`store.py`, `bitemporal_store.py`, `tiered_vector.py`, `engine/store.py`)
were deleted in the 2026-12 cutover; every storage plane is opened through
`super_cortex.storage_backend`, which requires `MONGODB_URI`.

## 1. Configure the backend

```bash
export MONGODB_URI='mongodb+srv://user:pass@cluster.example.mongodb.net/?retryWrites=true&w=majority'
export MONGODB_DB_NAME=super_cortex
# Optional: pin the tenant identity this install writes as.
export CORTEX_TENANT_ID=default
export CORTEX_NAMESPACES=xibalba,xibalba-solutions
export CORTEX_DEFAULT_NAMESPACE=xibalba
```

`CORTEX_STORAGE_BACKEND` no longer selects a backend: unset it, or set it to
`mongo`. Any other value (including the former `sqlite`) is rejected at
startup. Without `MONGODB_URI` the process refuses to start.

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

## 3. Data migration (completed 2026-12-24)

The one-time migrations from SQLite to Atlas have already been executed for
the production deployment:

- **v1 data plane + v2 ledger**: copied with the former `migrate-mongo` /
  `migrate-ledger` commands (both deleted after the cutover). Historical
  `provenance.db` files remain on disk as cold archives only; nothing reads
  them at runtime.
- **Managed control plane** (accounts, sessions, tenants, billing links,
  pairing, invitations, inquiries): migrated with
  `scripts/migrate_managed_control_to_mongo.py`, from both the local
  `managed_control.sqlite3` and the last Render GridFS snapshot
  (`--from-snapshot`, needs `SUPER_CORTEX_SNAPSHOT_KEY`). The script is
  idempotent and kept for disaster-recovery replays against other installs.
- **v1 → v2 ledger backfill** remains available for MongoDB v1 rows:
  `super-cortex migrate-v2` (idempotent by deterministic `fact_id`).

The v1 global event chain was not replayed into the per-namespace MongoDB
chain (it has no namespace/seq columns and replaying it would change
historical hashes). Its archive is the pre-cutover `provenance.db`; the live
per-namespace chains verify with `verify-replay` / `verify_chain`.

## 4. Verify

- `super-cortex mongo-init` is clean (collections, validators, indexes).
- Each namespace's chain verifies: `super-cortex verify-replay` or the
  `/api/v2/strata` snapshot's `namespaces[].chain_verified`.
- Studio `/api/status` reports the expected memory/entity/relation counts.
- A quick `/api/contradictions` call returns the expected `count`.

## 5. Rollback

There is no SQLite rollback path: the SQLite stores no longer exist. Roll
back by redeploying the previous release and restoring the Atlas cluster
from an Atlas backup snapshot. Keep pre-cutover `provenance.db` /
`managed_control.sqlite3` archives until the MongoDB deployment has soaked.

## Notes

- One tenant per install by default. Hosted requests resolve their tenant from
  the authenticated identity; the contextvar value wins over `CORTEX_TENANT_ID`.
- The MongoDB client is cached per process; do not create one per request.
- Legal holds, tombstones and vector tombstones live in the ledger collections,
  and the vector index reads the same tombstone documents, so an erasure hides
  the vector immediately.
- Credentials belong in the KeePass vault (`Xibalba Credentials.kdbx`), not in
  screenshots: the Atlas project API key and the `super_cortex_app` DB
  password are stored there. The DB-user password that the deployment uses is
  the one in the service env (`MONGODB_URI`); rotate it through the Atlas UI
  or Admin API (database-user passwords cannot be changed over a mongod
  connection), then update every consumer (`atlas.env`, Render env) together.
