"""Managed-control SQLite -> MongoDB mirror and restore."""

import sqlite3

import mongomock

from super_cortex.mongo_mirror import (
    mirror_sqlite_to_mongo,
    mirror_status,
    restore_sqlite_from_mongo,
)


def _managed_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY, email TEXT, role TEXT)")
    conn.execute("CREATE TABLE account_sessions (token_hash TEXT PRIMARY KEY, account_id TEXT)")
    conn.execute("CREATE TABLE managed_tenants (id TEXT PRIMARY KEY, plan TEXT)")
    conn.execute("INSERT INTO accounts VALUES ('acc-1', 'rn@example.com', 'operator')")
    conn.execute("INSERT INTO account_sessions VALUES ('hash-1', 'acc-1')")
    conn.execute("INSERT INTO managed_tenants VALUES ('t-1', 'free')")
    conn.commit()
    return conn


def test_managed_tables_project_into_mongo_collections():
    client = mongomock.MongoClient()
    conn = _managed_db()

    result = mirror_sqlite_to_mongo(conn, client)

    assert result["status"] == "OK"
    mdb = client["super_cortex"]
    assert mdb["accounts"].find_one({"id": "acc-1"})["email"] == "rn@example.com"
    assert mdb["account_sessions"].find_one({"token_hash": "hash-1"})["account_id"] == "acc-1"
    assert mdb["managed_tenants"].find_one({"id": "t-1"})["plan"] == "free"
    assert mirror_status(client)["tables"]["accounts"] == 1


def test_managed_mirror_propagates_updates_and_deletes():
    client = mongomock.MongoClient()
    conn = _managed_db()
    mirror_sqlite_to_mongo(conn, client)

    conn.execute("UPDATE accounts SET role='admin' WHERE id='acc-1'")
    conn.execute("DELETE FROM managed_tenants WHERE id='t-1'")
    conn.commit()
    mirror_sqlite_to_mongo(conn, client)

    mdb = client["super_cortex"]
    assert mdb["accounts"].find_one({"id": "acc-1"})["role"] == "admin"
    assert mdb["managed_tenants"].find_one({"id": "t-1"}) is None


def test_managed_restore_rebuilds_sqlite():
    client = mongomock.MongoClient()
    conn = _managed_db()
    mirror_sqlite_to_mongo(conn, client)

    fresh = sqlite3.connect(":memory:")
    fresh.row_factory = sqlite3.Row
    fresh.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY, email TEXT, role TEXT)")
    fresh.execute("CREATE TABLE account_sessions (token_hash TEXT PRIMARY KEY, account_id TEXT)")
    fresh.execute("CREATE TABLE managed_tenants (id TEXT PRIMARY KEY, plan TEXT)")

    result = restore_sqlite_from_mongo(fresh, client)

    assert result["status"] == "OK"
    assert fresh.execute("SELECT email FROM accounts WHERE id='acc-1'").fetchone()[0] == "rn@example.com"
    assert fresh.execute("SELECT COUNT(*) FROM account_sessions").fetchone()[0] == 1


def test_managed_mirror_is_disabled_on_mongo(monkeypatch):
    from super_cortex.mongo_mirror import managed_mirror_enabled

    monkeypatch.delenv("MONGODB_URI", raising=False)
    monkeypatch.delenv("CORTEX_STORAGE_BACKEND", raising=False)
    assert managed_mirror_enabled() is True

    monkeypatch.setenv("MONGODB_URI", "mongodb://example")
    assert managed_mirror_enabled() is False
