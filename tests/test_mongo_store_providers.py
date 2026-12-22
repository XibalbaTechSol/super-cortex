"""Parity of the Mongo store's provider surface with the SQLite ledger.

A fresh SQLite store seeds default providers, so the tests use their own
``test-`` ids and compare only those rows. Both stores encrypt API keys at rest
with the same AES-256-GCM key, so they pin ``SUPER_CORTEX_SECRET_KEY``.
"""

from __future__ import annotations

import base64
import sqlite3

import mongomock
import pytest

from super_cortex.models import ProviderRecord
from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.secrets_at_rest import is_encrypted_text
from super_cortex.store import ProvenanceStore

NS = "ns1"
SECRET = base64.b64encode(b"k" * 32).decode("ascii")


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", SECRET)
    for name in (
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx(tenant: str = "t1") -> TenantContext:
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset({NS}))


def _stores(tmp_path):
    return ProvenanceStore(tmp_path / "provenance.db", hosted=False), MongoStore(
        _db(), _ctx(), hosted=False
    )


def _provider(**overrides) -> ProviderRecord:
    fields = {
        "id": "test-one",
        "name": "Test One",
        "provider_type": "gemini",
        "api_key": "sk-secret",
        "base_url": "https://example.test",
        "default_model": "test-model",
        "is_active": False,
        "settings": {"temperature": 0.2},
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    fields.update(overrides)
    return ProviderRecord(**fields)


def _comparable(record: ProviderRecord | None) -> dict | None:
    return record.model_dump(exclude={"updated_at"}) if record else None


def _test_providers(store) -> list[dict]:
    return [_comparable(p) for p in store.list_providers() if p.id.startswith("test-")]


def test_providers_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_provider(_provider())
        store.save_provider(_provider(id="test-ollama", name="Ollama",
                                      provider_type="ollama", api_key=""))
    assert _test_providers(mongo_store) == _test_providers(sqlite_store)
    assert _comparable(mongo_store.get_provider("test-one")) == _comparable(
        sqlite_store.get_provider("test-one")
    )
    assert mongo_store.get_provider("test-missing") is None


def test_saving_without_a_key_keeps_the_stored_one(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_provider(_provider())
        store.save_provider(_provider(name="Renamed", api_key=""))
    for store in (sqlite_store, mongo_store):
        record = store.get_provider("test-one")
        assert record.name == "Renamed"
        assert record.api_key == "sk-secret"
        # created_at is insert-only, like the SQLite upsert.
        assert record.created_at == "2026-01-01T00:00:00+00:00"


def test_keys_are_encrypted_at_rest(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_provider(_provider())
    with sqlite3.connect(tmp_path / "provenance.db") as conn:
        sqlite_key = conn.execute(
            "SELECT api_key FROM providers WHERE id='test-one'"
        ).fetchone()[0]
    mongo_key = mongo_store._db["providers"].find_one({"provider_id": "test-one"})["api_key"]
    assert is_encrypted_text(sqlite_key) and is_encrypted_text(mongo_key)
    assert sqlite_store.get_provider("test-one").api_key == "sk-secret"
    assert mongo_store.get_provider("test-one").api_key == "sk-secret"


def test_plaintext_keys_are_migrated_on_init(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    with sqlite_store._get_conn() as conn:
        conn.execute(
            "INSERT INTO providers (id, name, provider_type, api_key, base_url, default_model,"
            " is_active, settings_json, created_at, updated_at)"
            " VALUES ('test-legacy','Legacy','gemini','plain-key','','',0,'{}','2026-01-01','2026-01-01')"
        )
    mongo_store._db["providers"].insert_one({
        "provider_id": "test-legacy", "name": "Legacy", "provider_type": "gemini",
        "api_key": "plain-key", "base_url": "", "default_model": "", "is_active": False,
        "settings": {}, "tenant_id": "t1", "namespace_id": NS, "schema_version": 1,
        "created_at": "2026-01-01", "updated_at": "2026-01-01",
    })

    sqlite_reopened = ProvenanceStore(tmp_path / "provenance.db", hosted=False)
    assert sqlite_reopened.get_provider("test-legacy").api_key == "plain-key"
    with sqlite_reopened._get_conn() as conn:
        stored = conn.execute(
            "SELECT api_key FROM providers WHERE id='test-legacy'"
        ).fetchone()[0]
    assert is_encrypted_text(stored)

    mongo_reopened = MongoStore(mongo_store._db, _ctx(), hosted=False)
    assert mongo_reopened.get_provider("test-legacy").api_key == "plain-key"
    stored = mongo_store._db["providers"].find_one({"provider_id": "test-legacy"})["api_key"]
    assert is_encrypted_text(stored)


def test_active_provider_selection_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_provider(_provider())
        store.save_provider(_provider(id="test-backup", name="Backup", api_key="other"))
        assert store.set_active_provider("test-backup")
        assert store.get_active_provider().id == "test-backup"
    assert _comparable(mongo_store.get_active_provider()) == _comparable(
        sqlite_store.get_active_provider()
    )

    for store in (sqlite_store, mongo_store):
        store.save_provider(_provider(name="Gemini", is_active=True))
        assert store.get_active_provider().id == "test-one"
    assert _comparable(mongo_store.get_active_provider()) == _comparable(
        sqlite_store.get_active_provider()
    )


def test_active_provider_falls_back_to_a_keyed_one():
    # Only the Mongo store: the SQLite fallback can hit seeded rows first.
    mongo_store = MongoStore(_db(), _ctx(), hosted=False)
    mongo_store.save_provider(_provider(id="test-keyed", name="Keyed",
                                        provider_type="openai", api_key="k"))
    assert mongo_store.get_active_provider().id == "test-keyed"


def test_env_key_is_used_when_none_is_stored(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "env-key")
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_provider(_provider(api_key=""))
        assert store.get_provider("test-one").api_key == "env-key"


def test_delete_provider_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_provider(_provider())
        assert store.delete_provider("test-one")
        assert not store.delete_provider("test-one")
        assert store.get_provider("test-one") is None


def test_providers_are_contained_by_the_context():
    db = _db()
    mine = MongoStore(db, _ctx(), hosted=False)
    other = MongoStore(db, _ctx("t2"), hosted=False)
    other.save_provider(_provider())
    assert mine.get_provider("test-one") is None
    assert [p for p in mine.list_providers() if p.id.startswith("test-")] == []
    assert not mine.set_active_provider("test-one")
    assert not mine.delete_provider("test-one")
    assert other.get_provider("test-one") is not None
