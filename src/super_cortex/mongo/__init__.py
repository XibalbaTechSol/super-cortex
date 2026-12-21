"""MongoDB storage foundation for Super-Cortex.

This package owns the document model, the tenancy guard, the collection and
index registry, and the hybrid-search primitives. The SQLite plane remains the
runtime until the adapter covers the full surface; nothing here is a second
source of truth yet.
"""

from .config import MongoConfig
from .fleet_repository import FleetRepository
from .repository import MemoryRepository
from .scope_repository import ScopeRepository
from .schema import COLLECTIONS, CollectionSpec, IndexSpec, ensure_collections, ensure_indexes
from .tenancy import TenantContext

__all__ = [
    "COLLECTIONS",
    "CollectionSpec",
    "FleetRepository",
    "IndexSpec",
    "MemoryRepository",
    "MongoConfig",
    "ScopeRepository",
    "TenantContext",
    "ensure_collections",
    "ensure_indexes",
]
