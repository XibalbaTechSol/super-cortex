"""One-shot verbatim copy of the v2 bitemporal ledger from SQLite to MongoDB.

Unlike :mod:`super_cortex.migration_v2`, which re-derives facts from v1
memories (and rebuilds the whole 256-level SMT path for each one), this copies
an already-built ledger: every event, fact, telemetry row, SMT node, vector
tombstone, legal hold and namespace head keeps its id and hash. The chains
therefore verify unchanged, and the expensive part is not repeated.

The copy is an idempotent upsert keyed by each document's natural identity, so
it can be re-run after an interruption.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable

from pymongo import UpdateOne

from .models import utc_now_iso
from .mongo.bitemporal import MongoBitemporalLedger
from .mongo.schema import SCHEMA_VERSION

Document = tuple[dict[str, Any], dict[str, Any], dict[str, Any]]  # key, $set, $setOnInsert


def _connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _copy_stream(
    conn: sqlite3.Connection,
    sql: str,
    collection: Any,
    build: Callable[[dict[str, Any]], Document],
    *,
    batch_size: int,
) -> int:
    total = 0
    operations: list[UpdateOne] = []
    for row in conn.execute(sql):
        key, set_fields, insert_fields = build(dict(row))
        update: dict[str, Any] = {"$set": set_fields}
        if insert_fields:
            update["$setOnInsert"] = insert_fields
        operations.append(UpdateOne(key, update, upsert=True))
        if len(operations) >= batch_size:
            collection.bulk_write(operations, ordered=False)
            total += len(operations)
            operations = []
    if operations:
        collection.bulk_write(operations, ordered=False)
        total += len(operations)
    return total


def migrate_v2_ledger_to_mongo(
    sqlite_path: Path | str,
    ledger: MongoBitemporalLedger,
    *,
    batch_size: int = 1000,
) -> dict[str, int]:
    """Copy every v2 ledger table into ``ledger``'s MongoDB collections."""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    tenant = ledger._tenant_id
    now = utc_now_iso()
    conn = _connect(sqlite_path)
    try:
        summary: dict[str, int] = {}

        def namespace(row: dict[str, Any]) -> Document:
            return (
                {"tenant_id": tenant, "namespace_id": row["namespace"]},
                {
                    "chain_head_hash": row["chain_head_hash"],
                    "merkle_state_root": row["merkle_state_root"],
                    "chain_seq": int(row["chain_seq"]),
                    "checkpoint_pubkey": row["checkpoint_pubkey"],
                    "updated_at_tx": int(row["updated_at_tx"]),
                },
                {"schema_version": SCHEMA_VERSION, "created_at": now},
            )

        summary["namespaces"] = _copy_stream(
            conn, "SELECT * FROM cortex_namespaces", ledger._namespaces, namespace,
            batch_size=batch_size,
        )

        def event(row: dict[str, Any]) -> Document:
            return (
                {"tenant_id": tenant, "namespace_id": row["namespace"], "seq": int(row["seq"])},
                {
                    "op": row["op"],
                    "fact_id": row["fact_id"],
                    "target_fact_id": row["target_fact_id"],
                    "valid_from": row["valid_from"],
                    "valid_to": row["valid_to"],
                    "tx_from": row["tx_from"],
                    "tx_to": row["tx_to"],
                    "payload_commitment": row["payload_commitment"],
                    "policy_trace_hash": row["policy_trace_hash"],
                    "prev_event_hash": row["prev_event_hash"],
                    "event_hash": row["event_hash"],
                    "actor_id": row["actor_id"],
                    "purpose_tag": row["purpose_tag"],
                },
                {"schema_version": SCHEMA_VERSION, "created_at": now},
            )

        summary["events"] = _copy_stream(
            conn, "SELECT * FROM cortex_event_log ORDER BY namespace, seq", ledger._events, event,
            batch_size=batch_size,
        )

        def fact(row: dict[str, Any]) -> Document:
            return (
                {"tenant_id": tenant, "fact_id": row["fact_id"]},
                {
                    "namespace_id": row["namespace"],
                    "subject_id": row["subject_id"],
                    "predicate": row["predicate"],
                    "object_id": row["object_id"],
                    "claim_json": row["claim_json"],
                    "salt_hex": row["salt_hex"],
                    "payload_commitment": row["payload_commitment"],
                    "extractor_version": row["extractor_version"],
                    "source_doc_hash": row["source_doc_hash"],
                    "status": row["status"],
                    "superseded_by_id": row["superseded_by_id"],
                    "valid_from": row["valid_from"],
                    "valid_to": row["valid_to"],
                    "tx_from": row["tx_from"],
                    "tx_to": row["tx_to"],
                    "created_event_seq": row["created_event_seq"],
                    "updated_event_seq": row["updated_event_seq"],
                },
                {"schema_version": SCHEMA_VERSION, "created_at": now},
            )

        summary["facts"] = _copy_stream(
            conn, "SELECT * FROM cortex_facts", ledger._facts, fact, batch_size=batch_size
        )

        def telemetry(row: dict[str, Any]) -> Document:
            return (
                {"tenant_id": tenant, "fact_id": row["fact_id"]},
                {
                    "namespace_id": row["namespace"],
                    "tier": row["tier"],
                    "time_added": row["time_added"],
                    "last_accessed": row["last_accessed"],
                    "num_recalled": row["num_recalled"],
                    "salience_score": row["salience_score"],
                    "corroboration_count": row["corroboration_count"],
                    "vector_version": row["vector_version"],
                    "segment_id": row["segment_id"],
                    "updated_at_ms": row["updated_at_ms"],
                },
                {"schema_version": SCHEMA_VERSION, "created_at": now},
            )

        summary["telemetry"] = _copy_stream(
            conn, "SELECT * FROM cortex_fact_telemetry", ledger._telemetry, telemetry,
            batch_size=batch_size,
        )

        def smt_node(row: dict[str, Any]) -> Document:
            return (
                {
                    "tenant_id": tenant,
                    "namespace_id": row["namespace"],
                    "depth": int(row["depth"]),
                    "prefix_hex": row["prefix_hex"],
                },
                {"node_hash": bytes.fromhex(row["node_hash"]), "updated_at": now},
                {"schema_version": SCHEMA_VERSION, "created_at": now},
            )

        summary["smt_nodes"] = _copy_stream(
            conn, "SELECT * FROM cortex_smt_nodes", ledger._smt, smt_node, batch_size=batch_size
        )

        def vector_tombstone(row: dict[str, Any]) -> Document:
            return (
                {
                    "tenant_id": tenant,
                    "namespace_id": row["namespace"],
                    "fact_id": row["fact_id"],
                },
                {
                    "obsolete_up_to_ver": int(row["obsolete_up_to_ver"]),
                    "purge_all_versions": int(row["purge_all_versions"]),
                    "recorded_at_tx": int(row["recorded_at_tx"]),
                },
                {"schema_version": SCHEMA_VERSION, "created_at": now},
            )

        summary["vector_tombstones"] = _copy_stream(
            conn, "SELECT * FROM cortex_vector_tombstones", ledger._vector_tombstones,
            vector_tombstone, batch_size=batch_size,
        )

        def legal_hold(row: dict[str, Any]) -> Document:
            try:
                scope = json.loads(row["scope_fact_ids"]) if row["scope_fact_ids"] else None
            except (TypeError, ValueError):
                scope = None
            return (
                {"tenant_id": tenant, "hold_id": row["hold_id"]},
                {
                    "namespace_id": row["namespace"],
                    "reason": row["reason"],
                    "placed_at_tx": row["placed_at_tx"],
                    "expires_at_tx": row["expires_at_tx"],
                    "released_at_tx": row["released_at_tx"],
                    "scope_fact_ids": scope,
                },
                {"schema_version": SCHEMA_VERSION, "created_at": now},
            )

        summary["legal_holds"] = _copy_stream(
            conn, "SELECT * FROM cortex_legal_holds", ledger._legal_holds, legal_hold,
            batch_size=batch_size,
        )

        return summary
    finally:
        conn.close()


def verify_migrated_ledger(ledger: MongoBitemporalLedger) -> dict[str, Any]:
    """Verify every copied chain and report per-namespace validity."""
    results: dict[str, Any] = {}
    for document in ledger._namespaces.find(
        {"tenant_id": ledger._tenant_id}, {"_id": 0, "namespace_id": 1}
    ):
        namespace = str(document["namespace_id"])
        check = ledger.verify_namespace_chain(namespace)
        results[namespace] = {
            "valid": bool(check.get("valid")),
            "error": check.get("error"),
        }
    return results
