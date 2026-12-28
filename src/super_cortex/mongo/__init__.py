"""MongoDB storage foundation for Super-Cortex.

This package owns the document model, the tenancy guard, the collection and
index registry, and the hybrid-search primitives. The SQLite plane remains the
runtime until the adapter covers the full surface; nothing here is a second
source of truth yet.
"""

from .config import MongoConfig
from .control_plane import ControlPlaneRepository
from .engine_store import MongoEngineStore
from .fleet_repository import FleetRepository
from .provenance import ProvenanceEvent, ProvenanceRepository
from .repository import MemoryRepository
from .scope_repository import ScopeRepository
from .search_indexes import EmbeddingRegistry, SearchIndex, VectorIndex, ensure_atlas_indexes
from .session_repository import SessionRepository
from .schema import COLLECTIONS, CollectionSpec, IndexSpec, ensure_collections, ensure_indexes
from .store import MongoStore
from .tenancy import TenantContext

__all__ = [
    "COLLECTIONS",
    "CollectionSpec",
    "ControlPlaneRepository",
    "EmbeddingRegistry",
    "FleetRepository",
    "IndexSpec",
    "MemoryRepository",
    "MongoConfig",
    "MongoEngineStore",
    "MongoStore",
    "ProvenanceEvent",
    "ProvenanceRepository",
    "ScopeRepository",
    "SearchIndex",
    "SessionRepository",
    "TenantContext",
    "VectorIndex",
    "ensure_atlas_indexes",
    "ensure_collections",
    "ensure_indexes",
]
