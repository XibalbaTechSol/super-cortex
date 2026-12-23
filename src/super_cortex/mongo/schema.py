"""Collection, validator, and index registry for the MongoDB plane.

This is the single place the document model is declared. Validators are
``$jsonSchema`` because they are enforced by the server on write, not just by
the application. Indexes are declared here so an environment cannot drift into
a different query plan by being set up by hand.

Timestamps are stored as ISO-8601 UTC strings, matching the existing Python
models and JSON surfaces. They sort lexicographically. Retention therefore uses
the policy-aware sweeper rather than TTL indexes for anything that can be under
legal hold.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from ..memory_model import (
    EPISTEMIC_CLASSES,
    LIFECYCLE_STATUSES,
    MEMORY_TYPES,
    VISIBILITY_SCOPES,
)
from ..fleet_model import (
    AgentRole,
    AssertionSource,
    DeploymentScope,
    DidClass,
    Harness,
    LivenessState,
    RegistrationState,
)
from ..scope_model import (
    ActionClass,
    MembershipRole,
    MembershipState,
    NamespaceScope,
    PrincipalKind,
)

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class IndexSpec:
    keys: tuple[tuple[str, int], ...]
    name: str
    unique: bool = False
    expire_after_seconds: int | None = None
    partial: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class CollectionSpec:
    name: str
    validator: Mapping[str, Any]
    indexes: tuple[IndexSpec, ...] = field(default_factory=tuple)
    tenant_scoped: bool = True


def _envelope(
    *,
    required: tuple[str, ...],
    properties: Mapping[str, Any],
    tenant_scoped: bool = True,
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "schema_version": {"bsonType": ["int", "long"]},
        "created_at": {"bsonType": "string"},
        "updated_at": {"bsonType": "string"},
    }
    required_fields = ["schema_version", *required, "created_at"]
    if tenant_scoped:
        props["tenant_id"] = {"bsonType": "string", "minLength": 1}
        props["namespace_id"] = {"bsonType": "string", "minLength": 1}
        required_fields = ["tenant_id", "namespace_id", *required_fields]
    props.update(dict(properties))
    return {
        "$jsonSchema": {
            "bsonType": "object",
            "required": required_fields,
            "properties": props,
            "additionalProperties": True,
        }
    }


_STRING = {"bsonType": "string"}
_INT = {"bsonType": ["int", "long"]}
_BOOL = {"bsonType": "bool"}

COLLECTIONS: dict[str, CollectionSpec] = {
    "memories": CollectionSpec(
        name="memories",
        validator=_envelope(
            required=(
                "memory_id",
                "memory_type",
                "epistemic_class",
                "lifecycle_status",
                "visibility",
                "content_hash",
            ),
            properties={
                "memory_id": {"bsonType": "string", "minLength": 1},
                "memory_type": {"enum": list(MEMORY_TYPES)},
                "epistemic_class": {"enum": list(EPISTEMIC_CLASSES)},
                "lifecycle_status": {"enum": list(LIFECYCLE_STATUSES)},
                "visibility": {"enum": list(VISIBILITY_SCOPES)},
                "content_hash": {"bsonType": "string", "pattern": "^[0-9a-f]{64}$"},
                "text": _STRING,
                "embedding": {"bsonType": "array"},
                "embedding_model": _STRING,
                "supersedes_id": {"bsonType": ["string", "null"]},
                "salience": {"bsonType": ["double", "int", "long", "null"]},
                "valid_from": _STRING,
                "valid_until": {"bsonType": ["string", "null"]},
                "tx_from": _STRING,
                "tx_to": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("lifecycle_status", 1), ("valid_from", -1)),
                      name="mem_scope_status_valid"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("memory_type", 1), ("salience", -1)),
                      name="mem_scope_type_salience"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("memory_id", 1)),
                      name="mem_scope_memory_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("content_hash", 1)),
                      name="mem_scope_content_hash"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("epistemic_class", 1), ("created_at", -1)),
                      name="mem_scope_epistemic_created"),
            # list_memories / iter_memory_rows: scope + newest-first, and the
            # metadata.scope / metadata.tenant_id application filters.
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("created_at", -1)),
                      name="mem_scope_created"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("lifecycle_status", 1),
                       ("created_at", -1)), name="mem_scope_status_created"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("metadata.scope", 1),
                       ("created_at", -1)), name="mem_scope_meta_scope_created"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("metadata.tenant_id", 1),
                       ("created_at", -1)), name="mem_scope_meta_tenant_created"),
        ),
    ),
    "memory_sources": CollectionSpec(
        name="memory_sources",
        validator=_envelope(
            required=("memory_id", "doc_id", "doc_version", "quote"),
            properties={
                "memory_id": {"bsonType": "string", "minLength": 1},
                "doc_id": {"bsonType": "string", "minLength": 1},
                "doc_version": _INT,
                "chunk_id": {"bsonType": ["string", "null"]},
                "quote": {"bsonType": "string", "minLength": 1},
                "detached_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("memory_id", 1)), name="src_scope_memory"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("doc_id", 1)), name="src_scope_doc"),
        ),
    ),
    "memory_shares": CollectionSpec(
        name="memory_shares",
        validator=_envelope(
            required=("recipient_id", "granted_by_id", "purpose", "expires_at"),
            properties={
                "shared_memory_id": {"bsonType": ["string", "null"]},
                "namespace_id": {"bsonType": ["string", "null"]},
                "from_tenant_id": {"bsonType": ["string", "null"]},
                "recipient_id": {"bsonType": "string", "minLength": 1},
                "recipient_kind": {"enum": ["tenant", "agent"]},
                "granted_by_id": {"bsonType": "string", "minLength": 1},
                "purpose": {"bsonType": "string", "minLength": 8},
                "expires_at": {"bsonType": "string", "minLength": 20},
                "revoked_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("recipient_id", 1), ("expires_at", 1)), name="share_recipient_expiry"),
            IndexSpec((("tenant_id", 1), ("shared_memory_id", 1)), name="share_memory"),
        ),
    ),
    "entities": CollectionSpec(
        name="entities",
        validator=_envelope(
            required=("entity_id", "label"),
            properties={
                "entity_id": {"bsonType": "string", "minLength": 1},
                "label": {"bsonType": "string", "minLength": 1},
                "aliases": {"bsonType": "array"},
                "evidence_links": {"bsonType": "array"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("label", 1)),
                      name="ent_scope_label", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("entity_id", 1)),
                      name="ent_scope_entity_id", unique=True),
        ),
    ),
    "relations": CollectionSpec(
        name="relations",
        validator=_envelope(
            required=("relation_id", "subject", "predicate", "object"),
            properties={
                "relation_id": {"bsonType": "string", "minLength": 1},
                "subject": {"bsonType": "string", "minLength": 1},
                "predicate": {"bsonType": "string", "minLength": 1},
                "object": {"bsonType": "string", "minLength": 1},
                "confidence": {"bsonType": ["double", "int", "long"]},
                "evidence_links": {"bsonType": "array"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("relation_id", 1)),
                      name="rel_scope_relation_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("subject", 1)),
                      name="rel_scope_subject"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("object", 1)),
                      name="rel_scope_object"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("created_at", 1),
                       ("relation_id", 1)), name="rel_scope_created"),
        ),
    ),
    "exchanges": CollectionSpec(
        name="exchanges",
        validator=_envelope(
            required=("exchange_id", "session_id", "seq", "turn_hash", "parent_hash"),
            properties={
                "exchange_id": {"bsonType": "string", "minLength": 1},
                "session_id": {"bsonType": "string", "minLength": 1},
                "seq": _INT,
                "prompt_text": _STRING,
                "prompt_hash": _STRING,
                "response_text": _STRING,
                "response_hash": _STRING,
                "thinking_text": _STRING,
                "tool_calls": {"bsonType": "array"},
                "context_hashes": {"bsonType": "array"},
                "turn_hash": {"bsonType": "string", "minLength": 64},
                "parent_hash": {"bsonType": "string", "minLength": 64},
                "scope_id": {"bsonType": ["string", "null"]},
                "agent_id": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("session_id", 1), ("seq", 1)),
                      name="exch_session_seq", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("exchange_id", 1)),
                      name="exch_scope_exchange_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("created_at", 1)),
                      name="exch_scope_created"),
        ),
    ),
    "scopes": CollectionSpec(
        name="scopes",
        validator=_envelope(
            required=("scope_id", "name", "scope_type"),
            properties={
                "scope_id": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "scope_type": {"enum": ["shared", "single_agent"]},
                "agent_id": {"bsonType": ["string", "null"]},
                "description": _STRING,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("scope_id", 1)),
                      name="scope_tenant_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("created_at", 1)),
                      name="scope_scope_created"),
        ),
    ),
    # Runtime agent registry (the ported SQLite ``agents`` table). The fleet
    # identity registry below owns the ``agents`` collection, so this one is
    # ``runtime_agents``.
    "runtime_agents": CollectionSpec(
        name="runtime_agents",
        validator=_envelope(
            required=("agent_id", "name", "default_scope_id", "client_type", "status", "last_active_at"),
            properties={
                "agent_id": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "default_scope_id": {"bsonType": "string", "minLength": 1},
                "client_type": _STRING,
                "status": _STRING,
                "last_active_at": _STRING,
                "did": {"bsonType": ["string", "null"]},
                # The tenant an agent asserts for itself; the envelope keeps the
                # caller's tenant. Null preserves legacy rows that predate it.
                "asserted_tenant_id": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("agent_id", 1)),
                      name="agent_tenant_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("created_at", 1)),
                      name="agent_scope_created"),
        ),
    ),
    "namespaces": CollectionSpec(
        name="namespaces",
        validator=_envelope(
            required=("name", "scope_type"),
            properties={
                "namespace_id": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "scope_type": {"enum": ["shared", "single_agent"]},
                "scope": {"enum": [s.value for s in NamespaceScope]},
                "workspace_id": {"bsonType": ["string", "null"]},
                "bound_agent_id": {"bsonType": ["string", "null"]},
                "agent_id": {"bsonType": ["string", "null"]},
                "description": _STRING,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1)), name="ns_tenant_namespace", unique=True),
        ),
    ),
    "events": CollectionSpec(
        name="events",
        validator=_envelope(
            required=("seq", "prior_hash", "event_hash", "actor_id", "transition", "timestamp"),
            properties={
                "seq": _INT,
                "prior_hash": {"bsonType": "string", "minLength": 64},
                "event_hash": {"bsonType": "string", "minLength": 64},
                "actor_id": {"bsonType": "string", "minLength": 1},
                "transition": {"bsonType": "string", "minLength": 1},
                "timestamp": {"bsonType": "string", "minLength": 20},
                "payload_commitment": {"bsonType": "string"},
                "policy_trace_hash": {"bsonType": "string"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("seq", 1)), name="evt_scope_seq", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("event_hash", 1)), name="evt_scope_hash"),
        ),
    ),
    "namespace_heads": CollectionSpec(
        name="namespace_heads",
        validator=_envelope(
            required=("seq", "head_hash"),
            properties={
                "seq": _INT,
                "head_hash": {"bsonType": "string", "minLength": 64},
                "merkle_state_root": {"bsonType": "string"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1)), name="head_tenant_namespace", unique=True),
        ),
    ),
    "spans": CollectionSpec(
        name="spans",
        validator=_envelope(
            required=("trace_id", "span_id", "step_kind", "start_time"),
            properties={
                "trace_id": {"bsonType": "string", "pattern": "^[0-9a-f]{32}$"},
                "span_id": {"bsonType": "string", "pattern": "^[0-9a-f]{16}$"},
                "parent_span_id": {"bsonType": ["string", "null"]},
                "session_id": {"bsonType": ["string", "null"]},
                "run_id": {"bsonType": ["string", "null"]},
                "agent_id": {"bsonType": ["string", "null"]},
                "step_kind": {"enum": ["llm", "tool", "memory", "guardrail", "policy", "a2a", "graph", "human_review"]},
                "name": _STRING,
                "start_time": {"bsonType": "string", "minLength": 20},
                "end_time": {"bsonType": ["string", "null"]},
                "status": {"enum": ["ok", "error", "unset"]},
                "attributes": {"bsonType": "object"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("session_id", 1), ("start_time", 1)), name="span_scope_session_time"),
            IndexSpec((("tenant_id", 1), ("trace_id", 1), ("span_id", 1)), name="span_scope_trace", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("step_kind", 1), ("start_time", -1)),
                      name="span_scope_kind_time"),
        ),
    ),
    "agent_sessions": CollectionSpec(
        name="agent_sessions",
        validator=_envelope(
            required=("session_id", "agent_id", "started_at"),
            properties={
                "session_id": {"bsonType": "string", "minLength": 1},
                "agent_id": {"bsonType": "string", "minLength": 1},
                "started_at": {"bsonType": "string", "minLength": 20},
                "ended_at": {"bsonType": ["string", "null"]},
                "summary_memory_id": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("session_id", 1)), name="sess_tenant_session", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("started_at", -1)), name="sess_scope_started"),
        ),
    ),
    "turns": CollectionSpec(
        name="turns",
        validator=_envelope(
            required=("session_id", "turn_index", "role", "content_hash"),
            properties={
                "session_id": {"bsonType": "string", "minLength": 1},
                "turn_index": _INT,
                "role": {"enum": ["user", "assistant", "tool", "system"]},
                "content_hash": {"bsonType": "string", "minLength": 64},
                "content": _STRING,
                "parent_turn_id": {"bsonType": ["string", "null"]},
                "promoted_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("session_id", 1), ("turn_index", 1)), name="turn_session_index", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("promoted_at", 1)), name="turn_scope_promoted"),
        ),
    ),
    "documents": CollectionSpec(
        name="documents",
        validator=_envelope(
            required=("doc_id", "version", "content_hash"),
            properties={
                "doc_id": {"bsonType": "string", "minLength": 1},
                "version": _INT,
                "content_hash": {"bsonType": "string", "minLength": 64},
                "task_type": _STRING,
                "dream_status": _STRING,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("doc_id", 1)), name="doc_scope_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("dream_status", 1)), name="doc_scope_dream"),
        ),
    ),
    "document_versions": CollectionSpec(
        name="document_versions",
        validator=_envelope(
            required=("doc_id", "version", "content_hash", "received_at"),
            properties={
                "doc_id": {"bsonType": "string", "minLength": 1},
                "version": _INT,
                "content_hash": {"bsonType": "string", "minLength": 64},
                "content": _STRING,
                "received_at": {"bsonType": "string", "minLength": 20},
                "replaced_at": {"bsonType": ["string", "null"]},
                "deleted_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("doc_id", 1), ("version", 1)),
                      name="docver_scope_doc_version", unique=True),
        ),
    ),
    "chunks": CollectionSpec(
        name="chunks",
        validator=_envelope(
            required=("chunk_id", "doc_id", "ordinal", "content_hash", "embedding_model"),
            properties={
                "chunk_id": {"bsonType": "string", "minLength": 1},
                "doc_id": {"bsonType": "string", "minLength": 1},
                "ordinal": _INT,
                "content": _STRING,
                "content_hash": {"bsonType": "string", "minLength": 64},
                "embedding_model": _STRING,
                "embedding": {"bsonType": "array"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("doc_id", 1), ("ordinal", 1)),
                      name="chunk_scope_doc_ordinal", unique=True),
        ),
    ),
    "embedding_models": CollectionSpec(
        name="embedding_models",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("model_key", "dimension", "index_name"),
            properties={
                "model_key": {"bsonType": "string", "minLength": 1},
                "dimension": _INT,
                "index_name": {"bsonType": "string", "minLength": 1},
                "provider": _STRING,
                "active": _BOOL,
            },
        ),
        indexes=(
            IndexSpec((("model_key", 1),), name="embedding_model_key", unique=True),
            IndexSpec((("index_name", 1),), name="embedding_model_index_name", unique=True),
            IndexSpec((("active", 1), ("model_key", 1)), name="embedding_model_active"),
        ),
    ),
    "schema_migrations": CollectionSpec(
        name="schema_migrations",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("version", "name", "applied_at"),
            properties={
                "version": _INT,
                "name": {"bsonType": "string", "minLength": 1},
                "applied_at": {"bsonType": "string", "minLength": 20},
            },
        ),
        indexes=(
            IndexSpec((("version", 1),), name="migration_version", unique=True),
        ),
    ),
    # -- fleet, account and control (ontology v0.5) ------------------------------------------
    "tenants": CollectionSpec(
        name="tenants",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("tenant_id", "name"),
            properties={
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "plan": {"bsonType": "string"},
                "status": {"enum": ["active", "suspended", "closed"]},
                "rate_limit_rpm": _INT,
                "daily_quota_requests": _INT,
                "is_active": _BOOL,
                "metadata": {"bsonType": "object"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1),), name="tenant_id_unique", unique=True),
            IndexSpec((("created_at", 1),), name="tenant_created"),
        ),
    ),
    "operators": CollectionSpec(
        name="operators",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("operator_id", "display_name"),
            properties={
                "operator_id": {"bsonType": "string", "minLength": 1},
                "display_name": {"bsonType": "string", "minLength": 1},
            },
        ),
        indexes=(
            IndexSpec((("operator_id", 1),), name="operator_id_unique", unique=True),
        ),
    ),
    "accounts": CollectionSpec(
        name="accounts",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("account_id", "operator_id"),
            properties={
                "account_id": {"bsonType": "string", "minLength": 1},
                "operator_id": {"bsonType": "string", "minLength": 1},
                "principal_id": {"bsonType": ["string", "null"]},
                "status": {"enum": ["active", "disabled"]},
            },
        ),
        indexes=(
            IndexSpec((("account_id", 1),), name="account_id_unique", unique=True),
            IndexSpec((("operator_id", 1),), name="account_operator"),
        ),
    ),
    "account_memberships": CollectionSpec(
        name="account_memberships",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("account_id", "tenant_id", "role"),
            properties={
                "account_id": {"bsonType": "string", "minLength": 1},
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "role": {"enum": ["owner", "admin", "operator", "agent", "reader"]},
                "state": {"enum": ["invited", "active", "suspended", "removed"]},
            },
        ),
        indexes=(
            IndexSpec((("account_id", 1), ("tenant_id", 1)), name="acct_member_unique", unique=True),
            IndexSpec((("tenant_id", 1), ("role", 1)), name="acct_member_tenant_role"),
            IndexSpec((("account_id", 1), ("created_at", 1)), name="acct_member_account_created"),
        ),
    ),
    "agents": CollectionSpec(
        name="agents",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("agent_id", "did", "did_class", "display_name", "asserted_by"),
            properties={
                "agent_id": {"bsonType": "string", "minLength": 1},
                "did": {"bsonType": "string", "pattern": "^did:integrity:"},
                "did_class": {"enum": [c.value for c in DidClass]},
                "display_name": {"bsonType": "string", "minLength": 1},
                "handle": {"bsonType": ["string", "null"]},
                "harness": {"enum": [h.value for h in Harness]},
                "agent_role": {"enum": [r.value for r in AgentRole]},
                "agent_class": {"bsonType": "string"},
                "synthetic": {"bsonType": "bool"},
                "deployment_scope": {"enum": [s.value for s in DeploymentScope]},
                "controlled_by_operator_id": {"bsonType": ["string", "null"]},
                "controlled_by_principal_ids": {"bsonType": "array", "items": {"bsonType": "string"}},
                "acts_for_principal_ids": {"bsonType": "array", "items": {"bsonType": "string"}},
                "current_did": {"bsonType": ["string", "null"]},
                "active_identity_id": {"bsonType": ["string", "null"]},
                "asserted_by": {"enum": [a.value for a in AssertionSource]},
            },
        ),
        indexes=(
            IndexSpec((("agent_id", 1),), name="agent_id_unique", unique=True),
            IndexSpec((("did", 1),), name="agent_did_unique", unique=True),
            IndexSpec((("controlled_by_operator_id", 1),), name="agent_operator"),
        ),
    ),
    "fleet_memberships": CollectionSpec(
        name="fleet_memberships",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("agent_id", "tenant_id", "asserted_by"),
            properties={
                "agent_id": {"bsonType": "string", "minLength": 1},
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "asserted_by": {"enum": [a.value for a in AssertionSource]},
                "registration_state": {"enum": [s.value for s in RegistrationState]},
                "liveness_state": {"enum": [s.value for s in LivenessState]},
                "deployment_scope": {"enum": [s.value for s in DeploymentScope]},
                "enrolled_at": {"bsonType": ["string", "null"]},
                "last_seen_at": {"bsonType": ["string", "null"]},
                "observed_on": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("agent_id", 1), ("tenant_id", 1)), name="fleet_member_unique", unique=True),
            IndexSpec((("tenant_id", 1), ("registration_state", 1), ("liveness_state", 1)),
                      name="fleet_tenant_state"),
            IndexSpec((("tenant_id", 1), ("asserted_by", 1)), name="fleet_tenant_asserted"),
        ),
    ),
    # -- scope chain and identity (ontology v0.6) ---------------------------------------------
    "organizations": CollectionSpec(
        name="organizations",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("organization_id", "name"),
            properties={
                "organization_id": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "status": {"enum": ["active", "suspended", "closed"]},
            },
        ),
        indexes=(
            IndexSpec((("organization_id", 1),), name="org_id_unique", unique=True),
        ),
    ),
    "workspaces": CollectionSpec(
        name="workspaces",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("workspace_id", "tenant_id", "name"),
            properties={
                "workspace_id": {"bsonType": "string", "minLength": 1},
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "status": {"enum": ["active", "archived"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("workspace_id", 1)), name="workspace_tenant_id", unique=True),
        ),
    ),
    "agent_identities": CollectionSpec(
        name="agent_identities",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("identity_id", "agent_id", "subject_id", "did", "did_class",
                      "key_algorithm", "public_key_fingerprint", "valid_from"),
            properties={
                "identity_id": {"bsonType": "string", "minLength": 1},
                "agent_id": {"bsonType": "string", "minLength": 1},
                "subject_id": {"bsonType": "string", "minLength": 1},
                "did": {"bsonType": "string", "pattern": "^did:integrity:"},
                "did_class": {"enum": [c.value for c in DidClass]},
                "key_algorithm": {"bsonType": "string", "minLength": 1},
                "public_key_fingerprint": {"bsonType": "string", "minLength": 1},
                "valid_from": {"bsonType": "string", "minLength": 20},
                "valid_until": {"bsonType": ["string", "null"]},
                "revoked_at": {"bsonType": ["string", "null"]},
                "supersedes_identity_id": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("identity_id", 1),), name="identity_id_unique", unique=True),
            IndexSpec((("did", 1),), name="identity_did"),
            IndexSpec((("agent_id", 1), ("valid_from", -1)), name="identity_agent_valid"),
        ),
    ),
    "agent_instances": CollectionSpec(
        name="agent_instances",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("instance_id", "agent_id", "host_id", "deployment_scope", "started_at"),
            properties={
                "instance_id": {"bsonType": "string", "minLength": 1},
                "agent_id": {"bsonType": "string", "minLength": 1},
                "host_id": {"bsonType": "string", "minLength": 1},
                "deployment_scope": {"enum": [s.value for s in DeploymentScope]},
                "started_at": {"bsonType": "string", "minLength": 20},
                "ended_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("instance_id", 1),), name="instance_id_unique", unique=True),
            IndexSpec((("agent_id", 1), ("started_at", -1)), name="instance_agent_started"),
            IndexSpec((("host_id", 1), ("ended_at", 1)), name="instance_host_open"),
        ),
    ),
    "authority_grants": CollectionSpec(
        name="authority_grants",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("grant_id", "principal_id", "agent_id", "tenant_id",
                      "action_class", "valid_from", "valid_until"),
            properties={
                "grant_id": {"bsonType": "string", "minLength": 1},
                "principal_id": {"bsonType": "string", "minLength": 1},
                "agent_id": {"bsonType": "string", "minLength": 1},
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "action_class": {"enum": [a.value for a in ActionClass]},
                "valid_from": {"bsonType": "string", "minLength": 20},
                "valid_until": {"bsonType": "string", "minLength": 20},
                "revoked_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("grant_id", 1),), name="grant_id_unique", unique=True),
            IndexSpec((("agent_id", 1), ("tenant_id", 1), ("valid_until", 1)), name="grant_agent_tenant"),
            IndexSpec((("principal_id", 1), ("agent_id", 1)), name="grant_principal_agent"),
        ),
    ),
    "publication_records": CollectionSpec(
        name="publication_records",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("publication_id", "memory_id", "tenant_id", "published_by", "published_at"),
            properties={
                "publication_id": {"bsonType": "string", "minLength": 1},
                "memory_id": {"bsonType": "string", "minLength": 1},
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "published_by": {"bsonType": "string", "minLength": 1},
                "published_at": {"bsonType": "string", "minLength": 20},
                "revoked_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("publication_id", 1),), name="publication_id_unique", unique=True),
            IndexSpec((("memory_id", 1), ("revoked_at", 1)), name="publication_memory"),
        ),
    ),
    "auth_identities": CollectionSpec(
        name="auth_identities",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("auth0_sub", "account_id"),
            properties={
                "auth0_sub": {"bsonType": "string", "minLength": 1},
                "account_id": {"bsonType": "string", "minLength": 1},
                "issuer": {"bsonType": "string"},
                "email": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("auth0_sub", 1),), name="identity_sub_unique", unique=True),
            IndexSpec((("account_id", 1),), name="identity_account"),
        ),
    ),
    "auth_sessions": CollectionSpec(
        name="auth_sessions",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("account_id", "token_hash", "expires_at"),
            properties={
                "account_id": {"bsonType": "string", "minLength": 1},
                "token_hash": {"bsonType": "string", "pattern": "^[0-9a-f]{64}$"},
                "expires_at": {"bsonType": "string", "minLength": 20},
                "revoked_at": {"bsonType": ["string", "null"]},
                "last_used_at": {"bsonType": ["string", "null"]},
                "user_agent": {"bsonType": ["string", "null"]},
                "ip": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("token_hash", 1),), name="session_token_unique", unique=True),
            IndexSpec((("account_id", 1), ("created_at", -1)), name="session_account_created"),
        ),
    ),
    # -- managed control plane (managed.py port) ---------------------------------------------
    # Grouped together on purpose: this block is the MongoDB side of the
    # managed_control.sqlite3 tables, kept contiguous so a later cutover merge
    # has one place to reconcile.
    "auth_events": CollectionSpec(
        name="auth_events",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("event_type",),
            properties={
                "profile_id": {"bsonType": ["string", "null"]},
                "email": {"bsonType": ["string", "null"]},
                "event_type": {"bsonType": "string", "minLength": 1},
                "detail": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("profile_id", 1), ("created_at", -1)), name="auth_event_profile_created"),
            IndexSpec((("created_at", -1),), name="auth_event_created"),
        ),
    ),
    "device_pairing_requests": CollectionSpec(
        name="device_pairing_requests",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("id", "user_code", "device_id", "device_name", "agent_did",
                      "agent_name", "expires_at", "status"),
            properties={
                "id": {"bsonType": "string", "minLength": 1},
                "user_code": {"bsonType": "string", "minLength": 1},
                "device_id": {"bsonType": "string", "minLength": 1},
                "device_name": {"bsonType": "string", "minLength": 1},
                "agent_did": {"bsonType": "string", "pattern": "^did:integrity:"},
                "agent_name": {"bsonType": "string", "minLength": 1},
                "callback_url": {"bsonType": ["string", "null"]},
                "expires_at": {"bsonType": "string", "minLength": 20},
                "status": {"enum": ["pending", "approved", "expired"]},
                "approved_account_id": {"bsonType": ["string", "null"]},
                "approved_tenant_id": {"bsonType": ["string", "null"]},
                "issued_token": {"bsonType": ["string", "null"]},
                "redeemed_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("id", 1),), name="pairing_id_unique", unique=True),
            IndexSpec((("user_code", 1),), name="pairing_user_code_unique", unique=True),
        ),
    ),
    "workspace_memberships": CollectionSpec(
        name="workspace_memberships",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("membership_id", "tenant_id", "account_id", "role"),
            properties={
                "membership_id": {"bsonType": "string", "minLength": 1},
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "account_id": {"bsonType": "string", "minLength": 1},
                "role": {"enum": ["owner", "admin", "member", "auditor", "agent"]},
                "invited_by": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("account_id", 1)), name="workspace_member_unique", unique=True),
            IndexSpec((("tenant_id", 1),), name="workspace_member_tenant"),
            IndexSpec((("account_id", 1),), name="workspace_member_account"),
            IndexSpec((("tenant_id", 1), ("created_at", 1)), name="workspace_member_tenant_created"),
        ),
    ),
    "workspace_invitations": CollectionSpec(
        name="workspace_invitations",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("invitation_id", "tenant_id", "email", "role", "token_hash",
                      "invited_by", "expires_at"),
            properties={
                "invitation_id": {"bsonType": "string", "minLength": 1},
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "email": {"bsonType": "string", "minLength": 3},
                "role": {"enum": ["admin", "member", "auditor", "agent"]},
                "token_hash": {"bsonType": "string", "pattern": "^[0-9a-f]{64}$"},
                "invited_by": {"bsonType": "string", "minLength": 1},
                "expires_at": {"bsonType": "string", "minLength": 20},
                "accepted_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("token_hash", 1),), name="invitation_token_unique", unique=True),
            IndexSpec((("tenant_id", 1),), name="invitation_tenant"),
            IndexSpec((("email", 1),), name="invitation_email"),
            IndexSpec((("tenant_id", 1), ("created_at", -1)), name="invitation_tenant_created"),
            IndexSpec((("email", 1), ("created_at", -1)), name="invitation_email_created"),
        ),
    ),
    "managed_usage": CollectionSpec(
        name="managed_usage",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("tenant_id", "month", "meter", "amount"),
            properties={
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "month": {"bsonType": "string", "minLength": 7},
                "meter": {"enum": ["writes", "retrievals"]},
                "amount": _INT,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("month", 1), ("meter", 1)),
                      name="usage_tenant_month_meter", unique=True),
        ),
    ),
    "managed_operations": CollectionSpec(
        name="managed_operations",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("tenant_id", "request_key", "fingerprint"),
            properties={
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "request_key": {"bsonType": "string", "minLength": 1},
                "fingerprint": {"bsonType": "string"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("request_key", 1)),
                      name="operation_request_key", unique=True),
        ),
    ),
    "contact_inquiries": CollectionSpec(
        name="contact_inquiries",
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("inquiry_id", "name", "email", "message"),
            properties={
                "inquiry_id": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "email": {"bsonType": "string", "minLength": 3},
                "organization": {"bsonType": "string"},
                "message": {"bsonType": "string", "minLength": 1},
            },
        ),
        indexes=(
            IndexSpec((("inquiry_id", 1),), name="inquiry_id_unique", unique=True),
            IndexSpec((("created_at", -1),), name="inquiry_created"),
        ),
    ),
    "providers": CollectionSpec(
        name="providers",
        validator=_envelope(
            required=("provider_id", "name", "provider_type"),
            properties={
                "provider_id": {"bsonType": "string", "minLength": 1},
                "name": {"bsonType": "string", "minLength": 1},
                "provider_type": _STRING,
                # Only ever enc:v1: ciphertext; legacy plaintext is migrated on
                # startup and never written back.
                "api_key": _STRING,
                "base_url": _STRING,
                "default_model": _STRING,
                "is_active": _BOOL,
                "settings": {"bsonType": "object"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("provider_id", 1)),
                      name="provider_tenant_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("is_active", 1)),
                      name="provider_scope_active"),
        ),
    ),
    "tenant_keys": CollectionSpec(
        name="tenant_keys",
        # Looked up by key hash before a TenantContext exists (auth middleware),
        # so it cannot be scoped by that context.
        tenant_scoped=False,
        validator=_envelope(
            tenant_scoped=False,
            required=("key_id", "tenant_id", "key_hash", "key_prefix", "label"),
            properties={
                "key_id": {"bsonType": "string", "minLength": 1},
                "tenant_id": {"bsonType": "string", "minLength": 1},
                "key_hash": {"bsonType": "string", "pattern": "^[0-9a-f]{64}$"},
                "key_prefix": _STRING,
                "label": _STRING,
                "scopes": {"bsonType": "array"},
                "rate_limit_rpm": _INT,
                "requests_count": _INT,
                "zero_inference_tokens_saved": _INT,
                "last_used_at": {"bsonType": ["string", "null"]},
                "expires_at": {"bsonType": ["string", "null"]},
                "is_revoked": _BOOL,
            },
        ),
        indexes=(
            IndexSpec((("key_hash", 1),), name="tenant_key_hash_unique", unique=True),
            IndexSpec((("tenant_id", 1),), name="tenant_key_tenant"),
            IndexSpec((("tenant_id", 1), ("created_at", -1)), name="tenant_key_tenant_created"),
        ),
    ),
    "workflow_definitions": CollectionSpec(
        name="workflow_definitions",
        validator=_envelope(
            required=("workflow_id", "name", "description", "definition", "bound_scopes",
                      "enforcement_mode"),
            properties={
                "workflow_id": {"bsonType": "string", "minLength": 1},
                "name": _STRING,
                "description": _STRING,
                "definition": {"bsonType": "object"},
                "bound_scopes": {"bsonType": "array"},
                "enforcement_mode": _STRING,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("workflow_id", 1)),
                      name="wf_def_tenant_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("updated_at", -1)),
                      name="wf_def_scope_updated"),
        ),
    ),
    "workflow_runs": CollectionSpec(
        name="workflow_runs",
        validator=_envelope(
            required=("run_id", "workflow_id", "scope", "verdict", "governance_decision",
                      "result"),
            properties={
                "run_id": {"bsonType": "string", "minLength": 1},
                "workflow_id": {"bsonType": "string", "minLength": 1},
                "target_id": _STRING,
                "scope": _STRING,
                "verdict": _STRING,
                "cie_score": {"bsonType": ["double", "int", "long"]},
                "governance_decision": _STRING,
                "result": {"bsonType": "object"},
                "receipt_hash": _STRING,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("run_id", 1)),
                      name="wf_run_tenant_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("scope", 1), ("created_at", -1)),
                      name="wf_run_scope_created"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("created_at", -1)),
                      name="wf_run_scope_all_created"),
        ),
    ),
    "smt_nodes": CollectionSpec(
        name="smt_nodes",
        # Non-empty nodes of the v2 StateSMT. `namespace_id` is the ledger
        # namespace (the tree's own label), scoped by the caller's tenant.
        validator=_envelope(
            required=("depth", "prefix_hex", "node_hash"),
            properties={
                "depth": {"bsonType": ["int", "long"], "minimum": 0, "maximum": 256},
                "prefix_hex": _STRING,
                "node_hash": {"bsonType": "binData"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("depth", 1), ("prefix_hex", 1)),
                      name="smt_node_key", unique=True),
        ),
    ),
    "ledger_namespaces": CollectionSpec(
        name="ledger_namespaces",
        # The v2 ledger's own namespaces (its partition label), scoped by tenant.
        validator=_envelope(
            required=("chain_head_hash", "merkle_state_root", "chain_seq", "updated_at_tx"),
            properties={
                "chain_head_hash": {"bsonType": "string", "minLength": 64},
                "merkle_state_root": {"bsonType": "string", "minLength": 64},
                "chain_seq": _INT,
                "checkpoint_pubkey": {"bsonType": ["string", "null"]},
                "updated_at_tx": _INT,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1)),
                      name="ledger_ns_tenant_namespace", unique=True),
        ),
    ),
    "ledger_events": CollectionSpec(
        name="ledger_events",
        validator=_envelope(
            required=("seq", "op", "fact_id", "valid_from", "tx_from", "payload_commitment",
                      "policy_trace_hash", "prev_event_hash", "event_hash"),
            properties={
                "seq": _INT,
                "op": {"enum": ["INSERT", "SUPERSEDE", "TOMBSTONE", "PROMOTE", "REASONING_STEP"]},
                "fact_id": {"bsonType": "string", "minLength": 64},
                "target_fact_id": {"bsonType": ["string", "null"]},
                "valid_from": _INT,
                "valid_to": {"bsonType": ["int", "long", "null"]},
                "tx_from": _INT,
                "tx_to": {"bsonType": ["int", "long", "null"]},
                "payload_commitment": {"bsonType": "string", "minLength": 64},
                "policy_trace_hash": _STRING,
                "prev_event_hash": {"bsonType": "string", "minLength": 64},
                "event_hash": {"bsonType": "string", "minLength": 64},
                "actor_id": {"bsonType": ["string", "null"]},
                "purpose_tag": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("seq", 1)),
                      name="ledger_event_seq", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("fact_id", 1)),
                      name="ledger_event_fact"),
        ),
    ),
    "ledger_facts": CollectionSpec(
        name="ledger_facts",
        validator=_envelope(
            required=("fact_id", "subject_id", "predicate", "object_id", "payload_commitment",
                      "extractor_version", "source_doc_hash", "status", "valid_from", "tx_from",
                      "created_event_seq", "updated_event_seq"),
            properties={
                "fact_id": {"bsonType": "string", "minLength": 64},
                "subject_id": _STRING,
                "predicate": _STRING,
                "object_id": _STRING,
                "claim_json": {"bsonType": ["string", "null"]},
                "salt_hex": _STRING,
                "payload_commitment": {"bsonType": "string", "minLength": 64},
                "extractor_version": _STRING,
                "source_doc_hash": _STRING,
                "status": {"enum": ["ACTIVE", "SUPERSEDED", "TOMBSTONED"]},
                "superseded_by_id": {"bsonType": ["string", "null"]},
                "valid_from": _INT,
                "valid_to": {"bsonType": ["int", "long", "null"]},
                "tx_from": _INT,
                "tx_to": {"bsonType": ["int", "long", "null"]},
                "created_event_seq": _INT,
                "updated_event_seq": _INT,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("fact_id", 1)),
                      name="ledger_fact_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("status", 1), ("valid_from", 1)),
                      name="ledger_fact_bitemporal"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("subject_id", 1), ("predicate", 1), ("object_id", 1)),
                      name="ledger_fact_spo"),
        ),
    ),
    "ledger_fact_telemetry": CollectionSpec(
        name="ledger_fact_telemetry",
        validator=_envelope(
            required=("fact_id", "tier", "time_added", "num_recalled", "salience_score",
                      "corroboration_count", "vector_version", "updated_at_ms"),
            properties={
                "fact_id": {"bsonType": "string", "minLength": 64},
                "tier": {"enum": ["STAGING", "EPISODIC", "SEMANTIC"]},
                "time_added": _INT,
                "last_accessed": {"bsonType": ["int", "long", "null"]},
                "num_recalled": _INT,
                "salience_score": {"bsonType": ["double", "int", "long"]},
                "corroboration_count": _INT,
                "vector_version": _INT,
                "segment_id": {"bsonType": ["string", "null"]},
                "updated_at_ms": _INT,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("fact_id", 1)),
                      name="telemetry_fact_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("tier", 1), ("time_added", -1)),
                      name="telemetry_rank"),
            # $lookup from ledger_facts joins on fact_id alone; the scoped
            # indexes above cannot serve it (no tenant_id equality in lookup).
            IndexSpec((("fact_id", 1), ("tenant_id", 1)), name="telemetry_fact_lookup"),
        ),
    ),
    "vector_tail": CollectionSpec(
        name="vector_tail",
        validator=_envelope(
            required=("fact_id", "vector_version", "vector", "dim", "inserted_at_ms"),
            properties={
                "fact_id": {"bsonType": "string", "minLength": 1},
                "vector_version": _INT,
                "vector": {"bsonType": "array"},
                "dim": _INT,
                "inserted_at_ms": _INT,
            },
        ),
        indexes=(
            IndexSpec(
                (
                    ("tenant_id", 1),
                    ("namespace_id", 1),
                    ("fact_id", 1),
                    ("vector_version", 1),
                ),
                name="vector_tail_identity",
                unique=True,
            ),
        ),
    ),
    "vector_segments": CollectionSpec(
        name="vector_segments",
        validator=_envelope(
            required=("segment_id", "fact_id", "vector_version", "vector", "dim", "sealed_at_ms"),
            properties={
                "segment_id": {"bsonType": "string", "minLength": 1},
                "fact_id": {"bsonType": "string", "minLength": 1},
                "vector_version": _INT,
                "vector": {"bsonType": "array"},
                "dim": _INT,
                "sealed_at_ms": _INT,
            },
        ),
        indexes=(
            IndexSpec(
                (
                    ("tenant_id", 1),
                    ("namespace_id", 1),
                    ("segment_id", 1),
                    ("fact_id", 1),
                    ("vector_version", 1),
                ),
                name="vector_segment_identity",
                unique=True,
            ),
            IndexSpec(
                (("tenant_id", 1), ("namespace_id", 1), ("segment_id", 1)),
                name="vector_segment_namespace",
            ),
        ),
    ),
    "ledger_vector_tombstones": CollectionSpec(
        name="ledger_vector_tombstones",
        validator=_envelope(
            required=("fact_id", "obsolete_up_to_ver", "purge_all_versions", "recorded_at_tx"),
            properties={
                "fact_id": {"bsonType": "string", "minLength": 64},
                "obsolete_up_to_ver": _INT,
                "purge_all_versions": _INT,
                "recorded_at_tx": _INT,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("fact_id", 1)),
                      name="vector_tombstone_fact", unique=True),
        ),
    ),
    "ledger_legal_holds": CollectionSpec(
        name="ledger_legal_holds",
        validator=_envelope(
            required=("hold_id", "reason", "placed_at_tx"),
            properties={
                "hold_id": {"bsonType": "string", "minLength": 1},
                "reason": {"bsonType": "string", "minLength": 1},
                "placed_at_tx": _INT,
                "expires_at_tx": {"bsonType": ["int", "long", "null"]},
                "released_at_tx": {"bsonType": ["int", "long", "null"]},
                "scope_fact_ids": {"bsonType": ["array", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("hold_id", 1)), name="legal_hold_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("placed_at_tx", 1)),
                      name="legal_hold_namespace"),
        ),
    ),
    # -- engine store (MongoEngineStore) ----------------------------------------------------
    # The MongoDB port of the SQLite engine store. Kept together so a later
    # merge against other engine work resolves in one block.
    "engine_documents": CollectionSpec(
        name="engine_documents",
        validator=_envelope(
            required=("doc_id", "content", "metadata_json", "content_hash", "task_type",
                      "dreaming", "dream_status", "dream_attempts"),
            properties={
                "doc_id": {"bsonType": "string", "minLength": 1},
                "content": _STRING,
                "metadata_json": _STRING,
                "content_hash": {"bsonType": "string", "minLength": 64},
                "task_type": {"enum": ["memory", "superrag"]},
                "dreaming": {"enum": ["dynamic", "instant"]},
                "dream_status": _STRING,
                "dream_attempts": _INT,
                "raw_dropped": _INT,
                "dream_claim": {"bsonType": ["string", "null"]},
                "dream_claim_until": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("doc_id", 1)),
                      name="engine_doc_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("dream_status", 1), ("created_at", 1)),
                      name="engine_doc_dream"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("updated_at", -1), ("doc_id", 1)),
                      name="engine_doc_updated"),
        ),
    ),
    "engine_chunks": CollectionSpec(
        name="engine_chunks",
        validator=_envelope(
            required=("chunk_id", "doc_id", "ordinal", "content", "model_key", "embedding"),
            properties={
                "chunk_id": {"bsonType": "string", "minLength": 1},
                "doc_id": {"bsonType": "string", "minLength": 1},
                "ordinal": _INT,
                "content": _STRING,
                "model_key": _STRING,
                "embedding": {"bsonType": "array"},
                "tokens": {"bsonType": "array"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("chunk_id", 1)),
                      name="engine_chunk_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("doc_id", 1), ("ordinal", 1)),
                      name="engine_chunk_doc_ordinal"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("model_key", 1)),
                      name="engine_chunk_model"),
        ),
    ),
    "engine_document_versions": CollectionSpec(
        name="engine_document_versions",
        validator=_envelope(
            required=("doc_id", "version", "content", "content_hash", "metadata_json",
                      "task_type", "received_at"),
            properties={
                "doc_id": {"bsonType": "string", "minLength": 1},
                "version": _INT,
                "content": _STRING,
                "content_hash": {"bsonType": "string", "minLength": 64},
                "metadata_json": _STRING,
                "task_type": _STRING,
                "received_at": {"bsonType": "string", "minLength": 20},
                "replaced_at": {"bsonType": ["string", "null"]},
                "deleted_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("doc_id", 1), ("version", 1)),
                      name="engine_docver_id", unique=True),
        ),
    ),
    "engine_claims": CollectionSpec(
        name="engine_claims",
        validator=_envelope(
            required=("claim_id", "doc_ids", "related_ids", "expires_at"),
            properties={
                "claim_id": {"bsonType": "string", "minLength": 1},
                "doc_ids": {"bsonType": "array"},
                "related_ids": {"bsonType": "array"},
                "expires_at": {"bsonType": "string", "minLength": 20},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("claim_id", 1)), name="engine_claim_id", unique=True),
            IndexSpec((("tenant_id", 1), ("expires_at", 1)), name="engine_claim_expiry"),
        ),
    ),
    "engine_memories": CollectionSpec(
        name="engine_memories",
        validator=_envelope(
            required=("memory_id", "content", "status", "confidence", "kind", "memory_type",
                      "model_key", "embedding"),
            properties={
                "memory_id": {"bsonType": "string", "minLength": 1},
                "content": _STRING,
                "status": {"enum": ["latest", "superseded", "candidate", "forgotten"]},
                "is_inference": _BOOL,
                "confidence": {"bsonType": ["double", "int", "long"]},
                "kind": _STRING,
                "memory_type": _STRING,
                "supersedes_id": {"bsonType": ["string", "null"]},
                "extractor": _STRING,
                "model_key": _STRING,
                "embedding": {"bsonType": "array"},
                "tokens": {"bsonType": "array"},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("memory_id", 1)),
                      name="engine_memory_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("status", 1), ("updated_at", -1)),
                      name="engine_memory_status"),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("model_key", 1)),
                      name="engine_memory_model"),
        ),
    ),
    "engine_memory_sources": CollectionSpec(
        name="engine_memory_sources",
        validator=_envelope(
            required=("memory_id", "doc_id", "doc_version", "quote"),
            properties={
                "memory_id": {"bsonType": "string", "minLength": 1},
                "doc_id": {"bsonType": "string", "minLength": 1},
                "doc_version": _INT,
                "chunk_id": {"bsonType": ["string", "null"]},
                "quote": _STRING,
                "detached_at": {"bsonType": ["string", "null"]},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("memory_id", 1),
                       ("doc_id", 1), ("doc_version", 1)), name="engine_source_id", unique=True),
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("doc_id", 1)),
                      name="engine_source_doc"),
        ),
    ),
    "engine_llm_requests": CollectionSpec(
        name="engine_llm_requests",
        validator=_envelope(
            required=("day", "model", "requests"),
            properties={
                "day": {"bsonType": "string", "minLength": 10},
                "model": {"bsonType": "string", "minLength": 1},
                "requests": _INT,
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1), ("day", 1), ("model", 1)),
                      name="engine_llm_day_model", unique=True),
        ),
    ),
    "engine_policies": CollectionSpec(
        name="engine_policies",
        validator=_envelope(
            required=("preset", "policy_json", "set_at"),
            properties={
                "preset": {"enum": ["audit", "standard", "research"]},
                "policy_json": {"bsonType": "object"},
                "set_at": {"bsonType": "string", "minLength": 20},
            },
        ),
        indexes=(
            IndexSpec((("tenant_id", 1), ("namespace_id", 1)), name="engine_policy_ns", unique=True),
        ),
    ),
}


def ensure_collections(db: Any, *, with_validators: bool = True) -> list[str]:
    """Create missing collections with their validators. Returns created names.

    ``with_validators=False`` is for drivers (such as mongomock) that cannot
    express collection options; validators are still applied on Atlas.
    """
    existing = set(db.list_collection_names())
    created: list[str] = []
    for spec in COLLECTIONS.values():
        if spec.name in existing:
            continue
        options: dict[str, Any] = {}
        if with_validators:
            options = {
                "validator": spec.validator,
                "validationLevel": "strict",
                "validationAction": "error",
            }
        db.create_collection(spec.name, **options)
        created.append(spec.name)
    return created


def apply_validators(db: Any) -> None:
    """Push validators onto existing collections (Atlas migration step)."""
    for spec in COLLECTIONS.values():
        db.command(
            {
                "collMod": spec.name,
                "validator": spec.validator,
                "validationLevel": "strict",
                "validationAction": "error",
            }
        )


def ensure_indexes(db: Any) -> list[str]:
    """Create every declared index. Returns ``collection.index`` names."""
    created: list[str] = []
    for spec in COLLECTIONS.values():
        collection = db[spec.name]
        for index in spec.indexes:
            options: dict[str, Any] = {"name": index.name}
            if index.unique:
                options["unique"] = True
            if index.expire_after_seconds is not None:
                options["expireAfterSeconds"] = index.expire_after_seconds
            if index.partial:
                options["partialFilterExpression"] = dict(index.partial)
            collection.create_index(list(index.keys), **options)
            created.append(f"{spec.name}.{index.name}")
    return created


def ensure_indexes_fail_soft(db: Any) -> tuple[list[str], list[str]]:
    """Create declared indexes, logging-and-continuing past individual failures.

    Production startup uses this: a pre-existing duplicate that blocks one
    unique index (or a transient Atlas error) must not take the service down,
    and must not prevent the remaining indexes -- the ones that keep query
    targeting sane -- from being created. Returns (created, failed) names.
    """
    import logging

    logger = logging.getLogger(__name__)
    created: list[str] = []
    failed: list[str] = []
    for spec in COLLECTIONS.values():
        collection = db[spec.name]
        for index in spec.indexes:
            options: dict[str, Any] = {"name": index.name}
            if index.unique:
                options["unique"] = True
            if index.expire_after_seconds is not None:
                options["expireAfterSeconds"] = index.expire_after_seconds
            if index.partial:
                options["partialFilterExpression"] = dict(index.partial)
            try:
                collection.create_index(list(index.keys), **options)
            except Exception as exc:  # noqa: BLE001 - startup must stay up
                failed.append(f"{spec.name}.{index.name}")
                logger.warning(
                    "could not ensure index %s.%s: %s", spec.name, index.name, exc
                )
            else:
                created.append(f"{spec.name}.{index.name}")
    return created, failed


def ensure_schema(db: Any, *, update_validators: bool = False, with_validators: bool = True) -> dict[str, list[str]]:
    """Idempotent bootstrap. Validator updates on existing collections are
    opt-in because ``collMod`` is an administrative operation."""
    created = ensure_collections(db, with_validators=with_validators)
    if update_validators:
        apply_validators(db)
    indexes = ensure_indexes(db)
    return {"collections": created, "indexes": indexes}
