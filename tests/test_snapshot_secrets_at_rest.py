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
from super_cortex.oauth_and_storage import SnapshotObjectStore, SnapshotSync
from super_cortex.secrets_at_rest import (
    SecretDecryptionError,
    SecretKeyMissing,
    decrypt_bytes,
    decrypt_text,
    encrypt_bytes,
    encrypt_text,
    resolve_key,
)
from super_cortex.store import ProvenanceStore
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

def test_snapshot_encrypted_manifest_and_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SNAPSHOT_KEY", SNAP_KEY_B64)
    db = _make_db(tmp_path / "provenance.db", provider_key="plaintext-provider-key")
    snap_dir = tmp_path / "snapshots"
    sync = SnapshotSync(snapshot_dir=snap_dir, hosted=True)
    res = sync.backup_database(db, "provenance.db")
    assert res["backed_up"] is True and res["encrypted"] is True

    ciphertext = (snap_dir / "provenance.db").read_bytes()
    assert not ciphertext.startswith(b"SQLite format 3")
    assert b"plaintext-provider-key" not in ciphertext
    assert _mode(snap_dir / "provenance.db") == 0o600
    manifest = json.loads((snap_dir / "provenance.db.manifest.json").read_text())
    assert manifest["algorithm"] == "AES-256-GCM" and manifest["hmac_sha256"]
    assert _mode(snap_dir / "provenance.db.manifest.json") == 0o600

    restored = tmp_path / "restored.db"
    out = sync.restore_database(restored, "provenance.db")
    assert out["restored"] is True
    conn = sqlite3.connect(str(restored))
    assert conn.execute("SELECT val FROM items WHERE id='k1'").fetchone()[0] == "v1"
    # Legacy plaintext provider key was scrubbed from the snapshot copy.
    assert conn.execute("SELECT api_key FROM providers").fetchone()[0] == ""
    conn.close()
    assert _mode(restored) == 0o600


def test_tampered_snapshot_restore_rejected_live_db_untouched(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SNAPSHOT_KEY", SNAP_KEY_B64)
    db = _make_db(tmp_path / "provenance.db")
    snap_dir = tmp_path / "snapshots"
    sync = SnapshotSync(snapshot_dir=snap_dir, hosted=True)
    assert sync.backup_database(db, "provenance.db")["backed_up"]

    live = _make_db(tmp_path / "live.db")
    conn = sqlite3.connect(str(live))
    conn.execute("UPDATE items SET val='live' WHERE id='k1'")
    conn.commit(); conn.close()
    live_bytes = live.read_bytes()

    # 1. Tampered ciphertext.
    blob_path = snap_dir / "provenance.db"
    blob = bytearray(blob_path.read_bytes()); blob[-1] ^= 1
    blob_path.write_bytes(bytes(blob))
    out = sync.restore_database(live, "provenance.db")
    assert out["restored"] is False and live.read_bytes() == live_bytes

    # Fresh backup, then tampered manifest.
    assert sync.backup_database(db, "provenance.db")["backed_up"]
    manifest_path = snap_dir / "provenance.db.manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["plaintext_sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest))
    out = sync.restore_database(live, "provenance.db")
    assert out["restored"] is False
    assert out["reason"] == "snapshot_manifest_signature_invalid"
    assert live.read_bytes() == live_bytes

    # Missing manifest (legacy plaintext snapshot shape) is rejected too.
    manifest_path.unlink()
    out = sync.restore_database(live, "provenance.db")
    assert out["restored"] is False and live.read_bytes() == live_bytes


def test_snapshot_hosted_without_key_fail_closed(tmp_path):
    db = _make_db(tmp_path / "provenance.db")
    sync = SnapshotSync(snapshot_dir=tmp_path / "snap", hosted=True)
    with pytest.raises(SecretKeyMissing):
        sync.backup_database(db, "provenance.db")
    with pytest.raises(SecretKeyMissing):
        sync.restore_database(db, "provenance.db")
    assert not (tmp_path / "snap" / "provenance.db").exists()


def test_snapshot_uses_mongodb_gridfs_when_configured(monkeypatch):
    monkeypatch.delenv("SUPER_CORTEX_SNAPSHOT_DIR", raising=False)
    monkeypatch.setenv("MONGODB_URI", "mongodb://127.0.0.1:27017")
    sync = SnapshotSync(hosted=True)
    assert sync.enabled is True
    assert sync._object_store.backend_name == "mongodb_gridfs"


def test_snapshot_without_backend_is_disabled(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPER_CORTEX_SNAPSHOT_DIR", raising=False)
    monkeypatch.delenv("MONGODB_URI", raising=False)
    sync = SnapshotSync(hosted=True)
    assert sync.enabled is False
    db = _make_db(tmp_path / "provenance.db")
    monkeypatch.setenv("SUPER_CORTEX_SNAPSHOT_KEY", SNAP_KEY_B64)
    assert sync.backup_database(db, "provenance.db")["backed_up"] is False


class _MemoryObjectStore(SnapshotObjectStore):
    backend_name = "memory"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, object_key: str, data: bytes, content_type: str) -> None:
        self.objects[object_key] = data

    def get(self, object_key: str) -> bytes | None:
        return self.objects.get(object_key)


def test_snapshot_roundtrip_with_pluggable_object_store(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SNAPSHOT_KEY", SNAP_KEY_B64)
    store = _MemoryObjectStore()
    sync = SnapshotSync(object_store=store, hosted=True)
    db = _make_db(tmp_path / "provenance.db")
    res = sync.backup_database(db, "provenance.db")
    assert res["backed_up"] is True and res["backend"] == "memory"
    assert set(store.objects) == {"provenance.db", "provenance.db.manifest.json"}

    out = sync.restore_database(tmp_path / "restored.db", "provenance.db")
    assert out["restored"] is True
    conn = sqlite3.connect(str(tmp_path / "restored.db"))
    assert conn.execute("SELECT val FROM items WHERE id='k1'").fetchone()[0] == "v1"
    conn.close()


# ---------------------------------------------------------------------------
# Provider keys (P1#5)
# ---------------------------------------------------------------------------

def test_provider_key_encrypted_at_rest_and_migration(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPER_CORTEX_SECRET_KEY", KEY_B64)
    store = ProvenanceStore(tmp_path / "provenance.db", hosted=True)
    saved = store.save_provider(ProviderRecord(
        id="anthropic", name="Anthropic", provider_type="anthropic",
        api_key="sk-ant-plaintext-value", is_active=True))
    assert saved.api_key == "sk-ant-plaintext-value"  # decrypted for caller
    raw = sqlite3.connect(str(store.db_path)).execute(
        "SELECT api_key FROM providers WHERE id='anthropic'").fetchone()[0]
    assert raw.startswith("enc:v1:") and "plaintext" not in raw
    assert store.get_provider("anthropic").api_key == "sk-ant-plaintext-value"

    # Legacy plaintext row migrates on next store init.
    conn = sqlite3.connect(str(store.db_path))
    conn.execute("UPDATE providers SET api_key='legacy-plain' WHERE id='anthropic'")
    conn.commit(); conn.close()
    store2 = ProvenanceStore(tmp_path / "provenance.db", hosted=True)
    raw = sqlite3.connect(str(store.db_path)).execute(
        "SELECT api_key FROM providers WHERE id='anthropic'").fetchone()[0]
    assert raw.startswith("enc:v1:")
    assert store2.get_provider("anthropic").api_key == "legacy-plain"


def test_provider_key_hosted_without_secret_key_fail_closed(tmp_path):
    store = ProvenanceStore(tmp_path / "provenance.db", hosted=True)
    with pytest.raises(SecretKeyMissing):
        store.save_provider(ProviderRecord(
            id="openai", name="OpenAI", provider_type="openai",
            api_key="sk-must-not-be-stored-plain"))
    raw = sqlite3.connect(str(store.db_path)).execute(
        "SELECT api_key FROM providers WHERE id='openai'").fetchone()[0]
    assert "must-not" not in (raw or "")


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


def test_api_snapshot_operator_only_and_connector_config_tenant_bound(tmp_path, monkeypatch):
    client = _hosted_client(
        tmp_path, monkeypatch, SUPER_CORTEX_OPERATOR_EMAILS="operator@example.com")
    _signin(client, monkeypatch, "tenant@example.com")
    # Ordinary tenant session cannot trigger whole-DB backup/restore.
    assert client.post("/api/managed/storage/snapshot",
                       json={"action": "backup"}).status_code == 403
    assert client.get("/api/managed/storage/snapshot").status_code == 403

    # Tenant connector config is stored encrypted under its own bucket;
    # a client-supplied tenant_id is ignored.
    resp = client.post("/api/connectors/config", json={
        "connector_id": "github", "tenant_id": "tenant-victim",
        "config": {"token": "ghp_api_tenant_token", "tenant_id": "tenant-victim"}})
    assert resp.status_code == 200, resp.text
    state = json.loads((tmp_path / "connectors_state.json").read_text())
    assert "ghp_api_tenant_token" not in json.dumps(state)
    assert "tenant-victim" not in state.get("tenants", {})
    assert len(state.get("tenants", {})) == 1

    operator = TestClient(client.app, raise_server_exceptions=False,
                          base_url="https://cortex-managed-pilot.onrender.com")
    _signin(operator, monkeypatch, "operator@example.com")
    resp = operator.post("/api/managed/storage/snapshot", json={"action": "backup"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["backed_up"] is True and resp.json()["encrypted"] is True
    ciphertext = (tmp_path / "snapshots" / "provenance.db").read_bytes()
    assert not ciphertext.startswith(b"SQLite format 3")


def test_snapshot_working_copy_is_written_beside_the_database(tmp_path, monkeypatch):
    """The temp copy must use the DB's filesystem, not a container /tmp that can be full.

    Regression for `Snapshot autobackup failed for managed_control.sqlite3:
    disk I/O error` on the ephemeral Render instance.
    """
    from super_cortex import oauth_and_storage as mod

    monkeypatch.setenv("SUPER_CORTEX_SNAPSHOT_KEY", SNAP_KEY_B64)
    db = _make_db(tmp_path / "managed_control.sqlite3")
    sync = SnapshotSync(object_store=_MemoryObjectStore(), hosted=True)
    seen: dict = {}
    real = mod.tempfile.TemporaryDirectory

    class _Recorder:
        def __init__(self, *args, **kwargs):
            seen["dir"] = kwargs.get("dir")
            self._inner = real(*args, **kwargs)

        def __enter__(self):
            return self._inner.__enter__()

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    monkeypatch.setattr(mod.tempfile, "TemporaryDirectory", _Recorder)
    assert sync.create_clean_sqlite_snapshot(db)
    assert seen["dir"] == str(tmp_path)
