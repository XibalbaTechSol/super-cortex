"""Hashing and Merkle primitives shared by every storage backend.

These were module-level helpers in the SQLite ``ProvenanceStore``; they are
pure functions over hashes, so the Mongo store must use the same ones to keep
roots and inclusion proofs identical across backends.
"""

from __future__ import annotations

import hashlib

GENESIS_HASH = "0" * 64


def sha256_hex(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def compute_merkle_root(leaf_hashes: list[str]) -> str:
    """Compute binary Merkle root from a list of hexadecimal hashes."""
    if not leaf_hashes:
        return GENESIS_HASH

    current_level = leaf_hashes
    while len(current_level) > 1:
        next_level = []
        for i in range(0, len(current_level), 2):
            left = current_level[i]
            right = current_level[i + 1] if i + 1 < len(current_level) else left
            combined = sha256_hex(left + right)
            next_level.append(combined)
        current_level = next_level

    return current_level[0]


def compute_merkle_proof(leaf_hashes: list[str], target_index: int) -> list[dict[str, str]]:
    """Compute audit proof path (siblings) for a specific leaf index."""
    if not leaf_hashes or target_index < 0 or target_index >= len(leaf_hashes):
        return []

    proof = []
    current_level = leaf_hashes[:]
    idx = target_index

    while len(current_level) > 1:
        sibling_idx = idx + 1 if idx % 2 == 0 else idx - 1
        if sibling_idx < len(current_level):
            sibling_hash = current_level[sibling_idx]
            position = "right" if idx % 2 == 0 else "left"
            proof.append({"position": position, "hash": sibling_hash})
        else:
            proof.append({"position": "right", "hash": current_level[idx]})

        next_level = []
        for i in range(0, len(current_level), 2):
            left = current_level[i]
            right = current_level[i + 1] if i + 1 < len(current_level) else left
            next_level.append(sha256_hex(left + right))

        current_level = next_level
        idx = idx // 2

    return proof


def verify_merkle_proof(leaf_hash: str, proof: list[dict[str, str]], expected_root: str) -> bool:
    """Recompute root from leaf hash using audit proof path and check against expected root."""
    curr = leaf_hash
    for step in proof:
        if step["position"] == "right":
            curr = sha256_hex(curr + step["hash"])
        else:
            curr = sha256_hex(step["hash"] + curr)
    return curr == expected_root
