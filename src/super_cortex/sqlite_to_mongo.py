"""One-shot copy of the v1 SQLite provenance plane into MongoDB.

The v2 bitemporal ledger has its own migrator (:mod:`super_cortex.migration_v2`).
This moves the v1 data plane the runtime reads: memories, relations, entities,
scopes and agents.

The v1 event chain is a single global chain - the ``events`` table has no
namespace or seq column - so it cannot be replayed into the per-namespace
MongoDB chain without changing historical hashes. It is deliberately left in
the SQLite archive.

Every write is an idempotent upsert: running the copy twice changes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from pymongo import UpdateOne

from .models import AgentRecord, MemoryRecord, ScopeRecord, utc_now_iso
from .mongo.schema import SCHEMA_VERSION
from .mongo.store import MongoStore


class _BufferedCollection:
    """Queue ``update_one`` calls and apply them as one unordered bulk write."""

    def __init__(self, collection: Any, batch_size: int) -> None:
        self._collection = collection
        self._batch_size = batch_size
        self._operations: list[UpdateOne] = []
        self.written = 0

    def __getattr__(self, name: str) -> Any:
        if name in ("find", "find_one", "count_documents", "aggregate", "distinct"):
            self.flush()
        return getattr(self._collection, name)

    def update_one(self, filter: Any, update: Any, upsert: bool = False, **kwargs: Any) -> Any:
        if kwargs:
            return self._collection.update_one(filter, update, upsert=upsert, **kwargs)
        self._operations.append(UpdateOne(filter, update, upsert=upsert))
        if len(self._operations) >= self._batch_size:
            self.flush()
        return None

    def flush(self) -> None:
        if self._operations:
            self._collection.bulk_write(self._operations, ordered=False)
            self.written += len(self._operations)
            self._operations = []


def _connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _json(value: Any, fallback: Any) -> Any:
    try:
        return json.loads(value) if value else fallback
    except (TypeError, ValueError):
        return fallback


def _bulk(collection: Any, operations: list[UpdateOne], batch_size: int) -> int:
    total = 0
    for start in range(0, len(operations), batch_size):
        batch = operations[start : start + batch_size]
        collection.bulk_write(batch, ordered=False)
        total += len(batch)
    return total


def _copy_memories(
    conn: sqlite3.Connection, mongo_store: MongoStore, batch_size: int
) -> int:
    buffered = _BufferedCollection(mongo_store._memories, batch_size)
    mongo_store._memories = buffered
    try:
        for row in conn.execute("SELECT * FROM memories ORDER BY created_at, id"):
            metadata = _json(row["metadata_json"], {})
            mongo_store.save_memory(
                MemoryRecord(
                    id=row["id"],
                    source_id=row["source_id"],
                    text=row["text"],
                    epistemic_class=row["epistemic_class"],
                    memory_type=row["memory_type"],
                    lifecycle_status=row["lifecycle_status"],
                    content_hash=row["content_hash"],
                    namespace=row["namespace"],
                    metadata=metadata if isinstance(metadata, dict) else {},
                    created_at=row["created_at"],
                    updated_at=row["updated_at"] or row["created_at"],
                )
            )
    finally:
        buffered.flush()
        mongo_store._memories = buffered._collection
    return buffered.written


def _copy_relations(
    conn: sqlite3.Connection, mongo_store: MongoStore, batch_size: int
) -> int:
    now = utc_now_iso()
    namespace = mongo_store._default_namespace
    tenant = mongo_store._ctx.tenant_id
    operations = []
    for row in conn.execute("SELECT * FROM relations ORDER BY created_at, relation_id"):
        operations.append(
            UpdateOne(
                {"tenant_id": tenant, "relation_id": row["relation_id"]},
                {
                    "$set": {
                        "namespace_id": namespace,
                        "subject": row["subject"],
                        "predicate": row["predicate"],
                        "object": row["object"],
                        "confidence": row["confidence"],
                        "evidence_links": _json(row["evidence_links_json"], []),
                        "updated_at": now,
                    },
                    "$setOnInsert": {
                        "relation_id": row["relation_id"],
                        "schema_version": SCHEMA_VERSION,
                        "created_at": row["created_at"],
                    },
                },
                upsert=True,
            )
        )
    return _bulk(mongo_store._relations, operations, batch_size)


def _copy_entities(
    conn: sqlite3.Connection, mongo_store: MongoStore, batch_size: int
) -> int:
    now = utc_now_iso()
    namespace = mongo_store._default_namespace
    tenant = mongo_store._ctx.tenant_id
    operations = []
    for row in conn.execute("SELECT * FROM entities ORDER BY created_at, entity_id"):
        operations.append(
            UpdateOne(
                {"tenant_id": tenant, "namespace_id": namespace, "label": row["label"]},
                {
                    "$set": {
                        "aliases": _json(row["aliases_json"], []),
                        "evidence_links": _json(row["evidence_links_json"], []),
                        "updated_at": now,
                    },
                    "$setOnInsert": {
                        "entity_id": row["entity_id"],
                        "schema_version": SCHEMA_VERSION,
                        "created_at": row["created_at"],
                    },
                },
                upsert=True,
            )
        )
    return _bulk(mongo_store._entities, operations, batch_size)


def _copy_scopes(conn: sqlite3.Connection, mongo_store: MongoStore, batch_size: int) -> int:
    buffered = _BufferedCollection(mongo_store._scopes, batch_size)
    mongo_store._scopes = buffered
    try:
        for row in conn.execute("SELECT * FROM scopes ORDER BY created_at, scope_id"):
            mongo_store.save_scope(
                ScopeRecord(
                    scope_id=row["scope_id"],
                    name=row["name"],
                    scope_type=row["scope_type"],
                    agent_id=row["agent_id"],
                    description=row["description"] or "",
                    created_at=row["created_at"],
                )
            )
    finally:
        buffered.flush()
        mongo_store._scopes = buffered._collection
    return buffered.written


def _copy_agents(conn: sqlite3.Connection, mongo_store: MongoStore, batch_size: int) -> int:
    buffered = _BufferedCollection(mongo_store._agents, batch_size)
    mongo_store._agents = buffered
    try:
        for row in conn.execute("SELECT * FROM agents ORDER BY created_at, agent_id"):
            mongo_store.save_agent(
                AgentRecord(
                    agent_id=row["agent_id"],
                    name=row["name"],
                    default_scope_id=row["default_scope_id"],
                    client_type=row["client_type"],
                    status=row["status"],
                    last_active_at=row["last_active_at"],
                    created_at=row["created_at"],
                    did=row["did"],
                    tenant_id=None,
                )
            )
    finally:
        buffered.flush()
        mongo_store._agents = buffered._collection
    return buffered.written


def migrate_sqlite_to_mongo(
    sqlite_path: Path | str,
    mongo_store: MongoStore,
    *,
    batch_size: int = 1000,
) -> dict[str, int]:
    """Copy the v1 data plane into ``mongo_store``; returns rows written per group.

    ``mongo_store``'s tenant context must cover every namespace a memory lives
    in, or ``save_memory`` refuses the record.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    conn = _connect(sqlite_path)
    try:
        return {
            "memories": _copy_memories(conn, mongo_store, batch_size),
            "relations": _copy_relations(conn, mongo_store, batch_size),
            "entities": _copy_entities(conn, mongo_store, batch_size),
            "scopes": _copy_scopes(conn, mongo_store, batch_size),
            "agents": _copy_agents(conn, mongo_store, batch_size),
        }
    finally:
        conn.close()
