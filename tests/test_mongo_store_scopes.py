"""Parity of the Mongo store's scope/agent surface with the SQLite ledger.

A fresh SQLite store seeds default scopes and agents, so the tests use their
own `test:` ids and compare only those rows.
"""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.models import AgentRecord, ScopeRecord
from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

NS = "ns1"
STAMP = "2026-01-01T00:00:00+00:00"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx(tenant: str = "t1", *namespaces: str) -> TenantContext:
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset(namespaces or {NS}))


def _stores(tmp_path):
    return ProvenanceStore(tmp_path / "provenance.db"), MongoStore(_db(), _ctx())


def _scopes(store) -> list:
    return [s for s in store.list_scopes() if s.scope_id.startswith("test:")]


def _agents(store) -> list:
    return [a for a in store.list_agents() if a.agent_id.startswith("test-")]


def _scope(**overrides) -> ScopeRecord:
    fields = {
        "scope_id": "test:one",
        "name": "Test One",
        "scope_type": "single_agent",
        "agent_id": "tester",
        "description": "a scope",
        "created_at": STAMP,
    }
    fields.update(overrides)
    return ScopeRecord(**fields)


def _agent(**overrides) -> AgentRecord:
    fields = {
        "agent_id": "test-agent",
        "name": "Test Agent",
        "default_scope_id": "test:one",
        "client_type": "cli",
        "status": "active",
        "last_active_at": STAMP,
        "created_at": STAMP,
        "did": "did:integrity:abc",
        "tenant_id": "t1",
    }
    fields.update(overrides)
    return AgentRecord(**fields)


def test_scopes_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_scope(_scope())
        store.save_scope(_scope(
            scope_id="test:two",
            name="Test Two",
            scope_type="shared",
            agent_id=None,
            created_at="2026-01-02T00:00:00+00:00",
        ))
    for store in (sqlite_store, mongo_store):
        store.save_scope(_scope(name="Renamed"))  # upsert keeps created_at
    assert _scopes(mongo_store) == _scopes(sqlite_store)
    assert mongo_store.get_scope("test:one") == sqlite_store.get_scope("test:one")
    assert mongo_store.get_scope("test:one").created_at == STAMP
    assert mongo_store.get_scope("test:missing") is None


def test_agents_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_agent(_agent())
        store.save_agent(_agent(
            agent_id="test-agent-b",
            name="Second",
            created_at="2026-01-02T00:00:00+00:00",
        ))
    assert _agents(mongo_store) == _agents(sqlite_store)
    assert mongo_store.get_agent("test-agent") == sqlite_store.get_agent("test-agent")
    assert mongo_store.get_agent("test-missing") is None


def test_agent_did_and_tenant_are_sticky_like_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_agent(_agent())
        store.save_agent(_agent(name="Renamed", did=None, tenant_id=None))
    sqlite_agent = sqlite_store.get_agent("test-agent")
    mongo_agent = mongo_store.get_agent("test-agent")
    assert mongo_agent == sqlite_agent
    assert mongo_agent.did == "did:integrity:abc"
    assert mongo_agent.tenant_id == "t1"
    assert mongo_agent.name == "Renamed"


def test_touch_agent_active_updates_only_in_scope():
    db = _db()
    mine = MongoStore(db, _ctx())
    other = MongoStore(db, _ctx("t2"))
    mine.save_agent(_agent())
    other.touch_agent_active("test-agent")  # another tenant: no effect
    assert mine.get_agent("test-agent").last_active_at == STAMP
    mine.touch_agent_active("test-agent")
    assert mine.get_agent("test-agent").last_active_at != STAMP


def test_scopes_and_agents_are_contained_by_the_context():
    db = _db()
    mine = MongoStore(db, _ctx())
    other = MongoStore(db, _ctx("t2"))
    other.save_scope(_scope())
    other.save_agent(_agent(tenant_id="t2"))
    assert mine.get_scope("test:one") is None
    assert mine.get_agent("test-agent") is None
    with pytest.raises(PermissionError):
        mine.save_agent(_agent(tenant_id="t2"))
