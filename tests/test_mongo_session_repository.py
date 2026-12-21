"""Short-term memory: sessions and ordered turns, tenant-scoped."""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.mongo import SessionRepository, TenantContext
from super_cortex.mongo.schema import ensure_collections, ensure_indexes
from super_cortex.mongo.session_repository import content_hash

NS = "ns1"
TENANT = "t1"


@pytest.fixture
def repo():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return SessionRepository(db), db


def ctx(*, tenant: str = TENANT, namespaces: tuple[str, ...] = (NS,), agent: str | None = "agent-1"):
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset(namespaces), agent_id=agent)


def test_start_session_stamps_scope(repo):
    repository, _ = repo
    session = repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    assert session["tenant_id"] == TENANT
    assert session["namespace_id"] == NS
    assert session["agent_id"] == "agent-1"
    assert session["ended_at"] is None


def test_start_session_requires_an_agent_and_a_namespace(repo):
    repository, _ = repo
    with pytest.raises(ValueError, match="agent_id"):
        repository.start_session(ctx(agent=None), namespace_id=NS)
    with pytest.raises(PermissionError):
        repository.start_session(ctx(namespaces=("other",)), namespace_id=NS)


def test_starting_an_existing_session_does_not_reset_it(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    assert repository.end_session(ctx(), "s1") is True
    ended = repository.session(ctx(), "s1")["ended_at"]
    assert ended is not None
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    assert repository.session(ctx(), "s1")["ended_at"] == ended


def test_record_turns_are_ordered_and_hashed(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    for text in ("one", "two", "three"):
        repository.record_turn(ctx(), session_id="s1", role="user", content=text)

    rows = repository.turns(ctx(), "s1")
    assert [row["turn_index"] for row in rows] == [1, 2, 3]
    assert [row["content_hash"] for row in rows] == [content_hash(t) for t in ("one", "two", "three")]


def test_record_turn_rejects_a_bad_role(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    with pytest.raises(ValueError, match="role"):
        repository.record_turn(ctx(), session_id="s1", role="root", content="x")


def test_record_turn_requires_the_session_in_scope(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    with pytest.raises(PermissionError):
        repository.record_turn(ctx(tenant="t2", namespaces=(NS,)), session_id="s1", role="user", content="x")


def test_turns_page_after_an_index(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    for index in range(5):
        repository.record_turn(ctx(), session_id="s1", role="user", content=str(index))
    rows = repository.turns(ctx(), "s1", after_index=2, limit=2)
    assert [row["turn_index"] for row in rows] == [3, 4]


def test_recent_context_is_the_tail_in_chronological_order(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    for index in range(1, 6):
        repository.record_turn(ctx(), session_id="s1", role="user", content=f"t{index}")
    rows = repository.recent_context(ctx(), "s1", max_turns=3)
    assert [row["content"] for row in rows] == ["t3", "t4", "t5"]


def test_reads_never_cross_a_tenant(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    repository.record_turn(ctx(), session_id="s1", role="user", content="x")
    other = ctx(tenant="t2")
    assert repository.session(other, "s1") is None
    assert repository.turns(other, "s1") == []
    assert repository.list_sessions(other) == []


def test_mark_promoted_is_bounded_and_idempotent(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    for index in range(4):
        repository.record_turn(ctx(), session_id="s1", role="user", content=str(index))
    assert repository.mark_promoted(ctx(), "s1", up_to_index=2, snapshot_id="snap1") == 2
    assert repository.mark_promoted(ctx(), "s1", up_to_index=2, snapshot_id="snap1") == 0
    assert repository.mark_promoted(ctx(), "s1", up_to_index=4, snapshot_id="snap2") == 2
    assert sum(1 for row in repository.turns(ctx(), "s1") if row["promoted_at"]) == 4


def test_a_turn_written_elsewhere_is_continued_not_overwritten(repo):
    repository, db = repo
    session = repository.start_session(ctx(), namespace_id=NS, session_id="s1")
    db.turns.insert_one(
        {
            "turn_id": "turn_manual",
            "tenant_id": TENANT,
            "namespace_id": NS,
            "session_id": "s1",
            "turn_index": 1,
            "role": "user",
            "content": "manual",
            "content_hash": content_hash("manual"),
            "parent_turn_id": None,
            "metadata": {},
            "promoted_at": None,
            "schema_version": 1,
            "created_at": session["started_at"],
        }
    )
    turn = repository.record_turn(ctx(), session_id="s1", role="assistant", content="next")
    assert turn["turn_index"] == 2


def test_list_sessions_is_scoped_and_filterable(repo):
    repository, _ = repo
    repository.start_session(ctx(), namespace_id=NS, session_id="s1", agent_id="agent-1")
    repository.start_session(ctx(), namespace_id=NS, session_id="s2", agent_id="agent-2")
    assert {s["session_id"] for s in repository.list_sessions(ctx())} == {"s1", "s2"}
    assert {s["session_id"] for s in repository.list_sessions(ctx(), agent_id="agent-2")} == {"s2"}
