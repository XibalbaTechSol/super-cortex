"""Backend selection: MongoDB is the only backend; MONGODB_URI is required."""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.config import SuperCortexConfig
from super_cortex.engine.embedder import HashingEmbedder
from super_cortex.models import EpistemicClass, LifecycleStatus, MemoryRecord
from super_cortex.mongo.bitemporal import MongoBitemporalLedger
from super_cortex.mongo.engine_store import MongoEngineStore
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from super_cortex.mongo.store import MongoStore
from super_cortex.mongo.vector_index import MongoTieredVectorIndex
from super_cortex.storage_backend import (
    _mongo_db,
    current_tenant_id,
    mongo_database,
    namespaces,
    open_engine_store,
    open_store,
    open_v2_ledger,
    open_vector_index,
    storage_backend,
)

STAMP = "2026-01-01T00:00:00+00:00"
ENV_VARS = (
    "CORTEX_STORAGE_BACKEND",
    "MONGODB_URI",
    "MONGODB_DB_NAME",
    "CORTEX_TENANT_ID",
    "CORTEX_NAMESPACES",
    "CORTEX_DEFAULT_NAMESPACE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    _mongo_db.cache_clear()
    yield
    _mongo_db.cache_clear()


def _mongomock_db(monkeypatch):
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    monkeypatch.setattr(
        "super_cortex.storage_backend._mongo_db", lambda uri, name: db
    )
    return db


def test_mongo_is_required_without_a_uri(tmp_path):
    # The conftest autouse fixture patches mongo_database() itself, so only
    # the env-driven selector is asserted here.
    with pytest.raises(ValueError, match="MONGODB_URI is required"):
        storage_backend()


def test_mongodb_uri_selects_mongo(tmp_path, monkeypatch):
    monkeypatch.setenv("MONGODB_URI", "mongodb://example")
    _mongomock_db(monkeypatch)
    config = SuperCortexConfig(db_path=tmp_path / "provenance.db")

    assert storage_backend() == "mongo"
    assert isinstance(open_store(config), MongoStore)
    assert isinstance(open_v2_ledger(config.db_path), MongoBitemporalLedger)
    assert isinstance(open_vector_index(config.db_path), MongoTieredVectorIndex)


def test_explicit_sqlite_is_rejected(monkeypatch):
    monkeypatch.setenv("MONGODB_URI", "mongodb://example")
    monkeypatch.setenv("CORTEX_STORAGE_BACKEND", "sqlite")
    with pytest.raises(ValueError, match="unsupported CORTEX_STORAGE_BACKEND"):
        storage_backend()


def test_unknown_backend_is_rejected(monkeypatch):
    monkeypatch.setenv("CORTEX_STORAGE_BACKEND", "postgres")
    with pytest.raises(ValueError, match="unsupported CORTEX_STORAGE_BACKEND"):
        storage_backend()



def test_tenant_identity_defaults_and_overrides(monkeypatch):
    config = SuperCortexConfig()
    assert current_tenant_id() == "default"

    monkeypatch.setenv("CORTEX_TENANT_ID", "t1")
    monkeypatch.setenv("CORTEX_NAMESPACES", "a,b")
    monkeypatch.setenv("CORTEX_DEFAULT_NAMESPACE", "b")
    assert current_tenant_id() == "t1"
    scope, default = namespaces(config)
    assert scope == frozenset({"a", "b"})
    assert default == "b"

    # The default namespace is always in scope, even when not listed.
    monkeypatch.delenv("CORTEX_DEFAULT_NAMESPACE")
    scope, default = namespaces(config)
    assert default == config.default_namespace
    assert default in scope


def test_engine_store_factory_uses_mongo_when_configured(tmp_path, monkeypatch):
    monkeypatch.setenv("MONGODB_URI", "mongodb://example")
    _mongomock_db(monkeypatch)

    store = open_engine_store(tmp_path / "engine.db", HashingEmbedder(32))
    assert isinstance(store, MongoEngineStore)
    assert store.max_chunk_chars == 800

    store = open_engine_store(
        tmp_path / "engine.db", HashingEmbedder(32), max_chunk_chars=60
    )
    assert isinstance(store, MongoEngineStore)
    assert store.max_chunk_chars == 60


def test_mongo_store_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("MONGODB_URI", "mongodb://example")
    _mongomock_db(monkeypatch)
    config = SuperCortexConfig(db_path=tmp_path / "provenance.db")
    store = open_store(config)

    store.save_memory(
        MemoryRecord(
            id="m1",
            text="hello atlas",
            epistemic_class=EpistemicClass.FACT,
            lifecycle_status=LifecycleStatus.ACTIVE,
            content_hash="a" * 64,
            namespace=config.default_namespace,
            metadata={"scope": "shared"},
            created_at=STAMP,
            updated_at=STAMP,
        )
    )

    stored = store.get_memory("m1")
    assert stored is not None
    assert stored.text == "hello atlas"


def test_cli_mongo_init(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from super_cortex.cli import app

    monkeypatch.setenv("MONGODB_URI", "mongodb://example")
    _mongomock_db(monkeypatch)
    result = CliRunner().invoke(app, ["mongo-init"])
    assert result.exit_code == 0, result.output


def test_cli_migrate_v2(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from super_cortex.cli import app

    _mongomock_db(monkeypatch)
    result = CliRunner().invoke(app, ["migrate-v2", "--db", str(tmp_path / "provenance.db")])
    assert result.exit_code == 0, result.output
    assert '"memories_migrated": 0' in result.output
