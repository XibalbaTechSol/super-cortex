"""Parity of the analytics/export read API between the SQLite and Mongo stores.

These are the plain row iterators the inference, graph, trajectory and OTLP
modules used to build by hand from raw SQL connections.
"""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.models import MemoryRecord
from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

NS = "ns1"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx() -> TenantContext:
    return TenantContext(tenant_id="t1", namespace_ids=frozenset({NS}))


def _stores(tmp_path):
    return ProvenanceStore(tmp_path / "provenance.db", hosted=False), MongoStore(
        _db(), _ctx()
    )


def _memory(
    mid: str,
    text: str,
    *,
    scope: str = "shared",
    tenant: str | None = None,
    lifecycle: str = "active",
    source_id: str = "src:test",
    created: str = "2026-01-01T00:00:00+00:00",
) -> MemoryRecord:
    metadata: dict = {"scope": scope}
    if tenant:
        metadata["tenant_id"] = tenant
    return MemoryRecord(
        id=mid,
        source_id=source_id,
        text=text,
        epistemic_class="fact",
        lifecycle_status=lifecycle,
        content_hash="a" * 64,
        namespace=NS,
        metadata=metadata,
        created_at=created,
        updated_at=created,
    )


def _seed(store) -> None:
    store.save_memory(_memory("m1", "shared note", created="2026-01-01T00:00:00+00:00"))
    store.save_memory(_memory("m2", "tenant note", scope="agent:hermes", tenant="t1",
                              source_id="otlp:traces", created="2026-01-02T00:00:00+00:00"))
    store.save_memory(_memory("m3", "archived note", lifecycle="archived",
                              created="2026-01-03T00:00:00+00:00"))
    store.save_memory(_memory("m4", "forgotten note", lifecycle="forgotten",
                              created="2026-01-04T00:00:00+00:00"))
    store.add_entity("Hermes", evidence_links=["m1"])
    store.add_relation("Hermes", "uses", "backup", confidence=0.9, evidence_links=["m1"])
    store.save_exchange("sess-1", "first prompt", "first response",
                        thinking_text="deep thought", scope_id="agent:hermes",
                        agent_id="hermes", created_at="2026-01-01T00:00:00+00:00")
    store.save_exchange("sess-1", "second prompt", "second response",
                        tool_calls=[{"name": "search"}],
                        scope_id="agent:hermes", agent_id="hermes",
                        created_at="2026-01-02T00:00:00+00:00")


def _paired(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed(sqlite_store)
    _seed(mongo_store)
    return sqlite_store, mongo_store


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"exclude_lifecycle": ()},
        {"exclude_lifecycle": ("forgotten",), "order": "created_desc"},
        {"tenant_id": "t1"},
        {"tenant_id": "t1", "include_legacy": True},
        {"scope": "agent:hermes"},
        {"scope": "shared"},
        {"source_id": "otlp:traces"},
        {"order": "created_asc"},
        {"order": "insertion"},
        {"order": "insertion_desc"},
        {"text_any_of": ("tenant",)},
        {"text_any_of": ("NOTE",)},  # case-insensitive like SQL LIKE
        {"limit": 2},
    ],
)
def test_memory_rows_match_sqlite(tmp_path, kwargs):
    sqlite_store, mongo_store = _paired(tmp_path)
    assert mongo_store.iter_memory_rows(**kwargs) == sqlite_store.iter_memory_rows(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"order": "insertion_desc"},
        {"order": "created_asc"},
        {"subject": "Hermes"},
        {"object": "backup"},
        {"predicates": ("uses",)},
        {"predicate_contains": ("USE",)},  # case-insensitive like SQL LIKE
        {"predicates": ("nope",), "predicate_contains": ("backup",)},  # OR-ed
        {"predicates": ("nope",)},
        {"limit": 1},
        {"limit": 0},
    ],
)
def test_relation_rows_match_sqlite(tmp_path, kwargs):
    sqlite_store, mongo_store = _paired(tmp_path)
    sqlite_rows = sqlite_store.iter_relation_rows(**kwargs)
    mongo_rows = mongo_store.iter_relation_rows(**kwargs)
    assert len(mongo_rows) == len(sqlite_rows)
    for row in (*sqlite_rows, *mongo_rows):
        row.pop("relation_id")
        row.pop("created_at")
    assert mongo_rows == sqlite_rows


def test_relation_rows_keep_evidence_links(tmp_path):
    sqlite_store, mongo_store = _paired(tmp_path)
    assert sqlite_store.iter_relation_rows()[0]["evidence_links"] == ["m1"]
    assert mongo_store.iter_relation_rows()[0]["evidence_links"] == ["m1"]


def test_entity_rows_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _paired(tmp_path)
    sqlite_rows = sqlite_store.iter_entity_rows()
    mongo_rows = mongo_store.iter_entity_rows()
    assert len(sqlite_rows) == len(mongo_rows) == 1
    assert mongo_rows[0]["label"] == sqlite_rows[0]["label"] == "Hermes"
    assert mongo_rows[0]["evidence_links"] == sqlite_rows[0]["evidence_links"] == ["m1"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"scope_id": "agent:hermes"},
        {"order": "created_asc"},
        {"order": "insertion_desc"},
        {"has_thinking": True},
        {"has_tool_calls": True},
        {"tenant_prefix": "tenant:t1:"},
        {"limit": 1},
    ],
)
def test_exchange_rows_match_sqlite(tmp_path, kwargs):
    sqlite_store, mongo_store = _paired(tmp_path)
    fields = (
        "session_id", "prompt_text", "prompt_hash", "response_text", "response_hash",
        "thinking_text", "tool_calls", "context_hashes", "created_at", "scope_id", "agent_id",
    )
    sqlite_rows = sqlite_store.iter_exchange_rows(**kwargs)
    mongo_rows = mongo_store.iter_exchange_rows(**kwargs)
    assert len(mongo_rows) == len(sqlite_rows)
    for mongo_row, sqlite_row in zip(mongo_rows, sqlite_rows):
        assert {f: mongo_row[f] for f in fields} == {f: sqlite_row[f] for f in fields}


def test_exchange_rows_parse_tool_calls(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_exchange("sess-2", "p", "r", tool_calls=[{"name": "search"}],
                            context_hashes=["h1"])
    for store in (sqlite_store, mongo_store):
        row = store.iter_exchange_rows()[0]
        assert row["tool_calls"] == [{"name": "search"}]
        assert row["context_hashes"] == ["h1"]


def test_memory_rows_are_contained_by_the_context():
    db = _db()
    mine = MongoStore(db, _ctx())
    other = MongoStore(db, TenantContext(tenant_id="t2", namespace_ids=frozenset({NS})))
    other.save_memory(_memory("m1", "other tenant"))
    assert mine.iter_memory_rows() == []


def test_aggregate_reads_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _paired(tmp_path)
    for store in (sqlite_store, mongo_store):
        assert store.count_memories() == 4
        assert store.count_memories(exclude_lifecycle=("forgotten",)) == 3
        assert store.epistemic_class_counts() == {"fact": 3}
        assert store.count_relations() == 1
        assert store.count_entities() == 1
        stats = store.exchange_statistics()
        assert stats["total"] == 2
        assert stats["with_thinking"] == 1
        assert stats["with_tool_calls"] == 1
        assert stats["by_agent"] == {"hermes": 2}


def test_count_memories_filters_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _paired(tmp_path)
    for kwargs in (
        {"lifecycle_status": "active"},
        {"lifecycle_status": "forgotten"},
        {"tenant_id": "t1"},
        {"tenant_id": "t1", "include_legacy": True},
        {"lifecycle_status": "active", "tenant_id": "t1", "include_legacy": True},
    ):
        assert mongo_store.count_memories(**kwargs) == sqlite_store.count_memories(**kwargs)


def test_delete_exchanges_for_session_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _paired(tmp_path)
    for store in (sqlite_store, mongo_store):
        assert store.delete_exchanges_for_session("sess-1") == 2
        assert store.delete_exchanges_for_session("sess-1") == 0
        assert store.iter_exchange_rows() == []
