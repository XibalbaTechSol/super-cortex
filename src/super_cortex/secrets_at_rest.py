"""Secrets-at-rest encryption for Super-Cortex (P0#3 snapshot, P1#5 credentials).

AES-256-GCM with keys supplied via environment:

- ``SUPER_CORTEX_SECRET_KEY``   — provider API keys + connector tokens.
- ``SUPER_CORTEX_SNAPSHOT_KEY`` — client-side snapshot encryption + manifest HMAC.

Key format: 32 random bytes, base64/base64url or 64-char hex, e.g.
``openssl rand -base64 32``. Anything else is rejected (no passphrase
stretching of a guessable string into a "256-bit" key).

Hosted mode (``SUPER_CORTEX_REQUIRE_AUTH``/``CORTEX_MANAGED_REQUIRE_AUTH``
truthy, ``RENDER`` set, or a non-localhost https ``CORTEX_MANAGED_PUBLIC_URL``)
is fail-closed: a missing/invalid key raises :class:`SecretKeyMissing`
instead of ever writing plaintext.

Local-dev fallback (non-hosted only): a random master key is generated once
into ``<db_dir>/.local-secret-key`` (0600, or ``SUPER_CORTEX_LOCAL_SECRET_KEY_FILE``)
and per-purpose subkeys are HKDF-derived from it. This keeps local studio
zero-friction while still encrypting at rest; it protects against casual
file disclosure, not against an attacker who can read the whole db dir.
Set the env keys explicitly to move a local install to real key separation.
"""
from __future__ import annotations

import base64
import binascii
import os
import secrets
from pathlib import Path
from urllib.parse import urlparse

SECRET_KEY_ENV = "SUPER_CORTEX_SECRET_KEY"
SNAPSHOT_KEY_ENV = "SUPER_CORTEX_SNAPSHOT_KEY"
LOCAL_KEY_FILE_ENV = "SUPER_CORTEX_LOCAL_SECRET_KEY_FILE"
OPERATOR_TENANT_IDS_ENV = "SUPER_CORTEX_OPERATOR_TENANT_IDS"
OPERATOR_EMAILS_ENV = "SUPER_CORTEX_OPERATOR_EMAILS"

_ENC_PREFIX = "enc:v1:"
_NONCE_BYTES = 12


class SecretKeyMissing(RuntimeError):
    """Raised when encryption is required but no usable key is configured."""


class SecretDecryptionError(RuntimeError):
    """Raised when ciphertext cannot be authenticated/decrypted."""


def hosted_mode() -> bool:
    """Mirror ManagedConfig.require_auth derivation without importing it."""
    raw = os.getenv("SUPER_CORTEX_REQUIRE_AUTH") or os.getenv("CORTEX_MANAGED_REQUIRE_AUTH")
    if raw:
        return raw.strip().lower() in {"1", "true", "yes"}
    if os.getenv("RENDER"):
        return True
    public_url = os.getenv("CORTEX_MANAGED_PUBLIC_URL", "")
    host = (urlparse(public_url).hostname or "").lower()
    return public_url.startswith("https://") and host not in {"localhost", "127.0.0.1", "::1", ""}


def parse_key_material(raw: str, env_name: str) -> bytes:
    """Parse a 32-byte key from hex or base64/base64url; reject anything else."""
    value = (raw or "").strip()
    if len(value) == 64:
        try:
            decoded = bytes.fromhex(value)
            if len(decoded) == 32:
                return decoded
        except ValueError:
            pass
    padded = value + "=" * (-len(value) % 4)
    for altchars in (None, b"-_"):
        try:
            decoded = base64.b64decode(padded.encode("ascii"), altchars=altchars, validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            continue
        if len(decoded) == 32:
            return decoded
    raise SecretKeyMissing(
        f"{env_name} must be 32 random bytes encoded as base64 or hex "
        f"(generate with: openssl rand -base64 32)"
    )


def _load_or_create_local_master(local_key_path: Path | None) -> bytes:
    path = local_key_path
    if path is None:
        env_path = os.getenv(LOCAL_KEY_FILE_ENV, "").strip()
        path = Path(env_path).expanduser() if env_path else Path.home() / ".super-cortex" / ".local-secret-key"
    path = Path(path).expanduser()
    if path.exists():
        return parse_key_material(path.read_text(encoding="utf-8"), str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    material = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # lost a creation race; use the winner's key
        return parse_key_material(path.read_text(encoding="utf-8"), str(path))
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, (material + "\n").encode("ascii"))
    finally:
        os.close(fd)
    return parse_key_material(material, str(path))


def resolve_key(
    env_name: str,
    *,
    hosted: bool | None = None,
    local_key_path: Path | None = None,
) -> bytes:
    """Return the 32-byte key for ``env_name`` or raise SecretKeyMissing.

    Hosted: env only, fail-closed. Local: env if set, else HKDF subkey of
    the local master key file (separated per env_name/purpose).
    """
    raw = os.getenv(env_name, "").strip()
    if raw:
        return parse_key_material(raw, env_name)
    if hosted_mode() if hosted is None else hosted:
        raise SecretKeyMissing(
            f"{env_name} is required in hosted mode; refusing to store or read "
            f"secrets without it (generate with: openssl rand -base64 32)"
        )
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    master = _load_or_create_local_master(local_key_path)
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=f"super-cortex:{env_name}".encode("utf-8"),
    ).derive(master)


def _aesgcm(key: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(key) != 32:
        raise SecretKeyMissing("AES-256-GCM key must be exactly 32 bytes")
    return AESGCM(key)


def encrypt_bytes(plaintext: bytes, key: bytes, *, aad: str) -> bytes:
    """Return nonce||ciphertext (GCM tag appended by AESGCM)."""
    nonce = secrets.token_bytes(_NONCE_BYTES)
    return nonce + _aesgcm(key).encrypt(nonce, plaintext, aad.encode("utf-8"))


def decrypt_bytes(blob: bytes, key: bytes, *, aad: str) -> bytes:
    if len(blob) <= _NONCE_BYTES + 16:
        raise SecretDecryptionError("ciphertext too short")
    nonce, ciphertext = blob[:_NONCE_BYTES], blob[_NONCE_BYTES:]
    try:
        return _aesgcm(key).decrypt(nonce, ciphertext, aad.encode("utf-8"))
    except Exception as exc:
        raise SecretDecryptionError("ciphertext authentication failed") from exc


def is_encrypted_text(value: str | None) -> bool:
    return bool(value) and str(value).startswith(_ENC_PREFIX)


def encrypt_text(plaintext: str, key: bytes, *, aad: str) -> str:
    if not plaintext:
        return ""
    blob = encrypt_bytes(plaintext.encode("utf-8"), key, aad=aad)
    return _ENC_PREFIX + base64.urlsafe_b64encode(blob).rstrip(b"=").decode("ascii")


def decrypt_text(value: str | None, key: bytes, *, aad: str) -> str:
    """Decrypt an enc:v1: value. Non-prefixed values are legacy plaintext and
    returned as-is so callers can migrate them; they are never produced here."""
    if not value:
        return ""
    if not is_encrypted_text(value):
        return str(value)
    encoded = str(value)[len(_ENC_PREFIX):]
    try:
        blob = base64.urlsafe_b64decode((encoded + "=" * (-len(encoded) % 4)).encode("ascii"))
    except (binascii.Error, ValueError, UnicodeEncodeError) as exc:
        raise SecretDecryptionError("malformed encrypted secret") from exc
    return decrypt_bytes(blob, key, aad=aad).decode("utf-8")


def write_private_bytes(path: Path, data: bytes) -> None:
    """Atomically write ``data`` to ``path`` with 0600 permissions."""
    path = Path(path)
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    tmp = path.parent / f".{path.name}.tmp-{secrets.token_hex(6)}"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_private_text(path: Path, text: str) -> None:
    write_private_bytes(path, text.encode("utf-8"))


def _env_csv(name: str) -> set[str]:
    return {part.strip() for part in os.getenv(name, "").split(",") if part.strip()}


def is_operator_identity(identity: dict | None, *, require_auth: bool) -> bool:
    """Operator = explicit env allowlist only.

    accounts.role defaults to 'operator' for every signup, so it must never
    be used for this. Local (non-hosted) mode is the operator's own machine.
    API keys are never operator, even for an operator tenant.
    """
    if not require_auth:
        return True
    if not identity or identity.get("auth_type") == "api_key":
        return False
    if str(identity.get("tenant_id") or "") in _env_csv(OPERATOR_TENANT_IDS_ENV):
        return True
    account = identity.get("account") or {}
    email = str(account.get("email") or "").strip().lower()
    return bool(email) and email in {e.lower() for e in _env_csv(OPERATOR_EMAILS_ENV)}
