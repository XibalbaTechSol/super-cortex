"""MongoDB-backed Tiered Vector Index.

Direct port of :class:`super_cortex.tiered_vector.TieredVectorIndex`: the same
exact-scan write tail, immutable sealed segments, version-aware tombstones and
compaction, stored as documents instead of SQLite tables.

The tombstone collection is shared with the bitemporal ledger
(``ledger_vector_tombstones``), exactly as ``cortex_vector_tombstones`` is
shared by the SQLite ledger and index: a TOMBSTONE or purge recorded by the
ledger immediately hides the vector versions here.
"""

from __future__ import annotations

import json
import math
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

from ..models import utc_now_iso
from .bitemporal import _SessionScoped


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    if denom <= 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / denom))
from .schema import SCHEMA_VERSION


class MongoTieredVectorIndex:
    """Churn-safe vector store on MongoDB with the SQLite index's semantics."""

    def __init__(
        self,
        db: Any,
        *,
        tenant_id: str,
        tail_capacity: int = 512,
        transactional: bool | None = None,
    ) -> None:
        if tail_capacity < 1:
            raise ValueError("tail_capacity must be >= 1")
        tenant = (tenant_id or "").strip()
        if not tenant:
            raise ValueError("tenant_id is required")
        self._db = db
        self._tenant_id = tenant
        self.tail_capacity = tail_capacity
        self._tail = db["vector_tail"]
        self._segments = db["vector_segments"]
        self._tombstones = db["ledger_vector_tombstones"]
        client = getattr(db, "client", None)
        if transactional is None:
            transactional = client is not None and hasattr(client, "start_session")
        self._client = client if transactional else None

    @staticmethod
    def _scoped(collection: Any, session: Any) -> Any:
        return _SessionScoped(collection, session)

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        if self._client is None:
            yield None
            return
        try:
            session = self._client.start_session()
            transaction = session.start_transaction()
            transaction.__enter__()
        except NotImplementedError:
            # Drivers without session support (mongomock) run without one;
            # the contract tests still exercise every query and write.
            yield None
            return
        try:
            yield session
        finally:
            try:
                transaction.__exit__(None, None, None)
            finally:
                session.close()

    def _scope(self, namespace: str) -> dict[str, Any]:
        return {"tenant_id": self._tenant_id, "namespace_id": namespace}

    # -- write tail and sealed segments ---------------------------------------------------

    def upsert_vector(
        self,
        namespace: str,
        fact_id: str,
        vector: Sequence[float],
        *,
        vector_version: int = 1,
        auto_seal: bool = True,
    ) -> str | None:
        """Upsert into the exact-scan tail; seals it when the tail is full."""
        vec = [float(x) for x in vector]
        if not vec:
            raise ValueError("vector must be non-empty")
        now_ms = int(time.time() * 1000)

        with self._transaction() as session:
            tail = self._scoped(self._tail, session)
            tail.update_one(
                {**self._scope(namespace), "fact_id": fact_id, "vector_version": vector_version},
                {
                    "$set": {"vector": vec, "dim": len(vec), "inserted_at_ms": now_ms},
                    "$setOnInsert": {
                        "schema_version": SCHEMA_VERSION,
                        "created_at": utc_now_iso(),
                    },
                },
                upsert=True,
            )
            tail_count = tail.count_documents(self._scope(namespace))

        if auto_seal and tail_count >= self.tail_capacity:
            return self.seal_tail(namespace)
        return None

    def seal_tail(self, namespace: str) -> str | None:
        """Flush the write tail into a new immutable sealed segment."""
        segment_id = f"seg_{uuid.uuid4().hex[:12]}"
        now_ms = int(time.time() * 1000)
        now_iso = utc_now_iso()

        with self._transaction() as session:
            tail = self._scoped(self._tail, session)
            segments = self._scoped(self._segments, session)
            rows = list(tail.find(self._scope(namespace), {"_id": 0}))
            if not rows:
                return None
            for row in rows:
                segments.replace_one(
                    {
                        **self._scope(namespace),
                        "segment_id": segment_id,
                        "fact_id": row["fact_id"],
                        "vector_version": row["vector_version"],
                    },
                    {
                        "tenant_id": self._tenant_id,
                        "namespace_id": namespace,
                        "segment_id": segment_id,
                        "fact_id": row["fact_id"],
                        "vector_version": row["vector_version"],
                        "vector": row["vector"],
                        "dim": row["dim"],
                        "sealed_at_ms": now_ms,
                        "schema_version": SCHEMA_VERSION,
                        "created_at": now_iso,
                    },
                    upsert=True,
                )
            tail.delete_many(self._scope(namespace))
        return segment_id

    # -- tombstones ----------------------------------------------------------------------

    def record_supersede_tombstone(
        self,
        namespace: str,
        fact_id: str,
        obsolete_up_to_ver: int,
        *,
        tx_time: int,
    ) -> None:
        """Monotonically advance ``obsolete_up_to_ver`` for ``fact_id``."""
        self._tombstones.update_one(
            {**self._scope(namespace), "fact_id": fact_id},
            {
                "$max": {
                    "obsolete_up_to_ver": obsolete_up_to_ver,
                    "recorded_at_tx": tx_time,
                },
                "$setOnInsert": {
                    "purge_all_versions": 0,
                    "schema_version": SCHEMA_VERSION,
                    "created_at": utc_now_iso(),
                },
            },
            upsert=True,
        )

    def record_purge_tombstone(self, namespace: str, fact_id: str, *, tx_time: int) -> None:
        """Mark all vector versions for ``fact_id`` as permanently purged."""
        self._tombstones.update_one(
            {**self._scope(namespace), "fact_id": fact_id},
            {
                "$max": {"recorded_at_tx": tx_time},
                "$set": {"purge_all_versions": 1},
                "$setOnInsert": {
                    "obsolete_up_to_ver": 0,
                    "schema_version": SCHEMA_VERSION,
                    "created_at": utc_now_iso(),
                },
            },
            upsert=True,
        )

    def _load_tombstones(self, namespace: str) -> dict[str, tuple[int, int]]:
        rows = self._tombstones.find(self._scope(namespace), {"_id": 0})
        return {
            str(row["fact_id"]): (
                int(row["obsolete_up_to_ver"]),
                int(row["purge_all_versions"]),
            )
            for row in rows
        }

    @staticmethod
    def _is_tombstoned(
        fact_id: str,
        version: int,
        tombstones: dict[str, tuple[int, int]],
    ) -> bool:
        entry = tombstones.get(fact_id)
        if entry is None:
            return False
        obsolete_up_to, purge_all = entry
        return purge_all == 1 or version <= obsolete_up_to

    # -- compaction and search -----------------------------------------------------------

    def compact_segments(self, namespace: str) -> dict[str, Any]:
        """Merge sealed segments and physically drop tombstoned vectors."""
        new_segment_id = f"seg_compact_{uuid.uuid4().hex[:10]}"
        now_ms = int(time.time() * 1000)
        now_iso = utc_now_iso()

        with self._transaction() as session:
            segments = self._scoped(self._segments, session)
            tombstones = self._load_tombstones(namespace)
            rows = list(segments.find(self._scope(namespace), {"_id": 0}))
            if not rows:
                return {"segment_id": None, "kept": 0, "dropped": 0}

            latest_live: dict[str, tuple[int, list[float], int]] = {}
            dropped = 0
            for row in rows:
                fact_id = str(row["fact_id"])
                version = int(row["vector_version"])
                if self._is_tombstoned(fact_id, version, tombstones):
                    dropped += 1
                    continue
                previous = latest_live.get(fact_id)
                if previous is None or version > previous[0]:
                    if previous is not None:
                        dropped += 1
                    latest_live[fact_id] = (version, row["vector"], int(row["dim"]))
                else:
                    dropped += 1

            segments.delete_many(self._scope(namespace))
            for fact_id, (version, vector, dim) in latest_live.items():
                segments.replace_one(
                    {
                        **self._scope(namespace),
                        "segment_id": new_segment_id,
                        "fact_id": fact_id,
                        "vector_version": version,
                    },
                    {
                        "tenant_id": self._tenant_id,
                        "namespace_id": namespace,
                        "segment_id": new_segment_id,
                        "fact_id": fact_id,
                        "vector_version": version,
                        "vector": vector,
                        "dim": dim,
                        "sealed_at_ms": now_ms,
                        "schema_version": SCHEMA_VERSION,
                        "created_at": now_iso,
                    },
                    upsert=True,
                )

        return {
            "segment_id": new_segment_id if latest_live else None,
            "kept": len(latest_live),
            "dropped": dropped,
        }

    def search(
        self,
        namespace: str,
        query_vector: Sequence[float],
        candidate_fact_ids: set[str] | None = None,
        top_k: int = 10,
    ) -> list[tuple[str, float]]:
        """Score tail and segments, restricted to candidates and live versions."""
        if top_k <= 0:
            return []
        if candidate_fact_ids is not None and not candidate_fact_ids:
            return []
        qvec = [float(x) for x in query_vector]

        tombstones = self._load_tombstones(namespace)
        tail_rows = self._tail.find(self._scope(namespace), {"_id": 0})
        segment_rows = self._segments.find(self._scope(namespace), {"_id": 0})

        best_vector: dict[str, tuple[int, list[float]]] = {}
        for row in (*tail_rows, *segment_rows):
            fact_id = str(row["fact_id"])
            if candidate_fact_ids is not None and fact_id not in candidate_fact_ids:
                continue
            version = int(row["vector_version"])
            if self._is_tombstoned(fact_id, version, tombstones):
                continue
            previous = best_vector.get(fact_id)
            if previous is None or version > previous[0]:
                vector = row["vector"]
                if isinstance(vector, str):
                    vector = json.loads(vector)
                best_vector[fact_id] = (version, vector)

        scored = [
            (fact_id, _cosine_similarity(qvec, vector))
            for fact_id, (_, vector) in best_vector.items()
        ]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_k]
