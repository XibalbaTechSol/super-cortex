"""Hash-chained provenance in MongoDB.

The event log is the source of truth, not a mutable head pointer. Each append
reads the last event for its namespace, computes ``seq + 1`` and the next hash,
then inserts under a unique ``(tenant, namespace, seq)`` index. A concurrent
writer loses the insert and retries against the winner's event, so the chain
stays linear with no gaps. ``namespace_heads`` is a recomputable checkpoint.

Hash formula matches the SQLite ledger exactly, so a migrated chain verifies
unchanged:

    H_i = sha256(H_{i-1} : timestamp : actor : transition : canonical_json(payload))
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from .tenancy import TenantContext

GENESIS_HASH = "0" * 64
MAX_APPEND_RETRIES = 8


def canonical_json(data: Any) -> str:
    """Deterministic canonical JSON, matching the SQLite ledger."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def compute_event_hash(
    prior_hash: str, timestamp: str, actor: str, transition: str, payload_json: str
) -> str:
    return sha256_hex(f"{prior_hash}:{timestamp}:{actor}:{transition}:{payload_json}")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ProvenanceEvent:
    event_id: str
    tenant_id: str
    namespace_id: str
    seq: int
    prior_hash: str
    event_hash: str
    actor: str
    transition: str
    timestamp: str
    payload: dict[str, Any]


class ProvenanceRepository:
    """Append-only, per-namespace hash chain."""

    def __init__(self, db: Any) -> None:
        self._events = db["events"]
        self._heads = db["namespace_heads"]

    # -- writes -----------------------------------------------------------------------------

    def append_event(
        self,
        ctx: TenantContext,
        *,
        namespace_id: str,
        actor: str,
        transition: str,
        payload: Mapping[str, Any],
        timestamp: str | None = None,
        event_id: str | None = None,
    ) -> ProvenanceEvent:
        ctx.require_namespace(namespace_id)
        stamp = timestamp or _now()
        payload_json = canonical_json(dict(payload))

        for _ in range(MAX_APPEND_RETRIES):
            last = self._events.find_one(
                {"tenant_id": ctx.tenant_id, "namespace_id": namespace_id},
                sort=[("seq", -1)],
            )
            prior_hash = last["event_hash"] if last else GENESIS_HASH
            seq = (int(last["seq"]) + 1) if last else 1
            event_hash = compute_event_hash(prior_hash, stamp, actor, transition, payload_json)
            document = {
                "event_id": event_id or f"evt_{uuid.uuid4().hex}",
                "tenant_id": ctx.tenant_id,
                "namespace_id": namespace_id,
                "seq": seq,
                "prior_hash": prior_hash,
                "event_hash": event_hash,
                "actor_id": actor,
                "transition": transition,
                "timestamp": stamp,
                "payload_json": payload_json,
                "schema_version": 1,
                "created_at": stamp,
            }
            try:
                self._events.insert_one(document)
            except Exception as exc:  # duplicate seq: another writer won the race
                if "duplicate key" not in str(exc).lower():
                    raise
                continue
            return ProvenanceEvent(
                event_id=document["event_id"],
                tenant_id=ctx.tenant_id,
                namespace_id=namespace_id,
                seq=seq,
                prior_hash=prior_hash,
                event_hash=event_hash,
                actor=actor,
                transition=transition,
                timestamp=stamp,
                payload=dict(payload),
            )
        raise RuntimeError("could not append to the provenance chain after retries")

    def checkpoint(self, ctx: TenantContext, *, namespace_id: str) -> dict[str, Any]:
        """Project the current head into ``namespace_heads`` (recomputable)."""
        ctx.require_namespace(namespace_id)
        latest = self._events.find_one(
            {"tenant_id": ctx.tenant_id, "namespace_id": namespace_id},
            sort=[("seq", -1)],
        )
        seq = int(latest["seq"]) if latest else 0
        head_hash = latest["event_hash"] if latest else GENESIS_HASH
        self._heads.update_one(
            {"tenant_id": ctx.tenant_id, "namespace_id": namespace_id},
            {
                "$set": {"seq": seq, "head_hash": head_hash, "updated_at": _now()},
                "$setOnInsert": {
                    "tenant_id": ctx.tenant_id,
                    "namespace_id": namespace_id,
                    "schema_version": 1,
                    "created_at": _now(),
                },
            },
            upsert=True,
        )
        return {"seq": seq, "head_hash": head_hash}

    # -- reads ------------------------------------------------------------------------------

    def head(self, ctx: TenantContext, *, namespace_id: str) -> dict[str, Any]:
        ctx.require_namespace(namespace_id)
        latest = self._events.find_one(
            {"tenant_id": ctx.tenant_id, "namespace_id": namespace_id},
            sort=[("seq", -1)],
            projection={"_id": 0},
        )
        if latest is None:
            return {"seq": 0, "head_hash": GENESIS_HASH}
        return {"seq": int(latest["seq"]), "head_hash": latest["event_hash"]}

    def events(
        self,
        ctx: TenantContext,
        *,
        namespace_id: str,
        from_seq: int = 1,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        ctx.require_namespace(namespace_id)
        cursor = (
            self._events.find(
                {
                    "tenant_id": ctx.tenant_id,
                    "namespace_id": namespace_id,
                    "seq": {"$gte": int(from_seq)},
                },
                {"_id": 0},
            )
            .sort("seq", 1)
            .limit(max(1, min(int(limit), 1000)))
        )
        return list(cursor)

    def verify_chain(self, ctx: TenantContext, *, namespace_id: str) -> dict[str, Any]:
        """Recompute the chain exactly as the SQLite verifier does."""
        ctx.require_namespace(namespace_id)
        rows = list(
            self._events.find(
                {"tenant_id": ctx.tenant_id, "namespace_id": namespace_id}, {"_id": 0}
            ).sort("seq", 1)
        )
        if not rows:
            return {"valid": True, "event_count": 0, "head_hash": GENESIS_HASH}

        expected_prior = GENESIS_HASH
        for index, row in enumerate(rows):
            if int(row["seq"]) != index + 1:
                return {
                    "valid": False,
                    "error": f"Sequence gap at index {index}",
                    "event_id": row.get("event_id"),
                    "expected_seq": index + 1,
                    "found_seq": row["seq"],
                }
            if row["prior_hash"] != expected_prior:
                return {
                    "valid": False,
                    "error": f"Prior hash mismatch at index {index}",
                    "event_id": row.get("event_id"),
                    "expected_prior": expected_prior,
                    "found_prior": row["prior_hash"],
                }
            computed = compute_event_hash(
                row["prior_hash"],
                row["timestamp"],
                row["actor_id"],
                row["transition"],
                row["payload_json"],
            )
            if computed != row["event_hash"]:
                return {
                    "valid": False,
                    "error": f"Event hash corruption at index {index}",
                    "event_id": row.get("event_id"),
                    "expected_hash": computed,
                    "found_hash": row["event_hash"],
                }
            expected_prior = row["event_hash"]

        return {"valid": True, "event_count": len(rows), "head_hash": expected_prior}
