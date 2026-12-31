"""Agent registration carries one DID, one name and one tenant through to storage."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.identity_ontology import IdentityOntologyError
from super_cortex.managed import ManagedConfig
from super_cortex.memory import SuperCortex
from xibalba_auth0 import Auth0Verifier

SUBJECT_DID = "did:integrity:agent:" + "a" * 26
TENANT = "jacob-v-universe-org"


@pytest.fixture
def cortex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SuperCortex:
    monkeypatch.setenv("CORTEX_TENANT_ID", TENANT)
    return SuperCortex(config=SuperCortexConfig(db_path=tmp_path / "provenance.db"))


def test_register_agent_persists_the_validated_identity(cortex: SuperCortex):
    record = cortex.register_agent(
        "hermes", "Hermes", did=SUBJECT_DID, tenant_id=TENANT
    )
    assert record["did"] == SUBJECT_DID
    assert record["tenant_id"] == TENANT

    stored = cortex.store.get_agent("hermes")
    assert stored is not None
    assert stored.did == SUBJECT_DID
    assert stored.tenant_id == TENANT


def test_register_agent_rejects_a_noncanonical_did(cortex: SuperCortex):
    with pytest.raises(IdentityOntologyError, match="did:integrity:agent:<26 base32>"):
        cortex.register_agent("hermes-v9", "Hermes v9", did="did:integrity:nope", tenant_id=TENANT)
    assert cortex.store.get_agent("hermes-v9") is None


def test_register_agent_without_identity_keeps_legacy_rows_unclaimed(cortex: SuperCortex):
    record = cortex.register_agent("legacy", "Legacy Agent")
    assert record["did"] is None
    assert record["tenant_id"] is None


# ---------------------------------------------------------------------------
# The console asks the deployment who it is. The workspace must come from the
# authenticated identity, never a hardcoded profile id.
# ---------------------------------------------------------------------------


def _hosted_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setenv("CORTEX_TENANT_ID", TENANT)
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(
            home=tmp_path / "managed",
            public_url="https://cortex-managed-pilot.onrender.com",
        ),
    )
    return TestClient(
        app, raise_server_exceptions=False,
        base_url="https://cortex-managed-pilot.onrender.com",
    )


def _signin(client: TestClient, monkeypatch: pytest.MonkeyPatch, email: str) -> dict:
    claims = {"email": email, "sub": f"auth0|{email}", "name": email}
    monkeypatch.setattr(
        Auth0Verifier, "verify_token",
        lambda self, token, *, expected_nonce="": claims,
    )
    resp = client.post("/api/auth/auth0/session", json={"access_token": "header.payload.sig"})
    assert resp.status_code == 200, resp.text
    return client.get("/api/managed/me").json()


def test_agent_registry_reports_the_authenticated_workspace(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    me = _signin(client, monkeypatch, "jacob.v.universe@gmail.com")

    data = client.get("/api/agents").json()
    assert data["tenant_id"] == me["tenant_id"]
    assert data["primary_profile_id"] == me["tenant_id"]
    # The seeded fleet is not hidden behind a different hardcoded tenant.
    assert data["agents"]
    assert {a["profile_id"] for a in data["agents"]} == {me["tenant_id"]}

    members = client.get("/api/workspace/members").json()
    assert members["tenant_id"] == me["tenant_id"]


def test_hosted_registration_defaults_tenant_to_the_caller(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    me = _signin(client, monkeypatch, "jacob.v.universe@gmail.com")

    resp = client.post(
        "/api/agents",
        json={"agent_id": "hermes-v2", "name": "Hermes v2", "did": SUBJECT_DID},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["did"] == SUBJECT_DID
    assert body["tenant_id"] == me["tenant_id"]


def test_hosted_registration_rejects_a_bad_did_with_a_reason(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    _signin(client, monkeypatch, "jacob.v.universe@gmail.com")

    resp = client.post(
        "/api/agents",
        json={"agent_id": "bad", "name": "Bad", "did": "did:integrity:bad"},
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["shape"] == "agent-registration"
    assert "did:integrity:agent:<26 base32>" in body["error"]


def test_oauth_signin_derives_shield_matching_tenant_slug(tmp_path, monkeypatch):
    client = _hosted_client(tmp_path, monkeypatch)
    me = _signin(client, monkeypatch, "jacob.v.universe@gmail.com")
    assert me["tenant_id"] == "jacob-v-universe-org"


def test_api_agents_merges_shield_fleet_and_hides_undid_placeholders(tmp_path, monkeypatch):
    import json
    import urllib.request

    monkeypatch.setenv("SHIELD_URL", "https://shield.example")
    monkeypatch.setenv("SHIELD_TOKEN", "test-token")
    monkeypatch.setenv("SHIELD_TENANT_ID", TENANT)
    monkeypatch.setenv("INTEGRITY_ORACLE_URL", "https://oracle.example")

    shield_payload = {
        "tenant_id": TENANT,
        "ontology_version": "0.8.0",
        "agents": [
            {
                "agent_id": SUBJECT_DID,
                "did": SUBJECT_DID,
                "handle": "xibalba.hermes",
                "display_name": "Hermes",
                "deployment_scope": "DedicatedLocal",
                "agent_role": "Orchestrator",
                "erc8004_identities": [
                    {
                        "registry": "0x8004A818BFB912233c491871b3d84c89A494BD9e",
                        "chain_id": 84532,
                        "token_id": "11427",
                        "binding_state": "BindingVerified",
                        "verified_at": "2026-12-20T00:00:00Z",
                    }
                ],
            }
        ],
    }

    class _FakeResp:
        status = 200

        def __init__(self, body: bytes):
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=3.5):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "shield.example/api/shield/agents" in url:
            assert f"tenant_id={TENANT}" in url
            return _FakeResp(json.dumps(shield_payload).encode("utf-8"))
        raise OSError("oracle not mocked")

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    client = _hosted_client(tmp_path, monkeypatch)
    me = _signin(client, monkeypatch, "jacob.v.universe@gmail.com")
    assert me["tenant_id"] == TENANT

    data = client.get("/api/agents").json()
    assert data["tenant_id"] == TENANT
    assert data["ontology_version"] == "0.8.0"
    assert len(data["agents"]) == 1
    agent = data["agents"][0]
    assert agent["did"] == SUBJECT_DID
    assert agent["handle"] == "xibalba.hermes"
    assert agent["did_class"] == "DidClassSubject"
    assert agent["erc8004"]["token_id"] == "11427"
    assert agent["erc8004"]["binding_state"] == "BindingVerified"
