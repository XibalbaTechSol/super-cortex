"""The MongoDB schema registry is the single source of the document model."""

from __future__ import annotations

import mongomock

from super_cortex.memory_model import (
    EPISTEMIC_CLASSES,
    LIFECYCLE_STATUSES,
    MEMORY_TYPES,
    VISIBILITY_SCOPES,
)
from super_cortex.mongo.schema import COLLECTIONS, ensure_indexes_fail_soft, ensure_schema


def test_registry_covers_the_core_domains():
    assert {
        "memories",
        "memory_sources",
        "memory_shares",
        "namespaces",
        "events",
        "namespace_heads",
        "spans",
        "agent_sessions",
        "turns",
        "documents",
        "document_versions",
        "chunks",
        "embedding_models",
        "schema_migrations",
    } <= set(COLLECTIONS)


def test_every_tenant_scoped_collection_requires_tenancy():
    for spec in COLLECTIONS.values():
        if not spec.tenant_scoped:
            continue
        required = spec.validator["$jsonSchema"]["required"]
        assert "tenant_id" in required, spec.name
        assert "namespace_id" in required, spec.name


def test_memory_validator_pins_the_five_axes():
    props = COLLECTIONS["memories"].validator["$jsonSchema"]["properties"]
    assert props["memory_type"]["enum"] == list(MEMORY_TYPES)
    assert props["epistemic_class"]["enum"] == list(EPISTEMIC_CLASSES)
    assert props["lifecycle_status"]["enum"] == list(LIFECYCLE_STATUSES)
    assert props["visibility"]["enum"] == list(VISIBILITY_SCOPES)
    assert props["content_hash"]["pattern"] == "^[0-9a-f]{64}$"


def test_bootstrap_is_idempotent():
    db = mongomock.MongoClient()["test"]
    first = ensure_schema(db, with_validators=False)
    assert "memories" in first["collections"]
    assert "memories.mem_scope_status_valid" in first["indexes"]

    second = ensure_schema(db, with_validators=False)
    assert second["collections"] == []

    index_names = {index["name"] for index in db["memories"].list_indexes()}
    assert {"_id_", "mem_scope_memory_id", "mem_scope_status_valid"} <= index_names


def test_index_names_are_unique_per_collection():
    for spec in COLLECTIONS.values():
        names = [index.name for index in spec.indexes]
        assert len(names) == len(set(names)), spec.name


def test_validators_have_no_duplicate_required_fields():
    """MongoDB rejects a $jsonSchema whose required array repeats a field."""
    for spec in COLLECTIONS.values():
        required = spec.validator.get("$jsonSchema", {}).get("required", [])
        assert len(required) == len(set(required)), f"{spec.name}: {required}"


def test_required_fields_are_declared_in_properties():
    for spec in COLLECTIONS.values():
        schema = spec.validator.get("$jsonSchema", {})
        required = schema.get("required", [])
        properties = schema.get("properties", {})
        missing = [field for field in required if field not in properties]
        assert not missing, f"{spec.name}: {missing}"


def test_query_targeting_indexes_are_declared():
    """Indexes backing the hot list/search/lookup paths (Atlas ratio fix)."""
    declared = {
        f"{spec.name}.{index.name}"
        for spec in COLLECTIONS.values()
        for index in spec.indexes
    }
    assert {
        "memories.mem_scope_created",
        "memories.mem_scope_status_created",
        "memories.mem_scope_meta_scope_created",
        "relations.rel_scope_created",
        "ledger_fact_telemetry.telemetry_fact_lookup",
        "engine_documents.engine_doc_updated",
    } <= declared


def test_ensure_indexes_fail_soft_continues_past_failures():
    db = mongomock.MongoClient()["test"]
    # Duplicate memory_id in one scope blocks the unique index only.
    db["memories"].insert_many(
        [
            {"tenant_id": "t", "namespace_id": "n", "memory_id": "dup"},
            {"tenant_id": "t", "namespace_id": "n", "memory_id": "dup"},
        ]
    )
    created, failed = ensure_indexes_fail_soft(db)
    assert "memories.mem_scope_memory_id" in failed
    assert "memories.mem_scope_created" in created
    assert "relations.rel_scope_created" in created
