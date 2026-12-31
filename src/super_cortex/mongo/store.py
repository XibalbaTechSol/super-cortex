"""MongoDB-backed implementation of the ``ProvenanceStore`` surface.

The SQLite ``ProvenanceStore`` was deleted in the 2026-12 cutover; this class
is the only v1 store, covering the full parity-tested surface. Nothing in this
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

import hashlib
import logging
import os
import re
import secrets
import uuid
from pathlib import Path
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
    ProviderRecord,
    ProviderType,
    RelationRecord,
    ScopeRecord,
    ScopeType,
    TenantPlan,
    TenantRecord,
    utc_now_iso,
)
from ..secrets_at_rest import (
    SECRET_KEY_ENV,
    decrypt_text,
    encrypt_text,
    is_encrypted_text,
    resolve_key,
)
from ..session_views import chronological_actions, empty_rebuild
from ..session_views import rebuild_session as rebuild_session_view
from .provenance import ProvenanceRepository, canonical_json
from .tenancy import TenantContext

logger = logging.getLogger(__name__)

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
        hosted: bool | None = None,
        secret_key_path: Path | None = None,
    ) -> None:
        self._db = db
        self._ctx = ctx
        self._provenance = ProvenanceRepository(db)
        self._memories = db["memories"]
        self._entities = db["entities"]
        self._relations = db["relations"]
        self._exchanges = db["exchanges"]
        self._scopes = db["scopes"]
        self._agents = db["runtime_agents"]
        self._events = db["events"]
        self._workflow_definitions = db["workflow_definitions"]
        self._workflow_runs = db["workflow_runs"]
        self._providers = db["providers"]
        self._tenants = db["tenants"]
        self._tenant_keys = db["tenant_keys"]
        self._spans = db["spans"]
        # None = derive from the environment (secrets_at_rest.hosted_mode), like
        # ProvenanceStore. The local fallback key lives next to the SQLite one
        # unless a path is given.
        self._hosted = hosted
        self._secret_key_path = secret_key_path
        if namespace_id is not None:
            self._default_namespace = ctx.require_namespace(namespace_id)
        else:
            candidates = sorted(ctx.namespace_ids)
            if len(candidates) != 1:
                raise ValueError(
                    "namespace_id is required when the context covers more than one namespace"
                )
            self._default_namespace = candidates[0]
        # Same startup migration as the SQLite store: encrypt legacy plaintext
        # provider keys (fail-closed in hosted mode when no key is configured).
        self.migrate_plaintext_provider_keys()
        self._seed_defaults()

    def _seed_defaults(self) -> None:
        """Seed default providers/tenants on a fresh install (SQLite parity)."""
        now = utc_now_iso()
        if self._providers.count_documents({}) == 0:
            gemini_env = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
            anthropic_env = os.getenv("ANTHROPIC_API_KEY") or ""
            has_gemini = bool(gemini_env)
            defaults = [
                ("gemini", "Google Gemini", ProviderType.GEMINI.value,
                 "https://generativelanguage.googleapis.com/v1beta", "gemini-2.5-flash",
                 1 if has_gemini else 0,
                 {"description": "Google Gemini 2.5 Flash / Pro Multimodal Engine", "rpm_limit": 60}),
                ("anthropic", "Anthropic Claude", ProviderType.ANTHROPIC.value,
                 "https://api.anthropic.com/v1", "claude-3-7-sonnet-20250219",
                 1 if (not has_gemini and anthropic_env) else 0,
                 {"description": "Anthropic Claude 3.7 / 3.5 Sonnet Deep Reasoning", "max_tokens": 1500}),
                ("openai", "OpenAI", ProviderType.OPENAI.value,
                 "https://api.openai.com/v1", "gpt-4o", 0,
                 {"description": "OpenAI GPT-4o / GPT-4o-mini", "max_tokens": 1500}),
                ("groq", "Groq LPU", ProviderType.GROQ.value,
                 "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile", 0,
                 {"description": "Groq Ultra-Fast LPU Inference"}),
                ("ollama", "Ollama Local", ProviderType.OLLAMA.value,
                 "http://localhost:11434/v1", "llama3.2", 0,
                 {"description": "Local Offline Ollama Endpoint"}),
            ]
            for pid, name, ptype, url, model, active, settings in defaults:
                self._providers.insert_one({
                    "provider_id": pid, "name": name, "provider_type": ptype, "api_key": "",
                    "base_url": url, "default_model": model, "is_active": bool(active),
                    "settings": settings, "tenant_id": self._ctx.tenant_id,
                    "namespace_id": self._default_namespace, "schema_version": SCHEMA_VERSION,
                    "created_at": now, "updated_at": now,
                })
        if self._scopes.count_documents({}) == 0:
            for scope in [
                ScopeRecord(scope_id="shared", name="Xibalba Solutions",
                            scope_type=ScopeType.SHARED.value,
                            description="Company-wide memory shared by every Xibalba Solutions agent"),
                ScopeRecord(scope_id="agent:xibalba", name="Xibalba Executive Scope",
                            scope_type=ScopeType.SINGLE_AGENT.value, agent_id="xibalba",
                            description="Isolated operational memory enclave for Xibalba orchestrator"),
                ScopeRecord(scope_id="agent:hermes", name="Hermes Agent Scope",
                            scope_type=ScopeType.SINGLE_AGENT.value, agent_id="hermes",
                            description="Private operational memory for Hermes agent"),
                ScopeRecord(scope_id="agent:agy", name="Antigravity Agent Scope",
                            scope_type=ScopeType.SINGLE_AGENT.value, agent_id="agy",
                            description="Autonomous workspace orchestration and swarm execution memory"),
                ScopeRecord(scope_id="agent:claude", name="Claude Code Scope",
                            scope_type=ScopeType.SINGLE_AGENT.value, agent_id="claude",
                            description="Private operational memory for Claude Code CLI sessions"),
                ScopeRecord(scope_id="agent:cortex", name="Xibalba Cortex Scope",
                            scope_type=ScopeType.SINGLE_AGENT.value, agent_id="cortex",
                            description="Graph Laplacian & Epistemic verification memory engine"),
                ScopeRecord(scope_id="agent:cursor", name="Cursor IDE Scope",
                            scope_type=ScopeType.SINGLE_AGENT.value, agent_id="cursor",
                            description="Composer agent code synthesis and editor workspace memory"),
                ScopeRecord(scope_id="agent:shield", name="Xibalba Shield Scope",
                            scope_type=ScopeType.SINGLE_AGENT.value, agent_id="shield",
                            description="Private operational memory for Xibalba Shield defensive monitoring"),
            ]:
                self.save_scope(scope)
        if self._agents.count_documents({}) == 0:
            for agent_id, name, scope_id, client_type in [
                ("xibalba", "Xibalba Orchestrator", "shared", "antigravity"),
                ("hermes", "Hermes Prime", "agent:hermes", "hermes"),
                ("agy", "Antigravity Controller", "agent:agy", "antigravity"),
                ("claude", "Claude Code CLI", "agent:claude", "claude_code"),
                ("cortex", "Xibalba Cortex", "agent:cortex", "cortex"),
                ("cursor", "Cursor IDE Composer", "agent:cursor", "cursor"),
                ("shield", "Xibalba Shield", "agent:shield", "shield"),
            ]:
                self.save_agent(AgentRecord(
                    agent_id=agent_id, name=name, default_scope_id=scope_id,
                    client_type=client_type,
                ))
        if self._tenants.count_documents({}) == 0:
            for rec in [
                TenantRecord(
                    id="tenant_xibalba_core", name="Xibalba Enterprise Cluster",
                    plan=TenantPlan.ENTERPRISE.value, rate_limit_rpm=1200,
                    daily_quota_requests=100000,
                    metadata={"company": "Xibalba Solutions LLC",
                              "tier": "Enterprise Multi-Agent Orchestration",
                              "contact": "engineering@xibalba.io"},
                ),
                TenantRecord(
                    id="tenant_agent_collective", name="Autonomous Agent Swarm Network",
                    plan=TenantPlan.SCALE.value, rate_limit_rpm=300,
                    daily_quota_requests=25000,
                    metadata={"description": "Distributed Agent Swarms & Consensus Engine"},
                ),
                TenantRecord(
                    id="tenant_dev_sandbox", name="Developer Pro Sandbox",
                    plan=TenantPlan.PRO.value, rate_limit_rpm=120,
                    daily_quota_requests=10000,
                    metadata={"description": "Individual Developer & Researcher Tier"},
                ),
            ]:
                self.save_tenant(rec)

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

        Hosted-API callers arrive tenant-prefixed (``tenant:<id>:<ns>``) for
        metadata-scope isolation; the prefix is not part of the namespace id,
        so it is stripped before the scope check (defense in depth behind the
        normalization in ``SuperCortex.remember``).
        """
        plain = re.sub(r"^tenant:[^:]+:", "", namespace, count=1)
        if plain in self._ctx.namespace_ids:
            return plain
        if plain == _MODEL_DEFAULT_NAMESPACE:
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

    @staticmethod
    def _plain_scope(value: Any) -> str:
        """Strip the hosted-API ``tenant:<id>:`` prefix from a scope id.

        Tenant-prefixed scopes (``tenant:jacob-v:agent:opencode``) and plain
        scopes (``agent:opencode``) name the same scope; grouping and
        filtering must treat them as one, or console counts split by spelling.
        """
        return re.sub(r"^tenant:[^:]+:", "", str(value or ""), count=1)

    def count_memories_by_scope(self) -> dict[str, int]:
        """Count memories by metadata scope, falling back to namespace.

        Keys are tenant-normalized (see ``_plain_scope``) so a tenant-prefixed
        scope record counts the plain-spelled memories of the same scope.
        """
        counts: dict[str, int] = {}
        cursor = self._memories.find(
            self._ctx.scope_filter(), {"_id": 0, "metadata": 1, "namespace_id": 1}
        )
        for document in cursor:
            metadata = document.get("metadata") or {}
            scope = metadata.get("scope") or document.get("namespace_id") or "shared"
            plain = self._plain_scope(scope)
            counts[plain] = counts.get(plain, 0) + 1
        return counts

    def count_memories_by_agent(self) -> dict[str, int]:
        """Count memories by ``metadata.agent_id`` over the full collection.

        Uses a server-side ``$match`` -> ``$group`` aggregation pipeline so
        full documents are never transferred over Atlas TLS.
        """
        counts: dict[str, int] = {}
        try:
            pipeline = [
                {"$match": self._ctx.scope_filter()},
                {
                    "$group": {
                        "_id": {"$ifNull": ["$metadata.agent_id", "$agent_id"]},
                        "count": {"$sum": 1},
                    }
                },
            ]
            for row in self._memories.aggregate(pipeline):
                agent = str(row.get("_id") or "")
                if agent:
                    counts[agent] = int(row.get("count") or 0)
            return counts
        except AttributeError:
            pass
        cursor = self._memories.find(
            self._ctx.scope_filter(), {"_id": 0, "metadata": 1, "agent_id": 1}
        )
        for document in cursor:
            metadata = document.get("metadata") or {}
            agent = str(metadata.get("agent_id") or document.get("agent_id") or "")
            if agent:
                counts[agent] = counts.get(agent, 0) + 1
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
                # Tenant-prefix normalized: plain and tenant-prefixed spellings
                # of the same scope match each other's memories.
                plain = self._plain_scope(scope)
                conditions.append(
                    {"metadata.scope": {"$regex": rf"^(tenant:[^:]+:)?{re.escape(plain)}$"}}
                )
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

    def delete_exchanges_for_session(self, session_id: str) -> int:
        """Delete every exchange of a session (re-imports replace a session)."""
        result = self._exchanges.delete_many(self._ctx.query_filter({"session_id": session_id}))
        return int(result.deleted_count)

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
        """Per-session aggregates, newest session first, like SQLite.

        Uses a single projected query in insertion order so ``merkle_root`` is
        computed in-memory without N+1 ``session_merkle_root`` round-trips or
        transferring full prompt/response/thinking text bodies over Atlas TLS.
        """
        groups: dict[str, dict[str, Any]] = {}
        try:
            pipeline = [
                {"$match": self._ctx.scope_filter()},
                {"$sort": {"_id": 1}},
                {
                    "$project": {
                        "_id": 0,
                        "session_id": 1,
                        "created_at": 1,
                        "scope_id": 1,
                        "agent_id": 1,
                        "turn_hash": 1,
                        "tool_count": {"$size": {"$ifNull": ["$tool_calls", []]}},
                        "has_thought": {
                            "$gt": [
                                {
                                    "$strLenCP": {
                                        "$trim": {"input": {"$ifNull": ["$thinking_text", ""]}}
                                    }
                                },
                                0,
                            ]
                        },
                    }
                },
            ]
            docs = list(self._exchanges.aggregate(pipeline))
            used_agg = True
        except Exception:  # noqa: BLE001
            docs = list(
                self._exchanges.find(
                    self._ctx.scope_filter(),
                    {
                        "_id": 0,
                        "session_id": 1,
                        "created_at": 1,
                        "scope_id": 1,
                        "agent_id": 1,
                        "turn_hash": 1,
                        "tool_calls.name": 1,
                        "thinking_text": 1,
                    },
                ).sort([("_id", 1)])
            )
            used_agg = False

        for document in docs:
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
                    "leaves": [],
                }
            group["start_time"] = min(group["start_time"], document["created_at"])
            group["end_time"] = max(group["end_time"], document["created_at"])
            group["turn_count"] += 1
            th = document.get("turn_hash")
            if th:
                group["leaves"].append(th)
            if used_agg:
                group["tool_count"] += int(document.get("tool_count") or 0)
                if document.get("has_thought"):
                    group["thought_count"] += 1
            else:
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
            leaves = group["leaves"]
            sessions.append({
                "session_id": sid,
                "agent_id": agent_id,
                "scope_id": scope_id,
                "start_time": group["start_time"],
                "end_time": group["end_time"],
                "turn_count": group["turn_count"],
                "tool_execution_count": group["tool_count"],
                "thought_count": group["thought_count"],
                "merkle_root": compute_merkle_root(leaves) if leaves else GENESIS_HASH,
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
        """List agents in the caller's scope, oldest first.

        Legacy seeded agents carry no tenant (they predate tenancy) and stay
        visible to every caller, matching the SQLite listing.
        """
        query = self._ctx.scope_filter()
        query["tenant_id"] = {"$in": [self._ctx.tenant_id, None]}
        cursor = self._agents.find(query, {"_id": 0}).sort("created_at", 1)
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

    # -- providers -------------------------------------------------------------------------

    def _secret_key(self) -> bytes:
        return resolve_key(
            SECRET_KEY_ENV, hosted=self._hosted, local_key_path=self._secret_key_path
        )

    def _encrypt_provider_key(self, provider_id: str, api_key: str) -> str:
        if not api_key or is_encrypted_text(api_key):
            return api_key or ""
        return encrypt_text(api_key, self._secret_key(), aad=f"provider:{provider_id}")

    def _decrypt_provider_key(self, provider_id: str, stored: str) -> str:
        if not stored:
            return ""
        if not is_encrypted_text(stored):
            return stored  # legacy plaintext; migrated on init/save
        return decrypt_text(stored, self._secret_key(), aad=f"provider:{provider_id}")

    def migrate_plaintext_provider_keys(self) -> int:
        """Encrypt legacy plaintext provider keys in scope. Returns the count."""
        plaintext = [
            (document["provider_id"], document["api_key"])
            for document in self._providers.find(
                self._ctx.scope_filter(), {"_id": 0, "provider_id": 1, "api_key": 1}
            )
            if document.get("api_key") and not is_encrypted_text(str(document["api_key"]))
        ]
        if not plaintext:
            return 0
        key = self._secret_key()  # hosted fail-closed before any write
        for provider_id, api_key in plaintext:
            self._providers.update_one(
                self._ctx.query_filter({"provider_id": provider_id}),
                {
                    "$set": {
                        "api_key": encrypt_text(
                            str(api_key), key, aad=f"provider:{provider_id}"
                        )
                    }
                },
            )
        return len(plaintext)

    def _resolve_env_key(self, provider_type: str, current_key: str) -> str:
        import os

        if current_key and current_key.strip():
            return current_key.strip()
        if provider_type == ProviderType.GEMINI.value:
            return os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
        elif provider_type == ProviderType.ANTHROPIC.value:
            return os.getenv("ANTHROPIC_API_KEY") or ""
        elif provider_type == ProviderType.OPENAI.value:
            return os.getenv("OPENAI_API_KEY") or ""
        elif provider_type == ProviderType.GROQ.value:
            return os.getenv("GROQ_API_KEY") or ""
        return ""

    def _to_provider_record(self, document: dict[str, Any]) -> ProviderRecord:
        provider_type = document.get("provider_type", ProviderType.GEMINI.value)
        return ProviderRecord(
            id=document["provider_id"],
            name=document["name"],
            provider_type=provider_type,
            api_key=self._resolve_env_key(
                provider_type,
                self._decrypt_provider_key(document["provider_id"], document.get("api_key") or ""),
            ),
            base_url=document.get("base_url") or "",
            default_model=document.get("default_model") or "",
            is_active=bool(document.get("is_active")),
            settings=document.get("settings") or {},
            created_at=document["created_at"],
            updated_at=document["updated_at"],
        )

    def list_providers(self) -> list[ProviderRecord]:
        """List providers in the caller's scope, the active one first."""
        cursor = self._providers.find(self._ctx.scope_filter(), {"_id": 0}).sort(
            [("is_active", -1), ("name", 1)]
        )
        return [self._to_provider_record(document) for document in cursor]

    def get_provider(self, provider_id: str) -> ProviderRecord | None:
        document = self._providers.find_one(
            self._ctx.query_filter({"provider_id": provider_id}), {"_id": 0}
        )
        return self._to_provider_record(document) if document else None

    def get_active_provider(self) -> ProviderRecord | None:
        """The active provider, else any with a key (or ollama), else gemini."""
        order = [("created_at", 1), ("_id", 1)]
        document = self._providers.find_one(
            self._ctx.query_filter({"is_active": True}), {"_id": 0}, sort=order
        )
        if not document:
            document = self._providers.find_one(
                self._ctx.query_filter(
                    {
                        "$or": [
                            {"api_key": {"$nin": ["", None]}},
                            {"provider_type": ProviderType.OLLAMA.value},
                        ]
                    }
                ),
                {"_id": 0},
                sort=order,
            )
        if not document:
            return self.get_provider(ProviderType.GEMINI.value)
        return self._to_provider_record(document)

    def save_provider(self, record: ProviderRecord) -> ProviderRecord:
        """Upsert a provider; an empty api_key never clears the stored one."""
        now = utc_now_iso()
        if record.is_active:
            self._providers.update_many(self._ctx.scope_filter(), {"$set": {"is_active": False}})
        update: dict[str, dict[str, Any]] = {
            "$set": {
                "name": record.name,
                "provider_type": record.provider_type,
                "base_url": record.base_url,
                "default_model": record.default_model,
                "is_active": bool(record.is_active),
                "settings": record.settings,
                "updated_at": now,
            },
            "$setOnInsert": {
                "provider_id": record.id,
                "namespace_id": self._default_namespace,
                "schema_version": SCHEMA_VERSION,
                "created_at": record.created_at or now,
            },
        }
        encrypted = self._encrypt_provider_key(record.id, record.api_key)
        if encrypted:
            update["$set"]["api_key"] = encrypted
        self._providers.update_one(
            self._ctx.query_filter({"provider_id": record.id}), update, upsert=True
        )
        return self.get_provider(record.id) or record

    def delete_provider(self, provider_id: str) -> bool:
        result = self._providers.delete_one(self._ctx.query_filter({"provider_id": provider_id}))
        return result.deleted_count > 0

    def set_active_provider(self, provider_id: str) -> bool:
        self._providers.update_many(self._ctx.scope_filter(), {"$set": {"is_active": False}})
        result = self._providers.update_one(
            self._ctx.query_filter({"provider_id": provider_id}),
            {"$set": {"is_active": True, "updated_at": utc_now_iso()}},
        )
        return result.matched_count > 0

    # -- commercial tenants and API keys ---------------------------------------------------
    #
    # ``tenants`` and ``tenant_keys`` are the identity control plane, not tenant
    # data: the auth middleware resolves a key by its hash before any
    # TenantContext exists, and the operator console manages tenants across the
    # deployment. They are therefore intentionally unscoped, like
    # auth_identities/auth_sessions; authorization stays at the API layer just
    # as it was for the global SQLite tables.

    @staticmethod
    def _to_tenant_dict(document: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": document["tenant_id"],
            "name": document["name"],
            "plan": document.get("plan", "starter"),
            "rate_limit_rpm": document.get("rate_limit_rpm", 60),
            "daily_quota_requests": document.get("daily_quota_requests", 10000),
            "is_active": bool(document.get("is_active", True)),
            "metadata": document.get("metadata") or {},
            "created_at": document["created_at"],
            "updated_at": document["updated_at"],
        }

    def list_tenants(self) -> list[dict[str, Any]]:
        """List every tenant with its live-key usage rollup, oldest first."""
        stats: dict[str, dict[str, int]] = {}
        for key in self._tenant_keys.find({"is_revoked": False}, {"_id": 0}):
            entry = stats.setdefault(
                key["tenant_id"], {"key_count": 0, "total_requests": 0, "total_tokens_saved": 0}
            )
            entry["key_count"] += 1
            entry["total_requests"] += int(key.get("requests_count") or 0)
            entry["total_tokens_saved"] += int(key.get("zero_inference_tokens_saved") or 0)
        result = []
        for document in self._tenants.find({}, {"_id": 0}).sort("created_at", 1):
            tenant = self._to_tenant_dict(document)
            entry = stats.get(
                tenant["id"], {"key_count": 0, "total_requests": 0, "total_tokens_saved": 0}
            )
            tenant.update(entry)
            tenant["estimated_dollar_savings"] = round(entry["total_tokens_saved"] * 0.000003, 4)
            result.append(tenant)
        return result

    def get_tenant(self, tenant_id: str) -> dict[str, Any] | None:
        document = self._tenants.find_one({"tenant_id": tenant_id}, {"_id": 0})
        return self._to_tenant_dict(document) if document else None

    def save_tenant(self, tenant: TenantRecord) -> TenantRecord:
        """Upsert a tenant; created_at stays at its first value."""
        now = utc_now_iso()
        self._tenants.update_one(
            {"tenant_id": tenant.id},
            {
                "$set": {
                    "name": tenant.name,
                    "plan": tenant.plan,
                    "rate_limit_rpm": tenant.rate_limit_rpm,
                    "daily_quota_requests": tenant.daily_quota_requests,
                    "is_active": bool(tenant.is_active),
                    "metadata": tenant.metadata,
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "tenant_id": tenant.id,
                    "schema_version": SCHEMA_VERSION,
                    "created_at": tenant.created_at or now,
                },
            },
            upsert=True,
        )
        return tenant

    def delete_tenant(self, tenant_id: str) -> bool:
        """Delete a tenant and its keys (SQLite does this with ON DELETE CASCADE)."""
        result = self._tenants.delete_one({"tenant_id": tenant_id})
        if result.deleted_count:
            self._tenant_keys.delete_many({"tenant_id": tenant_id})
        return result.deleted_count > 0

    def create_tenant_key(
        self,
        tenant_id: str,
        label: str,
        scopes: list[str] | None = None,
        rate_limit_rpm: int = 60,
        expires_at: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Issue a new scoped API key for a tenant; the raw key is returned once."""
        now = utc_now_iso()
        key_id = f"key_{uuid.uuid4().hex[:12]}"
        raw_key = f"sc_live_{secrets.token_urlsafe(24)}"
        key_prefix = f"{raw_key[:8]}...{raw_key[-4:]}"
        key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        scopes = scopes or ["read:graph", "read:memory", "write:memory", "exec:deterministic"]

        self._tenant_keys.insert_one({
            "key_id": key_id,
            "tenant_id": tenant_id,
            "key_hash": key_hash,
            "key_prefix": key_prefix,
            "label": label,
            "scopes": scopes,
            "rate_limit_rpm": rate_limit_rpm,
            "requests_count": 0,
            "zero_inference_tokens_saved": 0,
            "last_used_at": None,
            "expires_at": expires_at,
            "is_revoked": False,
            "schema_version": SCHEMA_VERSION,
            "created_at": now,
        })
        record = {
            "key_id": key_id,
            "tenant_id": tenant_id,
            "key_prefix": key_prefix,
            "label": label,
            "scopes": scopes,
            "rate_limit_rpm": rate_limit_rpm,
            "requests_count": 0,
            "zero_inference_tokens_saved": 0,
            "last_used_at": None,
            "expires_at": expires_at,
            "is_revoked": False,
            "created_at": now,
        }
        return record, raw_key

    def list_tenant_keys(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        """List keys joined to their tenant (orphan keys are hidden, like SQL)."""
        query = {"tenant_id": tenant_id} if tenant_id else {}
        keys = list(self._tenant_keys.find(query, {"_id": 0}).sort("created_at", -1))
        tenant_ids = {key["tenant_id"] for key in keys}
        tenants = {
            document["tenant_id"]: document
            for document in self._tenants.find({"tenant_id": {"$in": sorted(tenant_ids)}})
        }
        results = []
        for key in keys:
            tenant = tenants.get(key["tenant_id"])
            if tenant is None:
                continue
            tokens_saved = int(key.get("zero_inference_tokens_saved") or 0)
            results.append({
                "key_id": key["key_id"],
                "tenant_id": key["tenant_id"],
                "tenant_name": tenant["name"],
                "tenant_plan": tenant.get("plan", "starter"),
                "key_prefix": key["key_prefix"],
                "label": key["label"],
                "scopes": key.get("scopes") or [],
                "rate_limit_rpm": key.get("rate_limit_rpm", 60),
                "requests_count": int(key.get("requests_count") or 0),
                "zero_inference_tokens_saved": tokens_saved,
                "estimated_savings_dollars": round(tokens_saved * 0.000003, 4),
                "last_used_at": key.get("last_used_at"),
                "expires_at": key.get("expires_at"),
                "is_revoked": bool(key.get("is_revoked")),
                "created_at": key["created_at"],
            })
        return results

    def revoke_tenant_key(self, key_id: str, tenant_id: str | None = None) -> bool:
        query = {"key_id": key_id}
        if tenant_id:
            query["tenant_id"] = tenant_id
        result = self._tenant_keys.update_one(query, {"$set": {"is_revoked": True}})
        return result.matched_count > 0

    def verify_and_consume_key(self, raw_key: str, cost_tokens: int = 0) -> dict[str, Any] | None:
        """Authenticate a key, reject revoked/inactive/expired ones, count the use."""
        key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        key = self._tenant_keys.find_one({"key_hash": key_hash})
        if not key or key.get("is_revoked"):
            return None
        tenant = self._tenants.find_one({"tenant_id": key["tenant_id"]})
        if not tenant or not tenant.get("is_active", True):
            return None
        if key.get("expires_at"):
            try:
                from datetime import datetime, timezone

                expires = datetime.fromisoformat(str(key["expires_at"]).replace("Z", "+00:00"))
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                if datetime.now(timezone.utc) >= expires:
                    return None
            except ValueError:
                return None

        self._tenant_keys.update_one(
            {"key_id": key["key_id"]},
            {
                "$inc": {
                    "requests_count": 1,
                    "zero_inference_tokens_saved": cost_tokens,
                },
                "$set": {"last_used_at": utc_now_iso()},
            },
        )
        return {
            "key_id": key["key_id"],
            "tenant_id": key["tenant_id"],
            "tenant_name": tenant["name"],
            "tenant_plan": tenant.get("plan", "starter"),
            "label": key["label"],
            "scopes": key.get("scopes") or [],
            "rate_limit_rpm": key.get("rate_limit_rpm", 60),
        }
    # -- workflow definitions and runs -----------------------------------------------------

    def save_workflow_definition(self, defn: dict[str, Any]) -> dict[str, Any]:
        """Upsert a workflow definition; created_at is insert-only."""
        now = utc_now_iso()
        workflow_id = str(defn["workflow_id"])
        self._workflow_definitions.update_one(
            self._ctx.query_filter({"workflow_id": workflow_id}),
            {
                "$set": {
                    "name": str(defn.get("name") or workflow_id),
                    "description": str(defn.get("description") or ""),
                    "definition": defn,
                    "bound_scopes": list(defn.get("bound_scopes") or []),
                    "enforcement_mode": str(defn.get("enforcement_mode") or "escalate"),
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "namespace_id": self._default_namespace,
                    "schema_version": SCHEMA_VERSION,
                    "created_at": now,
                },
            },
            upsert=True,
        )
        return defn

    def list_workflow_definitions(self) -> list[dict[str, Any]]:
        """List definitions in the caller's scope, most recently updated first."""
        cursor = self._workflow_definitions.find(self._ctx.scope_filter(), {"_id": 0}).sort(
            "updated_at", -1
        )
        return [document["definition"] for document in cursor]

    def get_workflow_definition(self, workflow_id: str) -> dict[str, Any] | None:
        document = self._workflow_definitions.find_one(
            self._ctx.query_filter({"workflow_id": workflow_id}), {"_id": 0}
        )
        return document["definition"] if document else None

    def delete_workflow_definition(self, workflow_id: str) -> bool:
        result = self._workflow_definitions.delete_one(
            self._ctx.query_filter({"workflow_id": workflow_id})
        )
        return result.deleted_count > 0

    def get_bound_workflows_for_scope(self, scope: str) -> list[dict[str, Any]]:
        target = str(scope or "shared").strip()
        matched: list[dict[str, Any]] = []
        for definition in self.list_workflow_definitions():
            for pattern in (str(s).strip() for s in (definition.get("bound_scopes") or [])):
                if pattern == target or pattern in {"all", "*"}:
                    matched.append(definition)
                    break
                if pattern.endswith("*") and target.startswith(pattern[:-1]):
                    matched.append(definition)
                    break
        return matched

    def record_workflow_run(
        self, result: dict[str, Any], *, actor: str = "workflow_engine"
    ) -> dict[str, Any]:
        """Store a run (replacing any prior record) and anchor it in the chain."""
        run_id = str(result["run_id"])
        workflow_id = str(result["workflow_id"])
        target_id = str(result.get("target_id") or "")
        scope = str(result.get("scope") or "shared")
        verdict = str(result.get("verdict") or "VERIFIED_INTENT")
        cie_score = float(result.get("cie_score") or 0.0)
        governance = str(result.get("governance_decision") or "ALLOW")
        receipt_hash = str(result.get("receipt_hash") or "")
        created_at = str(result.get("created_at") or utc_now_iso())

        # INSERT OR REPLACE: the whole document is rewritten, so a rerun with
        # the same id never leaves stale fields behind.
        self._workflow_runs.replace_one(
            self._ctx.query_filter({"run_id": run_id}),
            {
                "run_id": run_id,
                "workflow_id": workflow_id,
                "target_id": target_id,
                "scope": scope,
                "verdict": verdict,
                "cie_score": cie_score,
                "governance_decision": governance,
                "result": result,
                "receipt_hash": receipt_hash,
                "tenant_id": self._ctx.tenant_id,
                "namespace_id": self._default_namespace,
                "schema_version": SCHEMA_VERSION,
                "created_at": created_at,
                "updated_at": created_at,
            },
            upsert=True,
        )

        self.append_event(
            actor=actor,
            transition="workflow_intent_audit",
            payload={
                "run_id": run_id,
                "workflow_id": workflow_id,
                "target_id": target_id,
                "scope": scope,
                "verdict": verdict,
                "cie_score": cie_score,
                "governance_decision": governance,
                "receipt_hash": receipt_hash,
            },
            timestamp=created_at,
        )
        return result

    def list_workflow_runs(
        self, *, limit: int = 50, scope: str | None = None
    ) -> list[dict[str, Any]]:
        """List runs newest first, optionally narrowed to one scope."""
        extra = {"scope": scope} if scope and scope != "all" else None
        cursor = (
            self._workflow_runs.find(self._ctx.query_filter(extra), {"_id": 0})
            .sort("created_at", -1)
            .limit(int(limit))
        )
        return [document["result"] for document in cursor]

    def record_workflow_run_signoff(
        self,
        run_id: str,
        *,
        verdict: str,
        reviewer: str = "auditor",
        note: str = "",
    ) -> dict[str, Any] | None:
        """Attach a human-in-the-loop sign-off to an existing run."""
        rid = str(run_id or "").strip()
        if not rid:
            return None
        document = self._workflow_runs.find_one(
            self._ctx.query_filter({"run_id": rid}), {"_id": 0, "result": 1}
        )
        if document is None or not isinstance(document.get("result"), dict):
            return None
        payload = document["result"]
        signoff = {
            "verdict": str(verdict).lower().strip(),
            "reviewer": str(reviewer or "auditor").strip(),
            "note": str(note or "").strip(),
            "signed_at": utc_now_iso(),
        }
        payload["hitl_signoff"] = signoff
        self._workflow_runs.update_one(
            self._ctx.query_filter({"run_id": rid}), {"$set": {"result": payload}}
        )
        return signoff

    # -- analytics and export reads ---------------------------------------------------------
    #
    # Plain row dicts for modules that used to open a raw SQLite connection.
    # Shapes match ``ProvenanceStore``'s iterators exactly; insertion order is
    # approximated by ObjectId order, as rowid order is in SQLite.

    _MEMORY_ROW_FIELDS = {
        "id": "memory_id",
        "source_id": "source_id",
        "text": "text",
        "epistemic_class": "epistemic_class",
        "memory_type": "memory_type",
        "lifecycle_status": "lifecycle_status",
        "visibility": "visibility",
        "content_hash": "content_hash",
        "namespace": "namespace_id",
        "tenant_id": "tenant_id",
        "supersedes_id": "supersedes_id",
        "salience": "salience",
        "reinforcement_count": "reinforcement_count",
        "valid_from": "valid_from",
        "valid_until": "valid_until",
        "tx_from": "tx_from",
        "tx_to": "tx_to",
        "metadata": "metadata",
        "created_at": "created_at",
        "updated_at": "updated_at",
    }

    def iter_memory_rows(
        self,
        *,
        exclude_lifecycle: tuple[str, ...] = ("archived",),
        source_id: str | None = None,
        scope: str | None = None,
        tenant_id: str | None = None,
        include_legacy: bool = False,
        text_any_of: tuple[str, ...] | None = None,
        service_name: str | None = None,
        trace_id: str | None = None,
        metadata_q: str | None = None,
        order: str = "created_desc",
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Plain memory rows with ``metadata`` as a dict, like SQLite."""
        conditions: list[dict[str, Any]] = []
        if exclude_lifecycle:
            conditions.append({"lifecycle_status": {"$nin": list(exclude_lifecycle)}})
        if source_id:
            conditions.append({"source_id": source_id})
        if service_name:
            svc_clean = str(service_name).strip()
            if svc_clean:
                svc_rx = {"$regex": rf"^{re.escape(svc_clean)}$", "$options": "i"}
                conditions.append({
                    "$or": [
                        {"metadata.service_name": svc_rx},
                        {"metadata.agent_id": svc_rx},
                    ]
                })
        if trace_id:
            tid_clean = str(trace_id).strip()
            if tid_clean:
                conditions.append({
                    "metadata.trace_id": {"$regex": rf"^{re.escape(tid_clean)}$", "$options": "i"}
                })
        if metadata_q:
            q_clean = str(metadata_q).strip()
            if q_clean:
                q_rx = {"$regex": re.escape(q_clean), "$options": "i"}
                conditions.append({
                    "$or": [
                        {"text": q_rx},
                        {"metadata.span_name": q_rx},
                        {"metadata.title": q_rx},
                        {"metadata.service_name": q_rx},
                        {"metadata.trace_id": q_rx},
                    ]
                })
        if scope:
            if scope == "shared":
                conditions.append({
                    "$or": [
                        {"metadata.scope": "shared"},
                        {"metadata.scope": {"$exists": False}},
                        {"metadata.scope": None},
                    ]
                })
            else:
                plain = self._plain_scope(scope)
                conditions.append(
                    {"metadata.scope": {"$regex": rf"^(tenant:[^:]+:)?{re.escape(plain)}$"}}
                )
        if tenant_id:
            if include_legacy:
                conditions.append({
                    "$or": [
                        {"metadata.tenant_id": tenant_id},
                        {"metadata.tenant_id": {"$exists": False}},
                        {"metadata.tenant_id": None},
                    ]
                })
            else:
                conditions.append({"metadata.tenant_id": tenant_id})
        if text_any_of:
            conditions.append({
                "$or": [
                    {"text": {"$regex": re.escape(pattern), "$options": "i"}}
                    for pattern in text_any_of
                ]
            })
        query = self._ctx.query_filter({"$and": conditions} if conditions else None)
        proj = {field: 1 for field in self._MEMORY_ROW_FIELDS.values()}
        proj["_id"] = 0
        cursor = self._memories.find(query, proj).batch_size(250).sort(
            {
                "created_desc": [("created_at", -1)],
                "created_asc": [("created_at", 1), ("memory_id", 1)],
                "insertion": [("_id", 1)],
                "insertion_desc": [("_id", -1)],
            }[order]
        )
        if limit is not None:
            if int(limit) <= 0:  # Mongo treats limit(0) as "no limit", SQL as "no rows"
                return []
            cursor = cursor.limit(int(limit))
        rows = []
        for document in cursor:
            row = {
                name: document.get(field)
                for name, field in self._MEMORY_ROW_FIELDS.items()
            }
            row["metadata"] = row["metadata"] or {}
            row["updated_at"] = row["updated_at"] or row["created_at"]
            rows.append(row)
        return rows

    def iter_relation_rows(
        self,
        *,
        order: str = "insertion",
        limit: int | None = None,
        subject: str | None = None,
        object: str | None = None,
        predicates: tuple[str, ...] | None = None,
        predicate_contains: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        """Plain relation rows with ``evidence_links`` as a list, like SQLite."""
        extra: dict[str, Any] = {}
        if subject:
            extra["subject"] = subject
        if object:
            extra["object"] = object
        predicate_parts: list[dict[str, Any]] = []
        if predicates:
            predicate_parts.append({"predicate": {"$in": list(predicates)}})
        for fragment in predicate_contains or ():
            predicate_parts.append(
                {"predicate": {"$regex": re.escape(fragment), "$options": "i"}}
            )
        if predicate_parts:
            extra["$or"] = predicate_parts
        sort = {
            "created_asc": [("created_at", 1), ("relation_id", 1)],
            "created_desc": [("created_at", -1), ("relation_id", -1)],
            "insertion": [("_id", 1)],
            "insertion_desc": [("_id", -1)],
        }[order]
        cursor = self._relations.find(self._ctx.query_filter(extra), {"_id": 0}).sort(sort)
        if limit is not None:
            if int(limit) <= 0:  # Mongo treats limit(0) as "no limit", SQL as "no rows"
                return []
            cursor = cursor.limit(int(limit))
        return [
            {
                "relation_id": document["relation_id"],
                "subject": document["subject"],
                "predicate": document["predicate"],
                "object": document["object"],
                "confidence": document.get("confidence"),
                "evidence_links": document.get("evidence_links") or [],
                "created_at": document["created_at"],
            }
            for document in cursor
        ]

    def iter_entity_rows(self) -> list[dict[str, Any]]:
        """Plain entity rows in insertion order, ``evidence_links`` as a list."""
        cursor = self._entities.find(self._ctx.scope_filter(), {"_id": 0}).sort("_id", 1)
        return [
            {
                "entity_id": document["entity_id"],
                "label": document["label"],
                "evidence_links": document.get("evidence_links") or [],
                "created_at": document["created_at"],
            }
            for document in cursor
        ]

    @staticmethod
    def _exchange_row(document: dict[str, Any]) -> dict[str, Any]:
        return {
            "exchange_id": document["exchange_id"],
            "session_id": document["session_id"],
            "prompt_text": document.get("prompt_text", ""),
            "prompt_hash": document.get("prompt_hash", ""),
            "response_text": document.get("response_text", ""),
            "response_hash": document.get("response_hash", ""),
            "thinking_text": document.get("thinking_text", ""),
            "tool_calls": document.get("tool_calls") or [],
            "context_hashes": document.get("context_hashes") or [],
            "turn_hash": document["turn_hash"],
            "parent_hash": document["parent_hash"],
            "created_at": document["created_at"],
            "scope_id": document.get("scope_id"),
            "agent_id": document.get("agent_id"),
        }

    def iter_exchange_rows(
        self,
        *,
        scope_id: str | None = None,
        has_thinking: bool = False,
        has_tool_calls: bool = False,
        reasoning_only: bool = False,
        tenant_prefix: str | None = None,
        order: str = "created_desc",
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Plain exchange rows with ``tool_calls``/``context_hashes`` as lists."""
        extra: dict[str, Any] = {}
        if scope_id:
            extra["scope_id"] = scope_id
        if has_thinking:
            extra["thinking_text"] = {"$ne": ""}
        if has_tool_calls:
            extra["tool_calls.0"] = {"$exists": True}
        if tenant_prefix:
            pattern = f"^{re.escape(tenant_prefix)}"
            extra["$or"] = [
                {"session_id": {"$regex": pattern}},
                {"scope_id": {"$regex": pattern}},
            ]
        sort = {
            "created_asc": [("created_at", 1), ("seq", 1)],
            "created_desc": [("created_at", -1), ("seq", -1)],
            "insertion_desc": [("_id", -1)],
        }[order]
        if limit is not None and int(limit) <= 0:
            # Mongo treats limit(0) as "no limit", SQL as "no rows".
            return []
        if reasoning_only:
            # Scan newest first and keep matching turns until the limit, so
            # the result is exactly the SQL filter-then-limit-then-reverse.
            documents = []
            cursor = self._exchanges.find(self._ctx.query_filter(extra), {"_id": 0}).sort(sort)
            for document in cursor:
                if not (
                    (document.get("thinking_text") or "").strip()
                    or (
                        (document.get("response_text") or "").strip()
                        and len(document.get("prompt_text") or "") > 8
                    )
                    or document.get("tool_calls")
                ):
                    continue
                documents.append(document)
                if limit is not None and len(documents) >= int(limit):
                    break
        else:
            cursor = self._exchanges.find(self._ctx.query_filter(extra), {"_id": 0}).sort(sort)
            if limit is not None:
                cursor = cursor.limit(int(limit))
            documents = list(cursor)
        return [self._exchange_row(document) for document in documents]

    def count_memories(
        self,
        *,
        exclude_lifecycle: tuple[str, ...] = (),
        lifecycle_status: str | None = None,
        tenant_id: str | None = None,
        include_legacy: bool = False,
    ) -> int:
        """Count memories with the same lifecycle/tenant filters as the listings."""
        extra: dict[str, Any] = {}
        if exclude_lifecycle:
            extra["lifecycle_status"] = {"$nin": list(exclude_lifecycle)}
        if lifecycle_status:
            extra["lifecycle_status"] = lifecycle_status
        if tenant_id:
            if include_legacy:
                extra["$or"] = [
                    {"metadata.tenant_id": tenant_id},
                    {"metadata.tenant_id": {"$exists": False}},
                    {"metadata.tenant_id": None},
                ]
            else:
                extra["metadata.tenant_id"] = tenant_id
        return int(self._memories.count_documents(self._ctx.query_filter(extra or None)))

    def count_relations(self) -> int:
        return int(self._relations.count_documents(self._ctx.scope_filter()))

    def count_entities(self) -> int:
        return int(self._entities.count_documents(self._ctx.scope_filter()))

    def epistemic_class_counts(
        self, *, exclude_lifecycle: tuple[str, ...] = ("forgotten",)
    ) -> dict[str, int]:
        """Memory count per epistemic class, optionally skipping lifecycles."""
        match = self._ctx.scope_filter()
        if exclude_lifecycle:
            match["lifecycle_status"] = {"$nin": list(exclude_lifecycle)}
        pipeline = [
            {"$match": match},
            {"$group": {"_id": "$epistemic_class", "count": {"$sum": 1}}},
        ]
        return {
            str(document["_id"]): int(document["count"])
            for document in self._memories.aggregate(pipeline)
        }

    def exchange_statistics(self) -> dict[str, Any]:
        """Exchange totals plus how many carry thoughts, tool calls and per agent."""
        total = with_thinking = with_tool_calls = 0
        by_agent: dict[Any, int] = {}
        projection = {"_id": 0, "thinking_text": 1, "tool_calls": 1, "agent_id": 1}
        for document in self._exchanges.find(self._ctx.scope_filter(), projection):
            total += 1
            if (document.get("thinking_text") or "").strip():
                with_thinking += 1
            if document.get("tool_calls"):
                with_tool_calls += 1
            agent = document.get("agent_id")
            by_agent[agent] = by_agent.get(agent, 0) + 1
        return {
            "total": total,
            "with_thinking": with_thinking,
            "with_tool_calls": with_tool_calls,
            "by_agent": by_agent,
        }

    def list_recent_events(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """Newest provenance events first, in the SQLite dashboard shape."""
        cursor = (
            self._events.find(self._ctx.scope_filter(), {"_id": 0})
            .sort("seq", -1)
            .limit(int(limit))
        )
        return [
            {
                "id": document["seq"],
                "event_id": document.get("event_id"),
                "prior_hash": document["prior_hash"],
                "event_hash": document["event_hash"],
                "actor": document.get("actor_id"),
                "transition": document["transition"],
                "timestamp": document["timestamp"],
            }
            for document in cursor
        ]

    def find_memory_id_by_metadata(
        self, field: str, values: tuple[str, ...]
    ) -> str | None:
        """First memory id whose ``metadata[field]`` is one of ``values``."""
        if not values:
            return None
        if not re.fullmatch(r"[A-Za-z0-9_]+", field or ""):
            raise ValueError(f"invalid metadata field: {field!r}")
        document = self._memories.find_one(
            self._ctx.query_filter({f"metadata.{field}": {"$in": list(values)}}),
            {"_id": 0, "memory_id": 1},
        )
        return document["memory_id"] if document else None

    def delete_relations_for_node(self, node_id: str) -> int:
        """Delete every relation touching a node (either end)."""
        result = self._relations.delete_many(
            self._ctx.query_filter({"$or": [{"subject": node_id}, {"object": node_id}]})
        )
        return int(result.deleted_count)

    def hard_delete_memory(self, memory_id: str) -> bool:
        """Delete the memory document outright (admin node deletion).

        Unlike :meth:`delete_memory`, which only forgets the record, this is a
        hard delete and is meant for the explicit graph-node removal endpoint.
        """
        result = self._memories.delete_one(self._ctx.query_filter({"memory_id": memory_id}))
        return result.deleted_count > 0

    # -- v0.7 telemetry spans & ontology collections ----------------------------------------

    _VALID_STEP_KINDS = frozenset({
        "llm", "tool", "memory", "guardrail", "policy", "a2a", "graph", "human_review"
    })
    _VALID_SPAN_STATUSES = frozenset({"ok", "error", "unset"})

    @staticmethod
    def _normalize_hex_id(raw: Any, *, length: int) -> str:
        """Normalize arbitrary trace/span identifiers to exact lowercase hex length."""
        text = str(raw or "").strip().lower()
        if re.fullmatch(rf"[0-9a-f]{{{length}}}", text):
            return text
        if not text:
            return hashlib.sha256(uuid.uuid4().bytes).hexdigest()[:length]
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]

    def _normalize_span_record(self, doc: dict[str, Any]) -> dict[str, Any]:
        """Normalize a scrubbed OTel telemetry span document for MongoDB ``spans``."""
        now = utc_now_iso()
        raw_step = str(doc.get("step_kind") or "graph").strip().lower()
        step_kind = raw_step if raw_step in self._VALID_STEP_KINDS else "graph"
        raw_status = str(doc.get("status") or "unset").strip().lower()
        status = raw_status if raw_status in self._VALID_SPAN_STATUSES else "unset"
        start_time = str(doc.get("start_time") or now).strip()
        if len(start_time) < 20:
            start_time = now
        end_time_raw = doc.get("end_time")
        end_time = str(end_time_raw).strip() if end_time_raw else None
        if end_time is not None and len(end_time) < 20:
            end_time = None
        parent_raw = str(doc.get("parent_span_id") or "").strip()
        parent_span_id = self._normalize_hex_id(parent_raw, length=16) if parent_raw else None
        trace_id = self._normalize_hex_id(doc.get("trace_id"), length=32)
        span_id = self._normalize_hex_id(doc.get("span_id"), length=16)
        raw_ns = str(doc.get("namespace_id") or self._default_namespace).strip()
        namespace_id = (
            raw_ns if raw_ns in self._ctx.namespace_ids else self._default_namespace
        )
        tenant_id = str(doc.get("tenant_id") or self._ctx.tenant_id).strip()
        return {
            "schema_version": SCHEMA_VERSION,
            "tenant_id": tenant_id,
            "namespace_id": namespace_id,
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "session_id": str(doc["session_id"]) if doc.get("session_id") else None,
            "run_id": str(doc["run_id"]) if doc.get("run_id") else None,
            "agent_id": str(doc["agent_id"]) if doc.get("agent_id") else None,
            "step_kind": step_kind,
            "name": str(doc.get("name") or "unnamed_span"),
            "start_time": start_time,
            "end_time": end_time,
            "status": status,
            "attributes": dict(doc.get("attributes") or {}),
            "created_at": str(doc.get("created_at") or now),
            "updated_at": now,
        }

    def insert_span(self, doc: dict[str, Any]) -> dict[str, Any] | None:
        """Upsert one scrubbed OTel telemetry span into MongoDB ``spans``.

        Honors the ``spans`` ``$jsonSchema`` validator (32-hex ``trace_id``,
        16-hex ``span_id``, v0.7 ``xb:StepKind`` enum, ISO-8601 ``start_time``).
        Never conflates ``xb:OtelSpan`` with signed ``xb:ExecutionSpan``.
        """
        record = self._normalize_span_record(doc)
        try:
            self._spans.replace_one(
                {
                    "tenant_id": record["tenant_id"],
                    "trace_id": record["trace_id"],
                    "span_id": record["span_id"],
                },
                record,
                upsert=True,
            )
            return {k: v for k, v in record.items() if k != "_id"}
        except Exception as exc:  # noqa: BLE001
            logger.debug("Span insert skipped for trace=%s span=%s: %s", record["trace_id"], record["span_id"], exc)
            return None

    def insert_spans_batch(self, docs: list[dict[str, Any]]) -> int:
        """Upsert many scrubbed OTel spans in a single MongoDB bulk_write round-trip."""
        if not docs:
            return 0
        from pymongo import ReplaceOne

        ops = []
        for doc in docs:
            record = self._normalize_span_record(doc)
            ops.append(
                ReplaceOne(
                    {
                        "tenant_id": record["tenant_id"],
                        "trace_id": record["trace_id"],
                        "span_id": record["span_id"],
                    },
                    record,
                    upsert=True,
                )
            )
        try:
            res = self._spans.bulk_write(ops, ordered=False)
            return int((res.upserted_count or 0) + (res.modified_count or 0) + (res.matched_count or 0))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Span bulk_write skipped (%d docs): %s", len(ops), exc)
            return 0

    def list_spans(
        self,
        *,
        trace_id: str | None = None,
        agent_id: str | None = None,
        step_kind: str | None = None,
        status: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Read tenant-scoped OTel telemetry spans sorted newest-first."""
        if int(limit) <= 0:
            return []
        extra: dict[str, Any] = {}
        if trace_id:
            extra["trace_id"] = str(trace_id).strip().lower()
        if agent_id:
            aid_clean = str(agent_id).strip()
            aid_rx = {"$regex": rf"^{re.escape(aid_clean)}$", "$options": "i"}
            extra["$or"] = [
                {"agent_id": aid_rx},
                {"attributes.cortex.service_name": aid_rx},
            ]
        if step_kind:
            extra["step_kind"] = str(step_kind).strip().lower()
        if status:
            extra["status"] = str(status).strip().lower()
        try:
            cursor = (
                self._spans.find(self._ctx.query_filter(extra or None), {"_id": 0})
                .sort([("start_time", -1), ("_id", -1)])
                .limit(int(limit))
            )
            return list(cursor)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Span query failed: %s", exc)
            return []

    def list_otel_services(
        self,
        *,
        source_id: str = "otlp:traces",
        tenant_id: str | None = None,
        include_legacy: bool = True,
    ) -> list[dict[str, Any]]:
        """Aggregate distinct OTel services with counts and latest timestamps."""
        merged: dict[str, dict[str, Any]] = {}

        def _record(name: Any, count: int, latest_at: Any) -> None:
            svc = str(name or "").strip()
            if not svc:
                return
            ts = str(latest_at or "")
            cur = merged.get(svc)
            if cur is None:
                merged[svc] = {"service_name": svc, "span_count": int(count), "latest_at": ts}
            else:
                cur["span_count"] = int(cur["span_count"]) + int(count)
                if ts > cur["latest_at"]:
                    cur["latest_at"] = ts

        conditions: list[dict[str, Any]] = [{"source_id": source_id}]
        if tenant_id:
            if include_legacy:
                conditions.append({
                    "$or": [
                        {"metadata.tenant_id": tenant_id},
                        {"metadata.tenant_id": {"$exists": False}},
                        {"metadata.tenant_id": None},
                    ]
                })
            else:
                conditions.append({"metadata.tenant_id": tenant_id})
        mem_match = self._ctx.query_filter({"$and": conditions})
        try:
            for row in self._memories.aggregate([
                {"$match": mem_match},
                {
                    "$group": {
                        "_id": {
                            "$ifNull": [
                                "$metadata.service_name",
                                {"$ifNull": ["$metadata.agent_id", "otlp-service"]},
                            ]
                        },
                        "span_count": {"$sum": 1},
                        "latest_at": {"$max": "$created_at"},
                    }
                },
            ]):
                _record(row.get("_id"), int(row.get("span_count") or 0), row.get("latest_at"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("OTel service aggregation on memories failed: %s", exc)

        if source_id == "otlp:traces":
            try:
                for row in self._spans.aggregate([
                    {"$match": self._ctx.query_filter(None)},
                    {
                        "$group": {
                            "_id": {
                                "$ifNull": [
                                    "$attributes.cortex.service_name",
                                    {"$ifNull": ["$agent_id", "otlp-service"]},
                                ]
                            },
                            "span_count": {"$sum": 1},
                            "latest_at": {"$max": "$start_time"},
                        }
                    },
                ]):
                    _record(row.get("_id"), int(row.get("span_count") or 0), row.get("latest_at"))
            except Exception as exc:  # noqa: BLE001
                logger.debug("OTel service aggregation on spans failed: %s", exc)

        out = list(merged.values())
        out.sort(key=lambda item: item.get("latest_at") or "", reverse=True)
        return out

    def list_v7_ontology_collections(self) -> dict[str, list[dict[str, Any]]]:
        """Fail-soft read of v0.7 ontology collections scoped by tenant where applicable."""
        collection_names = (
            "namespaces",
            "memory_shares",
            "publication_records",
            "agents",
            "fleet_memberships",
            "agent_identities",
            "authority_grants",
        )
        out: dict[str, list[dict[str, Any]]] = {}
        tenant_id = self._ctx.tenant_id
        for name in collection_names:
            try:
                coll = self._db[name]
                if name == "agents":
                    filt: dict[str, Any] = {}
                elif name == "memory_shares":
                    filt = {
                        "$or": [
                            {"tenant_id": tenant_id},
                            {"from_tenant_id": tenant_id},
                            {"recipient_id": tenant_id},
                        ]
                    }
                else:
                    filt = {"tenant_id": tenant_id}
                out[name] = list(coll.find(filt, {"_id": 0}).limit(500))
            except Exception as exc:  # noqa: BLE001
                logger.debug("v0.7 collection read skipped for %s: %s", name, exc)
                out[name] = []
        return out
