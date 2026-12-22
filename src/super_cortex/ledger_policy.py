"""Governance policy constants shared by the ledger backends.

Kept out of ``bitemporal_store`` so the MongoDB ledger can enforce the same
gates without importing the SQLite implementation.
"""

from __future__ import annotations

PROMOTION_POLICY_VERSION = "cortex-governance-v2.0"


class LedgerPolicyError(ValueError):
    """Raised when a ledger operation violates a governance policy gate."""
