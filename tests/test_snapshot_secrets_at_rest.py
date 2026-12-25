"""P0#3 snapshot encryption + P1#5 secrets-at-rest / per-tenant connector tokens."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
import stat
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig
from super_cortex.connectors import SuperCortexConnectors
from super_cortex.managed import ManagedConfig
from super_cortex.memory import SuperCortex
from super_cortex.models import ProviderRecord
from super_cortex.secrets_at_rest import (
    SecretDecryptionError,
    SecretKeyMissing,
    decrypt_bytes,
    decrypt_text,
    encrypt_bytes,
    encrypt_text,
    resolve_key,
)
from super_cortex.mongo.store import MongoStore
from support_mongo import make_store
from xibalba_auth0 import Auth0Verifier

KEY_B64 = base64.b64encode(b"k" * 32).decode()
SNAP_KEY_B64 = base64.b64encode(b"s" * 32).decode()


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        "SUPER_CORTEX_SECRET_KEY", "SUPER_CORTEX_SNAPSHOT_KEY",
        "SUPER_CORTEX_REQUIRE_AUTH", "CORTEX_MANAGED_REQUIRE_AUTH",
        "CORTEX_MANAGED_PUBLIC_URL", "RENDER", "SUPABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_ANON_KEY",
        "SUPER_CORTEX_SNAPSHOT_DIR", "GOOGLE_WORKSPACE_ACCESS_TOKEN",
        "GITHUB_TOKEN", "GH_TOKEN", "SUPER_CORTEX_OPERATOR_EMAILS",
        "SUPER_CORTEX_OPERATOR_TENANT_IDS",
    ):
        monkeypatch.delenv(name, raising=False)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _make_db(path: Path, provider_key: str = "") -> Path:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE items (id TEXT PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO items VALUES ('k1', 'v1')")
    conn.execute(
        "CREATE TABLE providers (id TEXT PRIMARY KEY, api_key TEXT)")
    conn.execute("INSERT INTO providers VALUES ('gemini', ?)", (provider_key,))
    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------------------
# Crypto primitives
# ---------------------------------------------------------------------------

def test_encrypt_decrypt_roundtrip_and_aad_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", KEY_B64)
    key = resolve_key("SUPER_CORTEX_SECRET_KEY", hosted=True)
    blob = encrypt_text("super-secret-value", key, aad="connector:tenant:a:github:token")
    assert blob.startswith("enc:v1:") and "super-secret-value" not in blob
    assert decrypt_text(blob, key, aad="connector:tenant:a:github:token") == "super-secret-value"
    # Ciphertext transplanted to another tenant/field must not decrypt.
    with pytest.raises(SecretDecryptionError):
        decrypt_text(blob, key, aad="connector:tenant:b:github:token")
    raw = encrypt_bytes(b"SQLite format 3\x00payload", key, aad="snapshot:provenance.db")
    assert decrypt_bytes(raw, key, aad="snapshot:provenance.db").endswith(b"payload")
    tampered = raw[:-1] + bytes([raw[-1] ^ 1])
    with pytest.raises(SecretDecryptionError):
        decrypt_bytes(tampered, key, aad="snapshot:provenance.db")


def test_hosted_missing_or_weak_key_fail_closed(tmp_path):
    with pytest.raises(SecretKeyMissing):
        resolve_key("SUPER_CORTEX_SECRET_KEY", hosted=True)
    os.environ["SUPER_CORTEX_SECRET_KEY"] = "hunter2"
    try:
        with pytest.raises(SecretKeyMissing):
            resolve_key("SUPER_CORTEX_SECRET_KEY", hosted=True)
    finally:
        del os.environ["SUPER_CORTEX_SECRET_KEY"]


def test_local_dev_fallback_key_file_0600(tmp_path):
    key_path = tmp_path / ".local-secret-key"
    key1 = resolve_key("SUPER_CORTEX_SECRET_KEY", hosted=False, local_key_path=key_path)
    key2 = resolve_key("SUPER_CORTEX_SECRET_KEY", hosted=False, local_key_path=key_path)
    assert key1 == key2 and len(key1) == 32
    assert _mode(key_path) == 0o600
    # Per-purpose separation from the same local master.
    snap = resolve_key("SUPER_CORTEX_SNAPSHOT_KEY", hosted=False, local_key_path=key_path)
    assert snap != key1


# ---------------------------------------------------------------------------
# Snapshot (P0#3)
# ---------------------------------------------------------------------------

def test_provider_key_encrypted_at_rest_and_migration(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", KEY_B64)
    store = make_store(hosted=True)
    saved = store.save_provider(ProviderRecord(
        id="anthropic", name="Anthropic", provider_type="anthropic",
        api_key="sk-ant-plaintext-value", is_active=True))
    assert saved.api_key == "sk-ant-plaintext-value"  # decrypted for caller
    raw = store._db["providers"].find_one({"provider_id": "anthropic"})["api_key"]
    assert raw.startswith("enc:v1:") and "plaintext" not in raw
    assert store.get_provider("anthropic").api_key == "sk-ant-plaintext-value"

    # Legacy plaintext row migrates on next store init.
    store._db["providers"].update_one(
        {"provider_id": "anthropic"}, {"$set": {"api_key": "legacy-plain"}}
    )
    store2 = MongoStore(store._db, store._ctx, namespace_id="shared", hosted=True)
    raw = store._db["providers"].find_one({"provider_id": "anthropic"})["api_key"]
    assert raw.startswith("enc:v1:")
    assert store2.get_provider("anthropic").api_key == "legacy-plain"


def test_provider_key_hosted_without_secret_key_fail_closed(tmp_path):
    store = make_store(hosted=True)
    with pytest.raises(SecretKeyMissing):
        store.save_provider(ProviderRecord(
            id="openai", name="OpenAI", provider_type="openai",
            api_key="sk-must-not-be-stored-plain"))
    raw_doc = store._db["providers"].find_one({"provider_id": "openai"})
    stored = raw_doc["api_key"] if raw_doc else ""
    assert "must-not" not in (stored or "")


# ---------------------------------------------------------------------------
# Connector tokens: encryption, per-tenant binding, perms, fallbacks
# ---------------------------------------------------------------------------

def _connectors(tmp_path, *, hosted: bool) -> SuperCortexConnectors:
    cfg = SuperCortexConfig(db_path=tmp_path / "provenance.db")
    return SuperCortexConnectors(SuperCortex(cfg), hosted=hosted)


def test_connector_tokens_encrypted_per_tenant_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", KEY_B64)
    connectors = _connectors(tmp_path, hosted=True)
    connectors.save_connector_config(
        "github", {"token": "ghp_tenant_a_token"}, tenant_id="tenant-a")
    connectors.save_connector_config(
        "google_workspace",
        {"access_token": "ya29.tenant-a", "refresh_token": "1//tenant-a-refresh",
         "account_email": "a@example.com"},
        tenant_id="tenant-a")

    raw_text = connectors.state_file.read_text()
    assert "ghp_tenant_a_token" not in raw_text
    assert "ya29.tenant-a" not in raw_text and "tenant-a-refresh" not in raw_text
    assert _mode(connectors.state_file) == 0o600

    # Owner can use them; other tenant and operator bucket cannot.
    assert connectors._discover_github_token("tenant-a") == "ghp_tenant_a_token"
    assert connectors._discover_github_token("tenant-b") == ""
    assert connectors._discover_github_token(None) == ""
    assert connectors._discover_google_access_token("tenant-a")[0] == "ya29.tenant-a"
    assert connectors._discover_google_access_token("tenant-b") == ("", "")

    # Tenant B overwriting its own config does not touch tenant A or operator.
    connectors.save_connector_config(
        "github", {"token": "ghp_tenant_b_token"}, tenant_id="tenant-b")
    assert connectors._discover_github_token("tenant-a") == "ghp_tenant_a_token"
    assert connectors._discover_github_token("tenant-b") == "ghp_tenant_b_token"

    # Hosted call with no tenant cannot write operator config.
    with pytest.raises(PermissionError):
        connectors.save_connector_config("github", {"token": "ghp_operator"})


def test_operator_token_not_visible_to_tenant_and_legacy_migration(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", KEY_B64)
    # Pre-existing plaintext operator state file (legacy shape, loose perms).
    state_file = tmp_path / "connectors_state.json"
    state_file.write_text(json.dumps({
        "configs": {"github": {"token": "ghp_operator_legacy"}},
        "stats": {}, "history": [],
    }))
    os.chmod(state_file, 0o644)

    local = _connectors(tmp_path, hosted=False)  # init migrates + chmods
    assert "ghp_operator_legacy" not in state_file.read_text()
    assert _mode(state_file) == 0o600
    assert local._discover_github_token(None) == "ghp_operator_legacy"
    # A tenant bucket never sees the operator token, even in local mode.
    assert local._discover_github_token("tenant-a") == ""

    hosted = _connectors(tmp_path, hosted=True)
    assert hosted._discover_github_token("tenant-a") == ""
    assert hosted._discover_github_token(None) == ""


def test_hosted_env_and_gh_fallbacks_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", KEY_B64)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_env_operator")
    monkeypatch.setenv("GOOGLE_WORKSPACE_ACCESS_TOKEN", "ya29.env-operator")
    hosted = _connectors(tmp_path, hosted=True)
    assert hosted._discover_github_token("tenant-a") == ""
    assert hosted._discover_google_access_token("tenant-a") == ("", "")
    assert hosted._check_gh_cli_authenticated("tenant-a") == (False, "")
    assert hosted._discover_google_oauth_client("tenant-a") == {}

    local = _connectors(tmp_path, hosted=False)
    assert local._discover_github_token(None) == "ghp_env_operator"
    assert local._discover_google_access_token(None)[0] == "ya29.env-operator"


def test_connector_save_hosted_without_secret_key_fail_closed(tmp_path):
    hosted = _connectors(tmp_path, hosted=True)
    with pytest.raises(SecretKeyMissing):
        hosted.save_connector_config(
            "github", {"token": "ghp_must_not_persist"}, tenant_id="tenant-a")
    assert not hosted.state_file.exists() or \
        "must_not_persist" not in hosted.state_file.read_text()


# ---------------------------------------------------------------------------
# API: operator-only snapshot trigger + tenant-bound connector config
# ---------------------------------------------------------------------------

def _hosted_client(tmp_path, monkeypatch, **env) -> TestClient:
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", KEY_B64)
    monkeypatch.setenv("SUPER_CORTEX_SNAPSHOT_KEY", SNAP_KEY_B64)
    monkeypatch.setenv("SUPER_CORTEX_SNAPSHOT_DIR", str(tmp_path / "snapshots"))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    app = create_app(
        config=SuperCortexConfig(db_path=tmp_path / "provenance.db"),
        managed_config=ManagedConfig(
            home=tmp_path / "managed",
            public_url="https://cortex-managed-pilot.onrender.com",
        ),
    )
    return TestClient(app, raise_server_exceptions=False,
                      base_url="https://cortex-managed-pilot.onrender.com")


def _signin(client: TestClient, monkeypatch, email: str) -> dict:
    claims = {"email": email, "sub": f"auth0|{email}", "name": email}
    monkeypatch.setattr(
        Auth0Verifier, "verify_token",
        lambda self, token, *, expected_nonce="": claims,
    )
    resp = client.post("/api/auth/auth0/session", json={"access_token": "header.payload.sig"})
    assert resp.status_code == 200, resp.text
    return client.get("/api/managed/me").json()


