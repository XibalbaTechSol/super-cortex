"""Continuous SQLite -> MongoDB mirror for the managed control plane.

The managed-control database (accounts, sessions, tenants, pairing, invites,
usage) is a small relational working store. This module projects every table
into MongoDB collections so Atlas is the durable copy, and restores the
working store if the Render disk is lost.

The marker convention is the same as the pca-os mirror: documents written by
the mirror carry ``_mirror``; deletion propagation only ever touches those.
"""

from __future__ import annotations

import datetime
import logging
import os
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

STATE_COLLECTION = "_mirror_state"
STATE_ID = "managed_control"


def managed_mirror_enabled() -> bool:
    """Whether the raw SQLite -> MongoDB mirror should run.

    Once the control plane writes MongoDB directly (``storage_backend()`` is
    "mongo"), projecting raw SQLite rows into the same collections is obsolete:
    it duplicates the app's writes and can collide with their validators and
    unique indexes. The SQLite working store is still backed up by the GridFS
    snapshot, so nothing is lost.
    """
    from .storage_backend import storage_backend

    return storage_backend() != "mongo"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _tables(conn: sqlite3.Connection) -> List[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def _columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _key_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    keyed = sorted((r for r in rows if r[5]), key=lambda r: r[5])
    return [r[1] for r in keyed]


def _mongo_db(client: Any = None):
    if client is None:
        uri = os.getenv("MONGODB_URI", "")
        if not uri:
            return None
        from pymongo import MongoClient

        client = MongoClient(uri, serverSelectionTimeoutMS=8000, appname="super-cortex-mirror")
    return client[os.getenv("MONGODB_DB_NAME") or "super_cortex"]


def mirror_sqlite_to_mongo(
    conn: sqlite3.Connection,
    client: Any = None,
    *,
    tables: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    mdb = _mongo_db(client)
    if mdb is None:
        return {"status": "NOT_CONFIGURED", "mirrored": {}}

    selected = list(tables) if tables is not None else _tables(conn)
    mirrored: Dict[str, int] = {}
    errors: Dict[str, str] = {}
    now = _now_iso()

    for table in selected:
        try:
            rows = [dict(r) for r in conn.execute(f"SELECT * FROM {table}").fetchall()]
            keys = _key_columns(conn, table) or _columns(conn, table)
            collection = mdb[table]

            if len(keys) == 1:
                key = keys[0]
                collection.delete_many(
                    {"_mirror": True, "_mirror_table": table, key: {"$nin": [r[key] for r in rows]}}
                )

            for row in rows:
                if not keys:
                    continue
                doc = dict(row)
                doc.update({"_mirror": True, "_mirror_table": table, "_mirror_synced_at": now})
                collection.update_one({k: row[k] for k in keys}, {"$set": doc}, upsert=True)
            mirrored[table] = len(rows)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Managed mirror failed for %s: %s", table, exc)
            errors[table] = str(exc)[:300]

    mdb[STATE_COLLECTION].update_one(
        {"_id": STATE_ID},
        {"$set": {"tables": mirrored, "errors": errors, "synced_at": now}},
        upsert=True,
    )
    return {"status": "OK" if not errors else "PARTIAL", "mirrored": mirrored, "errors": errors, "synced_at": now}


def mirror_status(client: Any = None) -> Dict[str, Any]:
    mdb = _mongo_db(client)
    if mdb is None:
        return {"status": "NOT_CONFIGURED", "connected": False}
    state = mdb[STATE_COLLECTION].find_one({"_id": STATE_ID}) or {}
    state.pop("_id", None)
    return {"status": "OK", "connected": True, **state}


def restore_sqlite_from_mongo(conn: sqlite3.Connection, client: Any = None) -> Dict[str, Any]:
    mdb = _mongo_db(client)
    if mdb is None:
        return {"status": "NOT_CONFIGURED", "restored": {}}
    state = mdb[STATE_COLLECTION].find_one({"_id": STATE_ID}) or {}
    tables = state.get("tables") or {}
    if not tables:
        return {"status": "NO_MIRROR", "restored": {}}

    restored: Dict[str, int] = {}
    errors: Dict[str, str] = {}
    for table in tables:
        try:
            cols = _columns(conn, table)
            rows = []
            for doc in mdb[table].find({}):
                clean = {c: doc[c] for c in cols if c in doc}
                if clean:
                    rows.append(clean)
            with conn:
                conn.execute(f"DELETE FROM {table}")
                if rows:
                    names = list(rows[0].keys())
                    placeholders = ", ".join("?" for _ in names)
                    conn.executemany(
                        f"INSERT OR REPLACE INTO {table} ({', '.join(names)}) VALUES ({placeholders})",
                        [tuple(r.get(n) for n in names) for r in rows],
                    )
            restored[table] = len(rows)
        except Exception as exc:  # noqa: BLE001
            logger.error("Managed restore failed for %s: %s", table, exc)
            errors[table] = str(exc)[:300]
    return {"status": "OK" if not errors else "PARTIAL", "restored": restored, "errors": errors}


_loop_lock = threading.Lock()
_loop_started = False


def start_mirror_loop(db_path: str, interval_seconds: Optional[int] = None) -> bool:
    """Start the periodic managed-control mirror thread once."""
    global _loop_started
    with _loop_lock:
        if _loop_started:
            return False
        interval = interval_seconds or int(os.getenv("SUPER_CORTEX_SNAPSHOT_INTERVAL_SECONDS", "300"))
        if interval <= 0:
            return False

        def _run() -> None:
            while True:
                time.sleep(interval)
                conn = None
                try:
                    conn = sqlite3.connect(db_path, timeout=30.0)
                    conn.row_factory = sqlite3.Row
                    mirror_sqlite_to_mongo(conn)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Periodic managed mirror failed: %s", exc)
                finally:
                    if conn is not None:
                        conn.close()

        threading.Thread(target=_run, name="managed-mongo-mirror", daemon=True).start()
        _loop_started = True
        return True
