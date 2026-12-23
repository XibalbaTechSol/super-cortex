"""MongoDB persistence for the v2 StateSMT nodes.

The tree is a sparse 256-bit Merkle trie: only non-empty nodes are stored, one
document per node, keyed by (tenant, ledger namespace, depth, prefix). A leaf
update touches the 257 nodes on its path, so writes are buffered and flushed
with a single ``bulk_write`` instead of 257 round trips.
"""

from __future__ import annotations

from typing import Any

from pymongo import DeleteOne, UpdateOne

from ..crypto_v2 import smt_sibling_path
from ..models import utc_now_iso
from .schema import SCHEMA_VERSION


class MongoSMTNodeStore:
    """``SMTNodeStore`` over the ``smt_nodes`` collection for one tenant."""

    def __init__(self, collection: Any, *, tenant_id: str) -> None:
        tenant = (tenant_id or "").strip()
        if not tenant:
            raise ValueError("tenant_id is required")
        self._collection = collection
        self._tenant_id = tenant
        self._pending: dict[tuple[str, int, str], bytes | None] = {}
        self._cache: dict[tuple[str, int, str], bytes | None] = {}

    def _key_filter(self, namespace: str, depth: int, prefix_hex: str) -> dict[str, Any]:
        return {
            "tenant_id": self._tenant_id,
            "namespace_id": namespace,
            "depth": int(depth),
            "prefix_hex": prefix_hex,
        }

    def get(self, namespace: str, depth: int, prefix_hex: str) -> bytes | None:
        key = (namespace, int(depth), prefix_hex)
        if key in self._pending:
            return self._pending[key]
        if key in self._cache:
            return self._cache[key]
        document = self._collection.find_one(
            self._key_filter(namespace, depth, prefix_hex), {"_id": 0, "node_hash": 1}
        )
        return bytes(document["node_hash"]) if document else None

    def set(self, namespace: str, depth: int, prefix_hex: str, digest: bytes | None) -> None:
        self._pending[(namespace, int(depth), prefix_hex)] = digest

    def prefetch(self, namespace: str, fact_id: str) -> None:
        """Load every sibling on the leaf's path with one query, misses included."""
        key_bytes = bytes.fromhex(fact_id)
        if len(key_bytes) != 32:
            raise ValueError(f"fact_id must be 64 hex chars (32 bytes), got {len(fact_id)}")
        wanted = [
            (depth + 1, prefix)
            for depth, prefix in smt_sibling_path(int.from_bytes(key_bytes, "big"))
        ]
        found: dict[tuple[int, str], bytes] = {}
        if wanted:
            cursor = self._collection.find(
                {"$or": [self._key_filter(namespace, depth, prefix) for depth, prefix in wanted]},
                {"_id": 0, "depth": 1, "prefix_hex": 1, "node_hash": 1},
            )
            for document in cursor:
                found[(int(document["depth"]), document["prefix_hex"])] = bytes(
                    document["node_hash"]
                )
        self._cache = {
            (namespace, depth, prefix): found.get((depth, prefix))
            for depth, prefix in wanted
        }

    def all_nodes(self, namespace: str) -> dict[tuple[int, str], bytes]:
        self.flush()
        cursor = self._collection.find(
            {"tenant_id": self._tenant_id, "namespace_id": namespace},
            {"_id": 0, "depth": 1, "prefix_hex": 1, "node_hash": 1},
        )
        return {
            (int(document["depth"]), document["prefix_hex"]): bytes(document["node_hash"])
            for document in cursor
        }

    def flush(self) -> None:
        """Apply every buffered node change in one unordered bulk write."""
        if not self._pending:
            return
        now = utc_now_iso()
        operations = []
        for (namespace, depth, prefix_hex), digest in self._pending.items():
            query = self._key_filter(namespace, depth, prefix_hex)
            if digest is None:
                operations.append(DeleteOne(query))
            else:
                operations.append(
                    UpdateOne(
                        query,
                        {
                            "$set": {"node_hash": digest, "updated_at": now},
                            "$setOnInsert": {
                                "schema_version": SCHEMA_VERSION,
                                "created_at": now,
                            },
                        },
                        upsert=True,
                    )
                )
        self._collection.bulk_write(operations, ordered=False)
        self._pending.clear()
        self._cache.clear()
