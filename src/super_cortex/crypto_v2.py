"""Domain-separated cryptographic commitments and 256-bit Incremental Sparse Merkle Tree (StateSMT)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Protocol

DOMAIN_SMT_LEAF = b"\x00"
DOMAIN_SMT_NODE = b"\x01"
DOMAIN_EVENT_HDR = b"\x02"
DOMAIN_PAYLOAD = b"\x03"

EMPTY_LEAF_DIGEST = b"\x00" * 32


def canonical_json_bytes(data: Any) -> bytes:
    """Deterministic UTF-8 canonical JSON bytes for cryptographic hashing."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_bytes(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def hash_smt_leaf(leaf_payload: dict[str, Any]) -> bytes:
    """Compute domain-separated 0x00 StateSMT leaf digest."""
    return sha256_bytes(DOMAIN_SMT_LEAF + canonical_json_bytes(leaf_payload))


def hash_smt_interior(left: bytes, right: bytes) -> bytes:
    """Compute domain-separated 0x01 StateSMT interior node digest."""
    return sha256_bytes(DOMAIN_SMT_NODE + left + right)


def hash_event_header(header: dict[str, Any]) -> str:
    """Compute domain-separated 0x02 EventHeader hex digest."""
    return hashlib.sha256(DOMAIN_EVENT_HDR + canonical_json_bytes(header)).hexdigest()


def compute_salted_payload_commitment(salt_bytes: bytes, claim_payload: dict[str, Any]) -> str:
    """Compute domain-separated 0x03 salted payload commitment hex digest."""
    return hashlib.sha256(DOMAIN_PAYLOAD + salt_bytes + canonical_json_bytes(claim_payload)).hexdigest()


def compute_fact_id(
    namespace: str,
    subject_id: str,
    predicate: str,
    object_id: str,
    valid_from: int,
    tx_from: int,
) -> str:
    """Compute canonical 256-bit fact_id hex digest."""
    body = {
        "namespace": namespace,
        "subject_id": subject_id,
        "predicate": predicate,
        "object_id": object_id,
        "valid_from": valid_from,
        "tx_from": tx_from,
    }
    return hashlib.sha256(canonical_json_bytes(body)).hexdigest()


def _build_empty_hashes() -> list[bytes]:
    """Precompute EMPTY_HASHES[0..256] bottom-up from EMPTY_LEAF_DIGEST."""
    hashes: list[bytes] = [b""] * 257
    hashes[256] = EMPTY_LEAF_DIGEST
    for depth in range(255, -1, -1):
        child = hashes[depth + 1]
        hashes[depth] = hash_smt_interior(child, child)
    return hashes


EMPTY_HASHES: list[bytes] = _build_empty_hashes()
EMPTY_SMT_ROOT_HEX: str = EMPTY_HASHES[0].hex()


def _prefix_hex(key_int: int, depth: int) -> str:
    if depth == 0:
        return ""
    shifted = key_int >> (256 - depth)
    width = (depth + 3) // 4
    return f"{shifted:0{width}x}"


def _bit_at(key_int: int, depth: int) -> int:
    """Return MSB-first bit at `depth` (0 <= depth < 256)."""
    return (key_int >> (255 - depth)) & 1


def smt_sibling_path(key_int: int) -> list[tuple[int, str]]:
    """``(depth, prefix)`` of the sibling at every level, deepest first.

    ``depth`` is the parent depth; the sibling node lives at ``depth + 1``.
    """
    path: list[tuple[int, str]] = []
    for depth in range(255, -1, -1):
        bit = _bit_at(key_int, depth)
        parent_shifted = key_int >> (256 - depth) if depth > 0 else 0
        sibling_shifted = (parent_shifted << 1) | (1 - bit)
        sib_width = (depth + 1 + 3) // 4
        path.append((depth, f"{sibling_shifted:0{sib_width}x}"))
    return path


class SMTNodeStore(Protocol):
    """Persistence for the non-empty nodes of one StateSMT.

    ``set`` with ``None`` means "this node is empty again": the backends prune
    it rather than store a default-hash document.
    """

    def get(self, namespace: str, depth: int, prefix_hex: str) -> bytes | None: ...

    def set(self, namespace: str, depth: int, prefix_hex: str, digest: bytes | None) -> None: ...

    def prefetch(self, namespace: str, fact_id: str) -> None:
        """Optionally load a leaf's whole path up front (remote backends batch it)."""
        ...

    def all_nodes(self, namespace: str) -> dict[tuple[int, str], bytes]: ...

    def flush(self) -> None: ...


class SqliteSMTNodeStore:
    """``SMTNodeStore`` over the ``cortex_smt_nodes`` SQLite table."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def get(self, namespace: str, depth: int, prefix_hex: str) -> bytes | None:
        row = self._conn.execute(
            "SELECT node_hash FROM cortex_smt_nodes WHERE namespace = ? AND depth = ? AND prefix_hex = ?",
            (namespace, depth, prefix_hex),
        ).fetchone()
        if row is None:
            return None
        value = row[0] if isinstance(row, tuple) else row["node_hash"]
        return bytes.fromhex(value)

    def set(self, namespace: str, depth: int, prefix_hex: str, digest: bytes | None) -> None:
        if digest is None:
            self._conn.execute(
                "DELETE FROM cortex_smt_nodes WHERE namespace = ? AND depth = ? AND prefix_hex = ?",
                (namespace, depth, prefix_hex),
            )
        else:
            self._conn.execute(
                """INSERT INTO cortex_smt_nodes (namespace, depth, prefix_hex, node_hash)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(namespace, depth, prefix_hex)
                   DO UPDATE SET node_hash = excluded.node_hash""",
                (namespace, depth, prefix_hex, digest.hex()),
            )

    def all_nodes(self, namespace: str) -> dict[tuple[int, str], bytes]:
        rows = self._conn.execute(
            "SELECT depth, prefix_hex, node_hash FROM cortex_smt_nodes WHERE namespace = ?",
            (namespace,),
        ).fetchall()
        out: dict[tuple[int, str], bytes] = {}
        for r in rows:
            depth = r[0] if isinstance(r, tuple) else r["depth"]
            prefix = r[1] if isinstance(r, tuple) else r["prefix_hex"]
            value = r[2] if isinstance(r, tuple) else r["node_hash"]
            out[(int(depth), str(prefix))] = bytes.fromhex(str(value))
        return out

    def prefetch(self, namespace: str, fact_id: str) -> None:
        return None  # local reads are already cheap

    def flush(self) -> None:  # SQLite writes are immediate
        return None


class IncrementalStateSMT:
    """256-bit Sparse Merkle Tree persisted in `cortex_smt_nodes`.

    The algorithm is backend-neutral: the ``*_from`` methods take an
    :class:`SMTNodeStore`, and the original connection-based methods delegate
    to them through :class:`SqliteSMTNodeStore` so existing callers are
    unchanged.
    """

    @staticmethod
    def _store_node(
        nodes: SMTNodeStore, namespace: str, depth: int, prefix_hex: str, digest: bytes
    ) -> None:
        nodes.set(namespace, depth, prefix_hex, None if digest == EMPTY_HASHES[depth] else digest)

    @classmethod
    def get_root_from(cls, nodes: SMTNodeStore, namespace: str) -> str:
        root = nodes.get(namespace, 0, "")
        return (root or EMPTY_HASHES[0]).hex()

    @classmethod
    def get_root(cls, conn: sqlite3.Connection, namespace: str) -> str:
        return cls.get_root_from(SqliteSMTNodeStore(conn), namespace)

    @classmethod
    def update_leaf_from(
        cls,
        nodes: SMTNodeStore,
        namespace: str,
        fact_id: str,
        leaf_data: dict[str, Any] | None,
    ) -> str:
        """Update leaf at `fact_id` and recompute only the 256 ancestors along its path."""
        key_bytes = bytes.fromhex(fact_id)
        if len(key_bytes) != 32:
            raise ValueError(f"fact_id must be 64 hex chars (32 bytes), got {len(fact_id)}")
        key_int = int.from_bytes(key_bytes, "big")

        curr_digest = hash_smt_leaf(leaf_data) if leaf_data is not None else EMPTY_LEAF_DIGEST
        nodes.prefetch(namespace, fact_id)
        cls._store_node(nodes, namespace, 256, _prefix_hex(key_int, 256), curr_digest)

        for depth, sib_prefix in smt_sibling_path(key_int):
            bit = _bit_at(key_int, depth)
            sibling_digest = nodes.get(namespace, depth + 1, sib_prefix) or EMPTY_HASHES[depth + 1]

            if bit == 0:
                curr_digest = hash_smt_interior(curr_digest, sibling_digest)
            else:
                curr_digest = hash_smt_interior(sibling_digest, curr_digest)

            cls._store_node(nodes, namespace, depth, _prefix_hex(key_int, depth), curr_digest)

        nodes.flush()
        return curr_digest.hex()

    @classmethod
    def update_leaf(
        cls,
        conn: sqlite3.Connection,
        namespace: str,
        fact_id: str,
        leaf_data: dict[str, Any] | None,
    ) -> str:
        return cls.update_leaf_from(SqliteSMTNodeStore(conn), namespace, fact_id, leaf_data)

    @classmethod
    def get_inclusion_proof_from(
        cls,
        nodes: SMTNodeStore,
        namespace: str,
        fact_id: str,
    ) -> dict[str, Any]:
        """Generate a compact 256-bit Sparse Merkle Tree inclusion/non-inclusion proof."""
        key_bytes = bytes.fromhex(fact_id)
        if len(key_bytes) != 32:
            raise ValueError(f"fact_id must be 64 hex chars (32 bytes), got {len(fact_id)}")
        key_int = int.from_bytes(key_bytes, "big")

        node_map = nodes.all_nodes(namespace)

        non_empty_siblings: dict[str, str] = {}
        for depth in range(255, -1, -1):
            bit = _bit_at(key_int, depth)
            parent_shifted = key_int >> (256 - depth) if depth > 0 else 0
            sibling_shifted = (parent_shifted << 1) | (1 - bit)
            sib_width = (depth + 1 + 3) // 4
            sib_prefix = f"{sibling_shifted:0{sib_width}x}"
            sib_digest = node_map.get((depth + 1, sib_prefix))
            if sib_digest is not None and sib_digest != EMPTY_HASHES[depth + 1]:
                non_empty_siblings[str(depth)] = sib_digest.hex()

        root_hex = node_map.get((0, ""), EMPTY_HASHES[0]).hex()
        leaf_digest = node_map.get((256, _prefix_hex(key_int, 256)), EMPTY_LEAF_DIGEST).hex()
        return {
            "namespace": namespace,
            "fact_id": fact_id,
            "leaf_hash": leaf_digest,
            "merkle_state_root": root_hex,
            "non_empty_siblings": non_empty_siblings,
        }

    @classmethod
    def get_inclusion_proof(
        cls,
        conn: sqlite3.Connection,
        namespace: str,
        fact_id: str,
    ) -> dict[str, Any]:
        return cls.get_inclusion_proof_from(SqliteSMTNodeStore(conn), namespace, fact_id)

    @classmethod
    def verify_inclusion_proof(
        cls,
        fact_id: str,
        leaf_data: dict[str, Any] | None,
        proof: dict[str, Any],
        expected_root: str,
    ) -> bool:
        """Verify a StateSMT inclusion proof offline against `expected_root`."""
        key_bytes = bytes.fromhex(fact_id)
        if len(key_bytes) != 32:
            return False
        key_int = int.from_bytes(key_bytes, "big")

        curr_digest = hash_smt_leaf(leaf_data) if leaf_data is not None else EMPTY_LEAF_DIGEST
        siblings = proof.get("non_empty_siblings") or {}

        for depth in range(255, -1, -1):
            bit = _bit_at(key_int, depth)
            sib_hex = siblings.get(str(depth)) or siblings.get(depth)
            sib_digest = bytes.fromhex(sib_hex) if sib_hex else EMPTY_HASHES[depth + 1]
            if bit == 0:
                curr_digest = hash_smt_interior(curr_digest, sib_digest)
            else:
                curr_digest = hash_smt_interior(sib_digest, curr_digest)

        return curr_digest.hex() == expected_root
