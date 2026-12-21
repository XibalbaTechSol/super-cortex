"""MongoDB-backed implementation of the ``ProvenanceStore`` surface.

The SQLite ``ProvenanceStore`` is still the runtime while this class grows one
method group at a time. Every group lands here as a parity-tested port, and the
SQLite implementation is deleted once the surface is complete. Nothing in this
module imports ``sqlite3``.

The first group is the provenance event chain: ``append_event`` and
``verify_chain`` on top of :class:`ProvenanceRepository`, whose hash formula is
byte-compatible with the SQLite ledger (see ``provenance.py``).

The second group is the memories surface (``save_memory`` through
``delete_memory``). Every query goes through the context's scope filter, so a
memory id is only ever resolved inside the caller's tenant and namespaces, and
the record fields map one-to-one onto the ``memories`` document.
"""

from __future__ import annotations

import re
from typing import Any

from ..models import EventRecord, LifecycleStatus, MemoryRecord, utc_now_iso
from .provenance import ProvenanceRepository
from .tenancy import TenantContext

SCHEMA_VERSION = 1
VISIBILITY_DEFAULT = "private"
_MODEL_DEFAULT_NAMESPACE = MemoryRecord.model_fields["namespace"].default


class MongoStore:
    """Mongo-backed store. Currently covers the provenance event chain.

    ``TenantContext`` owns tenancy, so no method takes a raw filter. A single
    default namespace is resolved once: the explicit ``namespace_id`` when
    given, otherwise the context's only namespace. Ambiguity is an error rather
    than a guess.
    """

    def __init__(
        self,
        db: Any,
        ctx: TenantContext,
        *,
        namespace_id: str | None = None,
    ) -> None:
        self._db = db
        self._ctx = ctx
        self._provenance = ProvenanceRepository(db)
        self._memories = db["memories"]
        if namespace_id is not None:
            self._default_namespace = ctx.require_namespace(namespace_id)
        else:
            candidates = sorted(ctx.namespace_ids)
            if len(candidates) != 1:
                raise ValueError(
                    "namespace_id is required when the context covers more than one namespace"
                )
            self._default_namespace = candidates[0]

    @property
    def default_namespace_id(self) -> str:
        return self._default_namespace

    def _namespace(self, namespace_id: str | None) -> str:
        if namespace_id is None:
            return self._default_namespace
        return self._ctx.require_namespace(namespace_id)

    # -- provenance events ------------------------------------------------------------------

    def append_event(
        self,
        actor: str,
        transition: str,
        payload: dict[str, Any],
        timestamp: str | None = None,
        *,
        namespace_id: str | None = None,
    ) -> EventRecord:
        """Append to this namespace's hash chain and return the SQLite-compatible record."""
        event = self._provenance.append_event(
            self._ctx,
            namespace_id=self._namespace(namespace_id),
            actor=actor,
            transition=transition,
            payload=payload,
            timestamp=timestamp,
        )
        return EventRecord(
            event_id=event.event_id,
            prior_hash=event.prior_hash,
            event_hash=event.event_hash,
            actor=event.actor,
            transition=event.transition,
            timestamp=event.timestamp,
            payload=event.payload,
        )

    def verify_chain(self, *, namespace_id: str | None = None) -> dict[str, Any]:
        """Verify this namespace's chain, with the same result shape as SQLite."""
        return self._provenance.verify_chain(self._ctx, namespace_id=self._namespace(namespace_id))

    # -- memories --------------------------------------------------------------------------

    def _memory_namespace(self, namespace: str) -> str:
        """Where a record may live: never outside the caller's context.

        ``MemoryRecord.namespace`` is an explicit placement when it names a
        namespace in scope. The model's placeholder default means "unset" and
        resolves to the store's default namespace; any other value is refused
        rather than silently relocated.
        """
        if namespace in self._ctx.namespace_ids:
            return namespace
        if namespace == _MODEL_DEFAULT_NAMESPACE:
            return self._default_namespace
        raise PermissionError(f"namespace {namespace!r} is not in the caller's scope")

    @staticmethod
    def _to_memory_record(document: dict[str, Any]) -> MemoryRecord:
        return MemoryRecord(
            id=document["memory_id"],
            source_id=document.get("source_id"),
            text=document.get("text", ""),
            epistemic_class=document.get("epistemic_class", "fact"),
            memory_type=document.get("memory_type", "semantic"),
            lifecycle_status=document.get("lifecycle_status", "active"),
            content_hash=document.get("content_hash", ""),
            namespace=document["namespace_id"],
            metadata=document.get("metadata") or {},
            created_at=document["created_at"],
            updated_at=document.get("updated_at") or document["created_at"],
        )

    @staticmethod
    def _to_summary(document: dict[str, Any]) -> dict[str, Any]:
        """The row shape ``ProvenanceStore.list_memories`` returns."""
        metadata = document.get("metadata") or {}
        valid_time = metadata.get("valid_time") or {
            "valid_from": document["created_at"],
            "valid_until": None,
            "is_currently_valid": document.get("lifecycle_status") == "active",
        }
        return {
            "id": document["memory_id"],
            "source_id": document.get("source_id"),
            "text": document.get("text", ""),
            "epistemic_class": document.get("epistemic_class"),
            "memory_type": document.get("memory_type"),
            "lifecycle_status": document.get("lifecycle_status"),
            "content_hash": document.get("content_hash"),
            "namespace": document["namespace_id"],
            "scope": metadata.get("scope", "shared"),
            "agent_id": metadata.get("agent_id"),
            "para": metadata.get("para", {}),
            "triples": metadata.get("triples", []),
            "valid_time": valid_time,
            "tags": metadata.get("tags", []),
            "created_at": document["created_at"],
            "updated_at": document.get("updated_at") or document["created_at"],
        }

    def save_memory(self, memory: MemoryRecord) -> None:
        """Store or update a memory, keeping the fields SQLite never rewrites."""
        namespace = self._memory_namespace(memory.namespace)
        self._memories.update_one(
            self._ctx.query_filter({"memory_id": memory.id}),
            {
                "$set": {
                    "text": memory.text,
                    "epistemic_class": memory.epistemic_class,
                    "memory_type": memory.memory_type,
                    "lifecycle_status": memory.lifecycle_status,
                    "metadata": memory.metadata,
                    "updated_at": memory.updated_at,
                },
                # Like the SQLite ON CONFLICT clause: an existing row keeps its
                # source, content hash, namespace and creation time.
                "$setOnInsert": {
                    "memory_id": memory.id,
                    "tenant_id": self._ctx.tenant_id,
                    "namespace_id": namespace,
                    "source_id": memory.source_id,
                    "content_hash": memory.content_hash,
                    "visibility": VISIBILITY_DEFAULT,
                    "schema_version": SCHEMA_VERSION,
                    "created_at": memory.created_at,
                },
            },
            upsert=True,
        )

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        """Fetch a memory inside the caller's scope."""
        document = self._memories.find_one(
            self._ctx.query_filter({"memory_id": memory_id}), {"_id": 0}
        )
        return self._to_memory_record(document) if document else None

    def record_access(self, memory_id: str) -> dict[str, Any] | None:
        """Reinforce a memory and return its temporal retention score."""
        document = self._memories.find_one(
            self._ctx.query_filter({"memory_id": memory_id}),
            {"_id": 0, "epistemic_class": 1, "metadata": 1, "created_at": 1},
        )
        if document is None:
            return None
        metadata = dict(document.get("metadata") or {})
        access_count = int(metadata.get("access_count", 0)) + 1
        now = utc_now_iso()
        metadata["access_count"] = access_count
        metadata["last_accessed_at"] = now
        self._memories.update_one(
            self._ctx.query_filter({"memory_id": memory_id}),
            {"$set": {"metadata": metadata, "updated_at": now}},
        )
        from ..deterministic import compute_temporal_retention

        return compute_temporal_retention(
            created_at_iso=document["created_at"],
            epistemic_class=document.get("epistemic_class", "fact"),
            access_count=access_count,
        )

    def update_memory_status(self, memory_id: str, status: LifecycleStatus) -> bool:
        """Update lifecycle status; True when the memory was in scope."""
        value = status.value if isinstance(status, LifecycleStatus) else str(status)
        result = self._memories.update_one(
            self._ctx.query_filter({"memory_id": memory_id}),
            {"$set": {"lifecycle_status": value, "updated_at": utc_now_iso()}},
        )
        return result.matched_count > 0

    def update_memory_content(
        self,
        memory_id: str,
        *,
        text: str | None = None,
        epistemic_class: str | None = None,
        memory_type: str | None = None,
        status: str | None = None,
        metadata_patch: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Update editable memory fields and merge a metadata patch."""
        memory = self.get_memory(memory_id)
        if memory is None:
            return None
        metadata = dict(memory.metadata)
        if metadata_patch:
            metadata.update(metadata_patch)
        current_status = memory.lifecycle_status
        if hasattr(current_status, "value"):
            current_status = current_status.value
        self._memories.update_one(
            self._ctx.query_filter({"memory_id": memory_id}),
            {
                "$set": {
                    "text": text if text is not None else memory.text,
                    "epistemic_class": (
                        epistemic_class if epistemic_class is not None else memory.epistemic_class
                    ),
                    "memory_type": memory_type if memory_type is not None else memory.memory_type,
                    "lifecycle_status": status if status is not None else str(current_status),
                    "metadata": metadata,
                    "updated_at": utc_now_iso(),
                }
            },
        )
        updated = self.get_memory(memory_id)
        return updated.model_dump() if updated else None

    def delete_memory(self, memory_id: str) -> bool:
        """Mark a memory forgotten."""
        return self.update_memory_status(memory_id, LifecycleStatus.FORGOTTEN)

    def count_memories_by_scope(self) -> dict[str, int]:
        """Count memories by metadata scope, falling back to namespace."""
        counts: dict[str, int] = {}
        cursor = self._memories.find(
            self._ctx.scope_filter(), {"_id": 0, "metadata": 1, "namespace_id": 1}
        )
        for document in cursor:
            metadata = document.get("metadata") or {}
            scope = metadata.get("scope") or document.get("namespace_id") or "shared"
            counts[scope] = counts.get(scope, 0) + 1
        return counts

    def list_memories(
        self,
        scope: str | None = None,
        epistemic_class: str | None = None,
        search_query: str | None = None,
        limit: int = 100,
        offset: int = 0,
        tenant_id: str | None = None,
        include_legacy: bool = False,
    ) -> list[dict[str, Any]]:
        """List memories with the same filters and row shape as SQLite.

        ``tenant_id`` here is an application-level filter over the metadata
        stamp, not tenancy: the context already bounds every row.
        """
        limit = max(0, int(limit))
        if limit == 0:
            return []
        conditions: list[dict[str, Any]] = [{"lifecycle_status": {"$ne": "archived"}}]
        if scope and scope != "all":
            if scope == "shared":
                conditions.append(
                    {
                        "$or": [
                            {"metadata.scope": "shared"},
                            {"metadata.scope": {"$exists": False}},
                            {"metadata.scope": None},
                        ]
                    }
                )
            else:
                conditions.append({"metadata.scope": scope})
        if tenant_id:
            if include_legacy:
                conditions.append(
                    {
                        "$or": [
                            {"metadata.tenant_id": tenant_id},
                            {"metadata.tenant_id": {"$exists": False}},
                            {"metadata.tenant_id": None},
                        ]
                    }
                )
            else:
                conditions.append({"metadata.tenant_id": tenant_id})
        if epistemic_class and epistemic_class != "all":
            conditions.append({"epistemic_class": epistemic_class})
        if search_query:
            conditions.append(
                {"text": {"$regex": re.escape(search_query), "$options": "i"}}
            )
        cursor = (
            self._memories.find(self._ctx.query_filter({"$and": conditions}), {"_id": 0})
            .sort("created_at", -1)
            .skip(max(0, int(offset)))
            .limit(limit)
        )
        return [self._to_summary(document) for document in cursor]

