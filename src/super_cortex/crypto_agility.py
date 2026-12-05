"""Modular cryptographic provenance & post-quantum agility for Super-Cortex.

Aligns Super-Cortex byte-for-byte with Integrity Protocol SPEC §3.8 / ADR-0003:
- `0x01` · `ed25519` (`0xed01`, 32B pk / 64B sig)
- `0x03` · `ed448` (`0x8324`, 57B pk / 114B sig)
- `0x11` · `ml-dsa-44` (`0x9024`, 1312B pk / 2420B sig, NIST FIPS 204 Category 2)
- `0x10` · `ml-dsa-65` (`0x9124`, 1952B pk / 3309B sig, NIST FIPS 204 Category 3)
- `0x12` · `ml-dsa-87` (`0x9224`, 2592B pk / 4627B sig, NIST FIPS 204 Category 5 / CNSA 2.0)
- `0x20` · `hybrid-ed25519-ml-dsa-65` (`0xa024`, 1984B pk / 3373B sig, strict `AND` over
  `b"integrity.hybrid.ed25519-mldsa65.v1\\x00" || message`)

Super-Cortex remains a memory/provenance store rather than a second policy gate;
this module validates self-describing multicodec public keys, binds DID fingerprints
without algorithm-downgrade exposure, and reports PQC readiness metadata.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Dict, Tuple

import base58
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed448, ed25519, mldsa

DEFAULT_SUITE_ID = "ed25519"
HYBRID_SUITE_ID = "hybrid-ed25519-ml-dsa-65"
HYBRID_TRANSCRIPT_DOMAIN = b"integrity.hybrid.ed25519-mldsa65.v1\x00"
DID_PREFIX = "did:integrity:"


@dataclass(frozen=True)
class CryptoSuiteInfo:
    suite_id: str
    alg_id: int
    multicodec_prefix: bytes
    verification_method_type: str
    public_key_bytes: int
    signature_bytes: int
    quantum_resistant: bool
    hybrid: bool
    standard: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "suite_id": self.suite_id,
            "alg_id": f"0x{self.alg_id:02x}",
            "multicodec_hex": "0x" + self.multicodec_prefix.hex(),
            "verification_method_type": self.verification_method_type,
            "public_key_bytes": self.public_key_bytes,
            "signature_bytes": self.signature_bytes,
            "quantum_resistant": self.quantum_resistant,
            "hybrid": self.hybrid,
            "standard": self.standard,
        }


SUITES: Tuple[CryptoSuiteInfo, ...] = (
    CryptoSuiteInfo(
        suite_id="ed25519",
        alg_id=0x01,
        multicodec_prefix=bytes([0xED, 0x01]),
        verification_method_type="Ed25519VerificationKey2020",
        public_key_bytes=32,
        signature_bytes=64,
        quantum_resistant=False,
        hybrid=False,
        standard="RFC 8032 (Ed25519)",
    ),
    CryptoSuiteInfo(
        suite_id="ed448",
        alg_id=0x03,
        multicodec_prefix=bytes([0x83, 0x24]),
        verification_method_type="Ed448VerificationKey2020",
        public_key_bytes=57,
        signature_bytes=114,
        quantum_resistant=False,
        hybrid=False,
        standard="RFC 8032 (Ed448)",
    ),
    CryptoSuiteInfo(
        suite_id="ml-dsa-44",
        alg_id=0x11,
        multicodec_prefix=bytes([0x90, 0x24]),
        verification_method_type="MlDsa44VerificationKey2024",
        public_key_bytes=1312,
        signature_bytes=2420,
        quantum_resistant=True,
        hybrid=False,
        standard="NIST FIPS 204 (ML-DSA-44, Category 2)",
    ),
    CryptoSuiteInfo(
        suite_id="ml-dsa-65",
        alg_id=0x10,
        multicodec_prefix=bytes([0x91, 0x24]),
        verification_method_type="MlDsa65VerificationKey2024",
        public_key_bytes=1952,
        signature_bytes=3309,
        quantum_resistant=True,
        hybrid=False,
        standard="NIST FIPS 204 (ML-DSA-65, Category 3)",
    ),
    CryptoSuiteInfo(
        suite_id="ml-dsa-87",
        alg_id=0x12,
        multicodec_prefix=bytes([0x92, 0x24]),
        verification_method_type="MlDsa87VerificationKey2024",
        public_key_bytes=2592,
        signature_bytes=4627,
        quantum_resistant=True,
        hybrid=False,
        standard="NIST FIPS 204 (ML-DSA-87, Category 5 / CNSA 2.0)",
    ),
    CryptoSuiteInfo(
        suite_id=HYBRID_SUITE_ID,
        alg_id=0x20,
        multicodec_prefix=bytes([0xA0, 0x24]),
        verification_method_type="HybridEd25519MlDsa65VerificationKey2026",
        public_key_bytes=32 + 1952,
        signature_bytes=64 + 3309,
        quantum_resistant=True,
        hybrid=True,
        standard="RFC 8032 (Ed25519) + NIST FIPS 204 (ML-DSA-65) Composite",
    ),
)

SUITE_BY_ID: Dict[str, CryptoSuiteInfo] = {s.suite_id: s for s in SUITES}
SUITE_BY_MULTICODEC: Dict[bytes, CryptoSuiteInfo] = {s.multicodec_prefix: s for s in SUITES}


def get_suite_info(suite_id: str) -> CryptoSuiteInfo:
    suite = SUITE_BY_ID.get(str(suite_id).strip().lower())
    if suite is None:
        raise ValueError(f"unsupported crypto suite {suite_id!r}; supported: {', '.join(SUITE_BY_ID)}")
    return suite


def generate_test_keypair(suite_id: str = DEFAULT_SUITE_ID) -> Tuple[Any, str, str]:
    """Generate `(private_key_handle, public_key_multibase, did)` for any registered suite."""
    suite = get_suite_info(suite_id)
    if suite.suite_id == "ed25519":
        sk = ed25519.Ed25519PrivateKey.generate()
        pk = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    elif suite.suite_id == "ed448":
        sk = ed448.Ed448PrivateKey.generate()
        pk = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    elif suite.suite_id == "ml-dsa-44":
        sk = mldsa.MLDSA44PrivateKey.generate()
        pk = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    elif suite.suite_id == "ml-dsa-65":
        sk = mldsa.MLDSA65PrivateKey.generate()
        pk = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    elif suite.suite_id == "ml-dsa-87":
        sk = mldsa.MLDSA87PrivateKey.generate()
        pk = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    else:
        ed_sk = ed25519.Ed25519PrivateKey.generate()
        pq_sk = mldsa.MLDSA65PrivateKey.generate()
        sk = (ed_sk, pq_sk)
        pk = ed_sk.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        ) + pq_sk.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
    mb = encode_multibase_pubkey(pk, suite.suite_id)
    did = DID_PREFIX + compute_did_fingerprint(pk, suite.suite_id)
    return sk, mb, did


def sign_with_suite(private_key: Any, message: bytes, suite_id: str = DEFAULT_SUITE_ID) -> bytes:
    suite = get_suite_info(suite_id)
    if suite.suite_id == HYBRID_SUITE_ID:
        ed_sk, pq_sk = private_key
        transcript = HYBRID_TRANSCRIPT_DOMAIN + message
        return ed_sk.sign(transcript) + pq_sk.sign(transcript)
    return private_key.sign(message)


def encode_multibase_pubkey(pubkey_bytes: bytes, suite_id: str = DEFAULT_SUITE_ID) -> str:
    suite = get_suite_info(suite_id)
    if len(pubkey_bytes) != suite.public_key_bytes:
        raise ValueError(
            f"{suite.suite_id} public key must be {suite.public_key_bytes} bytes, got {len(pubkey_bytes)}"
        )
    return "z" + base58.b58encode(suite.multicodec_prefix + pubkey_bytes).decode("ascii")


def decode_multibase_pubkey(multibase: str) -> Tuple[CryptoSuiteInfo, bytes]:
    if not isinstance(multibase, str) or not multibase.startswith("z"):
        raise ValueError("expected base58btc multibase string starting with 'z'")
    try:
        raw = base58.b58decode(multibase[1:])
    except Exception as exc:
        raise ValueError(f"invalid base58btc multibase encoding: {exc}") from exc
    if len(raw) < 3:
        raise ValueError("multibase key is too short")
    prefix = raw[:2]
    suite = SUITE_BY_MULTICODEC.get(prefix)
    if suite is None:
        raise ValueError(f"unsupported multicodec prefix 0x{prefix.hex()}")
    pk = raw[2:]
    if len(pk) != suite.public_key_bytes:
        raise ValueError(
            f"invalid {suite.suite_id} public key length: expected {suite.public_key_bytes}, got {len(pk)}"
        )
    return suite, pk


def compute_did_fingerprint(pubkey_bytes: bytes, suite_id: str = DEFAULT_SUITE_ID) -> str:
    suite = get_suite_info(suite_id)
    if len(pubkey_bytes) != suite.public_key_bytes:
        raise ValueError(
            f"{suite.suite_id} public key must be {suite.public_key_bytes} bytes, got {len(pubkey_bytes)}"
        )
    if suite.suite_id == "ed25519":
        return hashlib.sha256(pubkey_bytes).hexdigest()
    return hashlib.sha256(suite.multicodec_prefix + pubkey_bytes).hexdigest()


def verify_multibase_signature(multibase_pubkey: str, message: bytes, signature_hex_or_bytes: str | bytes) -> bool:
    try:
        suite, pk = decode_multibase_pubkey(multibase_pubkey)
        sig = (
            bytes.fromhex(signature_hex_or_bytes.removeprefix("0x"))
            if isinstance(signature_hex_or_bytes, str)
            else bytes(signature_hex_or_bytes)
        )
    except (ValueError, TypeError):
        return False
    if len(sig) != suite.signature_bytes:
        return False
    try:
        if suite.suite_id == "ed25519":
            ed25519.Ed25519PublicKey.from_public_bytes(pk).verify(sig, message)
            return True
        if suite.suite_id == "ed448":
            ed448.Ed448PublicKey.from_public_bytes(pk).verify(sig, message)
            return True
        if suite.suite_id == "ml-dsa-44":
            mldsa.MLDSA44PublicKey.from_public_bytes(pk).verify(sig, message)
            return True
        if suite.suite_id == "ml-dsa-65":
            mldsa.MLDSA65PublicKey.from_public_bytes(pk).verify(sig, message)
            return True
        if suite.suite_id == "ml-dsa-87":
            mldsa.MLDSA87PublicKey.from_public_bytes(pk).verify(sig, message)
            return True
        if suite.suite_id == HYBRID_SUITE_ID:
            transcript = HYBRID_TRANSCRIPT_DOMAIN + message
            ed25519.Ed25519PublicKey.from_public_bytes(pk[:32]).verify(sig[:64], transcript)
            mldsa.MLDSA65PublicKey.from_public_bytes(pk[32:]).verify(sig[64:], transcript)
            return True
    except (InvalidSignature, ValueError, TypeError):
        return False
    return False


def crypto_agility_catalog() -> Dict[str, Any]:
    return {
        "default_suite": DEFAULT_SUITE_ID,
        "recommended_pqc_suite": "ml-dsa-65",
        "recommended_hybrid_suite": HYBRID_SUITE_ID,
        "downgrade_protection": "multicodec_bound_public_key",
        "hybrid_transcript_domain": HYBRID_TRANSCRIPT_DOMAIN.rstrip(b"\x00").decode("ascii"),
        "suites": [s.to_dict() for s in SUITES],
    }
