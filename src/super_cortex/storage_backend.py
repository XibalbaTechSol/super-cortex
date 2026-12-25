"""One seam that decides which storage backend the runtime uses.

MongoDB (Atlas) is the only storage backend::

    MONGODB_URI=mongodb://...
    MONGODB_DB_NAME=super_cortex
    CORTEX_TENANT_ID=default
    CORTEX_NAMESPACES=xibalba,xibalba-solutions
    CORTEX_DEFAULT_NAMESPACE=xibalba

Every constructor of a storage plane goes through this module. The MongoDB
handles are cached per process: a client per request would exhaust
connections.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import SuperCortexConfig

DEFAULT_TENANT = "default"


def storage_backend() -> str:
    """``"mongo"``: the only backend. Requires ``MONGODB_URI``."""
    explicit = os.getenv("CORTEX_STORAGE_BACKEND", "").strip().lower()
    if explicit and explicit not in ("mongo", "mongodb"):
        raise ValueError(
            f"unsupported CORTEX_STORAGE_BACKEND {explicit!r}: use 'mongo'"
        )
    if not os.getenv("MONGODB_URI", "").strip():
        raise ValueError("MONGODB_URI is required: MongoDB is the only storage backend")
    return "mongo"


def current_tenant_id() -> str:
    return os.getenv("CORTEX_TENANT_ID", "").strip() or DEFAULT_TENANT


def namespaces(config: SuperCortexConfig) -> tuple[frozenset[str], str]:
    """The namespaces this install may touch, and the default one."""
    raw = os.getenv("CORTEX_NAMESPACES", "").strip()
    if raw:
        candidates = [name.strip() for name in raw.split(",") if name.strip()]
    else:
        candidates = [config.default_namespace, config.shared_namespace]
    scope = frozenset(candidates)
    default = os.getenv("CORTEX_DEFAULT_NAMESPACE", "").strip() or config.default_namespace
    if default not in scope:
        scope = frozenset({*scope, default})
    return scope, default


def tenant_context(config: SuperCortexConfig) -> Any:
    from .mongo.tenancy import TenantContext

    scope, _ = namespaces(config)
    return TenantContext(tenant_id=current_tenant_id(), namespace_ids=scope)


@lru_cache(maxsize=4)
def _mongo_db(uri: str, name: str) -> Any:
    from pymongo import MongoClient

    client = MongoClient(uri, serverSelectionTimeoutMS=3000, appname="super-cortex")
    return client[name]


def mongo_database() -> Any:
    uri = os.getenv("MONGODB_URI", "").strip()
    if not uri:
        raise ValueError("MONGODB_URI is required for MongoDB storage")
    return _mongo_db(uri, os.getenv("MONGODB_DB_NAME", "").strip() or "super_cortex")


def open_store(config: SuperCortexConfig) -> Any:
    """The v1 provenance store for this install (MongoDB)."""
    from .mongo.store import MongoStore

    _, default = namespaces(config)
    return MongoStore(mongo_database(), tenant_context(config), namespace_id=default)


def open_engine_store(
    path: Path | str | None = None,
    embedder: Any = None,
    *,
    max_chunk_chars: int = 800,
    config: SuperCortexConfig | None = None,
) -> Any:
    """The engine store for this install (MongoDB).

    ``path`` is accepted for call-site compatibility and ignored: the MongoDB
    store is scoped by a ``TenantContext`` derived from ``config`` (or the
    environment defaults).
    """
    from .mongo.engine_store import MongoEngineStore

    return MongoEngineStore(
        mongo_database(),
        tenant_context(config or SuperCortexConfig()),
        embedder,
        max_chunk_chars=max_chunk_chars,
    )


def open_v2_ledger(
    db_path: Path | str | None = None,
    *,
    tenant_id: str | None = None,
) -> Any:
    """The v2 bitemporal ledger for this install (MongoDB)."""
    from .mongo.bitemporal import MongoBitemporalLedger

    return MongoBitemporalLedger(
        mongo_database(), tenant_id=tenant_id or current_tenant_id()
    )


def open_vector_index(
    db_path: Path | str | None = None,
    *,
    tenant_id: str | None = None,
    tail_capacity: int = 512,
) -> Any:
    """The tiered vector index for this install (MongoDB)."""
    from .mongo.vector_index import MongoTieredVectorIndex

    return MongoTieredVectorIndex(
        mongo_database(),
        tenant_id=tenant_id or current_tenant_id(),
        tail_capacity=tail_capacity,
    )
