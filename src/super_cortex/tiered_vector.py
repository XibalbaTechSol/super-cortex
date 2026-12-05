"""Churn-safe Tiered Vector Index: exact-scan write tail, immutable sealed segments, and version-aware tombstones."""
from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Sequence

VECTOR_INDEX_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS cortex_vector_tail (
    namespace            TEXT NOT NULL,
    fact_id              TEXT NOT NULL,
    vector_version       INTEGER NOT NULL DEFAULT 1,
    vector_json          TEXT NOT NULL,
    dim                  INTEGER NOT NULL,
    inserted_at_ms       INTEGER NOT NULL,
    PRIMARY KEY (namespace, fact_id, vector_version)
);

CREATE TABLE IF NOT EXISTS cortex_vector_segments (
    segment_id           TEXT NOT NULL,
    namespace            TEXT NOT NULL,
    fact_id              TEXT NOT NULL,
    vector_version       INTEGER NOT NULL DEFAULT 1,
    vector_json          TEXT NOT NULL,
    dim                  INTEGER NOT NULL,
    sealed_at_ms         INTEGER NOT NULL,
    PRIMARY KEY (segment_id, fact_id, vector_version)
);

CREATE INDEX IF NOT EXISTS idx_vector_segments_ns
    ON cortex_vector_segments (namespace, segment_id);
"""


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


class TieredVectorIndex:
    """HumemAI `tiervec`-inspired churn-safe vector store backed by SQLite.

    - Bounded exact-scan write tail gives 0ms read-after-write visibility.
    - Immutable sealed segments avoid in-place HNSW graph corruption on churn.
    - Monotonic version-aware tombstones in `cortex_vector_tombstones` filter out
      superseded/tombstoned vectors in O(1) prior to scoring.
    """

    def __init__(self, db_path: Path | str, *, tail_capacity: int = 512) -> None:
        if tail_capacity < 1:
            raise ValueError("tail_capacity must be >= 1")
        self.db_path = Path(db_path)
        self.tail_capacity = tail_capacity
        self._init_schema()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    def _init_schema(self) -> None:
        from .bitemporal_store import init_v2_schema

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._get_conn() as conn:
            init_v2_schema(conn)
            conn.executescript(VECTOR_INDEX_SCHEMA_SQL)

    def upsert_vector(
        self,
        namespace: str,
        fact_id: str,
        vector: Sequence[float],
        *,
        vector_version: int = 1,
        auto_seal: bool = True,
    ) -> str | None:
        """Insert vector into exact-scan write tail for immediate 0ms visibility.

        Returns `segment_id` if `auto_seal` triggered a tail flush, else `None`.
        """
        vec = [float(x) for x in vector]
        if not vec:
            raise ValueError("vector must be non-empty")
        now_ms = int(time.time() * 1000)
        vec_json = json.dumps(vec, separators=(",", ":"))

        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """INSERT OR REPLACE INTO cortex_vector_tail
                       (namespace, fact_id, vector_version, vector_json, dim, inserted_at_ms)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (namespace, fact_id, vector_version, vec_json, len(vec), now_ms),
                )
                tail_count = conn.execute(
                    "SELECT COUNT(*) AS c FROM cortex_vector_tail WHERE namespace = ?",
                    (namespace,),
                ).fetchone()["c"]
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        if auto_seal and tail_count >= self.tail_capacity:
            return self.seal_tail(namespace)
        return None

    def seal_tail(self, namespace: str) -> str | None:
        """Flush write tail into a new immutable sealed segment."""
        segment_id = f"seg_{uuid.uuid4().hex[:12]}"
        now_ms = int(time.time() * 1000)

        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    """SELECT fact_id, vector_version, vector_json, dim
                       FROM cortex_vector_tail WHERE namespace = ?""",
                    (namespace,),
                ).fetchall()
                if not rows:
                    conn.rollback()
                    return None
                conn.executemany(
                    """INSERT OR REPLACE INTO cortex_vector_segments
                       (segment_id, namespace, fact_id, vector_version, vector_json, dim, sealed_at_ms)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (segment_id, namespace, r["fact_id"], r["vector_version"], r["vector_json"], r["dim"], now_ms)
                        for r in rows
                    ],
                )
                conn.execute("DELETE FROM cortex_vector_tail WHERE namespace = ?", (namespace,))
                conn.commit()
                return segment_id
            except Exception:
                conn.rollback()
                raise

    def record_supersede_tombstone(
        self,
        namespace: str,
        fact_id: str,
        obsolete_up_to_ver: int,
        *,
        tx_time: int,
    ) -> None:
        """Monotonically advance `obsolete_up_to_ver` for `fact_id`."""
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """INSERT INTO cortex_vector_tombstones
                       (namespace, fact_id, obsolete_up_to_ver, purge_all_versions, recorded_at_tx)
                       VALUES (?, ?, ?, 0, ?)
                       ON CONFLICT(namespace, fact_id) DO UPDATE SET
                           obsolete_up_to_ver = MAX(obsolete_up_to_ver, excluded.obsolete_up_to_ver),
                           recorded_at_tx = MAX(recorded_at_tx, excluded.recorded_at_tx)""",
                    (namespace, fact_id, obsolete_up_to_ver, tx_time),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def record_purge_tombstone(self, namespace: str, fact_id: str, *, tx_time: int) -> None:
        """Mark all vector versions for `fact_id` as permanently purged."""
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """INSERT INTO cortex_vector_tombstones
                       (namespace, fact_id, obsolete_up_to_ver, purge_all_versions, recorded_at_tx)
                       VALUES (?, ?, 0, 1, ?)
                       ON CONFLICT(namespace, fact_id) DO UPDATE SET
                           purge_all_versions = 1,
                           recorded_at_tx = MAX(recorded_at_tx, excluded.recorded_at_tx)""",
                    (namespace, fact_id, tx_time),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def _load_tombstones(self, conn: sqlite3.Connection, namespace: str) -> dict[str, tuple[int, int]]:
        rows = conn.execute(
            "SELECT fact_id, obsolete_up_to_ver, purge_all_versions FROM cortex_vector_tombstones WHERE namespace = ?",
            (namespace,),
        ).fetchall()
        return {str(r["fact_id"]): (int(r["obsolete_up_to_ver"]), int(r["purge_all_versions"])) for r in rows}

    @staticmethod
    def _is_tombstoned(
        fact_id: str,
        version: int,
        tombstones: dict[str, tuple[int, int]],
    ) -> bool:
        tb = tombstones.get(fact_id)
        if tb is None:
            return False
        obsolete_up_to, purge_all = tb
        return purge_all == 1 or version <= obsolete_up_to

    def compact_segments(self, namespace: str) -> dict[str, Any]:
        """Merge all sealed segments for `namespace` and physically drop tombstoned vectors."""
        new_segment_id = f"seg_compact_{uuid.uuid4().hex[:10]}"
        now_ms = int(time.time() * 1000)

        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                tombstones = self._load_tombstones(conn, namespace)
                rows = conn.execute(
                    """SELECT segment_id, fact_id, vector_version, vector_json, dim
                       FROM cortex_vector_segments WHERE namespace = ?""",
                    (namespace,),
                ).fetchall()
                if not rows:
                    conn.rollback()
                    return {"segment_id": None, "kept": 0, "dropped": 0}

                latest_live: dict[str, tuple[int, str, int]] = {}
                dropped = 0
                for r in rows:
                    fid = str(r["fact_id"])
                    ver = int(r["vector_version"])
                    if self._is_tombstoned(fid, ver, tombstones):
                        dropped += 1
                        continue
                    prev = latest_live.get(fid)
                    if prev is None or ver > prev[0]:
                        if prev is not None:
                            dropped += 1
                        latest_live[fid] = (ver, str(r["vector_json"]), int(r["dim"]))
                    else:
                        dropped += 1

                conn.execute("DELETE FROM cortex_vector_segments WHERE namespace = ?", (namespace,))
                if latest_live:
                    conn.executemany(
                        """INSERT INTO cortex_vector_segments
                           (segment_id, namespace, fact_id, vector_version, vector_json, dim, sealed_at_ms)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        [
                            (new_segment_id, namespace, fid, ver, vjson, dim, now_ms)
                            for fid, (ver, vjson, dim) in latest_live.items()
                        ],
                    )
                conn.commit()
                return {
                    "segment_id": new_segment_id if latest_live else None,
                    "kept": len(latest_live),
                    "dropped": dropped,
                }
            except Exception:
                conn.rollback()
                raise

    def search(
        self,
        namespace: str,
        query_vector: Sequence[float],
        candidate_fact_ids: set[str] | None = None,
        top_k: int = 10,
    ) -> list[tuple[str, float]]:
        """Score exact-scan tail + sealed segments, strictly restricted to `candidate_fact_ids` and non-tombstoned versions."""
        if top_k <= 0:
            return []
        if candidate_fact_ids is not None and not candidate_fact_ids:
            return []
        qvec = [float(x) for x in query_vector]

        with self._get_conn() as conn:
            tombstones = self._load_tombstones(conn, namespace)
            tail_rows = conn.execute(
                "SELECT fact_id, vector_version, vector_json FROM cortex_vector_tail WHERE namespace = ?",
                (namespace,),
            ).fetchall()
            seg_rows = conn.execute(
                "SELECT fact_id, vector_version, vector_json FROM cortex_vector_segments WHERE namespace = ?",
                (namespace,),
            ).fetchall()

        # Deduplicate by highest live vector_version per fact_id
        best_vec: dict[str, tuple[int, list[float]]] = {}
        for row in (*tail_rows, *seg_rows):
            fid = str(row["fact_id"])
            if candidate_fact_ids is not None and fid not in candidate_fact_ids:
                continue
            ver = int(row["vector_version"])
            if self._is_tombstoned(fid, ver, tombstones):
                continue
            prev = best_vec.get(fid)
            if prev is None or ver > prev[0]:
                best_vec[fid] = (ver, json.loads(row["vector_json"]))

        scored = [
            (fid, _cosine_similarity(qvec, vec))
            for fid, (_, vec) in best_vec.items()
        ]
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:top_k]
