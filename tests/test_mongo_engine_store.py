"""Parity of the MongoDB engine store with the SQLite ``EngineStore``.

Every test drives both backends through the same scenario and compares what
comes back, so the port cannot drift from the runtime it will replace. Time is
frozen (both modules' ``_now``) and memory ids are made deterministic, because
otherwise nothing that carries a timestamp or a generated id is comparable.
"""

from __future__ import annotations

import uuid

import mongomock
import pytest

import super_cortex.engine.store as sqlite_engine
import super_cortex.mongo.engine_store as mongo_engine
from super_cortex.engine import EngineStore, HashingEmbedder
from super_cortex.mongo import MongoEngineStore, TenantContext
from super_cortex.mongo.schema import ensure_collections, ensure_indexes

NS = "ns1"
OTHER_NS = "ns2"
STAMP = "2026-01-01T00:00:00+00:00"
_LATER = "2030-01-01T00:00:00+00:00"
_NOW = {"value": STAMP}


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch):
    _NOW["value"] = STAMP
    monkeypatch.setattr(sqlite_engine, "_now", lambda: _NOW["value"])
    monkeypatch.setattr(mongo_engine, "_now", lambda: _NOW["value"])


def _ctx(*namespaces: str) -> TenantContext:
    return TenantContext(tenant_id="t1", namespace_ids=frozenset(namespaces or {NS, OTHER_NS}))


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    ensure_indexes(db)
    return db


def _stores(tmp_path):
    sqlite_store = EngineStore(tmp_path / "engine.db", HashingEmbedder(32))
    # Compare against the exact Python search path, not sqlite-vec.
    sqlite_store.vector_backend = "python"
    mongo_store = MongoEngineStore(_db(), _ctx(), HashingEmbedder(32))
    return sqlite_store, mongo_store


def _chunk_fields(hits: dict) -> dict:
    return {
        chunk_id: (hit.chunk_id, hit.doc_id, hit.namespace, hit.content, hit.ordinal)
        for chunk_id, hit in hits.items()
    }


def _scores(ranked: list[tuple[str, float]]) -> list[tuple[str, float]]:
    return [(chunk_id, round(score, 12)) for chunk_id, score in ranked]


class _UuidSeq:
    """Deterministic uuid4: the first 20 hex chars (what memory ids keep) differ per call."""

    def __init__(self) -> None:
        self.n = 0

    def __call__(self):
        self.n += 1
        return uuid.UUID(hex=f"{self.n:08x}" + "0" * 24)


# -- documents ------------------------------------------------------------------------------


def test_upsert_versioning_list_and_delete(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        assert store.upsert_document(NS, "alpha beta gamma", "d1") == {
            "id": "d1", "status": "created", "chunks": 1, "version": 1
        }
        assert store.upsert_document(NS, "alpha beta gamma", "d1") == {
            "id": "d1", "status": "unchanged"
        }
        assert store.upsert_document(NS, "alpha beta gamma", "d1", metadata={"a": 1}) == {
            "id": "d1", "status": "updated", "version": 2
        }
        assert store.upsert_document(NS, "delta epsilon", "d1") == {
            "id": "d1", "status": "updated", "chunks": 1, "version": 3
        }
    assert mongo_store.get_document(NS, "d1") == sqlite_store.get_document(NS, "d1")
    assert mongo_store.current_version(NS, "d1") == sqlite_store.current_version(NS, "d1") == 3
    assert mongo_store.document_versions(NS, "d1") == sqlite_store.document_versions(NS, "d1")
    assert mongo_store.list_documents(NS) == sqlite_store.list_documents(NS)
    assert mongo_store.delete_documents(NS, ["d1"]) == sqlite_store.delete_documents(NS, ["d1"]) == 1
    assert mongo_store.get_document(NS, "d1") is None
    assert sqlite_store.get_document(NS, "d1") is None
    assert mongo_store.document_versions(NS, "d1") == sqlite_store.document_versions(NS, "d1") == []
    assert mongo_store.current_version(NS, "d1") is None
    assert mongo_store.delete_documents(NS, []) == sqlite_store.delete_documents(NS, []) == 0


def test_list_documents_pages_match(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for i in range(7):
        for store in (sqlite_store, mongo_store):
            store.upsert_document(NS, f"note {i} about the gateway", f"d{i}")
    assert mongo_store.list_documents(NS, page=2, limit=3) == sqlite_store.list_documents(NS, page=2, limit=3)
    assert mongo_store.list_documents(NS, limit=1000) == sqlite_store.list_documents(NS, limit=1000)


def test_audit_policy_keeps_versions_on_delete(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.set_policy(NS, "audit")
        store.upsert_document(NS, "alpha", "d1")
        store.upsert_document(NS, "beta", "d1")
        store.delete_documents(NS, ["d1"])
    versions = sqlite_store.document_versions(NS, "d1")
    assert mongo_store.document_versions(NS, "d1") == versions
    assert len(versions) == 2 and all(v["deletedAt"] == STAMP for v in versions)
    assert mongo_store.get_document(NS, "d1") is None
    with pytest.raises(PermissionError):
        mongo_store.set_policy(NS, "standard")
    with pytest.raises(PermissionError):
        sqlite_store.set_policy(NS, "standard")


def test_policy_defaults_and_overrides(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    assert mongo_store.get_policy(NS) == sqlite_store.get_policy(NS)
    for store in (sqlite_store, mongo_store):
        store.set_policy(NS, "standard", {"on_delete": "tombstone"})
    assert mongo_store.get_policy(NS) == sqlite_store.get_policy(NS)
    assert mongo_store.get_policy(NS).on_delete == "tombstone"


def test_namespace_listing_unions_documents_and_memories(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.upsert_document(NS, "document only namespace", "d1")
        store.upsert_document(OTHER_NS, "a source for a memory", "d2")
        store.insert_memory(
            OTHER_NS,
            "memory only",
            [("d2", "d2#0", "a source")],
            confidence=0.5,
            status="latest",
            extractor="test",
        )
    assert mongo_store.list_namespaces() == sqlite_store.list_namespaces() == [NS, OTHER_NS]


# -- retrieval channels ----------------------------------------------------------------------

CORPUS = {
    "a": "the quick brown fox jumped over the lazy dog",
    "b": "quick quick brown bear",
    "c": "lazy dog sleeps all day",
    "d": "the fox and the dog and the bear",
    "e": "brown fox brown fox brown",
}

QUERIES = ["quick brown", "quick-brown", "fox dog", "lazy", "brown", "sleeping", "jumping", "the of a"]


def _seed_corpus(store) -> None:
    for doc_id, text in CORPUS.items():
        store.upsert_document(NS, text, doc_id)


@pytest.mark.parametrize("query", QUERIES)
def test_keyword_ranking_matches(tmp_path, query):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed_corpus(sqlite_store)
    _seed_corpus(mongo_store)
    assert mongo_store.lexical_ranked(NS, query, 10) == sqlite_store.lexical_ranked(NS, query, 10)


def test_keyword_ranking_is_namespace_scoped(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.upsert_document(NS, "shared word here", "mine")
        store.upsert_document(OTHER_NS, "shared word elsewhere", "theirs")
    assert mongo_store.lexical_ranked(NS, "shared word", 10) == sqlite_store.lexical_ranked(NS, "shared word", 10) == ["mine#0"]


def test_vector_ranking_and_similarities_match(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    _seed_corpus(sqlite_store)
    _seed_corpus(mongo_store)
    query_vector = sqlite_store.embedder.embed(["brown fox quick"])[0]
    assert _scores(mongo_store.vector_ranked(NS, query_vector, 3)) == _scores(
        sqlite_store.vector_ranked(NS, query_vector, 3)
    )
    chunk_ids = ["a#0", "b#0", "missing#0"]
    assert mongo_store.similarities(chunk_ids, query_vector) == sqlite_store.similarities(
        chunk_ids, query_vector
    )
    assert mongo_store.stale_vector_count() == sqlite_store.stale_vector_count() == 0


def test_stale_vector_count_tracks_a_model_change(tmp_path):
    sqlite_a = EngineStore(tmp_path / "engine.db", HashingEmbedder(32))
    sqlite_a.vector_backend = "python"
    sqlite_b = EngineStore(tmp_path / "engine.db", HashingEmbedder(16))
    db = _db()
    mongo_a = MongoEngineStore(db, _ctx(), HashingEmbedder(32))
    mongo_b = MongoEngineStore(db, _ctx(), HashingEmbedder(16))
    for store in (sqlite_a, mongo_a):
        store.upsert_document(NS, "embedded by the first model", "d1")
    for store in (sqlite_b, mongo_b):
        store.upsert_document(NS, "embedded by the second model", "d2")
    assert sqlite_a.stale_vector_count() == mongo_a.stale_vector_count() == 1
    assert sqlite_b.stale_vector_count() == mongo_b.stale_vector_count() == 1


def test_chunk_lookups_and_quote_matching(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    long_text = " ".join(f"Sentence number {i} carries the same words." for i in range(80))
    for store in (sqlite_store, mongo_store):
        store.upsert_document(NS, long_text, "long")
        store.upsert_document(NS, "A [linked phrase](https://example.com) and `code` in **bold**.", "md")
    sqlite_hits = sqlite_store.chunks([f"long#{i}" for i in range(5)])
    mongo_hits = mongo_store.chunks([f"long#{i}" for i in range(5)])
    assert len(sqlite_hits) > 1
    assert _chunk_fields(mongo_hits) == _chunk_fields(sqlite_hits)
    for quote in ("Sentence number 3 carries", "linked phrase and code in bold", "not present anywhere", "short"):
        assert mongo_store.chunk_for_quote(NS, "md", quote) == sqlite_store.chunk_for_quote(NS, "md", quote)


# -- dreaming queue --------------------------------------------------------------------------


def test_leases_release_and_expiry(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.upsert_document(NS, "one", "d1")
        store.upsert_document(NS, "two", "d2")
    for store in (sqlite_store, mongo_store):
        assert store.lease_documents(NS, ["d2", "d1"], "holder-a", 60) == ["d2", "d1"]
    for store in (sqlite_store, mongo_store):
        assert store.lease_documents(NS, ["d1"], "holder-b", 60) == []
        assert [d["id"] for d in store.leased_documents(NS, ["d1", "d2"], "holder-a")] == ["d1", "d2"]
        assert store.pending_documents() == []
        store.release_lease(NS, ["d1"], "holder-a")
        assert [d["id"] for d in store.leased_documents(NS, ["d1", "d2"], "holder-a")] == ["d2"]
        assert [d["id"] for d in store.pending_documents()] == ["d1"]
        assert store.lease_documents(NS, ["d1"], "holder-b", 60) == ["d1"]
    # The lease lapsed: a later clock hides it from the holder but not the queue.
    _NOW["value"] = _LATER
    for store in (sqlite_store, mongo_store):
        assert [d["id"] for d in store.leased_documents(NS, ["d1"], "holder-b")] == []
        assert [d["id"] for d in store.pending_documents()] == ["d1", "d2"]
    _NOW["value"] = STAMP


def test_pending_documents_honours_dreaming_off(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.set_policy(NS, "standard", {"dreaming": "off"})
        store.upsert_document(NS, "queued before the policy changed", "d1")
        store.upsert_document(OTHER_NS, "still dreamable", "d2")
    assert [d["id"] for d in mongo_store.pending_documents()] == [
        d["id"] for d in sqlite_store.pending_documents()
    ] == ["d2"]


def test_pending_documents_prefers_instant_and_filters_namespace(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.upsert_document(NS, "dynamic one", "d1")
        store.upsert_document(NS, "dynamic two", "d2", dreaming="instant")
        store.upsert_document(OTHER_NS, "other namespace", "d3", dreaming="instant")
    assert [d["id"] for d in mongo_store.pending_documents()] == [
        d["id"] for d in sqlite_store.pending_documents()
    ] == ["d2", "d3", "d1"]
    assert [d["id"] for d in mongo_store.pending_documents(namespace=NS)] == [
        d["id"] for d in sqlite_store.pending_documents(namespace=NS)
    ] == ["d2", "d1"]


def test_version_ttl_pruning_matches(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.set_policy(NS, "standard", {"versions": "all", "version_ttl_days": 1})
        store.upsert_document(NS, "one", "d1")
        store.upsert_document(NS, "two", "d1")
        store.upsert_document(NS, "three", "d1")
    assert mongo_store.document_versions(NS, "d1") == sqlite_store.document_versions(NS, "d1")


def test_claims_round_trip_and_cleanup(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    expires = _LATER
    for store in (sqlite_store, mongo_store):
        store.save_claim("c1", NS, ["d1"], ["d2"], expires)
    assert mongo_store.get_claim("c1") == sqlite_store.get_claim("c1")
    assert mongo_store.get_claim("c1")["doc_ids"] == ["d1"]
    for store in (sqlite_store, mongo_store):
        store.save_claim("stale", NS, [], [], "2020-01-01T00:00:00+00:00")
        store.save_claim("fresh", NS, [], [], expires)
    assert mongo_store.get_claim("stale") is None
    assert sqlite_store.get_claim("stale") is None
    assert mongo_store.get_claim("fresh") is not None
    for store in (sqlite_store, mongo_store):
        store.delete_claim("c1")
    assert mongo_store.get_claim("c1") is None
    assert sqlite_store.get_claim("c1") is None


def test_dream_marking_failures_and_counts(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.upsert_document(NS, "one", "d1")
        store.upsert_document(NS, "two", "d2")
    for store in (sqlite_store, mongo_store):
        store.record_dream_failure(NS, ["d1"])
    assert mongo_store.dream_counts() == sqlite_store.dream_counts()
    for store in (sqlite_store, mongo_store):
        store.record_dream_failure(NS, ["d1"])
        store.record_dream_failure(NS, ["d1"])
        store.mark_dreamed(NS, ["d2"], "done")
    assert mongo_store.dream_counts() == sqlite_store.dream_counts()
    assert mongo_store.dream_counts() == {"failed": 1, "done": 1}
    assert mongo_store.pending_documents() == sqlite_store.pending_documents() == []


def test_research_policy_drops_raw_after_dream(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.set_policy(NS, "research")
        store.upsert_document(NS, "raw text to drop after extraction", "d1")
        store.mark_dreamed(NS, ["d1"], "done")
    assert mongo_store.get_document(NS, "d1") == sqlite_store.get_document(NS, "d1")
    assert mongo_store.get_document(NS, "d1")["rawDropped"] is True
    assert mongo_store.document_versions(NS, "d1") == sqlite_store.document_versions(NS, "d1") == []
    assert mongo_store.chunks(["d1#0"]) == sqlite_store.chunks(["d1#0"]) == {}


# -- learned memories ------------------------------------------------------------------------


def _memory_scenario(store) -> list[str]:
    store.upsert_document(NS, "the deployment postgres role failed on render", "doc1")
    store.upsert_document(NS, "billing stripe checkout passed", "doc2")
    first = store.insert_memory(
        NS,
        "the postgres deployment failed",
        [("doc1", "doc1#0", "deployment postgres")],
        confidence=0.9,
        status="latest",
        extractor="test-model",
    )
    second = store.insert_memory(
        NS,
        "stripe billing is healthy",
        [("doc2", "doc2#0", "stripe checkout"), ("doc1", "doc1#0", "postgres role")],
        confidence=0.8,
        status="candidate",
        extractor="test-model",
        memory_type="episodic",
    )
    third = store.insert_memory(
        NS,
        "the postgres deployment failed again",
        [("doc1", "doc1#0", "deployment failed")],
        confidence=0.7,
        status="latest",
        extractor="other-model",
        supersedes_id=first,
    )
    store.add_memory_source(third, NS, "doc2", "doc2#0", "billing")
    return [first, second, third]


def test_memory_insert_list_and_ranking(tmp_path, monkeypatch):
    sqlite_store, mongo_store = _stores(tmp_path)
    sequence = _UuidSeq()
    monkeypatch.setattr(uuid, "uuid4", sequence)
    sqlite_ids = _memory_scenario(sqlite_store)
    sequence.n = 0
    mongo_ids = _memory_scenario(mongo_store)
    assert mongo_ids == sqlite_ids

    assert mongo_store.get_memories(sqlite_ids) == sqlite_store.get_memories(sqlite_ids)
    assert mongo_store.get_memories([sqlite_ids[0]])[sqlite_ids[0]]["status"] == "superseded"
    assert mongo_store.list_memories(NS) == sqlite_store.list_memories(NS)
    assert mongo_store.list_memories(NS, status=None) == sqlite_store.list_memories(NS, status=None)
    assert mongo_store.list_memories(NS, status="candidate") == sqlite_store.list_memories(
        NS, status="candidate"
    )

    for query in ("postgres deployment", "stripe billing", "failed", "healthy"):
        assert mongo_store.memory_lexical_ranked(NS, query, 5) == sqlite_store.memory_lexical_ranked(
            NS, query, 5
        )
    assert mongo_store.memory_lexical_ranked(
        NS, "postgres", 5, statuses=("latest", "candidate")
    ) == sqlite_store.memory_lexical_ranked(NS, "postgres", 5, statuses=("latest", "candidate"))

    query_vector = sqlite_store.embedder.embed(["postgres deployment"])[0]
    assert _scores(mongo_store.memory_vector_ranked(NS, query_vector, 5)) == _scores(
        sqlite_store.memory_vector_ranked(NS, query_vector, 5)
    )
    assert _scores(
        mongo_store.memory_vector_ranked(NS, query_vector, 5, statuses=("latest", "candidate"))
    ) == _scores(
        sqlite_store.memory_vector_ranked(NS, query_vector, 5, statuses=("latest", "candidate"))
    )
    assert mongo_store.memory_similarities(sqlite_ids, query_vector) == sqlite_store.memory_similarities(
        sqlite_ids, query_vector
    )


def test_memories_are_forgotten_when_their_last_source_is_deleted(tmp_path, monkeypatch):
    sqlite_store, mongo_store = _stores(tmp_path)
    sequence = _UuidSeq()
    monkeypatch.setattr(uuid, "uuid4", sequence)
    for store in (sqlite_store, mongo_store):
        store.upsert_document(NS, "the only source", "doc1")
        store.insert_memory(
            NS,
            "derived from one source",
            [("doc1", "doc1#0", "only source")],
            confidence=0.5,
            status="latest",
            extractor="test",
        )
        store.delete_documents(NS, ["doc1"])
        sequence.n = 0
    # The memory is forgotten, never silently removed, and no longer listed as latest.
    assert mongo_store.list_memories(NS)["pagination"]["totalItems"] == 0
    assert sqlite_store.list_memories(NS)["pagination"]["totalItems"] == 0
    forgotten = mongo_store.list_memories(NS, status="forgotten")
    assert forgotten == sqlite_store.list_memories(NS, status="forgotten")
    assert forgotten["memories"][0]["status"] == "forgotten"
    assert forgotten["pagination"]["totalItems"] == 1


# -- LLM budget ------------------------------------------------------------------------------


def test_llm_request_counters(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.record_llm_request("gemini-embedding")
        store.record_llm_request("gemini-embedding")
        store.record_llm_request("qwen")
    assert mongo_store.llm_requests_today("gemini-embedding") == sqlite_store.llm_requests_today(
        "gemini-embedding"
    ) == 2
    assert mongo_store.llm_requests_today("qwen") == sqlite_store.llm_requests_today("qwen") == 1
    assert mongo_store.llm_requests_today("unused") == sqlite_store.llm_requests_today("unused") == 0


# -- tenancy ---------------------------------------------------------------------------------


def test_store_is_contained_by_its_context(tmp_path):
    db = _db()
    mine = MongoEngineStore(db, _ctx(NS), HashingEmbedder(32))
    other = MongoEngineStore(db, _ctx(OTHER_NS), HashingEmbedder(32))
    other.upsert_document(OTHER_NS, "not yours", "d1")
    assert mine.list_namespaces() == []
    assert mine.list_documents(NS)["pagination"]["totalItems"] == 0
    with pytest.raises(PermissionError):
        mine.upsert_document(OTHER_NS, "nope")
    with pytest.raises(PermissionError):
        mine.get_document(OTHER_NS, "d1")
