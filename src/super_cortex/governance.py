"""Phase 4 Governance Engine: tier promotion gates, legal-hold-gated TOMBSTONE erasure, and deterministic replay."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any

from .mongo.bitemporal import MongoBitemporalLedger as BitemporalLedger, _smt_leaf_payload
from .ledger_policy import (
    PROMOTION_POLICY_VERSION as _PROMOTION_POLICY_VERSION,
    LedgerPolicyError,
    LegalHoldViolationError,
)
from .crypto_v2 import (
    IncrementalStateSMT,
    canonical_json_bytes,
    compute_salted_payload_commitment,
)


class PromotionPolicyError(ValueError):
    """Raised when a claim does not satisfy tier promotion thresholds."""


class CortexGovernanceEngine:
    """Enforces STAGING->EPISODIC->SEMANTIC promotion, legal-hold-gated erasure, and deterministic replay."""

    PROMOTION_POLICY_VERSION = _PROMOTION_POLICY_VERSION

    def __init__(self, ledger: BitemporalLedger) -> None:
        self.ledger = ledger

    # -- Legal Holds -------------------------------------------------------------------------

    def place_legal_hold(
        self,
        namespace: str,
        *,
        reason: str,
        tx_time: int,
        scope_fact_ids: list[str] | None = None,
        expires_at_tx: int | None = None,
        hold_id: str | None = None,
    ) -> dict[str, Any]:
        return self.ledger.place_legal_hold(
            namespace,
            reason=reason,
            tx_time=tx_time,
            scope_fact_ids=scope_fact_ids,
            expires_at_tx=expires_at_tx,
            hold_id=hold_id,
        )

    def release_legal_hold(self, hold_id: str, *, tx_time: int) -> dict[str, Any]:
        return self.ledger.release_legal_hold(hold_id, tx_time=tx_time)

    def list_legal_holds(self, namespace: str | None = None, *, active_only: bool = False, tx_time: int | None = None) -> list[dict[str, Any]]:
        return self.ledger.list_legal_holds(namespace, active_only=active_only, tx_time=tx_time)

    def check_active_holds(self, namespace: str, fact_id: str, *, tx_time: int) -> list[dict[str, Any]]:
        holds = self.list_legal_holds(namespace, active_only=True, tx_time=tx_time)
        matching: list[dict[str, Any]] = []
        for h in holds:
            scope_ids = h["scope_fact_ids"]
            if scope_ids is None or fact_id in scope_ids:
                matching.append(h)
        return matching

    # -- Promotion Gate ----------------------------------------------------------------------

    def promote_claim(
        self,
        namespace: str,
        fact_id: str,
        *,
        target_tier: str,
        tx_time: int,
        human_signoff: bool = False,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """Promote a fact from STAGING->EPISODIC or EPISODIC->SEMANTIC under deterministic policy gates."""
        try:
            return self.ledger.promote_fact(
                namespace,
                fact_id,
                target_tier=target_tier,
                tx_time=tx_time,
                human_signoff=human_signoff,
                actor_id=actor_id,
            )
        except LedgerPolicyError as exc:
            raise PromotionPolicyError(str(exc)) from exc

    # -- Legal-Hold-Gated TOMBSTONE Erasure --------------------------------------------------

    def tombstone_claim(
        self,
        namespace: str,
        fact_id: str,
        *,
        tx_time: int,
        redaction_reason: str,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """Irreversibly erase claim content while preserving the commitment and SMT integrity.

        Fails closed with ``LegalHoldViolationError`` if an active legal hold
        covers ``(namespace, fact_id)``.
        """
        return self.ledger.tombstone_fact(
            namespace,
            fact_id,
            tx_time=tx_time,
            redaction_reason=redaction_reason,
            actor_id=actor_id,
        )

    # -- Deterministic Trajectory Replay Verification ----------------------------------------

    def verify_reasoning_step(
        self,
        namespace: str,
        *,
        trajectory_id: str,
        step_index: int,
        event_seq: int,
    ) -> dict[str, Any]:
        """Verify the chain, StateSMT inclusion proof and payload commitment at an event."""
        return self.ledger.verify_reasoning_step(
            namespace,
            trajectory_id=trajectory_id,
            step_index=step_index,
            event_seq=event_seq,
        )
