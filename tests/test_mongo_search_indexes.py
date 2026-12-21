"""Atlas index definitions, embedding registry and explicit index orchestration."""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.mongo import TenantContext
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from super_cortex.mongo.search import vector_search_stage
from super_cortex.mongo.search_indexes import (
    FILTER_FIELDS,
    VECTOR_FILTER_FIELDS,
    EmbeddingRegistry,
    SearchIndex,
    VectorIndex,
    ensure_atlas_indexes,
    vector_index_name,
)


class FakeCollection:
    """The slice of the Atlas collection API that ensure_atlas_indexes uses."""

    def __init__(self, existing: list[dict] | None = None) -> None:
        self.existing = list(existing or [])
        self.created: list[dict] = []
        self.dropped: list[str] = []

    def list_search_indexes(self):
        return iter([dict(item) for item in self.existing])

    def create_search_index(self, model: dict) -> None:
        self.created.append(model)
        self.existing.append(
            {"name": model["name"], "type": model["type"], "latestDefinition": model["definition"]}
        )

    def drop_search_index(self, name: str) -> None:
        self.dropped.append(name)
        self.existing = [item for item in self.existing if item["name"] != name]


@pytest.fixture
def db():
    database = mongomock.MongoClient()["test"]
    ensure_collections(database, with_validators=False)
    ensure_indexes(database)
    return database


def test_search_index_definition():
    definition = SearchIndex().definition()
    assert definition["mappings"]["dynamic"] is False
    fields = definition["mappings"]["fields"]
    assert fields["text"] == {"type": "string", "analyzer": "lucene.standard"}
    for path in FILTER_FIELDS:
        assert fields[path] == {"type": "string", "analyzer": "lucene.keyword"}


def test_vector_index_definition():
    definition = VectorIndex(name="mem_vec_bge_384", dimension=384).definition()
    vector = definition["fields"][0]
    assert vector == {
        "type": "vector",
        "path": "embedding",
        "numDimensions": 384,
        "similarity": "cosine",
    }
    filter_paths = {item["path"] for item in definition["fields"][1:]}
    assert filter_paths == set(VECTOR_FILTER_FIELDS)
    assert "embedding_model" in filter_paths


def test_vector_index_validation():
    with pytest.raises(ValueError, match="name"):
        VectorIndex(name="  ", dimension=384)
    with pytest.raises(ValueError, match="dimension"):
        VectorIndex(name="x", dimension=0)
    with pytest.raises(ValueError, match="similarity"):
        VectorIndex(name="x", dimension=384, similarity="manhattan")


def test_vector_index_name_is_deterministic_and_bounded():
    name = vector_index_name("BAAI/bge-small-en-v1.5@fastembed", 384)
    assert name == "mem_vec_baai_bge_small_en_v1_5_fastembed_384"
    assert name == vector_index_name("BAAI/bge-small-en-v1.5@fastembed", 384)
    assert vector_index_name("a", 384) != vector_index_name("b", 384)
    assert len(vector_index_name("x" * 200, 384)) < 80
    with pytest.raises(ValueError):
        vector_index_name("x", 0)


def test_registry_round_trip(db):
    registry = EmbeddingRegistry(db)
    name = registry.register(model_key="bge", dimension=384, provider="fastembed")
    assert name == "mem_vec_bge_384"
    assert registry.get("bge")["dimension"] == 384
    assert registry.register(model_key="bge", dimension=384, provider="fastembed") == name
    assert registry.vector_index("bge").name == name


def test_registry_refuses_a_dimension_change(db):
    registry = EmbeddingRegistry(db)
    registry.register(model_key="bge", dimension=384)
    with pytest.raises(ValueError, match="immutable"):
        registry.register(model_key="bge", dimension=768)
    with pytest.raises(ValueError, match="immutable"):
        registry.register(model_key="bge", dimension=384, index_name="another_index")


def test_registry_unknown_and_inactive_models(db):
    registry = EmbeddingRegistry(db)
    with pytest.raises(LookupError):
        registry.vector_index("missing")
    registry.register(model_key="off", dimension=384, active=False)
    assert registry.active() == []
    with pytest.raises(LookupError):
        registry.vector_index("off")


def test_ensure_creates_text_and_one_vector_index_per_active_model(db):
    registry = EmbeddingRegistry(db)
    registry.register(model_key="bge", dimension=384)
    registry.register(model_key="voyage", dimension=1024)
    registry.register(model_key="off", dimension=384, active=False)
    collection = FakeCollection()

    created = ensure_atlas_indexes(db, registry=registry, collection=collection)
    assert created == ["mem_text", "mem_vec_bge_384", "mem_vec_voyage_1024"]
    assert [item["type"] for item in collection.created] == ["search", "vectorSearch", "vectorSearch"]
    assert ensure_atlas_indexes(db, registry=registry, collection=collection) == []


def test_ensure_refuses_definition_drift(db):
    registry = EmbeddingRegistry(db)
    registry.register(model_key="bge", dimension=384)
    collection = FakeCollection(
        existing=[
            {"name": "mem_vec_bge_384", "type": "vectorSearch", "latestDefinition": {"fields": []}}
        ]
    )
    with pytest.raises(ValueError, match="different definition"):
        ensure_atlas_indexes(db, registry=registry, collection=collection)
    assert collection.created == []


def test_ensure_can_drop_unknown_only_when_explicit(db):
    collection = FakeCollection(existing=[{"name": "legacy_index", "type": "search"}])
    registry = EmbeddingRegistry(db)
    ensure_atlas_indexes(db, registry=registry, collection=collection)
    assert collection.dropped == []
    ensure_atlas_indexes(db, registry=registry, collection=collection, drop_unknown=True)
    assert collection.dropped == ["legacy_index"]


def test_vector_stage_uses_the_registry_name_and_model_filter(db):
    registry = EmbeddingRegistry(db)
    registry.register(model_key="bge", dimension=384)
    index = registry.vector_index("bge")
    ctx = TenantContext(tenant_id="t1", namespace_ids=frozenset({"ns1"}))

    stage = vector_search_stage(
        ctx=ctx, index=index.name, query_vector=[0.1, 0.2],
        extra_filter={"embedding_model": "bge"},
    )
    body = stage["$vectorSearch"]
    assert body["index"] == "mem_vec_bge_384"
    assert body["filter"]["embedding_model"] == "bge"
    assert body["filter"]["tenant_id"] == "t1"


def test_schema_bootstrap_never_touches_atlas(db):
    names = {index["name"] for index in db["memories"].list_indexes()}
    assert "mem_text" not in names
    assert not any(name.startswith("mem_vec_") for name in names)
