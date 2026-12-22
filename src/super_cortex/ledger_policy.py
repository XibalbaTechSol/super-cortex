"""Governance policy constants shared by the ledger backends.

Kept out of ``bitemporal_store`` so the MongoDB ledger can enforce the same
gates without importing the SQLite implementation.
"""

from __future__ import annotations

PROMOTION_POLICY_VERSION = "cortex-governance-v2.0"


class LedgerPolicyError(ValueError):
    """Raised when a ledger operation violates a governance policy gate."""


class LegalHoldViolationError(RuntimeError):
    """Raised (fail-closed) when a TOMBSTONE erasure is blocked by an active legal hold."""

    def __init__(self, message: str, *, hold_ids: list[str], fact_id: str, namespace: str) -> None:
        super().__init__(message)
        self.hold_ids = hold_ids
        self.fact_id = fact_id
        self.namespace = namespace
