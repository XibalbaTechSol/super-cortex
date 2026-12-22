"""Bounded STAGING working-memory ring with deterministic LRU/LFU/FIFO eviction."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from .crypto_v2 import canonical_json_bytes

EvictionPolicy = Literal["LRU", "LFU", "FIFO"]


class StagingLedger(Protocol):
    """The ledger surface the ring needs (both bitemporal backends provide it)."""

    def list_staging_facts(self, namespace: str) -> list[dict[str, Any]]: ...

    def evict_staging_facts(self, fact_ids: list[str]) -> None: ...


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
        ledger: StagingLedger,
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

    def _sort_key(self, row: dict[str, Any]) -> tuple[Any, ...]:
        if self.eviction_policy == "LRU":
            last_accessed = row["last_accessed"]
            return (row["time_added"] if last_accessed is None else last_accessed, row["fact_id"])
        if self.eviction_policy == "LFU":
            return (row["num_recalled"], row["fact_id"])
        return (row["time_added"], row["fact_id"])

    def list_staging(self, namespace: str) -> list[dict]:
        rows = self.ledger.list_staging_facts(namespace)
        return sorted(rows, key=self._sort_key)

    def enforce_capacity(self, namespace: str) -> EvictionReport:
        """Evict oldest/least-used `STAGING` facts until count <= `max_items`."""
        rows = self.list_staging(namespace)
        total = len(rows)
        excess = max(0, total - self.max_items)
        evicted_ids = [str(rows[i]["fact_id"]) for i in range(excess)]
        if evicted_ids:
            self.ledger.evict_staging_facts(evicted_ids)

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
