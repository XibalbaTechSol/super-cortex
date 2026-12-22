"""Atlas Search and Vector Search index definitions and lifecycle.

BSON indexes live in ``schema.py``. These are Atlas-only, asynchronous indexes,
so they are never created by ``ensure_schema()`` (which must keep working under
mongomock). Index definitions are data; creation is an explicit deployment step.

One vector index exists per embedding model because ``numDimensions`` is
immutable. ``embedding_model`` is a filter field as well: two models can produce
the same dimension, and their vectors must never be scored against each other.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

TEXT_INDEX_NAME = "mem_text"
VECTOR_INDEX_PREFIX = "mem_vec"
MEMORY_TEXT_PATH = "text"
MEMORY_VECTOR_PATH = "embedding"

#: Fields every Atlas Search filter clause may use. Tenancy always leads.
FILTER_FIELDS: tuple[str, ...] = (
    "tenant_id",
    "namespace_id",
    "visibility",
    "memory_type",
    "lifecycle_status",
)

#: Vector filters add the embedding model, so same-dimension models stay apart.
VECTOR_FILTER_FIELDS: tuple[str, ...] = (*FILTER_FIELDS, "embedding_model")

_SIMILARITIES = ("cosine", "euclidean", "dotProduct")


class AtlasIndex(Protocol):
    name: str
    kind: str

    def definition(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class SearchIndex:
    """The Atlas Search index for memory text. One per collection."""

    name: str = TEXT_INDEX_NAME
    text_path: str = MEMORY_TEXT_PATH
    filter_fields: tuple[str, ...] = FILTER_FIELDS
    text_analyzer: str = "lucene.standard"
    kind: str = "search"

    def definition(self) -> dict[str, Any]:
        fields: dict[str, Any] = {
            self.text_path: {"type": "string", "analyzer": self.text_analyzer}
        }
        for path in self.filter_fields:
            # Keyword: equality filters on values like "agent:hermes" must not
            # be tokenized by the standard analyzer.
            fields[path] = {"type": "string", "analyzer": "lucene.keyword"}
        return {"analyzer": "lucene.standard", "mappings": {"dynamic": False, "fields": fields}}


@dataclass(frozen=True)
class VectorIndex:
    """One Atlas Vector Search index for one embedding model."""

    name: str
    dimension: int
    path: str = MEMORY_VECTOR_PATH
    similarity: str = "cosine"
    filter_fields: tuple[str, ...] = VECTOR_FILTER_FIELDS
    kind: str = "vectorSearch"

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("vector index name is required")
        if int(self.dimension) < 1:
            raise ValueError("dimension must be positive")
        if self.similarity not in _SIMILARITIES:
            raise ValueError(f"similarity must be one of {_SIMILARITIES}")

    def definition(self) -> dict[str, Any]:
        return {
            "fields": [
                {
                    "type": "vector",
                    "path": self.path,
                    "numDimensions": int(self.dimension),
                    "similarity": self.similarity,
                },
                *({"type": "filter", "path": path} for path in self.filter_fields),
            ]
        }


def _slug(value: str, *, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_")
    return (slug[:limit].strip("_") or "model")


def vector_index_name(model_key: str, dimension: int) -> str:
    if int(dimension) < 1:
        raise ValueError("dimension must be positive")
    return f"{VECTOR_INDEX_PREFIX}_{_slug(model_key)}_{int(dimension)}"


class EmbeddingRegistry:
    """Maps an embedding model key to its vector index and dimension."""

    def __init__(self, db: Any) -> None:
        self._models = db["embedding_models"]

    def register(
        self,
        *,
        model_key: str,
        dimension: int,
        provider: str = "",
        index_name: str | None = None,
        active: bool = True,
    ) -> str:
        key = (model_key or "").strip()
        if not key:
            raise ValueError("model_key is required")
        if int(dimension) < 1:
            raise ValueError("dimension must be positive")
        resolved = index_name or vector_index_name(key, dimension)
        now = datetime.now(timezone.utc).isoformat()
        existing = self.get(key)
        if existing is not None:
            if int(existing["dimension"]) != int(dimension) or existing["index_name"] != resolved:
                raise ValueError(
                    "embedding dimension and index name are immutable; register a new model_key"
                )
            self._models.update_one(
                {"model_key": key},
                {"$set": {"provider": provider, "active": bool(active), "updated_at": now}},
            )
        else:
            self._models.insert_one(
                {
                    "model_key": key,
                    "dimension": int(dimension),
                    "index_name": resolved,
                    "provider": provider,
                    "active": bool(active),
                    "schema_version": 1,
                    "created_at": now,
                    "updated_at": now,
                }
            )
        return resolved

    def get(self, model_key: str) -> dict[str, Any] | None:
        return self._models.find_one({"model_key": model_key}, {"_id": 0})

    def active(self) -> list[dict[str, Any]]:
        return list(self._models.find({"active": True}, {"_id": 0}).sort("model_key", 1))

    def search_index(self) -> SearchIndex:
        return SearchIndex()

    def vector_index(self, model_key: str) -> VectorIndex:
        row = self.get(model_key)
        if row is None:
            raise LookupError(f"embedding model {model_key!r} is not registered")
        if not row.get("active"):
            raise LookupError(f"embedding model {model_key!r} is inactive")
        return VectorIndex(name=row["index_name"], dimension=int(row["dimension"]))


def _existing_definition(item: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("latestDefinition", "definition"):
        value = item.get(key)
        if isinstance(value, dict):
            return value
    return None


def ensure_atlas_indexes(
    db: Any,
    *,
    registry: EmbeddingRegistry | None = None,
    collection: Any | None = None,
    drop_unknown: bool = False,
) -> list[str]:
    """Create missing Atlas indexes for ``memories``. Requires a real Atlas cluster.

    Existing indexes are never silently recreated. A definition mismatch raises;
    ``drop_unknown=True`` is the explicit destructive path.
    """
    registry = registry or EmbeddingRegistry(db)
    target = collection if collection is not None else db["memories"]

    desired: dict[str, AtlasIndex] = {TEXT_INDEX_NAME: SearchIndex()}
    for row in registry.active():
        index = VectorIndex(name=row["index_name"], dimension=int(row["dimension"]))
        desired[index.name] = index

    existing = {item["name"]: item for item in target.list_search_indexes()}
    for name, index in desired.items():
        if name not in existing:
            continue
        found = _existing_definition(existing[name])
        if found is not None and found != index.definition():
            raise ValueError(
                f"Atlas index {name!r} exists with a different definition; "
                "recreate it explicitly"
            )

    created: list[str] = []
    for name, index in desired.items():
        if name in existing:
            continue
        target.create_search_index(
            {"name": name, "type": index.kind, "definition": index.definition()}
        )
        created.append(name)

    if drop_unknown:
        for name in existing:
            if name not in desired:
                target.drop_search_index(name)
    return created


# -- engine store text indexes ---------------------------------------------------------------
# ``MongoEngineStore`` keeps the SQLite FTS5 token stream beside each row so it
# can reproduce BM25 in Python; these are the server-side Atlas Search
# equivalents for the same text. Indexes are per collection, so there is one
# for chunks and one for memories.

ENGINE_CHUNK_TEXT_INDEX = SearchIndex(
    name="engine_chunk_text",
    text_path="content",
    filter_fields=("tenant_id", "namespace_id", "doc_id", "model_key"),
)

ENGINE_MEMORY_TEXT_INDEX = SearchIndex(
    name="engine_memory_text",
    text_path="content",
    filter_fields=("tenant_id", "namespace_id", "status", "kind", "memory_type", "model_key"),
)


def engine_search_indexes() -> dict[str, SearchIndex]:
    """Atlas Search definitions for the engine store, keyed by collection."""
    return {
        "engine_chunks": ENGINE_CHUNK_TEXT_INDEX,
        "engine_memories": ENGINE_MEMORY_TEXT_INDEX,
    }
