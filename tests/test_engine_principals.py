"""Per-namespace principals: the daemon decides who may touch which corpus.

These tests exist because the property is invisible from a passing happy path. Before this,
one shared bearer key opened every namespace, so "the request worked" said nothing about
who asked. Each test below pins one half of the pair: the principal's own namespace is
reachable, and everything else is refused with a diagnosable reason.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from super_cortex.engine import EngineStore, HashingEmbedder
from super_cortex.engine.app import create_app
from super_cortex.engine.principals import (
    NAMESPACE_RE,
    PrincipalError,
    PrincipalRegistry,
    token_digest,
)
from super_cortex.scope import subject_namespace
from support_mongo import make_engine_store

SUBJECT_A = "did:integrity:agent:aaaaaaaaaaaaaaaaaaaaaaaaaa"
SUBJECT_B = "did:integrity:agent:bbbbbbbbbbbbbbbbbbbbbbbbbb"
TOKEN_A = "token-for-agent-a"
TOKEN_B = "token-for-agent-b"
TOKEN_OP = "token-for-operator"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def write_principals(path, entries: list[dict], shared: list[str] | None = None) -> str:
    payload: dict = {"version": 1, "principals": entries}
    if shared is not None:
        payload["shared"] = shared
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


@pytest.fixture
def principals_file(tmp_path):
    return write_principals(
        tmp_path / "principals.json",
        [
            {"id": "alpha", "role": "agent", "subject": SUBJECT_A,
             "token_sha256": token_digest(TOKEN_A), "namespaces": ["agent-alpha", "shared"]},
            {"id": "beta", "role": "agent", "subject": SUBJECT_B,
             "token_sha256": token_digest(TOKEN_B), "namespaces": ["agent-beta", "shared", "memories-only"]},
            {"id": "operator", "role": "operator", "token_sha256": token_digest(TOKEN_OP),
             "namespaces": ["*"]},
        ],
        shared=["shared"],
    )


@pytest.fixture
def store():
    s = make_engine_store(HashingEmbedder(), namespace="agent-alpha", namespaces={"agent-alpha", "agent-beta", "shared", "memories-only", subject_namespace(SUBJECT_A), subject_namespace(SUBJECT_B)})
    s.upsert_document("agent-alpha", "the alpha corpus holds the deployment note", "a1")
    s.upsert_document("agent-beta", "the beta corpus holds the billing note", "b1")
    yield s
    s.close()


@pytest.fixture
def api(store, principals_file, tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_ENGINE_ACCESS_LOG", str(tmp_path / "access.log"))
    return TestClient(create_app(store, api_key="", principals_path=principals_file))


def access_log(tmp_path):
    path = tmp_path / "access.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# -- legacy mode ---------------------------------------------------------------------------

def test_without_a_principals_file_the_single_key_still_works_and_healthz_says_so(store, tmp_path):
    """Deploying this code alone must change no behaviour; the switch is the file."""
    client = TestClient(create_app(store, api_key="secret", principals_path=str(tmp_path / "absent.json")))
    assert client.post("/ns/agent-alpha/search", json={"query": "deployment"}, headers=bearer("secret")).status_code == 200
    assert client.get("/namespaces", headers=bearer("wrong")).status_code == 401
    assert client.get("/healthz").json()["auth"]["mode"] == "legacy-single-key"


def test_healthz_stays_open_but_says_nothing_about_principals(api):
    body = api.get("/healthz").json()
    assert body["ok"] is True
    assert body["auth"]["mode"] == "configured"
    assert body["auth"]["principals"] == 3
    text = json.dumps(body)
    for secret in (TOKEN_A, TOKEN_B, TOKEN_OP):
        assert secret not in text
    assert token_digest(TOKEN_A) not in text


# -- authentication -----------------------------------------------------------------------

def test_an_unknown_or_missing_token_is_401(api, tmp_path):
    assert api.get("/namespaces").status_code == 401
    assert api.get("/namespaces", headers=bearer("nope")).status_code == 401
    assert api.post("/ns/agent-alpha/search", json={"query": "x"}, headers=bearer("nope")).status_code == 401
    reasons = [line["reason"] for line in access_log(tmp_path)]
    assert "unknown_token" in reasons


# -- the checkpoint ----------------------------------------------------------------------

def test_a_principal_can_use_its_own_namespace(api):
    assert api.post("/ns/agent-alpha/search", json={"query": "deployment"},
                    headers=bearer(TOKEN_A)).status_code == 200
    assert api.post("/ns/shared/document", json={"content": "shared note"},
                    headers=bearer(TOKEN_A)).status_code == 201


def test_a_principal_cannot_read_another_principals_namespace(api):
    response = api.post("/ns/agent-beta/search", json={"query": "billing"}, headers=bearer(TOKEN_A))
    assert response.status_code == 403
    body = response.json()
    assert body["namespace"] == "agent-beta"
    assert body["principal"] == "alpha"
    assert "agent-beta" in body["error"]
    # And the refusal is not the same as an empty result: nothing was returned.
    assert "results" not in body


def test_a_principal_cannot_write_into_another_principals_namespace(api):
    response = api.post("/ns/agent-beta/document", json={"content": "planted"},
                        headers=bearer(TOKEN_A))
    assert response.status_code == 403
    assert api.post("/ns/agent-beta/search", json={"query": "planted"},
                    headers=bearer(TOKEN_B)).json()["results"] == []


def test_namespaces_are_filtered_so_the_inventory_is_not_a_census(api):
    listed = {entry["namespace"] for entry in api.get("/namespaces", headers=bearer(TOKEN_A)).json()["namespaces"]}
    # Only existing namespaces are listed: `shared` is reachable but empty, so it is absent.
    assert listed == {"agent-alpha"}
    assert "agent-beta" not in listed
    operator = {entry["namespace"] for entry in api.get("/namespaces", headers=bearer(TOKEN_OP)).json()["namespaces"]}
    assert {"agent-alpha", "agent-beta"} <= operator


def test_operator_reaches_every_namespace_and_is_recorded_as_operator(api, tmp_path):
    assert api.post("/ns/agent-beta/search", json={"query": "billing"},
                    headers=bearer(TOKEN_OP)).status_code == 200
    entries = access_log(tmp_path)
    assert any(line["role"] == "operator" and line["decision"] == "allow" for line in entries)


def test_the_self_sentinel_resolves_from_the_authenticated_principal(api):
    response = api.post("/ns/self/document", json={"content": "self-scoped note"}, headers=bearer(TOKEN_A))
    assert response.status_code == 201
    assert response.json()["namespace"] == subject_namespace(SUBJECT_A)
    # B's `self` is a different namespace, and B cannot see A's write through it.
    hit = api.post("/ns/self/search", json={"query": "self-scoped"}, headers=bearer(TOKEN_B)).json()
    assert hit["namespace"] == subject_namespace(SUBJECT_B)
    assert hit["results"] == []


def test_self_for_an_operator_is_a_400_not_a_wildcard_write(api):
    response = api.post("/ns/self/document", json={"content": "x"}, headers=bearer(TOKEN_OP))
    assert response.status_code == 400
    assert "subject" in response.json()["error"]


def test_a_trailing_newline_does_not_smuggle_a_second_namespace(api):
    """`re.match` with a `$` anchor accepts "agent-beta\\n"; fullmatch must not."""
    assert NAMESPACE_RE.fullmatch("agent-beta") is not None
    assert NAMESPACE_RE.fullmatch("agent-beta\n") is None
    response = api.post("/ns/agent-alpha%0A/search", json={"query": "deployment"}, headers=bearer(TOKEN_A))
    assert response.status_code == 400


# -- extraction claims reach a namespace indirectly ---------------------------------------

def test_submitting_a_foreign_namespace_claim_is_refused(store, api, tmp_path):
    expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    store.save_claim("claim-beta", "agent-beta", ["b1"], [], expires)

    response = api.post("/extraction/claims/claim-beta/submit",
                        json={"model": "test", "proposals": []}, headers=bearer(TOKEN_A))
    assert response.status_code == 403
    assert response.json()["namespace"] == "agent-beta"


def test_the_owning_principal_may_release_its_claim(store, api):
    expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    store.save_claim("claim-alpha", "agent-alpha", ["a1"], [], expires)
    assert api.post("/extraction/claims/claim-alpha/release", headers=bearer(TOKEN_A)).status_code == 200


def test_an_unknown_claim_is_refused_even_for_the_operator(api):
    """A claim that is not live cannot name a namespace, so it cannot be authorised."""
    response = api.post("/extraction/claims/nope/release", headers=bearer(TOKEN_OP))
    assert response.status_code == 409
    assert "unknown" in response.json()["error"]


# -- the config file is an authority, so a bad one denies ---------------------------------

def test_a_corrupt_principals_file_denies_every_guarded_route(store, tmp_path, monkeypatch):
    path = tmp_path / "principals.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("SUPER_CORTEX_ENGINE_ACCESS_LOG", str(tmp_path / "access.log"))
    client = TestClient(create_app(store, api_key="secret", principals_path=str(path)))

    for route in ("/namespaces", "/ns/agent-alpha/policy"):
        response = client.get(route, headers=bearer("secret"))
        assert response.status_code == 503, route
        assert "unusable" in response.json()["error"]


@pytest.mark.parametrize(
    "entries,message",
    [
        # One namespace belongs to one agent principal.
        ([{"id": "a", "role": "agent", "subject": SUBJECT_A, "token_sha256": "a" * 64, "namespaces": ["corpus"]},
          {"id": "b", "role": "agent", "subject": SUBJECT_B, "token_sha256": "b" * 64, "namespaces": ["corpus"]},
          {"id": "op", "role": "operator", "token_sha256": "c" * 64, "namespaces": ["*"]}],
         "already assigned"),
        # An agent may not hold a wildcard; that is the operator's role, which is audited.
        ([{"id": "a", "role": "agent", "subject": SUBJECT_A, "token_sha256": "a" * 64, "namespaces": ["*"]},
          {"id": "op", "role": "operator", "token_sha256": "b" * 64, "namespaces": ["*"]}],
         "may not use"),
        # Two principals cannot share a token: the token is the identity.
        ([{"id": "a", "role": "agent", "subject": SUBJECT_A, "token_sha256": "a" * 64, "namespaces": ["x"]},
          {"id": "b", "role": "agent", "subject": SUBJECT_B, "token_sha256": "a" * 64, "namespaces": ["y"]},
          {"id": "op", "role": "operator", "token_sha256": "c" * 64, "namespaces": ["*"]}],
         "reuses a token_sha256"),
        # An agent without a subject has no namespace to call its own.
        ([{"id": "a", "role": "agent", "token_sha256": "a" * 64, "namespaces": ["x"]},
          {"id": "op", "role": "operator", "token_sha256": "b" * 64, "namespaces": ["*"]}],
         "did:integrity:"),
        # Mirror and backfill workers need an operator; a file without one is a mistake.
        ([{"id": "a", "role": "agent", "subject": SUBJECT_A, "token_sha256": "a" * 64, "namespaces": ["x"]}],
         "no operator principal"),
        # A typo'd field must not be silently ignored.
        ([{"id": "a", "role": "agent", "subject": SUBJECT_A, "token_sha256": "a" * 64,
           "namespaces": ["x"], "namespace": "y"},
          {"id": "op", "role": "operator", "token_sha256": "b" * 64, "namespaces": ["*"]}],
         "unknown field"),
    ],
)
def test_contradictory_principals_configs_fail_closed(tmp_path, entries, message):
    path = tmp_path / "principals.json"
    path.write_text(json.dumps({"version": 1, "principals": entries}), encoding="utf-8")
    registry = PrincipalRegistry(path)
    with pytest.raises(PrincipalError) as exc:
        registry.principals()
    assert message in str(exc.value)


def test_a_declared_shared_namespace_may_be_listed_by_several_agents(tmp_path):
    """`shared` is shared on purpose; everything else has one owner."""
    path = tmp_path / "principals.json"
    entries = [
        {"id": "a", "role": "agent", "subject": SUBJECT_A, "token_sha256": token_digest("a"),
         "namespaces": ["agent-alpha", "shared"]},
        {"id": "b", "role": "agent", "subject": SUBJECT_B, "token_sha256": token_digest("b"),
         "namespaces": ["agent-beta", "shared", "memories-only"]},
        {"id": "op", "role": "operator", "token_sha256": token_digest("o"), "namespaces": ["*"]},
    ]
    write_principals(path, entries, shared=["shared"])
    registry = PrincipalRegistry(path)
    assert registry.authenticate("Bearer a").allows("shared")
    assert registry.authenticate("Bearer b").allows("shared")
    # Undeclared overlap is the dangerous case: two agents pooling one corpus.
    write_principals(path, entries, shared=[])
    with pytest.raises(PrincipalError) as exc:
        PrincipalRegistry(path).principals()
    assert "already assigned" in str(exc.value)


def test_the_registry_reloads_when_the_file_changes(tmp_path):
    path = tmp_path / "principals.json"
    write_principals(path, [{"id": "op", "role": "operator", "token_sha256": token_digest("one"),
                             "namespaces": ["*"]}])
    registry = PrincipalRegistry(path)
    assert registry.authenticate(f"Bearer one") is not None
    assert registry.authenticate(f"Bearer two") is None
    write_principals(path, [{"id": "op", "role": "operator", "token_sha256": token_digest("two"),
                             "namespaces": ["*"]}])
    assert registry.authenticate("Bearer one") is None
    assert registry.authenticate("Bearer two") is not None


# -- audit -------------------------------------------------------------------------------

def test_the_access_log_records_allow_and_deny_without_secrets(api, tmp_path):
    api.get("/namespaces", headers=bearer(TOKEN_A))
    api.post("/ns/agent-beta/search", json={"query": "billing"}, headers=bearer(TOKEN_A))
    entries = access_log(tmp_path)
    decisions = {(line["decision"], line["namespace"]) for line in entries}
    assert ("allow", None) in decisions
    assert ("deny", "agent-beta") in decisions
    text = (tmp_path / "access.log").read_text()
    for secret in (TOKEN_A, TOKEN_B, TOKEN_OP, token_digest(TOKEN_A)):
        assert secret not in text


# -- the store-side namespaces -----------------------------------------------------------

def test_list_namespaces_includes_a_namespace_that_only_has_memories(store):
    """Verified live: agent-shield.cloud had memories and no documents.

    `list_namespaces` scanned `documents` only, so a corpus written by a path that
    produces memories (extraction) without documents was invisible to /namespaces --
    including to an operator auditing what exists.
    """
    store._db["engine_memories"].insert_one({
        "memory_id": "m_only", "namespace_id": "memories-only", "tenant_id": "default",
        "content": "an isolated fact", "status": "latest", "is_inference": False,
        "confidence": 0.9, "kind": "fact", "supersedes_id": None, "extractor": "test",
        "model_key": "test-model", "embedding": [0.0] * 256,
        "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
        "schema_version": 1,
    })
    assert "memories-only" in store.list_namespaces()
