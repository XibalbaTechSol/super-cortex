"""Short-term memory in MongoDB: agent sessions and their ordered turns.

Turns are the raw conversation. They are append-only and indexed by
``(tenant, session, turn_index)``; extraction later promotes a contiguous run
into long-term memory. Nothing here interprets content.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping

from .tenancy import TenantContext

TURN_ROLES = ("user", "assistant", "tool", "system")
MAX_APPEND_RETRIES = 8


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class SessionRepository:
    def __init__(self, db: Any) -> None:
        self._sessions = db["agent_sessions"]
        self._turns = db["turns"]

    # -- sessions ---------------------------------------------------------------------------

    def start_session(
        self,
        ctx: TenantContext,
        *,
        namespace_id: str,
        session_id: str | None = None,
        agent_id: str | None = None,
        started_at: str | None = None,
    ) -> dict[str, Any]:
        ctx.require_namespace(namespace_id)
        resolved_agent = (agent_id or ctx.agent_id or "").strip()
        if not resolved_agent:
            raise ValueError("agent_id is required to start a session")
        sid = session_id or f"s_{uuid.uuid4().hex[:20]}"
        now = started_at or _now()
        self._sessions.update_one(
            {"tenant_id": ctx.tenant_id, "session_id": sid},
            {
                "$setOnInsert": {
                    "session_id": sid,
                    "tenant_id": ctx.tenant_id,
                    "namespace_id": namespace_id,
                    "agent_id": resolved_agent,
                    "started_at": now,
                    "ended_at": None,
                    "schema_version": 1,
                    "created_at": now,
                }
            },
            upsert=True,
        )
        session = self.session(ctx, sid)
        assert session is not None
        return session

    def session(self, ctx: TenantContext, session_id: str) -> dict[str, Any] | None:
        return self._sessions.find_one(
            {"tenant_id": ctx.tenant_id, "session_id": session_id,
             "namespace_id": {"$in": sorted(ctx.namespace_ids)}},
            {"_id": 0},
        )

    def end_session(self, ctx: TenantContext, session_id: str, ended_at: str | None = None) -> bool:
        result = self._sessions.update_one(
            {"tenant_id": ctx.tenant_id, "session_id": session_id,
             "namespace_id": {"$in": sorted(ctx.namespace_ids)}},
            {"$set": {"ended_at": ended_at or _now(), "updated_at": _now()}},
        )
        return bool(result.modified_count)

    def list_sessions(
        self,
        ctx: TenantContext,
        *,
        agent_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        query = ctx.scope_filter()
        if agent_id:
            query["agent_id"] = agent_id
        cursor = (
            self._sessions.find(query, {"_id": 0})
            .sort("started_at", -1)
            .limit(max(1, min(int(limit), 200)))
        )
        return list(cursor)

    # -- turns ------------------------------------------------------------------------------

    def record_turn(
        self,
        ctx: TenantContext,
        *,
        session_id: str,
        role: str,
        content: str,
        parent_turn_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        session = self.session(ctx, session_id)
        if session is None:
            raise PermissionError("session is not in the caller's scope")
        if role not in TURN_ROLES:
            raise ValueError(f"unknown turn role {role!r}; expected one of {TURN_ROLES}")

        now = created_at or _now()
        digest = content_hash(content)
        for _ in range(MAX_APPEND_RETRIES):
            last = self._turns.find_one(
                {"tenant_id": ctx.tenant_id, "session_id": session_id},
                sort=[("turn_index", -1)],
            )
            turn_index = (int(last["turn_index"]) + 1) if last else 1
            document = {
                "turn_id": f"turn_{uuid.uuid4().hex[:20]}",
                "tenant_id": ctx.tenant_id,
                "namespace_id": session["namespace_id"],
                "session_id": session_id,
                "turn_index": turn_index,
                "role": role,
                "content": content,
                "content_hash": digest,
                "parent_turn_id": parent_turn_id,
                "metadata": dict(metadata or {}),
                "promoted_at": None,
                "schema_version": 1,
                "created_at": now,
            }
            try:
                self._turns.insert_one(document)
            except Exception as exc:  # duplicate turn index: another writer won
                if "duplicate key" not in str(exc).lower():
                    raise
                continue
            document.pop("_id", None)
            return document
        raise RuntimeError("could not append a turn after retries")

    def turns(
        self,
        ctx: TenantContext,
        session_id: str,
        *,
        after_index: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        query = {
            **ctx.scope_filter(),
            "session_id": session_id,
            "turn_index": {"$gt": int(after_index)},
        }
        cursor = (
            self._turns.find(query, {"_id": 0})
            .sort("turn_index", 1)
            .limit(max(1, min(int(limit), 1000)))
        )
        return list(cursor)

    def recent_context(
        self, ctx: TenantContext, session_id: str, *, max_turns: int = 10
    ) -> list[dict[str, Any]]:
        """The last N turns, oldest first: the short-term prompt window."""
        rows = list(
            self._turns.find({**ctx.scope_filter(), "session_id": session_id}, {"_id": 0})
            .sort("turn_index", -1)
            .limit(max(1, int(max_turns)))
        )
        return list(reversed(rows))

    def mark_promoted(
        self,
        ctx: TenantContext,
        session_id: str,
        *,
        up_to_index: int,
        snapshot_id: str,
    ) -> int:
        """Mark a contiguous run as consumed by extraction."""
        result = self._turns.update_many(
            {
                **ctx.scope_filter(),
                "session_id": session_id,
                "turn_index": {"$lte": int(up_to_index)},
                "promoted_at": None,
            },
            {"$set": {"promoted_at": _now(), "snapshot_id": snapshot_id}},
        )
        return int(result.modified_count)
