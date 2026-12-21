"""The MongoDB provenance chain preserves the SQLite ledger's hash semantics."""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.mongo import ProvenanceRepository, TenantContext
from super_cortex.mongo.provenance import (
    GENESIS_HASH,
    canonical_json,
    compute_event_hash,
)
from super_cortex.mongo.schema import ensure_collections, ensure_indexes

NS = "ns1"
TENANT = "t1"


@pytest.fixture
def repo():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return ProvenanceRepository(db), db


def ctx(*, tenant: str = TENANT, namespaces: tuple[str, ...] = (NS,)) -> TenantContext:
    return TenantContext(
        tenant_id=tenant, namespace_ids=frozenset(namespaces), agent_id="agent-1"
    )


def append(repo, transition: str, payload: dict, timestamp: str) -> str:
    event = repo.append_event(
        ctx(),
        namespace_id=NS,
        actor="agent-1",
        transition=transition,
        payload=payload,
        timestamp=timestamp,
    )
    return event.event_hash


def test_genesis_head(repo):
    repository, _ = repo
    assert repository.head(ctx(), namespace_id=NS) == {"seq": 0, "head_hash": GENESIS_HASH}


def test_append_builds_a_linear_chain(repo):
    repository, _ = repo
    h1 = append(repository, "remember", {"text": "a"}, "2026-12-20T00:00:00+00:00")
    h2 = append(repository, "remember", {"text": "b"}, "2026-12-20T00:00:01+00:00")
    h3 = append(repository, "contradict", {"text": "c"}, "2026-12-20T00:00:02+00:00")

    rows = repository.events(ctx(), namespace_id=NS)
    assert [row["seq"] for row in rows] == [1, 2, 3]
    assert rows[0]["prior_hash"] == GENESIS_HASH
    assert rows[1]["prior_hash"] == h1
    assert rows[2]["prior_hash"] == h2
    assert repository.head(ctx(), namespace_id=NS) == {"seq": 3, "head_hash": h3}
    assert repository.verify_chain(ctx(), namespace_id=NS)["valid"] is True


def test_payload_round_trips_through_canonical_json(repo):
    repository, _ = repo
    event = repository.append_event(
        ctx(),
        namespace_id=NS,
        actor="agent-1",
        transition="remember",
        payload={"b": 2, "a": 1},
        timestamp="2026-12-20T00:00:00+00:00",
    )
    assert event.payload == {"b": 2, "a": 1}
    stored = repository.events(ctx(), namespace_id=NS)[0]
    assert stored["payload_json"] == canonical_json({"a": 1, "b": 2})


def test_tampering_with_a_payload_is_detected(repo):
    repository, db = repo
    append(repository, "remember", {"text": "a"}, "2026-12-20T00:00:00+00:00")
    append(repository, "remember", {"text": "b"}, "2026-12-20T00:00:01+00:00")
    db.events.update_one({"seq": 2}, {"$set": {"payload_json": '{"text":"rewritten"}'}})

    result = repository.verify_chain(ctx(), namespace_id=NS)
    assert result["valid"] is False
    assert "Event hash corruption" in result["error"]


def test_tampering_with_a_prior_hash_is_detected(repo):
    repository, db = repo
    append(repository, "remember", {"text": "a"}, "2026-12-20T00:00:00+00:00")
    append(repository, "remember", {"text": "b"}, "2026-12-20T00:00:01+00:00")
    db.events.update_one({"seq": 2}, {"$set": {"prior_hash": GENESIS_HASH}})

    result = repository.verify_chain(ctx(), namespace_id=NS)
    assert result["valid"] is False
    assert "Prior hash mismatch" in result["error"]


def test_a_deleted_event_is_a_sequence_gap(repo):
    repository, db = repo
    for index in range(3):
        append(repository, "remember", {"n": index}, f"2026-12-20T00:00:0{index}+00:00")
    db.events.delete_one({"seq": 2})

    result = repository.verify_chain(ctx(), namespace_id=NS)
    assert result["valid"] is False
    assert "Sequence gap" in result["error"]


def test_namespace_scope_is_enforced(repo):
    repository, _ = repo
    with pytest.raises(PermissionError):
        repository.append_event(
            ctx(namespaces=("other",)),
            namespace_id=NS,
            actor="agent-1",
            transition="remember",
            payload={},
        )
    assert repository.events(ctx(namespaces=("other",)), namespace_id="other") == []


def test_reads_never_cross_a_tenant(repo):
    repository, _ = repo
    append(repository, "remember", {"text": "a"}, "2026-12-20T00:00:00+00:00")
    assert repository.events(ctx(tenant="t2"), namespace_id=NS) == []
    assert repository.head(ctx(tenant="t2"), namespace_id=NS)["seq"] == 0
    assert repository.verify_chain(ctx(tenant="t2"), namespace_id=NS)["event_count"] == 0


def test_checkpoint_projects_the_recomputable_head(repo):
    repository, _ = repo
    append(repository, "remember", {"text": "a"}, "2026-12-20T00:00:00+00:00")
    head = repository.head(ctx(), namespace_id=NS)
    assert repository.checkpoint(ctx(), namespace_id=NS) == head
    assert repository.checkpoint(ctx(), namespace_id=NS) == head


def test_append_continues_a_chain_written_by_someone_else(repo):
    repository, db = repo
    timestamp = "2026-12-20T00:00:00+00:00"
    payload_json = canonical_json({"text": "first"})
    prior = GENESIS_HASH
    event_hash = compute_event_hash(prior, timestamp, "agent-1", "remember", payload_json)
    db.events.insert_one(
        {
            "event_id": "evt_manual",
            "tenant_id": TENANT,
            "namespace_id": NS,
            "seq": 1,
            "prior_hash": prior,
            "event_hash": event_hash,
            "actor_id": "agent-1",
            "transition": "remember",
            "timestamp": timestamp,
            "payload_json": payload_json,
            "schema_version": 1,
            "created_at": timestamp,
        }
    )

    event = repository.append_event(
        ctx(), namespace_id=NS, actor="agent-2", transition="remember",
        payload={"text": "second"}, timestamp="2026-12-20T00:00:01+00:00",
    )
    assert event.seq == 2
    assert event.prior_hash == event_hash
    assert repository.verify_chain(ctx(), namespace_id=NS)["valid"] is True
