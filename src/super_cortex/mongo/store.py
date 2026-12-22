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

The third group is the entity/relation graph (``add_entity`` through
``list_relations``). Nodes and edges are written into the store's default
namespace and read across the context's namespaces.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from pymongo.errors import DuplicateKeyError

from ..merkle import (
    GENESIS_HASH,
    compute_merkle_proof,
    compute_merkle_root,
    sha256_hex,
    verify_merkle_proof,
)
from ..models import (
    AgentRecord,
    EntityRecord,
    EventRecord,
    ExchangeRecord,
    LifecycleStatus,
    MemoryRecord,
    RelationRecord,
    ScopeRecord,
    utc_now_iso,
)
from ..session_views import chronological_actions, empty_rebuild
from ..session_views import rebuild_session as rebuild_session_view
from .provenance import ProvenanceRepository, canonical_json
from .tenancy import TenantContext

SCHEMA_VERSION = 1
VISIBILITY_DEFAULT = "private"
MAX_EXCHANGE_RETRIES = 8
_AGENT_CANDIDATES = (
    "hermes", "agy", "claude", "codex", "cortex", "cursor",
    "shield", "deepseek", "chrome", "quant", "xibalba",
)
# The SQLite distribution aggregator never infers codex, so neither do we.
_DISTRIBUTION_AGENT_CANDIDATES = tuple(c for c in _AGENT_CANDIDATES if c != "codex")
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
        self._entities = db["entities"]
        self._relations = db["relations"]
        self._exchanges = db["exchanges"]
        self._scopes = db["scopes"]
        self._agents = db["agents"]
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

    # -- entities and relations ----------------------------------------------------------

    def _find_entity(self, label: str) -> dict[str, Any] | None:
        cursor = (
            self._entities.find(self._ctx.query_filter({"label": label}), {"_id": 0})
            .sort("created_at", 1)
            .limit(1)
        )
        return next(iter(cursor), None)

    def add_entity(
        self,
        label: str,
        aliases: list[str] | None = None,
        evidence_links: list[str] | None = None,
    ) -> EntityRecord:
        """Insert or merge an entity node, matching the SQLite ledger."""
        aliases = aliases or []
        evidence_links = evidence_links or []
        now = utc_now_iso()
        existing = self._find_entity(label)
        if existing is None:
            entity_id = f"ent_{uuid.uuid4().hex[:16]}"
            document = self._ctx.stamp(
                {
                    "entity_id": entity_id,
                    "namespace_id": self._default_namespace,
                    "label": label,
                    "aliases": aliases,
                    "evidence_links": evidence_links,
                    "schema_version": SCHEMA_VERSION,
                    "created_at": now,
                    "updated_at": now,
                }
            )
            try:
                self._entities.insert_one(document)
            except DuplicateKeyError:
                # A concurrent writer won the label; merge into its node.
                existing = self._find_entity(label)
            else:
                return EntityRecord(
                    entity_id=entity_id,
                    label=label,
                    aliases=aliases,
                    evidence_links=evidence_links,
                    created_at=now,
                )
        merged_aliases = sorted(set(existing.get("aliases") or []) | set(aliases))
        merged_evidence = sorted(set(existing.get("evidence_links") or []) | set(evidence_links))
        self._entities.update_one(
            self._ctx.query_filter({"entity_id": existing["entity_id"]}),
            {
                "$set": {
                    "aliases": merged_aliases,
                    "evidence_links": merged_evidence,
                    "updated_at": now,
                }
            },
        )
        return EntityRecord(
            entity_id=existing["entity_id"],
            label=existing["label"],
            aliases=merged_aliases,
            evidence_links=merged_evidence,
            created_at=existing["created_at"],
        )

    def add_relation(
        self,
        subject: str,
        predicate: str,
        object: str,
        confidence: float = 1.0,
        evidence_links: list[str] | None = None,
    ) -> RelationRecord:
        """Add a directed relation edge to this namespace's graph."""
        evidence_links = evidence_links or []
        relation_id = f"rel_{uuid.uuid4().hex[:16]}"
        now = utc_now_iso()
        self._relations.insert_one(
            self._ctx.stamp(
                {
                    "relation_id": relation_id,
                    "namespace_id": self._default_namespace,
                    "subject": subject,
                    "predicate": predicate,
                    "object": object,
                    "confidence": confidence,
                    "evidence_links": evidence_links,
                    "schema_version": SCHEMA_VERSION,
                    "created_at": now,
                    "updated_at": now,
                }
            )
        )
        return RelationRecord(
            relation_id=relation_id,
            subject=subject,
            predicate=predicate,
            object=object,
            confidence=confidence,
            evidence_links=evidence_links,
            created_at=now,
        )

    @staticmethod
    def _to_relation_row(document: dict[str, Any]) -> dict[str, Any]:
        return {
            "relation_id": document["relation_id"],
            "subject": document["subject"],
            "predicate": document["predicate"],
            "object": document["object"],
            "confidence": document.get("confidence", 1.0),
            "evidence_links": document.get("evidence_links") or [],
            "created_at": document["created_at"],
        }

    def get_neighbors(self, node: str, max_depth: int = 1) -> list[dict[str, Any]]:
        """Relations where ``node`` is subject or object.

        ``max_depth`` is kept for signature compatibility: the SQLite ledger
        ignores it too, returning one hop only.
        """
        cursor = (
            self._relations.find(
                self._ctx.query_filter({"$or": [{"subject": node}, {"object": node}]}),
                {"_id": 0},
            )
            .sort([("created_at", 1), ("relation_id", 1)])
        )
        return [self._to_relation_row(document) for document in cursor]

    def delete_relation(self, relation_id: str) -> bool:
        """Delete a relation edge inside the caller's scope."""
        result = self._relations.delete_one(
            self._ctx.query_filter({"relation_id": relation_id})
        )
        return result.deleted_count > 0

    def list_relations(
        self,
        *,
        subject: str | None = None,
        predicate: str | None = None,
        object: str | None = None,
        limit: int = 250,
    ) -> list[dict[str, Any]]:
        """List relations, newest first, with optional endpoint filters."""
        limit = max(0, int(limit))
        if limit == 0:
            return []
        extra: dict[str, Any] = {}
        if subject:
            extra["subject"] = subject
        if predicate:
            extra["predicate"] = predicate
        if object:
            extra["object"] = object
        cursor = (
            self._relations.find(self._ctx.query_filter(extra), {"_id": 0})
            .sort([("created_at", -1), ("relation_id", -1)])
            .limit(limit)
        )
        return [self._to_relation_row(document) for document in cursor]

    # -- exchanges and sessions ----------------------------------------------------------

    def _exchange_rows(self, session_id: str, projection: dict[str, Any] | None = None):
        return self._exchanges.find(
            self._ctx.query_filter({"session_id": session_id}),
            {"_id": 0, **(projection or {})},
        ).sort("seq", 1)

    def save_exchange(
        self,
        session_id: str,
        prompt_text: str,
        response_text: str,
        thinking_text: str = "",
        tool_calls: list[dict[str, Any]] | None = None,
        context_hashes: list[str] | None = None,
        created_at: str | None = None,
        scope_id: str | None = None,
        agent_id: str | None = None,
    ) -> ExchangeRecord:
        """Capture a turn with the same hash link and scoping as SQLite.

        ``seq`` is the per-session position (the SQLite rowid). It is assigned
        from the last exchange and the insert retries if a concurrent writer
        took it, so the chain stays linear with no gaps.
        """
        tool_calls = tool_calls or []
        context_hashes = context_hashes or []
        exchange_id = f"exch_{uuid.uuid4().hex[:16]}"
        now = created_at or utc_now_iso()

        if not agent_id:
            for cand in _AGENT_CANDIDATES:
                if cand in session_id.lower():
                    agent_id = cand
                    break
            agent_id = agent_id or "xibalba"

        if not scope_id:
            scope_id = f"agent:{agent_id}" if agent_id != "shared" else "shared"

        prompt_hash = sha256_hex(prompt_text)
        response_hash = sha256_hex(response_text)
        tools_str = canonical_json(tool_calls)
        context_str = canonical_json(context_hashes)

        for _ in range(MAX_EXCHANGE_RETRIES):
            last = next(
                iter(
                    self._exchanges.find(
                        self._ctx.query_filter({"session_id": session_id}),
                        {"_id": 0, "seq": 1, "turn_hash": 1},
                    )
                    .sort("seq", -1)
                    .limit(1)
                ),
                None,
            )
            seq = int(last["seq"]) + 1 if last else 1
            parent_hash = last["turn_hash"] if last else GENESIS_HASH
            turn_raw = (
                f"{parent_hash}:{session_id}:{prompt_hash}:{response_hash}:"
                f"{thinking_text}:{tools_str}:{context_str}:{now}"
            )
            turn_hash = sha256_hex(turn_raw)
            try:
                self._exchanges.insert_one(
                    self._ctx.stamp(
                        {
                            "exchange_id": exchange_id,
                            "namespace_id": self._default_namespace,
                            "session_id": session_id,
                            "seq": seq,
                            "prompt_text": prompt_text,
                            "prompt_hash": prompt_hash,
                            "response_text": response_text,
                            "response_hash": response_hash,
                            "thinking_text": thinking_text,
                            "tool_calls": tool_calls,
                            "context_hashes": context_hashes,
                            "turn_hash": turn_hash,
                            "parent_hash": parent_hash,
                            "scope_id": scope_id,
                            "agent_id": agent_id,
                            "schema_version": SCHEMA_VERSION,
                            "created_at": now,
                            "updated_at": now,
                        }
                    )
                )
            except DuplicateKeyError:
                continue
            break
        else:
            raise RuntimeError("could not append the exchange after repeated seq conflicts")

        return ExchangeRecord(
            exchange_id=exchange_id,
            session_id=session_id,
            prompt_text=prompt_text,
            prompt_hash=prompt_hash,
            response_text=response_text,
            response_hash=response_hash,
            thinking_text=thinking_text,
            tool_calls=tool_calls,
            context_hashes=context_hashes,
            turn_hash=turn_hash,
            parent_hash=parent_hash,
            created_at=now,
            scope_id=scope_id,
            agent_id=agent_id,
        )

    def session_merkle_root(self, session_id: str) -> str:
        """Merkle root over the session's turn hashes in insertion order."""
        leaves = [
            document["turn_hash"]
            for document in self._exchange_rows(session_id, {"turn_hash": 1})
        ]
        return compute_merkle_root(leaves) if leaves else GENESIS_HASH

    def get_session_merkle_proof(
        self, session_id: str, turn_index: int = 0
    ) -> dict[str, Any]:
        """Inclusion proof for one turn, shaped like the SQLite result."""
        rows = list(
            self._exchange_rows(session_id, {"turn_hash": 1, "exchange_id": 1})
        )
        if not rows or turn_index >= len(rows):
            return {"verified": False, "error": "Invalid turn index or empty session"}

        leaf_hashes = [row["turn_hash"] for row in rows]
        target_leaf = leaf_hashes[turn_index]
        root = compute_merkle_root(leaf_hashes)
        proof = compute_merkle_proof(leaf_hashes, turn_index)
        valid = verify_merkle_proof(target_leaf, proof, root)

        return {
            "session_id": session_id,
            "turn_index": turn_index,
            "exchange_id": rows[turn_index]["exchange_id"],
            "target_turn_hash": target_leaf,
            "merkle_root": root,
            "proof_depth": len(proof),
            "proof_path": proof,
            "verified": valid,
        }

    def get_session_turns(self, session_id: str) -> list[dict[str, Any]]:
        """Chronological turns in the same shape as the SQLite ledger."""
        return [
            {
                "exchange_id": document["exchange_id"],
                "session_id": document["session_id"],
                "prompt_text": document.get("prompt_text", ""),
                "response_text": document.get("response_text", ""),
                "thinking_text": document.get("thinking_text") or "",
                "tool_calls": document.get("tool_calls") or [],
                "turn_hash": document["turn_hash"],
                "parent_hash": document["parent_hash"],
                "created_at": document["created_at"],
                "scope_id": document.get("scope_id"),
                "agent_id": document.get("agent_id"),
            }
            for document in self._exchange_rows(session_id)
        ]

    def get_chronological_actions(
        self,
        session_id: str | None = None,
        scope_id: str | None = None,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        """Flatten exchanges into the atomic action stream."""
        limit = max(0, int(limit))
        if limit == 0:
            return []
        extra: dict[str, Any] = {}
        if session_id:
            extra["session_id"] = session_id
        conditions: list[dict[str, Any]] = []
        if extra:
            conditions.append(extra)
        if scope_id and scope_id != "all":
            target = scope_id.replace("agent:", "").lower()
            conditions.append(
                {
                    "$or": [
                        {"agent_id": {"$regex": f"^{re.escape(target)}$", "$options": "i"}},
                        {"scope_id": {"$regex": f"^{re.escape(scope_id)}$", "$options": "i"}},
                    ]
                }
            )
        query = {"$and": conditions} if conditions else {}
        cursor = (
            self._exchanges.find(self._ctx.query_filter(query), {"_id": 0})
            .sort([("created_at", 1), ("seq", 1)])
            .limit(limit)
        )
        return chronological_actions(cursor)

    def get_session_distribution(self) -> list[dict[str, Any]]:
        """Per-session aggregates, newest session first, like SQLite."""
        groups: dict[str, dict[str, Any]] = {}
        for document in self._exchanges.find(self._ctx.scope_filter(), {"_id": 0}):
            sid = document["session_id"]
            group = groups.get(sid)
            if group is None:
                group = groups[sid] = {
                    "session_id": sid,
                    "start_time": document["created_at"],
                    "end_time": document["created_at"],
                    "turn_count": 0,
                    "tool_count": 0,
                    "thought_count": 0,
                    "scope_id": None,
                    "agent_id": None,
                }
            group["start_time"] = min(group["start_time"], document["created_at"])
            group["end_time"] = max(group["end_time"], document["created_at"])
            group["turn_count"] += 1
            tools = document.get("tool_calls") or []
            group["tool_count"] += canonical_json(tools).count('"name"')
            if (document.get("thinking_text") or "").strip():
                group["thought_count"] += 1
            scope = document.get("scope_id")
            if scope is not None and (group["scope_id"] is None or scope > group["scope_id"]):
                group["scope_id"] = scope
            agent = document.get("agent_id")
            if agent is not None and (group["agent_id"] is None or agent > group["agent_id"]):
                group["agent_id"] = agent

        sessions = []
        for group in sorted(groups.values(), key=lambda g: g["start_time"], reverse=True):
            sid = group["session_id"]
            agent_id = group["agent_id"]
            if not agent_id or agent_id == "unknown":
                for cand in _DISTRIBUTION_AGENT_CANDIDATES:
                    if cand in sid.lower():
                        agent_id = cand
                        break
                agent_id = agent_id or "xibalba"
            scope_id = group["scope_id"] or (
                f"agent:{agent_id}" if agent_id != "shared" else "shared"
            )
            sessions.append({
                "session_id": sid,
                "agent_id": agent_id,
                "scope_id": scope_id,
                "start_time": group["start_time"],
                "end_time": group["end_time"],
                "turn_count": group["turn_count"],
                "tool_execution_count": group["tool_count"],
                "thought_count": group["thought_count"],
                "merkle_root": self.session_merkle_root(sid),
            })
        return sessions

    def rebuild_session(self, session_id: str) -> dict[str, Any]:
        """Reconstruct the full forensic timeline and markdown transcript."""
        turns = self.get_session_turns(session_id)
        if not turns:
            return empty_rebuild(session_id)
        return rebuild_session_view(
            session_id, turns, self.session_merkle_root(session_id)
        )

    # -- scopes and agents ---------------------------------------------------------------

    def save_scope(self, scope: ScopeRecord) -> None:
        """Store or update a scope; created_at stays at its first value."""
        self._scopes.update_one(
            self._ctx.query_filter({"scope_id": scope.scope_id}),
            {
                "$set": {
                    "name": scope.name,
                    "scope_type": scope.scope_type,
                    "agent_id": scope.agent_id,
                    "description": scope.description,
                    "updated_at": utc_now_iso(),
                },
                "$setOnInsert": {
                    "scope_id": scope.scope_id,
                    "namespace_id": self._default_namespace,
                    "schema_version": SCHEMA_VERSION,
                    "created_at": scope.created_at,
                },
            },
            upsert=True,
        )

    @staticmethod
    def _to_scope_record(document: dict[str, Any]) -> ScopeRecord:
        return ScopeRecord(
            scope_id=document["scope_id"],
            name=document["name"],
            scope_type=document.get("scope_type", "shared"),
            agent_id=document.get("agent_id"),
            description=document.get("description", ""),
            created_at=document["created_at"],
        )

    def list_scopes(self) -> list[ScopeRecord]:
        """List scopes in the caller's scope, oldest first."""
        cursor = self._scopes.find(self._ctx.scope_filter(), {"_id": 0}).sort("created_at", 1)
        return [self._to_scope_record(document) for document in cursor]

    def get_scope(self, scope_id: str) -> ScopeRecord | None:
        document = self._scopes.find_one(
            self._ctx.query_filter({"scope_id": scope_id}), {"_id": 0}
        )
        return self._to_scope_record(document) if document else None

    def save_agent(self, agent: AgentRecord) -> None:
        """Store or update an agent; did and asserted tenant are sticky.

        ``did`` and ``tenant_id`` follow the SQLite COALESCE: a None value
        never clears what is already stored.
        """
        if agent.tenant_id is not None and agent.tenant_id != self._ctx.tenant_id:
            raise PermissionError("agent tenant does not match the caller")
        update: dict[str, dict[str, Any]] = {
            "$set": {
                "name": agent.name,
                "default_scope_id": agent.default_scope_id,
                "client_type": agent.client_type,
                "status": agent.status,
                "last_active_at": agent.last_active_at,
                "updated_at": utc_now_iso(),
            },
            "$setOnInsert": {
                "agent_id": agent.agent_id,
                "namespace_id": self._default_namespace,
                "schema_version": SCHEMA_VERSION,
                "created_at": agent.created_at,
            },
        }
        if agent.did is not None:
            update["$set"]["did"] = agent.did
        else:
            update["$setOnInsert"]["did"] = None
        if agent.tenant_id is not None:
            update["$set"]["asserted_tenant_id"] = agent.tenant_id
        else:
            update["$setOnInsert"]["asserted_tenant_id"] = None
        self._agents.update_one(
            self._ctx.query_filter({"agent_id": agent.agent_id}), update, upsert=True
        )

    @staticmethod
    def _to_agent_record(document: dict[str, Any]) -> AgentRecord:
        return AgentRecord(
            agent_id=document["agent_id"],
            name=document["name"],
            default_scope_id=document.get("default_scope_id", "shared"),
            client_type=document.get("client_type", "custom"),
            status=document.get("status", "active"),
            last_active_at=document["last_active_at"],
            created_at=document["created_at"],
            did=document.get("did"),
            tenant_id=document.get("asserted_tenant_id"),
        )

    def list_agents(self) -> list[AgentRecord]:
        """List agents in the caller's scope, oldest first."""
        cursor = self._agents.find(self._ctx.scope_filter(), {"_id": 0}).sort("created_at", 1)
        return [self._to_agent_record(document) for document in cursor]

    def get_agent(self, agent_id: str) -> AgentRecord | None:
        document = self._agents.find_one(
            self._ctx.query_filter({"agent_id": agent_id}), {"_id": 0}
        )
        return self._to_agent_record(document) if document else None

    def touch_agent_active(self, agent_id: str) -> None:
        """Update the last-active timestamp of an agent in scope."""
        now = utc_now_iso()
        self._agents.update_one(
            self._ctx.query_filter({"agent_id": agent_id}),
            {"$set": {"last_active_at": now, "updated_at": now}},
        )

