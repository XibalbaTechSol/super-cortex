"""Tests for subject-scoped Cortex memory.

Rejection-first: the interesting behaviour is what must be refused. A happy-path
test here would not distinguish a real scope from the free-text label it replaces.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from super_cortex.scope import (
    ATTESTED,
    UNBOUND,
    ScopeError,
    ScopeRegistry,
    bound_subject,
    subject_namespace,
)

SUBJECT_A = "did:integrity:agent:aaaaaaaaaaaaaaaaaaaaaaaaaa"
SUBJECT_B = "did:integrity:agent:bbbbbbbbbbbbbbbbbbbbbbbbbb"


@pytest.fixture
def registry(tmp_path):
    return ScopeRegistry(tmp_path / "scopes.json")


def test_namespace_is_derived_and_disjoint(registry):
    a = registry.bind(SUBJECT_A)
    b = registry.bind(SUBJECT_B)
    assert a.namespace == subject_namespace(SUBJECT_A)
    assert a.namespace != b.namespace
    assert a.attestation == ATTESTED and a.attested
    assert registry.owner_of(a.namespace) == SUBJECT_A


def test_bind_is_idempotent(registry):
    first = registry.bind(SUBJECT_A)
    second = registry.bind(SUBJECT_A)
    assert first == second
    assert len(json.loads((Path(registry._path)).read_text())["namespaces"]) == 1


def test_unbound_process_cannot_name_another_agents_namespace(registry):
    """The bypass this change closes: a caller-supplied namespace with no subject."""
    foreign = registry.bind(SUBJECT_B).namespace
    with pytest.raises(ScopeError) as exc:
        registry.resolve(None, foreign)
    assert "no subject is bound" in str(exc.value)


def test_unbound_process_falls_back_to_legacy_namespaces_marked_unattested(registry):
    scope = registry.resolve(None, None)
    assert scope.attestation == UNBOUND
    assert not scope.attested
    assert scope.namespace == registry._default_namespace


def test_shared_alias_resolves_for_unbound_and_bound_callers(registry):
    """Every existing caller spells it "shared"; the alias must not become a bypass."""
    unbound = registry.resolve(None, "shared")
    assert unbound.namespace == registry._shared_namespace
    assert unbound.attestation == UNBOUND

    bound = registry.resolve(SUBJECT_A, "shared")
    assert bound.namespace == registry._shared_namespace
    assert bound.attestation == ATTESTED

    with pytest.raises(ScopeError):
        registry.resolve(None, "agent-agy")


def test_bound_subject_gets_its_own_namespace_by_default(registry):
    scope = registry.resolve(SUBJECT_A)
    assert scope.subject == SUBJECT_A
    assert scope.namespace == subject_namespace(SUBJECT_A)
    assert scope.attested


def test_bound_subject_cannot_read_another_subjects_namespace(registry):
    registry.bind(SUBJECT_B)
    with pytest.raises(ScopeError) as exc:
        registry.resolve(SUBJECT_A, subject_namespace(SUBJECT_B))
    assert "belongs to another subject" in str(exc.value)


def test_an_unowned_namespace_is_denied_by_default(registry):
    with pytest.raises(ScopeError) as exc:
        registry.resolve(SUBJECT_A, "agent-agy")
    assert "no owning subject" in str(exc.value)


def test_legacy_namespace_requires_an_explicit_recorded_claim(registry):
    scope = registry.claim_legacy("agent-agy", SUBJECT_A, note="live rows do not carry a face", claimed_by="owner")
    assert scope.namespace == "agent-agy"
    assert registry.owner_of("agent-agy") == SUBJECT_A

    payload = json.loads(Path(registry._path).read_text())
    assert payload["namespaces"]["agent-agy"]["source"] == "claimed_legacy"
    claim = payload["claims"][-1]
    assert claim["subject"] == SUBJECT_A
    assert claim["claimed_by"] == "owner"
    assert claim["note"] == "live rows do not carry a face"

    # And a different subject may not take it afterwards.
    with pytest.raises(ScopeError):
        registry.claim_legacy("agent-agy", SUBJECT_B)


def test_a_claimed_legacy_namespace_is_readable_by_its_owner(registry):
    registry.claim_legacy("agent-agy", SUBJECT_A, claimed_by="owner")
    scope = registry.resolve(SUBJECT_A, "agent-agy")
    assert scope.namespace == "agent-agy"


def test_namespaces_for_includes_own_and_shared_only(registry):
    registry.bind(SUBJECT_B)
    allowed = registry.namespaces_for(SUBJECT_A)
    assert subject_namespace(SUBJECT_A) in allowed
    assert registry._shared_namespace in allowed
    assert subject_namespace(SUBJECT_B) not in allowed


def test_bound_subject_reads_only_its_own_env(monkeypatch):
    monkeypatch.delenv("SUPER_CORTEX_SUBJECT_ID", raising=False)
    assert bound_subject() is None
    monkeypatch.setenv("SUPER_CORTEX_SUBJECT_ID", SUBJECT_A)
    assert bound_subject() == SUBJECT_A


def test_corrupt_registry_fails_closed(tmp_path):
    path = tmp_path / "scopes.json"
    path.write_text("{not json")
    registry = ScopeRegistry(path)
    with pytest.raises(ScopeError) as exc:
        registry.resolve(SUBJECT_A)
    assert "unreadable or corrupt" in str(exc.value)


def test_every_namespace_accepting_tool_goes_through_the_checkpoint():
    """A new memory tool that names a namespace without the checkpoint reopens the hole."""
    import ast

    source = (Path(__file__).resolve().parents[1] / "src" / "super_cortex" / "server.py").read_text()
    assert "_scope(" in source, "the checkpoint is not wired into the server at all"
    # The hardcoded default that let any caller read agy's corpus is gone.
    assert 'namespace: str = "agent:agy"' not in source

    tree = ast.parse(source)
    namespace_tools = {
        "memory_remember",
        "memory_hybrid_retrieve",
        "memory_profile",
        "memory_extraction_claim",
        "memory_supersede",
        "memory_forget",
        "cortex_stage_thought",
        "cortex_query_truth",
        "cortex_promote_claim",
        "cortex_tombstone_claim",
        "cortex_verify_step",
        "cortex_manage_legal_hold",
        "cortex_spectral_reason",
        "cortex_zep_hybrid_search",
    }
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in namespace_tools:
            body = ast.get_source_segment(source, node) or ""
            found[node.name] = body

    missing = sorted(namespace_tools - found.keys())
    assert not missing, f"tools not found in server.py: {missing}"

    ungated = [
        name
        for name, body in found.items()
        if "_scope(" not in body and "_extraction_namespace(" not in body
    ]
    assert not ungated, (
        "these namespace-accepting tools do not pass their namespace through the subject "
        f"scope checkpoint: {ungated}"
    )

