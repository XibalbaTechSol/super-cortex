"""Bounded STAGING working-memory ring with deterministic LRU/LFU/FIFO eviction."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal

from .bitemporal_store import BitemporalLedger
from .crypto_v2 import canonical_json_bytes

EvictionPolicy = Literal["LRU", "LFU", "FIFO"]


@dataclass(frozen=True)
class EvictionReport:
    namespace: str
    policy_used: EvictionPolicy
    max_items: int
    active_staging_count: int
    evicted_fact_ids: list[str]
    evicted_count: int
    policy_trace_hash: str


class BoundedStagingRing:
    """Enforces working-memory capacity on `tier = 'STAGING'` without mutating the Committed Epistemic Plane.

    Eviction operates exclusively on `cortex_fact_telemetry.tier` (`'STAGING'` -> `'EVICTED'`),
    preserving `cortex_facts`, `cortex_event_log`, and `cortex_smt_nodes` intact.
    `EPISODIC` and `SEMANTIC` facts are strictly immune to staging eviction.
    """

    def __init__(
        self,
        ledger: BitemporalLedger,
        *,
        max_items: int = 256,
        eviction_policy: EvictionPolicy = "LRU",
    ) -> None:
        if max_items < 0:
            raise ValueError("max_items must be >= 0")
        if eviction_policy not in ("LRU", "LFU", "FIFO"):
            raise ValueError(f"unsupported eviction_policy: {eviction_policy!r}")
        self.ledger = ledger
        self.max_items = max_items
        self.eviction_policy: EvictionPolicy = eviction_policy

    def _order_clause(self) -> str:
        if self.eviction_policy == "LRU":
            return "COALESCE(t.last_accessed, t.time_added) ASC, f.fact_id ASC"
        if self.eviction_policy == "LFU":
            return "t.num_recalled ASC, f.fact_id ASC"
        return "t.time_added ASC, f.fact_id ASC"

    def list_staging(self, namespace: str) -> list[dict]:
        sql = f"""
            SELECT f.fact_id, f.namespace, f.subject_id, f.predicate, f.object_id,
                   t.tier, t.time_added, t.last_accessed, t.num_recalled, t.salience_score, t.segment_id
            FROM cortex_facts f
            JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
            WHERE f.namespace = ? AND f.status = 'ACTIVE' AND t.tier = 'STAGING'
              AND COALESCE(t.segment_id, '') != 'staging:evicted'
            ORDER BY {self._order_clause()}
        """
        with self.ledger._get_conn() as conn:
            return [dict(r) for r in conn.execute(sql, (namespace,)).fetchall()]

    def enforce_capacity(self, namespace: str) -> EvictionReport:
        """Evict oldest/least-used `STAGING` facts until count <= `max_items`."""
        with self.ledger._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    f"""SELECT f.fact_id
                        FROM cortex_facts f
                        JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
                        WHERE f.namespace = ? AND f.status = 'ACTIVE' AND t.tier = 'STAGING'
                          AND COALESCE(t.segment_id, '') != 'staging:evicted'
                        ORDER BY {self._order_clause()}""",
                    (namespace,),
                ).fetchall()
                total = len(rows)
                excess = max(0, total - self.max_items)
                evicted_ids = [str(rows[i]["fact_id"]) for i in range(excess)]
                if evicted_ids:
                    placeholders = ",".join("?" for _ in evicted_ids)
                    conn.execute(
                        f"UPDATE cortex_fact_telemetry SET segment_id = 'staging:evicted' WHERE fact_id IN ({placeholders})",
                        evicted_ids,
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        trace_payload = {
            "namespace": namespace,
            "policy": self.eviction_policy,
            "max_items": self.max_items,
            "evicted_fact_ids": evicted_ids,
        }
        trace_hash = hashlib.sha256(canonical_json_bytes(trace_payload)).hexdigest()
        return EvictionReport(
            namespace=namespace,
            policy_used=self.eviction_policy,
            max_items=self.max_items,
            active_staging_count=total - len(evicted_ids),
            evicted_fact_ids=evicted_ids,
            evicted_count=len(evicted_ids),
            policy_trace_hash=trace_hash,
        )
