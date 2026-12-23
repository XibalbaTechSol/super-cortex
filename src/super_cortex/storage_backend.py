"""One seam that decides which storage backend the runtime uses.

SQLite stays the default so nothing changes unless MongoDB is configured::

    CORTEX_STORAGE_BACKEND=mongo   # or "sqlite"; default: mongo iff MONGODB_URI
    MONGODB_URI=mongodb://...
    MONGODB_DB_NAME=super_cortex
    CORTEX_TENANT_ID=default
    CORTEX_NAMESPACES=xibalba,xibalba-solutions
    CORTEX_DEFAULT_NAMESPACE=xibalba

Every constructor of a storage plane goes through this module, so the runtime
can move to Atlas without editing each call site. The MongoDB handles are
cached per process: a client per request would exhaust connections.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import SuperCortexConfig

DEFAULT_TENANT = "default"


def storage_backend() -> str:
    """``"sqlite"`` or ``"mongo"``: explicit setting first, then MONGODB_URI."""
    explicit = os.getenv("CORTEX_STORAGE_BACKEND", "").strip().lower()
    if explicit:
        if explicit in ("mongo", "mongodb"):
            return "mongo"
        if explicit == "sqlite":
            return "sqlite"
        raise ValueError(
            f"unsupported CORTEX_STORAGE_BACKEND {explicit!r}: use 'sqlite' or 'mongo'"
        )
    return "mongo" if os.getenv("MONGODB_URI", "").strip() else "sqlite"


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
    """The v1 provenance store for this install."""
    if storage_backend() != "mongo":
        from .store import ProvenanceStore

        return ProvenanceStore(config.db_path)
    from .mongo.store import MongoStore

    _, default = namespaces(config)
    return MongoStore(mongo_database(), tenant_context(config), namespace_id=default)


def open_engine_store(
    path: Path | str,
    embedder: Any,
    *,
    max_chunk_chars: int = 800,
    config: SuperCortexConfig | None = None,
) -> Any:
    """The engine store for this install: SQLite by default, MongoDB when selected.

    ``path`` is only used by the SQLite store; the MongoDB store is scoped by a
    ``TenantContext`` derived from ``config`` (or the environment defaults).
    """
    if storage_backend() != "mongo":
        from .engine.store import EngineStore

        return EngineStore(path, embedder, max_chunk_chars=max_chunk_chars)
    from .mongo.engine_store import MongoEngineStore

    return MongoEngineStore(
        mongo_database(),
        tenant_context(config or SuperCortexConfig()),
        embedder,
        max_chunk_chars=max_chunk_chars,
    )


def open_v2_ledger(
    db_path: Path | str | None,
    *,
    tenant_id: str | None = None,
) -> Any:
    """The v2 bitemporal ledger for this install."""
    if storage_backend() != "mongo":
        from .bitemporal_store import BitemporalLedger

        if db_path is None:
            raise ValueError("db_path is required for the SQLite ledger")
        return BitemporalLedger(db_path)
    from .mongo.bitemporal import MongoBitemporalLedger

    return MongoBitemporalLedger(
        mongo_database(), tenant_id=tenant_id or current_tenant_id()
    )


def open_vector_index(
    db_path: Path | str | None,
    *,
    tenant_id: str | None = None,
    tail_capacity: int = 512,
) -> Any:
    """The tiered vector index for this install."""
    if storage_backend() != "mongo":
        from .tiered_vector import TieredVectorIndex

        if db_path is None:
            raise ValueError("db_path is required for the SQLite vector index")
        return TieredVectorIndex(db_path, tail_capacity=tail_capacity)
    from .mongo.vector_index import MongoTieredVectorIndex

    return MongoTieredVectorIndex(
        mongo_database(),
        tenant_id=tenant_id or current_tenant_id(),
        tail_capacity=tail_capacity,
    )
