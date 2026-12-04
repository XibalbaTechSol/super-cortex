"""Tests for Super-Cortex Modular Crypto-Agility & Post-Quantum Provenance."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from super_cortex.agent0_bridge import build_agent0_passport_card
from super_cortex.api import create_app
from super_cortex.crypto_agility import (
    HYBRID_SUITE_ID,
    SUITES,
    compute_did_fingerprint,
    crypto_agility_catalog,
    decode_multibase_pubkey,
    encode_multibase_pubkey,
    generate_test_keypair,
    sign_with_suite,
    verify_multibase_signature,
)


@pytest.mark.parametrize("suite_id", [s.suite_id for s in SUITES])
def test_all_suites_multibase_did_and_signature_roundtrip(suite_id: str) -> None:
    sk, mb, did = generate_test_keypair(suite_id)
    suite_info, raw_pk = decode_multibase_pubkey(mb)
    assert suite_info.suite_id == suite_id
    assert did == "did:integrity:" + compute_did_fingerprint(raw_pk, suite_id)

    msg = b"super-cortex provenance merkle anchor"
    sig = sign_with_suite(sk, msg, suite_id)
    assert verify_multibase_signature(mb, msg, sig.hex()) is True
    assert verify_multibase_signature(mb, msg + b"x", sig.hex()) is False


def test_hybrid_suite_resists_stripping_and_half_corruption() -> None:
    sk, mb, _ = generate_test_keypair(HYBRID_SUITE_ID)
    _, raw_pk = decode_multibase_pubkey(mb)
    msg = b"critical memory state transition"
    sig = sign_with_suite(sk, msg, HYBRID_SUITE_ID)

    bad_ed = bytearray(sig)
    bad_ed[0] ^= 0xFF
    assert verify_multibase_signature(mb, msg, bytes(bad_ed)) is False

    bad_pq = bytearray(sig)
    bad_pq[100] ^= 0xFF
    assert verify_multibase_signature(mb, msg, bytes(bad_pq)) is False

    # Stripping Ed25519 half cannot validate as standalone Ed25519
    ed_mb = encode_multibase_pubkey(raw_pk[:32], "ed25519")
    assert verify_multibase_signature(ed_mb, msg, sig[:64]) is False


def test_agent0_passport_binds_pqc_and_hybrid_multibase_to_did() -> None:
    _, mb, did = generate_test_keypair(HYBRID_SUITE_ID)
    card = build_agent0_passport_card(
        integrity_did=did,
        name="Atlas Hybrid Agent",
        description="Post-quantum + classical hybrid autonomous agent",
        public_key_multibase=mb,
        sovereign_actor_wallet="0x1111111111111111111111111111111111111111",
    )
    assert card["crypto_suite"] == HYBRID_SUITE_ID
    assert card["quantum_resistant"] is True
    assert card["metadata"]["cryptoSuite"] == HYBRID_SUITE_ID
    assert card["metadata"]["quantumResistant"] == "true"

    # Mismatched DID must be rejected
    _, other_mb, _ = generate_test_keypair("ml-dsa-65")
    with pytest.raises(ValueError, match="does not match"):
        build_agent0_passport_card(
            integrity_did=did,
            name="Spoofed",
            description="Mismatch test",
            public_key_multibase=other_mb,
        )


def test_api_crypto_suites_and_verify_endpoints(tmp_path) -> None:
    from super_cortex.config import SuperCortexConfig

    app = create_app(config=SuperCortexConfig(db_path=tmp_path / "test_crypto.db"))
    client = TestClient(app)

    cat = client.get("/api/crypto/suites")
    assert cat.status_code == 200
    data = cat.json()
    assert data["recommended_pqc_suite"] == "ml-dsa-65"
    assert data["recommended_hybrid_suite"] == HYBRID_SUITE_ID
    assert len(data["suites"]) == 6

    sk, mb, did = generate_test_keypair("ml-dsa-65")
    sig = sign_with_suite(sk, b"verify-me", "ml-dsa-65")
    res = client.post(
        "/api/crypto/verify",
        json={
            "did": did,
            "public_key_multibase": mb,
            "message": "verify-me",
            "signature": "0x" + sig.hex(),
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["valid"] is True
    assert body["suite_id"] == "ml-dsa-65"
    assert body["quantum_resistant"] is True
