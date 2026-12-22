"""Parity of the Mongo store's tenant/API-key control plane with SQLite."""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.models import TenantRecord
from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

NS = "ns1"
STAMP = "2026-01-01T00:00:00+00:00"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx(tenant: str = "tenant_test_one") -> TenantContext:
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset({NS}))


def _stores(tmp_path):
    return ProvenanceStore(tmp_path / "provenance.db", hosted=False), MongoStore(
        _db(), _ctx(), hosted=False
    )


def _tenant(**overrides) -> TenantRecord:
    fields = {
        "id": "tenant_test_one",
        "name": "Tenant One",
        "plan": "starter",
        "rate_limit_rpm": 60,
        "daily_quota_requests": 10000,
        "metadata": {"region": "us"},
        "created_at": STAMP,
    }
    fields.update(overrides)
    return TenantRecord(**fields)


def _without(record: dict, *names: str) -> dict:
    return {k: v for k, v in record.items() if k not in names}


def _test_tenants(store) -> list[dict]:
    return [
        _without(t, "updated_at")
        for t in store.list_tenants()
        if t["id"].startswith("tenant_test_")
    ]


def test_tenants_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_tenant(_tenant())
        store.save_tenant(_tenant(id="tenant_test_two", name="Second", plan="pro",
                                  created_at="2026-01-02T00:00:00+00:00"))
    assert _test_tenants(mongo_store) == _test_tenants(sqlite_store)
    assert _without(mongo_store.get_tenant("tenant_test_one"), "updated_at") == _without(
        sqlite_store.get_tenant("tenant_test_one"), "updated_at"
    )
    assert mongo_store.get_tenant("missing") is None


def test_save_tenant_keeps_created_at(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_tenant(_tenant())
        store.save_tenant(_tenant(name="Renamed", created_at="2030-01-01T00:00:00+00:00"))
    for store in (sqlite_store, mongo_store):
        tenant = store.get_tenant("tenant_test_one")
        assert tenant["name"] == "Renamed"
        assert tenant["created_at"] == STAMP


def test_tenant_key_lifecycle_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_tenant(_tenant())

    sqlite_record, sqlite_raw = sqlite_store.create_tenant_key("tenant_test_one", "Key A", rate_limit_rpm=120)
    mongo_record, mongo_raw = mongo_store.create_tenant_key("tenant_test_one", "Key A", rate_limit_rpm=120)
    assert _without(mongo_record, "key_id", "key_prefix", "created_at") == _without(
        sqlite_record, "key_id", "key_prefix", "created_at"
    )
    assert mongo_raw.startswith("sc_live_") and sqlite_raw.startswith("sc_live_")
    assert "..." in mongo_record["key_prefix"]

    sqlite_keys = sqlite_store.list_tenant_keys("tenant_test_one")
    mongo_keys = mongo_store.list_tenant_keys("tenant_test_one")
    assert [_without(k, "key_id", "key_prefix", "created_at") for k in mongo_keys] == [
        _without(k, "key_id", "key_prefix", "created_at") for k in sqlite_keys
    ]
    assert mongo_keys[0]["tenant_name"] == "Tenant One"
    assert mongo_keys[0]["tenant_plan"] == "starter"


def test_verify_and_consume_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_tenant(_tenant())
    _, sqlite_raw = sqlite_store.create_tenant_key("tenant_test_one", "Key A")
    _, mongo_raw = mongo_store.create_tenant_key("tenant_test_one", "Key A")

    sqlite_ok = sqlite_store.verify_and_consume_key(sqlite_raw, cost_tokens=500)
    mongo_ok = mongo_store.verify_and_consume_key(mongo_raw, cost_tokens=500)
    assert _without(mongo_ok, "key_id") == _without(sqlite_ok, "key_id")
    assert mongo_ok["tenant_id"] == "tenant_test_one" and mongo_ok["tenant_name"] == "Tenant One"

    for store in (sqlite_store, mongo_store):
        assert store.verify_and_consume_key("sc_live_wrong") is None
        key = store.list_tenant_keys("tenant_test_one")[0]
        assert key["requests_count"] == 1
        assert key["zero_inference_tokens_saved"] == 500
        assert key["last_used_at"] is not None


def test_revoked_expired_and_inactive_keys_are_rejected(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_tenant(_tenant())
        revoked, revoked_raw = store.create_tenant_key("tenant_test_one", "Revoked")
        _, expired_raw = store.create_tenant_key("tenant_test_one", "Expired",
                                                 expires_at="2020-01-01T00:00:00+00:00")
        assert store.revoke_tenant_key(revoked["key_id"], tenant_id="tenant_test_one")
        assert store.verify_and_consume_key(revoked_raw) is None
        assert store.verify_and_consume_key(expired_raw) is None
        store.save_tenant(_tenant(is_active=False))
        _, live_raw = store.create_tenant_key("tenant_test_one", "Live")
        assert store.verify_and_consume_key(live_raw) is None


def test_revoke_requires_the_matching_tenant(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_tenant(_tenant())
        store.create_tenant_key("tenant_test_one", "Key A")
        key_id = store.list_tenant_keys("tenant_test_one")[0]["key_id"]
        assert not store.revoke_tenant_key(key_id, tenant_id="other")
        assert store.revoke_tenant_key(key_id, tenant_id="tenant_test_one")


def test_delete_tenant_cascades_to_keys(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_tenant(_tenant())
        _, raw = store.create_tenant_key("tenant_test_one", "Key A")
        assert store.delete_tenant("tenant_test_one")
        assert not store.delete_tenant("tenant_test_one")
        assert store.list_tenant_keys("tenant_test_one") == []
        assert store.verify_and_consume_key(raw) is None
        assert store.get_tenant("tenant_test_one") is None


def test_tenant_rollup_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_tenant(_tenant())
        _, raw = store.create_tenant_key("tenant_test_one", "Key A")
        store.create_tenant_key("tenant_test_one", "Key B")
        store.verify_and_consume_key(raw, cost_tokens=1000)
    assert _test_tenants(mongo_store) == _test_tenants(sqlite_store)
    tenant = next(t for t in mongo_store.list_tenants() if t["id"] == "tenant_test_one")
    assert tenant["key_count"] == 2
    assert tenant["total_requests"] == 1
    assert tenant["total_tokens_saved"] == 1000
    assert tenant["estimated_dollar_savings"] == 0.003
