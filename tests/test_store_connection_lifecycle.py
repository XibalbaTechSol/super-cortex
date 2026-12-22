"""Every connection opened by the SQLite store is closed when its block ends."""

from __future__ import annotations

import sqlite3

import pytest

from super_cortex.models import MemoryRecord
from super_cortex.store import ProvenanceStore


def _memory(mid: str) -> MemoryRecord:
    return MemoryRecord(
        id=mid,
        text=f"memory {mid}",
        content_hash="a" * 64,
        namespace="shared",
        metadata={"scope": "shared"},
    )


@pytest.fixture
def tracked_connections(monkeypatch):
    opened: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def tracking_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracking_connect)
    return opened


def _assert_all_closed(connections: list[sqlite3.Connection]) -> None:
    assert connections
    for conn in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_reads_and_writes_close_their_connection(tmp_path, tracked_connections):
    store = ProvenanceStore(tmp_path / "provenance.db")
    store.save_memory(_memory("m1"))
    store.get_memory("m1")
    store.list_memories()
    store.list_relations()
    store.append_event("tester", "test", {"k": "v"})
    _assert_all_closed(tracked_connections)


def test_a_failing_block_rolls_back_and_closes(tmp_path, tracked_connections):
    store = ProvenanceStore(tmp_path / "provenance.db")
    with pytest.raises(RuntimeError):
        with store._get_conn() as conn:
            conn.execute(
                "INSERT INTO memories (id, text, epistemic_class, memory_type,"
                " lifecycle_status, content_hash, namespace, metadata_json,"
                " created_at, updated_at)"
                " VALUES ('bad','bad','fact','semantic','active','x','shared','{}','now','now')"
            )
            raise RuntimeError("boom")
    assert store.get_memory("bad") is None
    _assert_all_closed(tracked_connections)
