"""Parity of the Mongo store's workflow surface with the SQLite ledger.

A fresh SQLite store has no workflow rows, so the two stores start equal and
every comparison is exact.
"""

from __future__ import annotations

import mongomock
import pytest

from super_cortex.mongo import MongoStore, TenantContext
from super_cortex.mongo.schema import ensure_collections
from super_cortex.store import ProvenanceStore

NS = "ns1"


def _db():
    db = mongomock.MongoClient()["test"]
    ensure_collections(db, with_validators=False)
    return db


def _ctx(tenant: str = "t1") -> TenantContext:
    return TenantContext(tenant_id=tenant, namespace_ids=frozenset({NS}))


def _stores(tmp_path):
    return ProvenanceStore(tmp_path / "provenance.db", hosted=False), MongoStore(_db(), _ctx())


def _definition(workflow_id: str = "wf_test_a", **overrides) -> dict:
    definition = {
        "workflow_id": workflow_id,
        "name": f"Workflow {workflow_id}",
        "description": "a test workflow",
        "bound_scopes": ["agent:*"],
        "enforcement_mode": "escalate",
        "steps": [{"id": "check", "kind": "intent"}],
    }
    definition.update(overrides)
    return definition


def _run(run_id: str = "run_1", **overrides) -> dict:
    result = {
        "run_id": run_id,
        "workflow_id": "wf_test_a",
        "target_id": "target-1",
        "scope": "agent:hermes",
        "verdict": "VERIFIED_INTENT",
        "cie_score": 0.87,
        "governance_decision": "ALLOW",
        "receipt_hash": "abc123",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    result.update(overrides)
    return result


def test_definitions_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        assert store.save_workflow_definition(_definition()) == _definition()
        store.save_workflow_definition(_definition("wf_test_b", bound_scopes=["shared"]))
        # Re-saving updates the definition and moves it to the front.
        store.save_workflow_definition(_definition(description="updated"))
    assert mongo_store.list_workflow_definitions() == sqlite_store.list_workflow_definitions()
    assert mongo_store.list_workflow_definitions()[0]["description"] == "updated"
    assert mongo_store.get_workflow_definition("wf_test_b") == _definition(
        "wf_test_b", bound_scopes=["shared"]
    )
    assert mongo_store.get_workflow_definition("missing") is None


def test_delete_definition_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_workflow_definition(_definition())
        assert store.delete_workflow_definition("wf_test_a")
        assert not store.delete_workflow_definition("wf_test_a")
        assert store.get_workflow_definition("wf_test_a") is None


def test_bound_scope_matching_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.save_workflow_definition(_definition("wf_test_exact", bound_scopes=["shared"]))
        store.save_workflow_definition(_definition("wf_test_all", bound_scopes=["all"]))
        store.save_workflow_definition(_definition("wf_test_star", bound_scopes=["*"]))
        store.save_workflow_definition(_definition("wf_test_prefix", bound_scopes=["agent:*"]))
        store.save_workflow_definition(_definition("wf_test_other", bound_scopes=["tenant:x"]))
    for scope in ("shared", "agent:hermes", "tenant:x", "nothing"):
        assert [d["workflow_id"] for d in mongo_store.get_bound_workflows_for_scope(scope)] == [
            d["workflow_id"] for d in sqlite_store.get_bound_workflows_for_scope(scope)
        ]


def test_runs_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.record_workflow_run(_run("run_1"))
        store.record_workflow_run(_run("run_2", created_at="2026-01-02T00:00:00+00:00"))
    assert mongo_store.list_workflow_runs() == sqlite_store.list_workflow_runs()
    assert [r["run_id"] for r in mongo_store.list_workflow_runs()] == ["run_2", "run_1"]


def test_recording_a_run_replaces_the_previous_one(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.record_workflow_run(_run("run_1", verdict="ESCALATE", extra="stale"))
        store.record_workflow_run(_run("run_1"))
        runs = store.list_workflow_runs()
        assert len(runs) == 1
        assert runs[0] == _run("run_1")  # no leftover "extra" field
    assert mongo_store.list_workflow_runs() == sqlite_store.list_workflow_runs()


def test_recording_a_run_appends_a_chain_event(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.record_workflow_run(_run("run_1"), actor="tester")
        assert store.verify_chain()["valid"] is True
    with sqlite_store._get_conn() as conn:
        sqlite_events = conn.execute(
            "SELECT actor, transition FROM events WHERE transition = 'workflow_intent_audit'"
        ).fetchall()
    mongo_events = list(
        mongo_store._db["events"].find({"transition": "workflow_intent_audit"})
    )
    assert [tuple(r) for r in sqlite_events] == [
        (e["actor_id"], e["transition"]) for e in mongo_events
    ]


def test_run_listing_filters_match_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.record_workflow_run(_run("run_1", scope="agent:hermes",
                                      created_at="2026-01-01T00:00:00+00:00"))
        store.record_workflow_run(_run("run_2", scope="shared",
                                      created_at="2026-01-02T00:00:00+00:00"))
        store.record_workflow_run(_run("run_3", scope="agent:hermes",
                                      created_at="2026-01-03T00:00:00+00:00"))
    for scope in (None, "all", "shared", "agent:hermes"):
        assert mongo_store.list_workflow_runs(scope=scope) == sqlite_store.list_workflow_runs(
            scope=scope
        )
    assert [r["run_id"] for r in mongo_store.list_workflow_runs(limit=2)] == ["run_3", "run_2"]
    assert [r["run_id"] for r in mongo_store.list_workflow_runs(
        limit=1, scope="agent:hermes"
    )] == ["run_3"]


def test_signoff_matches_sqlite(tmp_path):
    sqlite_store, mongo_store = _stores(tmp_path)
    for store in (sqlite_store, mongo_store):
        store.record_workflow_run(_run("run_1"))
        signoff = store.record_workflow_run_signoff(
            "run_1", verdict="Approved", reviewer="alice", note="looks fine"
        )
        assert signoff["verdict"] == "approved"
        assert signoff["reviewer"] == "alice"
        assert store.list_workflow_runs()[0]["hitl_signoff"]["note"] == "looks fine"
        assert store.record_workflow_run_signoff("missing", verdict="Approved") is None
        assert store.record_workflow_run_signoff("  ", verdict="Approved") is None


def test_workflows_are_contained_by_the_context():
    db = _db()
    mine = MongoStore(db, _ctx())
    other = MongoStore(db, _ctx("t2"))
    other.save_workflow_definition(_definition())
    other.record_workflow_run(_run("run_1"))
    assert mine.get_workflow_definition("wf_test_a") is None
    assert mine.list_workflow_definitions() == []
    assert mine.list_workflow_runs() == []
    assert not mine.delete_workflow_definition("wf_test_a")
    assert mine.record_workflow_run_signoff("run_1", verdict="Approved") is None
    assert other.get_workflow_definition("wf_test_a") is not None
