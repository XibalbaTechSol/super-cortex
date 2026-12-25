"""SuperCortex engine: our own memory store and hybrid retrieval, Supermemory-API compatible."""

from .embedder import Embedder, HashingEmbedder, default_embedder
from .search import hybrid_search

__all__ = ["Embedder", "EngineStore", "HashingEmbedder", "default_embedder", "hybrid_search"]


def __getattr__(name: str):
    # Lazy: mongo.engine_store imports engine.chunking, so importing
    # MongoEngineStore at package-init time would be circular.
    if name == "EngineStore":
        from ..mongo.engine_store import MongoEngineStore

        return MongoEngineStore
    raise AttributeError(name)
