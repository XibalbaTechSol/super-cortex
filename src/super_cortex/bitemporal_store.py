"""Dual-Plane Bitemporal Ledger (Committed Epistemic Plane vs. Mutable Operational Telemetry Plane)."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from .ledger_policy import PROMOTION_POLICY_VERSION, LedgerPolicyError, LegalHoldViolationError
from .crypto_v2 import (
    EMPTY_SMT_ROOT_HEX,
    IncrementalStateSMT,
    canonical_json_bytes,
    compute_fact_id,
    compute_salted_payload_commitment,
    hash_event_header,
)

GENESIS_HASH_V2 = "0" * 64

V2_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS cortex_namespaces (
    namespace            TEXT PRIMARY KEY,
    chain_head_hash      TEXT NOT NULL,
    merkle_state_root    TEXT NOT NULL,
    chain_seq            INTEGER NOT NULL DEFAULT 0,
    checkpoint_pubkey    TEXT,
    updated_at_tx        INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS cortex_event_log (
    seq                  INTEGER NOT NULL,
    namespace            TEXT NOT NULL REFERENCES cortex_namespaces(namespace),
    op                   TEXT NOT NULL CHECK (op IN ('INSERT', 'SUPERSEDE', 'TOMBSTONE', 'PROMOTE', 'REASONING_STEP')),
    fact_id              TEXT NOT NULL,
    target_fact_id       TEXT,
    valid_from           INTEGER NOT NULL,
    valid_to             INTEGER,
    tx_from              INTEGER NOT NULL,
    tx_to                INTEGER,
    payload_commitment   TEXT NOT NULL,
    policy_trace_hash    TEXT NOT NULL,
    prev_event_hash      TEXT NOT NULL,
    event_hash           TEXT NOT NULL,
    actor_id             TEXT,
    purpose_tag          TEXT,
    PRIMARY KEY (namespace, seq)
);

CREATE TABLE IF NOT EXISTS cortex_facts (
    fact_id              TEXT PRIMARY KEY,
    namespace            TEXT NOT NULL REFERENCES cortex_namespaces(namespace),
    subject_id           TEXT NOT NULL,
    predicate            TEXT NOT NULL,
    object_id            TEXT NOT NULL,
    claim_json           TEXT,
    salt_hex             TEXT,
    payload_commitment   TEXT NOT NULL,
    extractor_version    TEXT NOT NULL,
    source_doc_hash      TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN ('ACTIVE', 'SUPERSEDED', 'TOMBSTONED')),
    superseded_by_id     TEXT,
    valid_from           INTEGER NOT NULL,
    valid_to             INTEGER,
    tx_from              INTEGER NOT NULL,
    tx_to                INTEGER,
    created_event_seq    INTEGER NOT NULL,
    updated_event_seq    INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_facts_bitemporal
    ON cortex_facts (namespace, status, valid_from, valid_to, tx_from, tx_to);
CREATE INDEX IF NOT EXISTS idx_facts_spo
    ON cortex_facts (namespace, subject_id, predicate, object_id);

CREATE TABLE IF NOT EXISTS cortex_fact_telemetry (
    fact_id              TEXT PRIMARY KEY REFERENCES cortex_facts(fact_id),
    namespace            TEXT NOT NULL,
    tier                 TEXT NOT NULL CHECK (tier IN ('STAGING', 'EPISODIC', 'SEMANTIC')),
    time_added           INTEGER NOT NULL,
    last_accessed        INTEGER,
    num_recalled         INTEGER NOT NULL DEFAULT 0,
    salience_score       REAL NOT NULL DEFAULT 0.0,
    corroboration_count  INTEGER NOT NULL DEFAULT 0,
    vector_version       INTEGER NOT NULL DEFAULT 1,
    segment_id           TEXT,
    updated_at_ms        INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_telemetry_rank
    ON cortex_fact_telemetry (namespace, tier, time_added DESC, last_accessed DESC, num_recalled DESC);

CREATE TABLE IF NOT EXISTS cortex_smt_nodes (
    namespace            TEXT NOT NULL,
    depth                INTEGER NOT NULL CHECK (depth BETWEEN 0 AND 256),
    prefix_hex           TEXT NOT NULL,
    node_hash            TEXT NOT NULL,
    PRIMARY KEY (namespace, depth, prefix_hex)
);

CREATE TABLE IF NOT EXISTS cortex_vector_tombstones (
    namespace            TEXT NOT NULL,
    fact_id              TEXT NOT NULL,
    obsolete_up_to_ver   INTEGER NOT NULL,
    purge_all_versions   INTEGER NOT NULL DEFAULT 0,
    recorded_at_tx       INTEGER NOT NULL,
    PRIMARY KEY (namespace, fact_id)
);

CREATE TABLE IF NOT EXISTS cortex_legal_holds (
    hold_id              TEXT PRIMARY KEY,
    namespace            TEXT NOT NULL REFERENCES cortex_namespaces(namespace),
    reason               TEXT NOT NULL,
    placed_at_tx         INTEGER NOT NULL,
    expires_at_tx        INTEGER,
    released_at_tx       INTEGER,
    scope_fact_ids       TEXT
);
"""


def init_v2_schema(conn: sqlite3.Connection) -> None:
    """Provision all Super-Cortex v2 tables and indexes idempotently."""
    conn.executescript(V2_SCHEMA_SQL)


def _smt_leaf_payload(
    *,
    fact_id: str,
    status: str,
    payload_commitment: str,
    valid_from: int,
    valid_to: int | None,
    tx_from: int,
    tx_to: int | None,
    event_seq: int,
) -> dict[str, Any]:
    return {
        "fact_id": fact_id,
        "status": status,
        "payload_commitment": payload_commitment,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "tx_from": tx_from,
        "tx_to": tx_to,
        "event_seq": event_seq,
    }


class BitemporalLedger:
    """Dual-plane bitemporal ledger backed by SQLite + IncrementalStateSMT."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._get_conn() as conn:
            init_v2_schema(conn)

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    def _ensure_namespace_tx(
        self,
        conn: sqlite3.Connection,
        namespace: str,
        tx_time: int,
        checkpoint_pubkey: str | None = None,
    ) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM cortex_namespaces WHERE namespace = ?",
            (namespace,),
        ).fetchone()
        if row is not None:
            return dict(row)
        conn.execute(
            """INSERT INTO cortex_namespaces
               (namespace, chain_head_hash, merkle_state_root, chain_seq, checkpoint_pubkey, updated_at_tx)
               VALUES (?, ?, ?, 0, ?, ?)""",
            (namespace, GENESIS_HASH_V2, EMPTY_SMT_ROOT_HEX, checkpoint_pubkey, tx_time),
        )
        return {
            "namespace": namespace,
            "chain_head_hash": GENESIS_HASH_V2,
            "merkle_state_root": EMPTY_SMT_ROOT_HEX,
            "chain_seq": 0,
            "checkpoint_pubkey": checkpoint_pubkey,
            "updated_at_tx": tx_time,
        }

    def ensure_namespace(self, namespace: str, tx_time: int = 0) -> dict[str, Any]:
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ns = self._ensure_namespace_tx(conn, namespace, tx_time)
                conn.execute("COMMIT")
                return ns
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def get_namespace_state(self, namespace: str) -> dict[str, Any] | None:
        with self._get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM cortex_namespaces WHERE namespace = ?",
                (namespace,),
            ).fetchone()
            return dict(row) if row else None

    def _append_event_tx(
        self,
        conn: sqlite3.Connection,
        *,
        namespace: str,
        op: str,
        fact_id: str,
        target_fact_id: str | None,
        valid_from: int,
        valid_to: int | None,
        tx_from: int,
        tx_to: int | None,
        payload_commitment: str,
        policy_trace_hash: str,
        actor_id: str | None,
        purpose_tag: str | None,
    ) -> tuple[int, str]:
        ns_state = self._ensure_namespace_tx(conn, namespace, tx_from)
        next_seq = int(ns_state["chain_seq"]) + 1
        prev_hash = str(ns_state["chain_head_hash"])
        header = {
            "seq": next_seq,
            "namespace": namespace,
            "op": op,
            "fact_id": fact_id,
            "target_fact_id": target_fact_id,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "tx_from": tx_from,
            "tx_to": tx_to,
            "payload_commitment": payload_commitment,
            "policy_trace_hash": policy_trace_hash,
            "prev_event_hash": prev_hash,
            "actor_id": actor_id,
            "purpose_tag": purpose_tag,
        }
        event_hash = hash_event_header(header)
        conn.execute(
            """INSERT INTO cortex_event_log
               (seq, namespace, op, fact_id, target_fact_id, valid_from, valid_to, tx_from, tx_to,
                payload_commitment, policy_trace_hash, prev_event_hash, event_hash, actor_id, purpose_tag)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                next_seq,
                namespace,
                op,
                fact_id,
                target_fact_id,
                valid_from,
                valid_to,
                tx_from,
                tx_to,
                payload_commitment,
                policy_trace_hash,
                prev_hash,
                event_hash,
                actor_id,
                purpose_tag,
            ),
        )
        return next_seq, event_hash

    def insert_fact(
        self,
        namespace: str,
        subject_id: str,
        predicate: str,
        object_id: str,
        claim_data: dict[str, Any],
        *,
        valid_from: int,
        valid_to: int | None = None,
        tx_from: int,
        extractor_version: str = "deterministic-v2",
        source_doc_hash: str = "",
        tier: str = "STAGING",
        salience_score: float = 0.40,
        corroboration_count: int = 0,
        actor_id: str | None = None,
        purpose_tag: str | None = None,
        policy_trace_hash: str = "",
    ) -> dict[str, Any]:
        """Insert an epistemic claim into Committed Epistemic Plane + Telemetry Plane."""
        fact_id = compute_fact_id(namespace, subject_id, predicate, object_id, valid_from, tx_from)
        salt_bytes = secrets.token_bytes(32)
        salt_hex = salt_bytes.hex()
        canonical_claim = canonical_json_bytes(claim_data).decode("utf-8")
        payload_commitment = compute_salted_payload_commitment(salt_bytes, claim_data)
        now_ms = int(time.time() * 1000)

        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                seq, event_hash = self._append_event_tx(
                    conn,
                    namespace=namespace,
                    op="INSERT",
                    fact_id=fact_id,
                    target_fact_id=None,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    tx_from=tx_from,
                    tx_to=None,
                    payload_commitment=payload_commitment,
                    policy_trace_hash=policy_trace_hash,
                    actor_id=actor_id,
                    purpose_tag=purpose_tag,
                )
                conn.execute(
                    """INSERT INTO cortex_facts
                       (fact_id, namespace, subject_id, predicate, object_id, claim_json, salt_hex,
                        payload_commitment, extractor_version, source_doc_hash, status, superseded_by_id,
                        valid_from, valid_to, tx_from, tx_to, created_event_seq, updated_event_seq)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', NULL, ?, ?, ?, NULL, ?, ?)""",
                    (
                        fact_id,
                        namespace,
                        subject_id,
                        predicate,
                        object_id,
                        canonical_claim,
                        salt_hex,
                        payload_commitment,
                        extractor_version,
                        source_doc_hash,
                        valid_from,
                        valid_to,
                        tx_from,
                        seq,
                        seq,
                    ),
                )
                conn.execute(
                    """INSERT INTO cortex_fact_telemetry
                       (fact_id, namespace, tier, time_added, last_accessed, num_recalled,
                        salience_score, corroboration_count, vector_version, segment_id, updated_at_ms)
                       VALUES (?, ?, ?, ?, NULL, 0, ?, ?, 1, NULL, ?)""",
                    (fact_id, namespace, tier, tx_from, salience_score, corroboration_count, now_ms),
                )
                new_root = IncrementalStateSMT.update_leaf(
                    conn,
                    namespace,
                    fact_id,
                    _smt_leaf_payload(
                        fact_id=fact_id,
                        status="ACTIVE",
                        payload_commitment=payload_commitment,
                        valid_from=valid_from,
                        valid_to=valid_to,
                        tx_from=tx_from,
                        tx_to=None,
                        event_seq=seq,
                    ),
                )
                conn.execute(
                    """UPDATE cortex_namespaces
                       SET chain_head_hash = ?, merkle_state_root = ?, chain_seq = ?, updated_at_tx = ?
                       WHERE namespace = ?""",
                    (event_hash, new_root, seq, tx_from, namespace),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return {
            "fact_id": fact_id,
            "namespace": namespace,
            "event_seq": seq,
            "event_hash": event_hash,
            "merkle_state_root": new_root,
            "payload_commitment": payload_commitment,
            "tier": tier,
            "status": "ACTIVE",
        }

    def supersede_fact(
        self,
        namespace: str,
        target_fact_id: str,
        new_claim_data: dict[str, Any],
        *,
        valid_from: int,
        tx_time: int,
        subject_id: str | None = None,
        predicate: str | None = None,
        object_id: str | None = None,
        extractor_version: str = "deterministic-v2",
        source_doc_hash: str = "",
        tier: str | None = None,
        salience_score: float | None = None,
        actor_id: str | None = None,
        purpose_tag: str | None = None,
        policy_trace_hash: str = "",
    ) -> dict[str, Any]:
        """Close `target_fact_id` bitemporally, insert replacement fact, and record vector tombstone."""
        now_ms = int(time.time() * 1000)

        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                old_row = conn.execute(
                    """SELECT f.*, t.tier, t.salience_score, t.vector_version
                       FROM cortex_facts f
                       JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
                       WHERE f.fact_id = ? AND f.namespace = ?""",
                    (target_fact_id, namespace),
                ).fetchone()
                if old_row is None:
                    raise ValueError(f"Target fact '{target_fact_id}' not found in namespace '{namespace}'")
                if old_row["status"] == "TOMBSTONED":
                    raise ValueError(f"Cannot supersede TOMBSTONED fact '{target_fact_id}'")

                eff_sub = subject_id or str(old_row["subject_id"])
                eff_pred = predicate or str(old_row["predicate"])
                eff_obj = object_id or str(old_row["object_id"])
                eff_tier = tier or str(old_row["tier"])
                eff_salience = salience_score if salience_score is not None else float(old_row["salience_score"])

                new_fact_id = compute_fact_id(namespace, eff_sub, eff_pred, eff_obj, valid_from, tx_time)
                salt_bytes = secrets.token_bytes(32)
                salt_hex = salt_bytes.hex()
                canonical_claim = canonical_json_bytes(new_claim_data).decode("utf-8")
                payload_commitment = compute_salted_payload_commitment(salt_bytes, new_claim_data)

                seq, event_hash = self._append_event_tx(
                    conn,
                    namespace=namespace,
                    op="SUPERSEDE",
                    fact_id=new_fact_id,
                    target_fact_id=target_fact_id,
                    valid_from=valid_from,
                    valid_to=None,
                    tx_from=tx_time,
                    tx_to=None,
                    payload_commitment=payload_commitment,
                    policy_trace_hash=policy_trace_hash,
                    actor_id=actor_id,
                    purpose_tag=purpose_tag,
                )

                old_valid_to = old_row["valid_to"] if old_row["valid_to"] is not None else valid_from
                conn.execute(
                    """UPDATE cortex_facts
                       SET status = 'SUPERSEDED', superseded_by_id = ?, valid_to = ?, tx_to = ?, updated_event_seq = ?
                       WHERE fact_id = ?""",
                    (new_fact_id, old_valid_to, tx_time, seq, target_fact_id),
                )

                conn.execute(
                    """INSERT INTO cortex_facts
                       (fact_id, namespace, subject_id, predicate, object_id, claim_json, salt_hex,
                        payload_commitment, extractor_version, source_doc_hash, status, superseded_by_id,
                        valid_from, valid_to, tx_from, tx_to, created_event_seq, updated_event_seq)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', NULL, ?, NULL, ?, NULL, ?, ?)""",
                    (
                        new_fact_id,
                        namespace,
                        eff_sub,
                        eff_pred,
                        eff_obj,
                        canonical_claim,
                        salt_hex,
                        payload_commitment,
                        extractor_version,
                        source_doc_hash or str(old_row["source_doc_hash"]),
                        valid_from,
                        tx_time,
                        seq,
                        seq,
                    ),
                )

                conn.execute(
                    """INSERT INTO cortex_fact_telemetry
                       (fact_id, namespace, tier, time_added, last_accessed, num_recalled,
                        salience_score, corroboration_count, vector_version, segment_id, updated_at_ms)
                       VALUES (?, ?, ?, ?, NULL, 0, ?, 0, 1, NULL, ?)""",
                    (new_fact_id, namespace, eff_tier, tx_time, eff_salience, now_ms),
                )

                # Monotonic vector tombstone for superseded fact
                old_ver = int(old_row["vector_version"])
                conn.execute(
                    """INSERT INTO cortex_vector_tombstones
                       (namespace, fact_id, obsolete_up_to_ver, purge_all_versions, recorded_at_tx)
                       VALUES (?, ?, ?, 0, ?)
                       ON CONFLICT(namespace, fact_id) DO UPDATE SET
                           obsolete_up_to_ver = MAX(obsolete_up_to_ver, excluded.obsolete_up_to_ver),
                           recorded_at_tx = excluded.recorded_at_tx""",
                    (namespace, target_fact_id, old_ver, tx_time),
                )

                # Update both SMT leaves
                IncrementalStateSMT.update_leaf(
                    conn,
                    namespace,
                    target_fact_id,
                    _smt_leaf_payload(
                        fact_id=target_fact_id,
                        status="SUPERSEDED",
                        payload_commitment=str(old_row["payload_commitment"]),
                        valid_from=int(old_row["valid_from"]),
                        valid_to=old_valid_to,
                        tx_from=int(old_row["tx_from"]),
                        tx_to=tx_time,
                        event_seq=seq,
                    ),
                )
                new_root = IncrementalStateSMT.update_leaf(
                    conn,
                    namespace,
                    new_fact_id,
                    _smt_leaf_payload(
                        fact_id=new_fact_id,
                        status="ACTIVE",
                        payload_commitment=payload_commitment,
                        valid_from=valid_from,
                        valid_to=None,
                        tx_from=tx_time,
                        tx_to=None,
                        event_seq=seq,
                    ),
                )
                conn.execute(
                    """UPDATE cortex_namespaces
                       SET chain_head_hash = ?, merkle_state_root = ?, chain_seq = ?, updated_at_tx = ?
                       WHERE namespace = ?""",
                    (event_hash, new_root, seq, tx_time, namespace),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return {
            "fact_id": new_fact_id,
            "superseded_fact_id": target_fact_id,
            "namespace": namespace,
            "event_seq": seq,
            "event_hash": event_hash,
            "merkle_state_root": new_root,
            "payload_commitment": payload_commitment,
            "tier": eff_tier,
            "status": "ACTIVE",
        }

    # -- Legal holds -------------------------------------------------------------------------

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
        """Place a legal hold; an active hold blocks TOMBSTONE erasure."""
        hid = hold_id or f"hold_{uuid.uuid4().hex[:12]}"
        scope_json = (
            json.dumps(sorted(set(scope_fact_ids))) if scope_fact_ids is not None else None
        )
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_namespace_tx(conn, namespace, tx_time)
                conn.execute(
                    """INSERT INTO cortex_legal_holds
                       (hold_id, namespace, reason, placed_at_tx, expires_at_tx, released_at_tx, scope_fact_ids)
                       VALUES (?, ?, ?, ?, ?, NULL, ?)""",
                    (hid, namespace, reason, tx_time, expires_at_tx, scope_json),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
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
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM cortex_legal_holds WHERE hold_id = ?", (hold_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(f"legal hold not found: {hold_id}")
                conn.execute(
                    "UPDATE cortex_legal_holds SET released_at_tx = ? WHERE hold_id = ?",
                    (tx_time, hold_id),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return {
            "hold_id": hold_id,
            "namespace": str(row["namespace"]),
            "released_at_tx": tx_time,
            "status": "RELEASED",
        }

    def list_legal_holds(
        self,
        namespace: str | None = None,
        *,
        active_only: bool = False,
        tx_time: int | None = None,
    ) -> list[dict[str, Any]]:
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
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM cortex_legal_holds {where} ORDER BY placed_at_tx ASC, hold_id ASC",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["scope_fact_ids"] = (
                json.loads(item["scope_fact_ids"]) if item["scope_fact_ids"] else None
            )
            out.append(item)
        return out

    # -- Promotion gate ----------------------------------------------------------------------

    def promote_fact(
        self,
        namespace: str,
        fact_id: str,
        *,
        target_tier: str,
        tx_time: int,
        human_signoff: bool = False,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """Promote STAGING->EPISODIC or EPISODIC->SEMANTIC under the policy gates."""
        if target_tier not in ("EPISODIC", "SEMANTIC"):
            raise LedgerPolicyError(f"unsupported target_tier: {target_tier!r}")

        now_ms = int(time.time() * 1000)

        with self._get_conn() as conn:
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
                    raise LedgerPolicyError(
                        f"cannot promote non-ACTIVE fact (status={row['status']})"
                    )

                current_tier = str(row["tier"])
                salience = float(row["salience_score"])
                corroboration = int(row["corroboration_count"])

                if current_tier == "STAGING" and target_tier == "EPISODIC":
                    if not (salience >= 0.35 or corroboration >= 1 or human_signoff):
                        raise LedgerPolicyError(
                            f"STAGING->EPISODIC denied: salience={salience:.2f} (<0.35), "
                            f"corroboration={corroboration} (<1), human_signoff=False"
                        )
                elif current_tier == "EPISODIC" and target_tier == "SEMANTIC":
                    if not (salience >= 0.70 and (corroboration >= 2 or human_signoff)):
                        raise LedgerPolicyError(
                            f"EPISODIC->SEMANTIC denied: requires salience>=0.70 "
                            f"(got {salience:.2f}) and (corroboration>=2 or human_signoff=True)"
                        )
                else:
                    raise LedgerPolicyError(
                        f"invalid tier transition: {current_tier} -> {target_tier}"
                    )

                policy_trace_hash = hashlib.sha256(
                    canonical_json_bytes({
                        "policy_version": PROMOTION_POLICY_VERSION,
                        "namespace": namespace,
                        "fact_id": fact_id,
                        "from_tier": current_tier,
                        "to_tier": target_tier,
                        "salience_score": round(salience, 6),
                        "corroboration_count": corroboration,
                        "human_signoff": bool(human_signoff),
                    })
                ).hexdigest()

                seq, event_hash = self._append_event_tx(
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
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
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

    # -- Tombstone erasure and reasoning-step verification ------------------------------------

    def tombstone_fact(
        self,
        namespace: str,
        fact_id: str,
        *,
        tx_time: int,
        redaction_reason: str,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """Erase claim content and salt, preserving the commitment and SMT integrity.

        Fails closed with :class:`LegalHoldViolationError` when an active legal
        hold covers ``(namespace, fact_id)``.
        """
        active_holds = [
            hold
            for hold in self.list_legal_holds(namespace, active_only=True, tx_time=tx_time)
            if hold["scope_fact_ids"] is None or fact_id in hold["scope_fact_ids"]
        ]
        if active_holds:
            hold_ids = [str(h["hold_id"]) for h in active_holds]
            raise LegalHoldViolationError(
                f"TOMBSTONE blocked by active legal hold(s): {', '.join(hold_ids)}",
                hold_ids=hold_ids,
                fact_id=fact_id,
                namespace=namespace,
            )

        with self._get_conn() as conn:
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
                        "policy_version": PROMOTION_POLICY_VERSION,
                        "op": "TOMBSTONE",
                        "namespace": namespace,
                        "fact_id": fact_id,
                        "redaction_reason": redaction_reason,
                        "tx_time": tx_time,
                    })
                ).hexdigest()

                seq, event_hash = self._append_event_tx(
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

                conn.execute(
                    """UPDATE cortex_facts
                       SET claim_json = NULL, salt_hex = NULL, status = 'TOMBSTONED',
                           tx_to = ?, updated_event_seq = ?
                       WHERE fact_id = ?""",
                    (tx_time, seq, fact_id),
                )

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
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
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

    def verify_reasoning_step(
        self,
        namespace: str,
        *,
        trajectory_id: str,
        step_index: int,
        event_seq: int,
    ) -> dict[str, Any]:
        """Verify the chain, the StateSMT inclusion proof and the payload commitment at ``event_seq``."""
        chain_check = self.verify_namespace_chain(namespace)
        ns_state = self.get_namespace_state(namespace)

        with self._get_conn() as conn:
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
            smt_valid = IncrementalStateSMT.verify_inclusion_proof(
                fact_id, leaf, proof, expected_root
            )

        status = str(fact_row["status"])
        if status == "TOMBSTONED":
            payload_valid = fact_row["claim_json"] is None and fact_row["salt_hex"] is None
        elif fact_row["claim_json"] is None or fact_row["salt_hex"] is None:
            payload_valid = False
        else:
            recomputed = compute_salted_payload_commitment(
                bytes.fromhex(str(fact_row["salt_hex"])),
                json.loads(str(fact_row["claim_json"])),
            )
            payload_valid = recomputed == str(fact_row["payload_commitment"])

        return {
            "verified": bool(chain_check.get("valid")) and smt_valid and payload_valid,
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

    def query_truth_gate(
        self,
        namespace: str,
        *,
        valid_time: int,
        tx_time: int,
        tiers: list[str] | None = None,
        include_superseded_as_of_tx: bool = True,
    ) -> list[dict[str, Any]]:
        """Execute strict bitemporal TruthGate filtering.

        When `include_superseded_as_of_tx=True`, a fact that was superseded at `tx_to > tx_time`
        is still historically valid at point-in-time `(valid_time, tx_time)` as long as
        `status != 'TOMBSTONED'`.
        """
        status_clause = "f.status != 'TOMBSTONED'" if include_superseded_as_of_tx else "f.status = 'ACTIVE'"
        params: list[Any] = [namespace, valid_time, valid_time, tx_time, tx_time]
        tier_clause = ""
        if tiers:
            placeholders = ",".join("?" for _ in tiers)
            tier_clause = f" AND t.tier IN ({placeholders})"
            params.extend(tiers)

        sql = f"""
            SELECT f.*, t.tier, t.time_added, t.last_accessed, t.num_recalled,
                   t.salience_score, t.corroboration_count, t.vector_version, t.segment_id
            FROM cortex_facts f
            JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
            WHERE f.namespace = ?
              AND {status_clause}
              AND f.valid_from <= ? AND (f.valid_to IS NULL OR f.valid_to > ?)
              AND f.tx_from <= ?    AND (f.tx_to IS NULL OR f.tx_to > ?)
              {tier_clause}
            ORDER BY f.fact_id ASC
        """
        with self._get_conn() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def touch_telemetry(self, fact_ids: list[str], accessed_at: int) -> None:
        """Mutate ONLY Operational Telemetry Plane (`last_accessed`, `num_recalled`)."""
        if not fact_ids:
            return
        now_ms = int(time.time() * 1000)
        with self._get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                placeholders = ",".join("?" for _ in fact_ids)
                conn.execute(
                    f"""UPDATE cortex_fact_telemetry
                        SET last_accessed = ?, num_recalled = num_recalled + 1, updated_at_ms = ?
                        WHERE fact_id IN ({placeholders})""",
                    [accessed_at, now_ms, *fact_ids],
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    # -- Working-memory helpers (Zep temporal edges + STAGING ring) -----------------------

    def strata_rows(
        self,
        *,
        namespace: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """Raw rows for the v2 strata snapshot: namespaces, tier/status counts, bounds."""

        def predicate(column: str) -> tuple[str, tuple[str, ...]]:
            clauses: list[str] = []
            params: list[str] = []
            if namespace:
                clauses.append(f"{column} = ?")
                params.append(namespace)
            if tenant_id:
                clauses.append(f"({column} = ? OR {column} LIKE ? ESCAPE '\\')")
                params.append(tenant_id)
                escaped = tenant_id.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                params.append(f"tenant:{escaped}:%")
            return (" WHERE " + " AND ".join(clauses)) if clauses else "", tuple(params)

        with self._get_conn() as conn:
            ns_where, ns_params = predicate("namespace")
            fact_where, fact_params = predicate("f.namespace")
            bounds_where, bounds_params = predicate("namespace")
            ns_rows = conn.execute(
                f"SELECT * FROM cortex_namespaces{ns_where} ORDER BY namespace ASC", ns_params
            ).fetchall()
            tier_rows = conn.execute(
                f"""SELECT t.tier, f.status, COUNT(*) AS cnt
                    FROM cortex_facts f
                    JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
                    {fact_where}
                    GROUP BY t.tier, f.status""",
                fact_params,
            ).fetchall()
            bounds_row = conn.execute(
                "SELECT MIN(valid_from) AS min_v, MAX(valid_from) AS max_v, "
                "MIN(tx_from) AS min_tx, MAX(tx_from) AS max_tx "
                f"FROM cortex_facts{bounds_where}",
                bounds_params,
            ).fetchone()
        return {
            "namespaces": [dict(row) for row in ns_rows],
            "tier_rows": [dict(row) for row in tier_rows],
            "bounds": (
                dict(bounds_row)
                if bounds_row is not None
                else {"min_v": None, "max_v": None, "min_tx": None, "max_tx": None}
            ),
        }

    def find_active_edge(
        self,
        namespace: str,
        *,
        subject_id: str,
        predicate: str,
        exclude_object_id: str,
    ) -> dict[str, Any] | None:
        """Latest ACTIVE fact for ``(subject, predicate)`` whose object differs."""
        with self._get_conn() as conn:
            row = conn.execute(
                """SELECT f.*, t.tier, t.time_added, t.last_accessed, t.num_recalled,
                          t.salience_score, t.corroboration_count, t.vector_version, t.segment_id
                   FROM cortex_facts f
                   JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
                   WHERE f.namespace = ? AND f.status = 'ACTIVE'
                     AND f.subject_id = ? AND f.predicate = ? AND f.object_id != ?
                   ORDER BY f.tx_from DESC LIMIT 1""",
                (namespace, subject_id, predicate, exclude_object_id),
            ).fetchone()
            return dict(row) if row else None

    def increment_corroboration(self, fact_id: str) -> None:
        """Bump the telemetry corroboration counter for ``fact_id``."""
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE cortex_fact_telemetry SET corroboration_count = corroboration_count + 1 WHERE fact_id = ?",
                (fact_id,),
            )

    def list_staging_facts(self, namespace: str) -> list[dict[str, Any]]:
        """ACTIVE facts in the STAGING tier that have not been evicted."""
        with self._get_conn() as conn:
            rows = conn.execute(
                """SELECT f.fact_id, f.namespace, f.subject_id, f.predicate, f.object_id,
                          t.tier, t.time_added, t.last_accessed, t.num_recalled,
                          t.salience_score, t.segment_id
                   FROM cortex_facts f
                   JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
                   WHERE f.namespace = ? AND f.status = 'ACTIVE' AND t.tier = 'STAGING'
                     AND COALESCE(t.segment_id, '') != 'staging:evicted'""",
                (namespace,),
            ).fetchall()
            return [dict(r) for r in rows]

    def evict_staging_facts(self, fact_ids: list[str]) -> None:
        """Mark staging telemetry rows as evicted; facts and the event log stay intact."""
        if not fact_ids:
            return
        with self._get_conn() as conn:
            placeholders = ",".join("?" for _ in fact_ids)
            conn.execute(
                f"""UPDATE cortex_fact_telemetry SET segment_id = 'staging:evicted'
                    WHERE fact_id IN ({placeholders})""",
                list(fact_ids),
            )

    def get_fact(self, fact_id: str) -> dict[str, Any] | None:
        with self._get_conn() as conn:
            row = conn.execute(
                """SELECT f.*, t.tier, t.time_added, t.last_accessed, t.num_recalled,
                          t.salience_score, t.corroboration_count, t.vector_version, t.segment_id
                   FROM cortex_facts f
                   JOIN cortex_fact_telemetry t ON t.fact_id = f.fact_id
                   WHERE f.fact_id = ?""",
                (fact_id,),
            ).fetchone()
            return dict(row) if row else None

    def verify_namespace_chain(self, namespace: str) -> dict[str, Any]:
        """Verify append-only 0x02 event hash chain and StateSMT root for a namespace."""
        with self._get_conn() as conn:
            ns_row = conn.execute(
                "SELECT * FROM cortex_namespaces WHERE namespace = ?",
                (namespace,),
            ).fetchone()
            if ns_row is None:
                return {"valid": False, "error": f"Namespace '{namespace}' not found"}

            events = conn.execute(
                "SELECT * FROM cortex_event_log WHERE namespace = ? ORDER BY seq ASC",
                (namespace,),
            ).fetchall()

            expected_prev = GENESIS_HASH_V2
            for idx, ev in enumerate(events, start=1):
                if int(ev["seq"]) != idx:
                    return {"valid": False, "error": f"Sequence gap at seq={ev['seq']} (expected {idx})"}
                if str(ev["prev_event_hash"]) != expected_prev:
                    return {"valid": False, "error": f"Broken prev_event_hash at seq={idx}"}

                header = {
                    "seq": int(ev["seq"]),
                    "namespace": str(ev["namespace"]),
                    "op": str(ev["op"]),
                    "fact_id": str(ev["fact_id"]),
                    "target_fact_id": ev["target_fact_id"],
                    "valid_from": int(ev["valid_from"]),
                    "valid_to": ev["valid_to"],
                    "tx_from": int(ev["tx_from"]),
                    "tx_to": ev["tx_to"],
                    "payload_commitment": str(ev["payload_commitment"]),
                    "policy_trace_hash": str(ev["policy_trace_hash"]),
                    "prev_event_hash": str(ev["prev_event_hash"]),
                    "actor_id": ev["actor_id"],
                    "purpose_tag": ev["purpose_tag"],
                }
                recomputed = hash_event_header(header)
                if recomputed != str(ev["event_hash"]):
                    return {"valid": False, "error": f"Event hash mismatch at seq={idx}"}
                expected_prev = recomputed

            if expected_prev != str(ns_row["chain_head_hash"]):
                return {"valid": False, "error": "Namespace chain_head_hash mismatch"}

            smt_root = IncrementalStateSMT.get_root(conn, namespace)
            if smt_root != str(ns_row["merkle_state_root"]):
                return {"valid": False, "error": "Namespace merkle_state_root mismatch"}

            return {
                "valid": True,
                "namespace": namespace,
                "event_count": len(events),
                "chain_head_hash": expected_prev,
                "merkle_state_root": smt_root,
            }
