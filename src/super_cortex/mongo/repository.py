"""Tenant-enforced MongoDB repositories.

No method accepts a raw filter. Every read and write goes through a
``TenantContext``, and ``save`` refuses a document whose namespace is outside
the caller's scope rather than silently relocating it.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .search import (
    atlas_search_stage,
    rank_fusion_pipeline,
    reciprocal_rank_fusion,
    vector_search_stage,
)
from .tenancy import TenantContext

SCHEMA_VERSION = 1


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryRepository:
    """CRUD and search over ``memories`` and ``memory_sources``."""

    def __init__(self, db: Any) -> None:
        self._db = db
        self._memories = db["memories"]
        self._sources = db["memory_sources"]

    # -- writes -----------------------------------------------------------------------------

    def save(self, ctx: TenantContext, record: Mapping[str, Any]) -> str:
        memory_id = str(record.get("memory_id") or record.get("_id") or "").strip()
        if not memory_id:
            raise ValueError("memory_id is required")
        namespace_id = str(record.get("namespace_id") or "").strip()
        if not namespace_id:
            raise ValueError("namespace_id is required")
        ctx.require_namespace(namespace_id)

        document = dict(record)
        document.pop("_id", None)
        document["memory_id"] = memory_id
        document["namespace_id"] = namespace_id
        document = ctx.stamp(document)
        document.setdefault("schema_version", SCHEMA_VERSION)
        now = _now()
        document.setdefault("created_at", now)
        document["updated_at"] = now

        self._memories.update_one(
            {"memory_id": memory_id, **ctx.scope_filter()},
            {"$set": document},
            upsert=True,
        )
        return memory_id

    def add_source(
        self,
        ctx: TenantContext,
        *,
        memory_id: str,
        doc_id: str,
        doc_version: int,
        quote: str,
        chunk_id: str | None = None,
    ) -> None:
        memory = self.get(ctx, memory_id)
        if memory is None:
            raise PermissionError("memory is not in the caller's scope")
        namespace_id = str(memory["namespace_id"])
        document = ctx.stamp(
            {
                "memory_id": memory_id,
                "namespace_id": namespace_id,
                "doc_id": doc_id,
                "doc_version": int(doc_version),
                "chunk_id": chunk_id,
                "quote": quote,
                "schema_version": SCHEMA_VERSION,
                "created_at": _now(),
            }
        )
        self._sources.insert_one(document)

    def set_lifecycle(self, ctx: TenantContext, memory_id: str, status: str) -> bool:
        result = self._memories.update_one(
            {"memory_id": memory_id, **ctx.scope_filter()},
            {"$set": {"lifecycle_status": status, "updated_at": _now()}},
        )
        return bool(result.modified_count)

    # -- reads -------------------------------------------------------------------------------

    def get(self, ctx: TenantContext, memory_id: str) -> dict[str, Any] | None:
        return self._memories.find_one(
            {"memory_id": memory_id, **ctx.scope_filter()}, {"_id": 0}
        )

    def list(
        self,
        ctx: TenantContext,
        *,
        memory_type: str | None = None,
        epistemic_class: str | None = None,
        lifecycle_status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        extra: dict[str, Any] = {}
        if memory_type:
            extra["memory_type"] = memory_type
        if epistemic_class:
            extra["epistemic_class"] = epistemic_class
        if lifecycle_status:
            extra["lifecycle_status"] = lifecycle_status
        cursor = (
            self._memories.find(ctx.query_filter(extra), {"_id": 0})
            .sort("created_at", -1)
            .skip(max(0, int(offset)))
            .limit(max(1, min(int(limit), 500)))
        )
        return list(cursor)

    def count(self, ctx: TenantContext) -> int:
        return int(self._memories.count_documents(ctx.scope_filter()))

    # -- search ------------------------------------------------------------------------------

    def vector_search(
        self,
        ctx: TenantContext,
        query_vector: Sequence[float],
        *,
        index: str,
        path: str = "embedding",
        limit: int = 10,
        num_candidates: int | None = None,
    ) -> list[dict[str, Any]]:
        pipeline = [
            vector_search_stage(
                ctx=ctx,
                index=index,
                query_vector=query_vector,
                path=path,
                limit=limit,
                num_candidates=num_candidates,
            ),
            {"$limit": int(limit)},
            {"$unset": ["embedding"]},
        ]
        return list(self._memories.aggregate(pipeline))

    def text_search(
        self,
        ctx: TenantContext,
        query: str,
        *,
        index: str,
        path: str = "text",
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        pipeline = [
            atlas_search_stage(ctx=ctx, index=index, query=query, path=path),
            {"$limit": int(limit)},
        ]
        return list(self._memories.aggregate(pipeline))

    def hybrid_search(
        self,
        ctx: TenantContext,
        *,
        query_text: str,
        query_vector: Sequence[float],
        vector_index: str,
        search_index: str,
        limit: int = 10,
        path: str = "embedding",
        text_path: str = "text",
    ) -> list[dict[str, Any]]:
        """Portable hybrid: run both legs, fuse ranks in the application."""
        vector_hits = self.vector_search(
            ctx, query_vector, index=vector_index, path=path, limit=limit
        )
        text_hits = self.text_search(
            ctx, query_text, index=search_index, path=text_path, limit=limit
        )
        return reciprocal_rank_fusion(vector_hits, text_hits)[: int(limit)]

    def hybrid_pipeline(
        self,
        ctx: TenantContext,
        *,
        query_text: str,
        query_vector: Sequence[float],
        vector_index: str,
        search_index: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Native ``$rankFusion`` pipeline (MongoDB 8.0+ on Atlas)."""
        return rank_fusion_pipeline(
            ctx=ctx,
            vector_index=vector_index,
            search_index=search_index,
            query_vector=query_vector,
            query_text=query_text,
            limit=limit,
        )
