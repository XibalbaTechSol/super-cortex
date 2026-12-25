"""Shared pytest fixtures.

App-building tests (create_app / SuperCortex / managed plane) construct their
stores through storage_backend, which now requires MONGODB_URI. Point it at a
per-test mongomock database whenever no real URI is configured, so the suite
never touches a network MongoDB.
"""

from __future__ import annotations

import os

import mongomock
import pytest

from super_cortex import storage_backend
from super_cortex.mongo.schema import ensure_collections
from support_mongo import CompatDB, _PermissiveContext


@pytest.fixture(autouse=True)
def _mongomock_backend(monkeypatch):
    if os.environ.get("MONGODB_URI", "").strip():
        yield
        return
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    compat = CompatDB(db)
    monkeypatch.setattr(storage_backend, "mongo_database", lambda: compat)
    monkeypatch.setattr(
        storage_backend,
        "tenant_context",
        lambda config: _PermissiveContext(
            tenant_id=storage_backend.current_tenant_id(),
            namespace_ids=frozenset({"shared"}),
        ),
    )
    yield
