"""Phase 4 Governance Engine: tier promotion gates, legal-hold-gated TOMBSTONE erasure, and deterministic replay."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any

from .bitemporal_store import BitemporalLedger, _smt_leaf_payload
from .crypto_v2 import (
    IncrementalStateSMT,
    canonical_json_bytes,
    compute_salted_payload_commitment,
)


class LegalHoldViolationError(RuntimeError):
    """Raised (fail-closed) when a TOMBSTONE erasure is blocked by an active legal hold."""

    def __init__(self, message: str, *, hold_ids: list[str], fact_id: str, namespace: str) -> None:
        super().__init__(message)
        self.hold_ids = hold_ids
        self.fact_id = fact_id
        self.namespace = namespace


class PromotionPolicyError(ValueError):
    """Raised when a claim does not satisfy tier promotion thresholds."""


class CortexGovernanceEngine:
    """Enforces STAGING->EPISODIC->SEMANTIC promotion, legal-hold-gated erasure, and deterministic replay."""

    PROMOTION_POLICY_VERSION = "cortex-governance-v2.0"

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
        hid = hold_id or f"hold_{uuid.uuid4().hex[:12]}"
        scope_json = json.dumps(sorted(set(scope_fact_ids))) if scope_fact_ids is not None else None

        with self.ledger._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self.ledger._ensure_namespace_tx(conn, namespace, tx_time)
                conn.execute(
                    """INSERT INTO cortex_legal_holds
                       (hold_id, namespace, reason, placed_at_tx, expires_at_tx, released_at_tx, scope_fact_ids)
                       VALUES (?, ?, ?, ?, ?, NULL, ?)""",
                    (hid, namespace, reason, tx_time, expires_at_tx, scope_json),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        return {
            "hold_id": hid,
            "namespace": namespace,
            "reason": reason,
            "placed_at_tx": tx_time,
            "expires_at_tx": expires_at_tx,
            "released_at_tx": None,
            "scope_fact_ids": scope_fact_ids,
        }

    def release_legal_hold(self, hold_id: str, *, tx_time: int) -> dict[str, Any]:
        with self.ledger._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM cortex_legal_holds WHERE hold_id = ?",
                    (hold_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"legal hold not found: {hold_id}")
                conn.execute(
                    "UPDATE cortex_legal_holds SET released_at_tx = ? WHERE hold_id = ?",
                    (tx_time, hold_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        return {
            "hold_id": hold_id,
            "namespace": str(row["namespace"]),
            "released_at_tx": tx_time,
            "status": "RELEASED",
        }

    def list_legal_holds(self, namespace: str | None = None, *, active_only: bool = False, tx_time: int | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if namespace is not None:
            clauses.append("namespace = ?")
            params.append(namespace)
        if active_only:
            clauses.append("released_at_tx IS NULL")
            if tx_time is not None:
                clauses.append("(expires_at_tx IS NULL OR expires_at_tx > ?)")
                params.append(tx_time)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.ledger._get_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM cortex_legal_holds {where} ORDER BY placed_at_tx ASC, hold_id ASC",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["scope_fact_ids"] = json.loads(item["scope_fact_ids"]) if item["scope_fact_ids"] else None
            out.append(item)
        return out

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
        if target_tier not in ("EPISODIC", "SEMANTIC"):
            raise PromotionPolicyError(f"unsupported target_tier: {target_tier!r}")

        now_ms = int(time.time() * 1000)

        with self.ledger._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    """SELECT f.*, t.tier, t.salience_score, t.corroboration_count
                       FROM cortex_facts f
                       JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
                       WHERE f.fact_id = ? AND f.namespace = ?""",
                    (fact_id, namespace),
                ).fetchone()
                if row is None:
                    raise KeyError(f"fact not found: {fact_id}")
                if row["status"] != "ACTIVE":
                    raise PromotionPolicyError(f"cannot promote non-ACTIVE fact (status={row['status']})")

                current_tier = str(row["tier"])
                salience = float(row["salience_score"])
                corroboration = int(row["corroboration_count"])

                if current_tier == "STAGING" and target_tier == "EPISODIC":
                    if not (salience >= 0.35 or corroboration >= 1 or human_signoff):
                        raise PromotionPolicyError(
                            f"STAGING->EPISODIC denied: salience={salience:.2f} (<0.35), "
                            f"corroboration={corroboration} (<1), human_signoff=False"
                        )
                elif current_tier == "EPISODIC" and target_tier == "SEMANTIC":
                    if not (salience >= 0.70 and (corroboration >= 2 or human_signoff)):
                        raise PromotionPolicyError(
                            f"EPISODIC->SEMANTIC denied: requires salience>=0.70 (got {salience:.2f}) "
                            f"and (corroboration>=2 or human_signoff=True)"
                        )
                else:
                    raise PromotionPolicyError(f"invalid tier transition: {current_tier} -> {target_tier}")

                policy_trace_hash = hashlib.sha256(
                    canonical_json_bytes({
                        "policy_version": self.PROMOTION_POLICY_VERSION,
                        "namespace": namespace,
                        "fact_id": fact_id,
                        "from_tier": current_tier,
                        "to_tier": target_tier,
                        "salience_score": round(salience, 6),
                        "corroboration_count": corroboration,
                        "human_signoff": bool(human_signoff),
                    })
                ).hexdigest()

                seq, event_hash = self.ledger._append_event_tx(
                    conn,
                    namespace=namespace,
                    op="PROMOTE",
                    fact_id=fact_id,
                    target_fact_id=fact_id,
                    valid_from=int(row["valid_from"]),
                    valid_to=row["valid_to"],
                    tx_from=int(row["tx_from"]),
                    tx_to=row["tx_to"],
                    payload_commitment=str(row["payload_commitment"]),
                    policy_trace_hash=policy_trace_hash,
                    actor_id=actor_id or ("human:signoff" if human_signoff else "governance:auto"),
                    purpose_tag=f"promote:{current_tier}->{target_tier}",
                )

                conn.execute(
                    "UPDATE cortex_fact_telemetry SET tier = ?, updated_at_ms = ? WHERE fact_id = ?",
                    (target_tier, now_ms, fact_id),
                )
                conn.execute(
                    "UPDATE cortex_facts SET updated_event_seq = ? WHERE fact_id = ?",
                    (seq, fact_id),
                )

                leaf = _smt_leaf_payload(
                    fact_id=fact_id,
                    status="ACTIVE",
                    payload_commitment=str(row["payload_commitment"]),
                    valid_from=int(row["valid_from"]),
                    valid_to=row["valid_to"],
                    tx_from=int(row["tx_from"]),
                    tx_to=row["tx_to"],
                    event_seq=seq,
                )
                new_root = IncrementalStateSMT.update_leaf(conn, namespace, fact_id, leaf)
                conn.execute(
                    """UPDATE cortex_namespaces
                       SET chain_head_hash = ?, merkle_state_root = ?, chain_seq = ?, updated_at_tx = ?
                       WHERE namespace = ?""",
                    (event_hash, new_root, seq, tx_time, namespace),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        return {
            "fact_id": fact_id,
            "namespace": namespace,
            "from_tier": current_tier,
            "to_tier": target_tier,
            "event_seq": seq,
            "event_hash": event_hash,
            "merkle_state_root": new_root,
            "policy_trace_hash": policy_trace_hash,
        }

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
        """Irreversibly erase `claim_json` + `salt_hex` while preserving `payload_commitment` and SMT integrity.

        Fails closed with `LegalHoldViolationError` if any active legal hold covers `(namespace, fact_id)`.
        """
        active_holds = self.check_active_holds(namespace, fact_id, tx_time=tx_time)
        if active_holds:
            hold_ids = [str(h["hold_id"]) for h in active_holds]
            raise LegalHoldViolationError(
                f"TOMBSTONE blocked by active legal hold(s): {', '.join(hold_ids)}",
                hold_ids=hold_ids,
                fact_id=fact_id,
                namespace=namespace,
            )

        with self.ledger._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM cortex_facts WHERE fact_id = ? AND namespace = ?",
                    (fact_id, namespace),
                ).fetchone()
                if row is None:
                    raise KeyError(f"fact not found: {fact_id}")

                policy_trace_hash = hashlib.sha256(
                    canonical_json_bytes({
                        "policy_version": self.PROMOTION_POLICY_VERSION,
                        "op": "TOMBSTONE",
                        "namespace": namespace,
                        "fact_id": fact_id,
                        "redaction_reason": redaction_reason,
                        "tx_time": tx_time,
                    })
                ).hexdigest()

                seq, event_hash = self.ledger._append_event_tx(
                    conn,
                    namespace=namespace,
                    op="TOMBSTONE",
                    fact_id=fact_id,
                    target_fact_id=fact_id,
                    valid_from=int(row["valid_from"]),
                    valid_to=row["valid_to"],
                    tx_from=int(row["tx_from"]),
                    tx_to=tx_time,
                    payload_commitment=str(row["payload_commitment"]),
                    policy_trace_hash=policy_trace_hash,
                    actor_id=actor_id or "governance:erasure",
                    purpose_tag=redaction_reason,
                )

                # Wipe raw content and salt while retaining payload_commitment
                conn.execute(
                    """UPDATE cortex_facts
                       SET claim_json = NULL, salt_hex = NULL, status = 'TOMBSTONED',
                           tx_to = ?, updated_event_seq = ?
                       WHERE fact_id = ?""",
                    (tx_time, seq, fact_id),
                )

                # Update StateSMT leaf to TOMBSTONED with preserved payload_commitment
                leaf = _smt_leaf_payload(
                    fact_id=fact_id,
                    status="TOMBSTONED",
                    payload_commitment=str(row["payload_commitment"]),
                    valid_from=int(row["valid_from"]),
                    valid_to=row["valid_to"],
                    tx_from=int(row["tx_from"]),
                    tx_to=tx_time,
                    event_seq=seq,
                )
                new_root = IncrementalStateSMT.update_leaf(conn, namespace, fact_id, leaf)

                # Purge all vector versions in cortex_vector_tombstones
                conn.execute(
                    """INSERT INTO cortex_vector_tombstones
                       (namespace, fact_id, obsolete_up_to_ver, purge_all_versions, recorded_at_tx)
                       VALUES (?, ?, 0, 1, ?)
                       ON CONFLICT(namespace, fact_id) DO UPDATE SET
                           purge_all_versions = 1,
                           recorded_at_tx = MAX(recorded_at_tx, excluded.recorded_at_tx)""",
                    (namespace, fact_id, tx_time),
                )

                conn.execute(
                    """UPDATE cortex_namespaces
                       SET chain_head_hash = ?, merkle_state_root = ?, chain_seq = ?, updated_at_tx = ?
                       WHERE namespace = ?""",
                    (event_hash, new_root, seq, tx_time, namespace),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        return {
            "fact_id": fact_id,
            "namespace": namespace,
            "status": "TOMBSTONED",
            "payload_commitment_preserved": str(row["payload_commitment"]),
            "event_seq": seq,
            "event_hash": event_hash,
            "merkle_state_root": new_root,
            "policy_trace_hash": policy_trace_hash,
        }

    # -- Deterministic Trajectory Replay Verification ----------------------------------------

    def verify_reasoning_step(
        self,
        namespace: str,
        *,
        trajectory_id: str,
        step_index: int,
        event_seq: int,
    ) -> dict[str, Any]:
        """Verify event hash-chain, StateSMT inclusion proof, and salted payload commitment at `event_seq`."""
        chain_check = self.ledger.verify_namespace_chain(namespace)
        ns_state = self.ledger.get_namespace_state(namespace)

        with self.ledger._get_conn() as conn:
            event_row = conn.execute(
                "SELECT * FROM cortex_event_log WHERE namespace = ? AND seq = ?",
                (namespace, event_seq),
            ).fetchone()
            if event_row is None:
                return {
                    "verified": False,
                    "reason": f"event_seq {event_seq} not found in namespace {namespace!r}",
                    "namespace": namespace,
                    "trajectory_id": trajectory_id,
                    "step_index": step_index,
                    "event_seq": event_seq,
                }

            fact_id = str(event_row["fact_id"])
            fact_row = conn.execute(
                "SELECT * FROM cortex_facts WHERE fact_id = ? AND namespace = ?",
                (fact_id, namespace),
            ).fetchone()
            if fact_row is None:
                return {
                    "verified": False,
                    "reason": f"fact {fact_id} missing from cortex_facts",
                    "namespace": namespace,
                    "trajectory_id": trajectory_id,
                    "step_index": step_index,
                    "event_seq": event_seq,
                }

            # Verify SMT inclusion proof for current fact state against namespace merkle_state_root
            leaf = _smt_leaf_payload(
                fact_id=fact_id,
                status=str(fact_row["status"]),
                payload_commitment=str(fact_row["payload_commitment"]),
                valid_from=int(fact_row["valid_from"]),
                valid_to=fact_row["valid_to"],
                tx_from=int(fact_row["tx_from"]),
                tx_to=fact_row["tx_to"],
                event_seq=int(fact_row["updated_event_seq"]),
            )
            proof = IncrementalStateSMT.get_inclusion_proof(conn, namespace, fact_id)
            expected_root = str(ns_state["merkle_state_root"]) if ns_state else ""
            smt_valid = IncrementalStateSMT.verify_inclusion_proof(fact_id, leaf, proof, expected_root)

        # Verify payload commitment (or tombstoned null-content invariant)
        status = str(fact_row["status"])
        if status == "TOMBSTONED":
            payload_valid = fact_row["claim_json"] is None and fact_row["salt_hex"] is None
        else:
            if fact_row["claim_json"] is None or fact_row["salt_hex"] is None:
                payload_valid = False
            else:
                recomputed = compute_salted_payload_commitment(
                    bytes.fromhex(str(fact_row["salt_hex"])),
                    json.loads(str(fact_row["claim_json"])),
                )
                payload_valid = recomputed == str(fact_row["payload_commitment"])

        verified = bool(chain_check.get("valid")) and smt_valid and payload_valid
        return {
            "verified": verified,
            "namespace": namespace,
            "trajectory_id": trajectory_id,
            "step_index": step_index,
            "event_seq": event_seq,
            "op": str(event_row["op"]),
            "fact_id": fact_id,
            "status": status,
            "chain_valid": bool(chain_check.get("valid")),
            "smt_valid": smt_valid,
            "payload_commitment_valid": payload_valid,
            "policy_trace_hash": str(event_row["policy_trace_hash"] or ""),
            "merkle_state_root": expected_root,
        }
