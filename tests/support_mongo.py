"""Shared helpers for the MongoDB contract tests (not a test module)."""

from __future__ import annotations

from pymongo import DeleteOne, UpdateOne

from super_cortex.mongo.tenancy import TenantContext


class BulkCompatCollection:
    """Apply bulk operations one by one and record each batch.

    mongomock's bulk builder predates the pymongo operation objects it is
    handed (it rejects the ``sort`` kwarg), so tests apply them through the
    regular collection methods while still proving the store issues a single
    bulk write per leaf update.
    """

    def __init__(self, inner) -> None:
        self.inner = inner
        self.batches: list[int] = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def bulk_write(self, operations, **kwargs):
        self.batches.append(len(operations))
        for operation in operations:
            if isinstance(operation, DeleteOne):
                self.inner.delete_one(operation._filter)
            elif isinstance(operation, UpdateOne):
                self.inner.update_one(operation._filter, operation._doc, upsert=operation._upsert)
            else:  # pragma: no cover - the store only emits the two above
                raise TypeError(f"unsupported bulk operation: {type(operation)}")
        return None


def mongo_db():
    """A fresh mongomock database with collections created (no validators)."""
    import mongomock

    from super_cortex.mongo.schema import ensure_collections

    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


_DEFAULT_STORE_NAMESPACES = frozenset({
    "shared", "xibalba-solutions", "xibalba",
    "agent:xibalba", "agent:hermes", "agent:agy", "agent:claude",
    "agent:cortex", "agent:cursor", "agent:shield",
})


class _AnyNamespaceSet(frozenset):
    """A frozenset that contains every namespace (iteration stays truthful)."""

    def __contains__(self, item):
        return True


class _PermissiveContext(TenantContext):
    """Behavior-test context: the SQLite store had no namespace scoping."""

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(self, "namespace_ids", _AnyNamespaceSet(self.namespace_ids))

    def require_namespace(self, namespace_id):
        value = (namespace_id or "").strip()
        return value or sorted(self.namespace_ids)[0]

    def scope_filter(self):
        return {"tenant_id": self.tenant_id}


def make_store(namespace="shared", tenant_id="default", hosted=False, namespaces=None):
    """A MongoStore on a fresh mongomock database (SQLite ProvenanceStore replacement)."""
    from super_cortex.mongo.store import MongoStore
    from super_cortex.mongo.tenancy import TenantContext

    scope = frozenset(namespaces) if namespaces is not None else (_DEFAULT_STORE_NAMESPACES | {namespace})
    ctx = _PermissiveContext(tenant_id=tenant_id, namespace_ids=scope)
    return MongoStore(mongo_db(), ctx, namespace_id=namespace, hosted=hosted)


def make_engine_store(embedder, namespace="t", tenant_id="default", max_chunk_chars=800, namespaces=None):
    """A MongoEngineStore on a fresh mongomock database (SQLite EngineStore replacement)."""
    from super_cortex.mongo.engine_store import MongoEngineStore
    from super_cortex.mongo.tenancy import TenantContext

    scope = frozenset(namespaces) if namespaces is not None else frozenset({namespace})
    return MongoEngineStore(
        mongo_db(),
        TenantContext(tenant_id=tenant_id, namespace_ids=scope),
        embedder,
        max_chunk_chars=max_chunk_chars,
    )


def make_ledger(tenant_id="default"):
    """A MongoBitemporalLedger on a fresh mongomock database."""
    from super_cortex.mongo.bitemporal import MongoBitemporalLedger

    return MongoBitemporalLedger(compat_db(), tenant_id=tenant_id)


def make_vector_index(tenant_id="default", tail_capacity=512):
    """A MongoTieredVectorIndex on a fresh mongomock database."""
    from super_cortex.mongo.vector_index import MongoTieredVectorIndex

    return MongoTieredVectorIndex(compat_db(), tenant_id=tenant_id, tail_capacity=tail_capacity)


class CompatDB:
    """Database proxy whose collections apply bulk writes one by one.

    mongomock's bulk builder cannot express every pymongo bulk operation the
    stores issue (e.g. UpdateOne upserts via SMT flush); BulkCompatCollection
    already bridges that gap per collection.
    """

    def __init__(self, inner):
        self._inner = inner

    def __getitem__(self, name):
        return BulkCompatCollection(self._inner[name])

    def __getattr__(self, name):
        return getattr(self._inner, name)


def compat_db():
    """A mongomock database behind CompatDB (bulk-write compatible)."""
    return CompatDB(mongo_db())
