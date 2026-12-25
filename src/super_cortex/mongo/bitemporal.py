"""MongoDB-backed core of the v2 bitemporal ledger.

First slice of the ``BitemporalLedger`` port: namespaces, the append-only
event chain, fact insertion and chain verification. Supersede, TruthGate,
vector tombstones and the promotion gate follow in later batches.

Writes that must be atomic use MongoDB transactions when the deployment
supports them (Atlas replica sets); contract tests under mongomock run the
same code without a session. A transaction can still abort with a
``TransientTransactionError`` under contention - callers may retry.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import secrets
import time
from contextlib import contextmanager
from typing import Any, Iterator

from pymongo.errors import DuplicateKeyError

from ..crypto_v2 import (
    EMPTY_SMT_ROOT_HEX,
    IncrementalStateSMT,
    canonical_json_bytes,
    compute_fact_id,
    compute_salted_payload_commitment,
    hash_event_header,
)
from ..models import utc_now_iso
from ..ledger_policy import PROMOTION_POLICY_VERSION, LedgerPolicyError, LegalHoldViolationError
from .schema import SCHEMA_VERSION
from .smt import MongoSMTNodeStore

GENESIS_HASH_V2 = "0" * 64

_SESSION_METHODS = frozenset({
    "aggregate", "bulk_write", "count_documents", "delete_many", "delete_one",
    "find", "find_one", "insert_one", "replace_one", "update_many", "update_one",
})


class _SessionScoped:
    """A collection that injects the active session into every operation."""

    def __init__(self, collection: Any, session: Any) -> None:
        self._collection = collection
        self._session = session

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._collection, name)
        if self._session is None or name not in _SESSION_METHODS:
            return attribute
        return functools.partial(attribute, session=self._session)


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


class MongoBitemporalLedger:
    """Dual-plane bitemporal ledger on MongoDB (namespaces, events, inserts)."""

    def __init__(
        self,
        db: Any,
        *,
        tenant_id: str,
        transactional: bool | None = None,
    ) -> None:
        tenant = (tenant_id or "").strip()
        if not tenant:
            raise ValueError("tenant_id is required")
        self._db = db
        self._tenant_id = tenant
        self._namespaces = db["ledger_namespaces"]
        self._events = db["ledger_events"]
        self._facts = db["ledger_facts"]
        self._telemetry = db["ledger_fact_telemetry"]
        self._vector_tombstones = db["ledger_vector_tombstones"]
        self._legal_holds = db["ledger_legal_holds"]
        self._smt = db["smt_nodes"]
        client = getattr(db, "client", None)
        if transactional is None:
            transactional = client is not None and hasattr(client, "start_session")
        self._client = client if transactional else None

    # -- session plumbing ----------------------------------------------------------------

    @staticmethod
    def _scoped(collection: Any, session: Any) -> Any:
        return _SessionScoped(collection, session)

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        if self._client is None:
            yield None
            return
        try:
            session = self._client.start_session()
            transaction = session.start_transaction()
            transaction.__enter__()
        except NotImplementedError:
            # Drivers without session support (mongomock) run without one;
            # the contract tests still exercise every query and write.
            yield None
            return
        try:
            yield session
        finally:
            try:
                transaction.__exit__(None, None, None)
            finally:
                session.close()

    def _namespace_filter(self, namespace: str) -> dict[str, Any]:
        return {"tenant_id": self._tenant_id, "namespace_id": namespace}

    def _fact_filter(self, fact_id: str) -> dict[str, Any]:
        return {"tenant_id": self._tenant_id, "fact_id": fact_id}

    @staticmethod
    def _namespace_dict(document: dict[str, Any]) -> dict[str, Any]:
        return {
            "namespace": document["namespace_id"],
            "chain_head_hash": document["chain_head_hash"],
            "merkle_state_root": document["merkle_state_root"],
            "chain_seq": int(document["chain_seq"]),
            "checkpoint_pubkey": document.get("checkpoint_pubkey"),
            "updated_at_tx": int(document["updated_at_tx"]),
        }

    # -- namespaces ----------------------------------------------------------------------

    def _ensure_namespace_tx(
        self,
        namespaces: Any,
        namespace: str,
        tx_time: int,
        checkpoint_pubkey: str | None = None,
    ) -> dict[str, Any]:
        document = namespaces.find_one(self._namespace_filter(namespace), {"_id": 0})
        if document is not None:
            return self._namespace_dict(document)
        created = {
            "tenant_id": self._tenant_id,
            "namespace_id": namespace,
            "chain_head_hash": GENESIS_HASH_V2,
            "merkle_state_root": EMPTY_SMT_ROOT_HEX,
            "chain_seq": 0,
            "checkpoint_pubkey": checkpoint_pubkey,
            "updated_at_tx": int(tx_time),
            "schema_version": SCHEMA_VERSION,
            "created_at": utc_now_iso(),
        }
        try:
            namespaces.insert_one(created)
        except DuplicateKeyError:
            document = namespaces.find_one(self._namespace_filter(namespace), {"_id": 0})
            return self._namespace_dict(document)
        return self._namespace_dict(created)

    def ensure_namespace(self, namespace: str, tx_time: int = 0) -> dict[str, Any]:
        with self._transaction() as session:
            return self._ensure_namespace_tx(
                self._scoped(self._namespaces, session), namespace, tx_time
            )

    def get_namespace_state(self, namespace: str) -> dict[str, Any] | None:
        document = self._namespaces.find_one(self._namespace_filter(namespace), {"_id": 0})
        return self._namespace_dict(document) if document else None

    # -- event chain ---------------------------------------------------------------------

    def _append_event_tx(
        self,
        session: Any,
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
        namespaces = self._scoped(self._namespaces, session)
        events = self._scoped(self._events, session)
        ns_state = self._ensure_namespace_tx(namespaces, namespace, tx_from)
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
        events.insert_one({
            "tenant_id": self._tenant_id,
            "namespace_id": namespace,
            "seq": next_seq,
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
            "event_hash": event_hash,
            "actor_id": actor_id,
            "purpose_tag": purpose_tag,
            "schema_version": SCHEMA_VERSION,
            "created_at": utc_now_iso(),
        })
        return next_seq, event_hash

    # -- facts ---------------------------------------------------------------------------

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
        """Insert an epistemic claim into the committed plane plus telemetry."""
        fact_id = compute_fact_id(namespace, subject_id, predicate, object_id, valid_from, tx_from)
        salt_bytes = secrets.token_bytes(32)
        salt_hex = salt_bytes.hex()
        canonical_claim = canonical_json_bytes(claim_data).decode("utf-8")
        payload_commitment = compute_salted_payload_commitment(salt_bytes, claim_data)
        now_ms = int(time.time() * 1000)
        now_iso = utc_now_iso()

        with self._transaction() as session:
            facts = self._scoped(self._facts, session)
            telemetry = self._scoped(self._telemetry, session)
            namespaces = self._scoped(self._namespaces, session)

            seq, event_hash = self._append_event_tx(
                session,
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
            facts.insert_one({
                "tenant_id": self._tenant_id,
                "namespace_id": namespace,
                "fact_id": fact_id,
                "subject_id": subject_id,
                "predicate": predicate,
                "object_id": object_id,
                "claim_json": canonical_claim,
                "salt_hex": salt_hex,
                "payload_commitment": payload_commitment,
                "extractor_version": extractor_version,
                "source_doc_hash": source_doc_hash,
                "status": "ACTIVE",
                "superseded_by_id": None,
                "valid_from": valid_from,
                "valid_to": valid_to,
                "tx_from": tx_from,
                "tx_to": None,
                "created_event_seq": seq,
                "updated_event_seq": seq,
                "schema_version": SCHEMA_VERSION,
                "created_at": now_iso,
            })
            telemetry.insert_one({
                "tenant_id": self._tenant_id,
                "namespace_id": namespace,
                "fact_id": fact_id,
                "tier": tier,
                "time_added": tx_from,
                "last_accessed": None,
                "num_recalled": 0,
                "salience_score": salience_score,
                "corroboration_count": corroboration_count,
                "vector_version": 1,
                "segment_id": None,
                "updated_at_ms": now_ms,
                "schema_version": SCHEMA_VERSION,
                "created_at": now_iso,
            })
            new_root = IncrementalStateSMT.update_leaf_from(
                MongoSMTNodeStore(
                    self._scoped(self._smt, session), tenant_id=self._tenant_id
                ),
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
            namespaces.update_one(
                self._namespace_filter(namespace),
                {
                    "$set": {
                        "chain_head_hash": event_hash,
                        "merkle_state_root": new_root,
                        "chain_seq": seq,
                        "updated_at_tx": tx_from,
                    }
                },
            )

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

    @staticmethod
    def _fact_row(fact: dict[str, Any], telemetry: dict[str, Any]) -> dict[str, Any]:
        """The SQLite ``SELECT f.*, t....`` row shape."""
        return {
            "fact_id": fact["fact_id"],
            "namespace": fact["namespace_id"],
            "subject_id": fact["subject_id"],
            "predicate": fact["predicate"],
            "object_id": fact["object_id"],
            "claim_json": fact.get("claim_json"),
            "salt_hex": fact.get("salt_hex"),
            "payload_commitment": fact["payload_commitment"],
            "extractor_version": fact["extractor_version"],
            "source_doc_hash": fact["source_doc_hash"],
            "status": fact["status"],
            "superseded_by_id": fact.get("superseded_by_id"),
            "valid_from": fact["valid_from"],
            "valid_to": fact.get("valid_to"),
            "tx_from": fact["tx_from"],
            "tx_to": fact.get("tx_to"),
            "created_event_seq": fact["created_event_seq"],
            "updated_event_seq": fact["updated_event_seq"],
            "tier": telemetry.get("tier"),
            "time_added": telemetry.get("time_added"),
            "last_accessed": telemetry.get("last_accessed"),
            "num_recalled": telemetry.get("num_recalled"),
            "salience_score": telemetry.get("salience_score"),
            "corroboration_count": telemetry.get("corroboration_count"),
            "vector_version": telemetry.get("vector_version"),
            "segment_id": telemetry.get("segment_id"),
        }

    def get_fact(self, fact_id: str) -> dict[str, Any] | None:
        fact = self._facts.find_one(self._fact_filter(fact_id), {"_id": 0})
        if fact is None:
            return None
        telemetry = self._telemetry.find_one(self._fact_filter(fact_id), {"_id": 0}) or {}
        return self._fact_row(fact, telemetry)

    # -- verification --------------------------------------------------------------------

    def verify_namespace_chain(self, namespace: str) -> dict[str, Any]:
        """Verify the append-only 0x02 event chain and StateSMT root of a namespace."""
        ns_document = self._namespaces.find_one(self._namespace_filter(namespace), {"_id": 0})
        if ns_document is None:
            return {"valid": False, "error": f"Namespace '{namespace}' not found"}

        events = list(
            self._events.find(self._namespace_filter(namespace), {"_id": 0}).sort("seq", 1)
        )
        expected_prev = GENESIS_HASH_V2
        for idx, ev in enumerate(events, start=1):
            if int(ev["seq"]) != idx:
                return {"valid": False, "error": f"Sequence gap at seq={ev['seq']} (expected {idx})"}
            if str(ev["prev_event_hash"]) != expected_prev:
                return {"valid": False, "error": f"Broken prev_event_hash at seq={idx}"}

            header = {
                "seq": int(ev["seq"]),
                "namespace": str(ev["namespace_id"]),
                "op": str(ev["op"]),
                "fact_id": str(ev["fact_id"]),
                "target_fact_id": ev.get("target_fact_id"),
                "valid_from": int(ev["valid_from"]),
                "valid_to": ev.get("valid_to"),
                "tx_from": int(ev["tx_from"]),
                "tx_to": ev.get("tx_to"),
                "payload_commitment": str(ev["payload_commitment"]),
                "policy_trace_hash": str(ev["policy_trace_hash"]),
                "prev_event_hash": str(ev["prev_event_hash"]),
                "actor_id": ev.get("actor_id"),
                "purpose_tag": ev.get("purpose_tag"),
            }
            recomputed = hash_event_header(header)
            if recomputed != str(ev["event_hash"]):
                return {"valid": False, "error": f"Event hash mismatch at seq={idx}"}
            expected_prev = recomputed

        if expected_prev != str(ns_document["chain_head_hash"]):
            return {"valid": False, "error": "Namespace chain_head_hash mismatch"}

        smt_root = IncrementalStateSMT.get_root_from(
            MongoSMTNodeStore(self._smt, tenant_id=self._tenant_id), namespace
        )
        if smt_root != str(ns_document["merkle_state_root"]):
            return {"valid": False, "error": "Namespace merkle_state_root mismatch"}

        return {
            "valid": True,
            "namespace": namespace,
            "event_count": len(events),
            "chain_head_hash": expected_prev,
            "merkle_state_root": smt_root,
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
        """Close the target fact bitemporally, insert its replacement and tombstone its vector."""
        now_ms = int(time.time() * 1000)
        now_iso = utc_now_iso()

        with self._transaction() as session:
            facts = self._scoped(self._facts, session)
            telemetry = self._scoped(self._telemetry, session)
            tombstones = self._scoped(self._vector_tombstones, session)
            namespaces = self._scoped(self._namespaces, session)

            old_fact = facts.find_one(
                {**self._fact_filter(target_fact_id), "namespace_id": namespace}, {"_id": 0}
            )
            old_telemetry = (
                telemetry.find_one(self._fact_filter(target_fact_id), {"_id": 0}) or {}
            )
            if old_fact is None:
                raise ValueError(
                    f"Target fact '{target_fact_id}' not found in namespace '{namespace}'"
                )
            if old_fact["status"] == "TOMBSTONED":
                raise ValueError(f"Cannot supersede TOMBSTONED fact '{target_fact_id}'")

            eff_sub = subject_id or str(old_fact["subject_id"])
            eff_pred = predicate or str(old_fact["predicate"])
            eff_obj = object_id or str(old_fact["object_id"])
            eff_tier = tier or str(old_telemetry.get("tier"))
            eff_salience = (
                salience_score
                if salience_score is not None
                else float(old_telemetry.get("salience_score") or 0.0)
            )

            new_fact_id = compute_fact_id(
                namespace, eff_sub, eff_pred, eff_obj, valid_from, tx_time
            )
            salt_bytes = secrets.token_bytes(32)
            salt_hex = salt_bytes.hex()
            canonical_claim = canonical_json_bytes(new_claim_data).decode("utf-8")
            payload_commitment = compute_salted_payload_commitment(salt_bytes, new_claim_data)

            seq, event_hash = self._append_event_tx(
                session,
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

            old_valid_to = (
                old_fact["valid_to"] if old_fact.get("valid_to") is not None else valid_from
            )
            facts.update_one(
                self._fact_filter(target_fact_id),
                {
                    "$set": {
                        "status": "SUPERSEDED",
                        "superseded_by_id": new_fact_id,
                        "valid_to": old_valid_to,
                        "tx_to": tx_time,
                        "updated_event_seq": seq,
                    }
                },
            )
            facts.insert_one({
                "tenant_id": self._tenant_id,
                "namespace_id": namespace,
                "fact_id": new_fact_id,
                "subject_id": eff_sub,
                "predicate": eff_pred,
                "object_id": eff_obj,
                "claim_json": canonical_claim,
                "salt_hex": salt_hex,
                "payload_commitment": payload_commitment,
                "extractor_version": extractor_version,
                "source_doc_hash": source_doc_hash or str(old_fact["source_doc_hash"]),
                "status": "ACTIVE",
                "superseded_by_id": None,
                "valid_from": valid_from,
                "valid_to": None,
                "tx_from": tx_time,
                "tx_to": None,
                "created_event_seq": seq,
                "updated_event_seq": seq,
                "schema_version": SCHEMA_VERSION,
                "created_at": now_iso,
            })
            telemetry.insert_one({
                "tenant_id": self._tenant_id,
                "namespace_id": namespace,
                "fact_id": new_fact_id,
                "tier": eff_tier,
                "time_added": tx_time,
                "last_accessed": None,
                "num_recalled": 0,
                "salience_score": eff_salience,
                "corroboration_count": 0,
                "vector_version": 1,
                "segment_id": None,
                "updated_at_ms": now_ms,
                "schema_version": SCHEMA_VERSION,
                "created_at": now_iso,
            })

            # Monotonic vector tombstone for the superseded fact.
            old_version = int(old_telemetry.get("vector_version") or 1)
            tombstones.update_one(
                {
                    "tenant_id": self._tenant_id,
                    "namespace_id": namespace,
                    "fact_id": target_fact_id,
                },
                {
                    "$max": {"obsolete_up_to_ver": old_version},
                    "$set": {"recorded_at_tx": tx_time},
                    "$setOnInsert": {
                        "purge_all_versions": 0,
                        "schema_version": SCHEMA_VERSION,
                        "created_at": now_iso,
                    },
                },
                upsert=True,
            )

            # Update both SMT leaves: the closed one first, then the new one.
            IncrementalStateSMT.update_leaf_from(
                MongoSMTNodeStore(
                    self._scoped(self._smt, session), tenant_id=self._tenant_id
                ),
                namespace,
                target_fact_id,
                _smt_leaf_payload(
                    fact_id=target_fact_id,
                    status="SUPERSEDED",
                    payload_commitment=str(old_fact["payload_commitment"]),
                    valid_from=int(old_fact["valid_from"]),
                    valid_to=old_valid_to,
                    tx_from=int(old_fact["tx_from"]),
                    tx_to=tx_time,
                    event_seq=seq,
                ),
            )
            new_root = IncrementalStateSMT.update_leaf_from(
                MongoSMTNodeStore(
                    self._scoped(self._smt, session), tenant_id=self._tenant_id
                ),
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
            namespaces.update_one(
                self._namespace_filter(namespace),
                {
                    "$set": {
                        "chain_head_hash": event_hash,
                        "merkle_state_root": new_root,
                        "chain_seq": seq,
                        "updated_at_tx": tx_time,
                    }
                },
            )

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

    def query_truth_gate(
        self,
        namespace: str,
        *,
        valid_time: int,
        tx_time: int,
        tiers: list[str] | None = None,
        include_superseded_as_of_tx: bool = True,
    ) -> list[dict[str, Any]]:
        """Strict bitemporal TruthGate filtering, same semantics as SQLite.

        With ``include_superseded_as_of_tx`` a fact superseded after
        ``tx_time`` is still valid at that point in time, unless tombstoned.
        """
        query: dict[str, Any] = {
            "tenant_id": self._tenant_id,
            "namespace_id": namespace,
            "status": (
                {"$ne": "TOMBSTONED"} if include_superseded_as_of_tx else "ACTIVE"
            ),
            "valid_from": {"$lte": valid_time},
            "tx_from": {"$lte": tx_time},
            "$and": [
                {"$or": [{"valid_to": None}, {"valid_to": {"$gt": valid_time}}]},
                {"$or": [{"tx_to": None}, {"tx_to": {"$gt": tx_time}}]},
            ],
        }
        rows: list[dict[str, Any]] = []
        for fact in self._facts.find(query, {"_id": 0}).sort("fact_id", 1):
            telemetry = self._telemetry.find_one(
                self._fact_filter(fact["fact_id"]), {"_id": 0}
            )
            if telemetry is None:  # the SQL query inner-joins telemetry
                continue
            if tiers and telemetry.get("tier") not in tiers:
                continue
            rows.append(self._fact_row(fact, telemetry))
        return rows

    def touch_telemetry(self, fact_ids: list[str], accessed_at: int) -> None:
        """Mutate only the operational telemetry plane, like SQLite."""
        if not fact_ids:
            return
        now_ms = int(time.time() * 1000)
        self._telemetry.update_many(
            {"tenant_id": self._tenant_id, "fact_id": {"$in": list(fact_ids)}},
            {
                "$set": {"last_accessed": accessed_at, "updated_at_ms": now_ms},
                "$inc": {"num_recalled": 1},
            },
        )

    # -- working-memory helpers (Zep temporal edges + STAGING ring) -----------------------

    def find_active_edge(
        self,
        namespace: str,
        *,
        subject_id: str,
        predicate: str,
        exclude_object_id: str,
    ) -> dict[str, Any] | None:
        """Latest ACTIVE fact for ``(subject, predicate)`` whose object differs."""
        fact = self._facts.find_one(
            {
                "tenant_id": self._tenant_id,
                "namespace_id": namespace,
                "status": "ACTIVE",
                "subject_id": subject_id,
                "predicate": predicate,
                "object_id": {"$ne": exclude_object_id},
            },
            {"_id": 0},
            sort=[("tx_from", -1)],
        )
        if fact is None:
            return None
        telemetry = self._telemetry.find_one(self._fact_filter(fact["fact_id"]), {"_id": 0}) or {}
        return self._fact_row(fact, telemetry)

    def increment_corroboration(self, fact_id: str) -> None:
        """Bump the telemetry corroboration counter for ``fact_id``."""
        self._telemetry.update_one(self._fact_filter(fact_id), {"$inc": {"corroboration_count": 1}})

    def list_staging_facts(self, namespace: str) -> list[dict[str, Any]]:
        """ACTIVE facts in the STAGING tier that have not been evicted."""
        telemetry_docs = list(
            self._telemetry.find(
                {
                    "tenant_id": self._tenant_id,
                    "namespace_id": namespace,
                    "tier": "STAGING",
                    "segment_id": {"$ne": "staging:evicted"},
                },
                {"_id": 0},
            )
        )
        if not telemetry_docs:
            return []
        fact_ids = [doc["fact_id"] for doc in telemetry_docs]
        facts = {
            fact["fact_id"]: fact
            for fact in self._facts.find(
                {
                    "tenant_id": self._tenant_id,
                    "fact_id": {"$in": fact_ids},
                    "status": "ACTIVE",
                },
                {"_id": 0},
            )
        }
        rows = []
        for telemetry in telemetry_docs:
            fact = facts.get(telemetry["fact_id"])
            if fact is None:
                continue
            rows.append(
                {
                    "fact_id": fact["fact_id"],
                    "namespace": fact["namespace_id"],
                    "subject_id": fact["subject_id"],
                    "predicate": fact["predicate"],
                    "object_id": fact["object_id"],
                    "tier": telemetry.get("tier"),
                    "time_added": telemetry.get("time_added"),
                    "last_accessed": telemetry.get("last_accessed"),
                    "num_recalled": telemetry.get("num_recalled"),
                    "salience_score": telemetry.get("salience_score"),
                    "segment_id": telemetry.get("segment_id"),
                }
            )
        return rows

    def evict_staging_facts(self, fact_ids: list[str]) -> None:
        """Mark staging telemetry rows as evicted; facts and the event log stay intact."""
        if not fact_ids:
            return
        self._telemetry.update_many(
            {"tenant_id": self._tenant_id, "fact_id": {"$in": list(fact_ids)}},
            {"$set": {"segment_id": "staging:evicted"}},
        )

    # -- strata snapshot -----------------------------------------------------------------

    def strata_rows(
        self,
        *,
        namespace: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """Raw rows for the v2 strata snapshot: namespaces, tier/status counts, bounds."""

        def namespace_filter() -> dict[str, Any]:
            query: dict[str, Any] = {"tenant_id": self._tenant_id}
            if namespace:
                query["namespace_id"] = namespace
            if tenant_id:
                query["$or"] = [
                    {"namespace_id": tenant_id},
                    {"namespace_id": {"$regex": f"^tenant:{re.escape(tenant_id)}:"}},
                ]
            return query

        namespaces = [
            self._namespace_dict(document)
            for document in self._namespaces.find(namespace_filter(), {"_id": 0}).sort(
                "namespace_id", 1
            )
        ]
        tier_rows = [
            {"tier": row["_id"]["tier"], "status": row["_id"]["status"], "cnt": int(row["cnt"])}
            for row in self._facts.aggregate(
                [
                    {"$match": namespace_filter()},
                    {
                        "$lookup": {
                            "from": "ledger_fact_telemetry",
                            "localField": "fact_id",
                            "foreignField": "fact_id",
                            "as": "telemetry",
                        }
                    },
                    {"$unwind": "$telemetry"},
                    {"$match": {"telemetry.tenant_id": self._tenant_id}},
                    {
                        "$group": {
                            "_id": {"tier": "$telemetry.tier", "status": "$status"},
                            "cnt": {"$sum": 1},
                        }
                    },
                ]
            )
        ]
        bounds = next(
            iter(
                self._facts.aggregate(
                    [
                        {"$match": namespace_filter()},
                        {
                            "$group": {
                                "_id": None,
                                "min_v": {"$min": "$valid_from"},
                                "max_v": {"$max": "$valid_from"},
                                "min_tx": {"$min": "$tx_from"},
                                "max_tx": {"$max": "$tx_from"},
                            }
                        },
                    ]
                )
            ),
            None,
        )
        return {
            "namespaces": namespaces,
            "tier_rows": tier_rows,
            "bounds": (
                {
                    "min_v": bounds["min_v"],
                    "max_v": bounds["max_v"],
                    "min_tx": bounds["min_tx"],
                    "max_tx": bounds["max_tx"],
                }
                if bounds is not None
                else {"min_v": None, "max_v": None, "min_tx": None, "max_tx": None}
            ),
        }

    # -- legal holds ---------------------------------------------------------------------

    @staticmethod
    def _legal_hold_row(document: dict[str, Any]) -> dict[str, Any]:
        """The SQLite ``SELECT * FROM cortex_legal_holds`` row shape."""
        return {
            "hold_id": document["hold_id"],
            "namespace": document["namespace_id"],
            "reason": document["reason"],
            "placed_at_tx": document["placed_at_tx"],
            "expires_at_tx": document.get("expires_at_tx"),
            "released_at_tx": document.get("released_at_tx"),
            "scope_fact_ids": document.get("scope_fact_ids"),
        }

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
        import uuid

        hid = hold_id or f"hold_{uuid.uuid4().hex[:12]}"
        scope = sorted(set(scope_fact_ids)) if scope_fact_ids is not None else None
        with self._transaction() as session:
            namespaces = self._scoped(self._namespaces, session)
            holds = self._scoped(self._legal_holds, session)
            self._ensure_namespace_tx(namespaces, namespace, tx_time)
            holds.insert_one({
                "tenant_id": self._tenant_id,
                "namespace_id": namespace,
                "hold_id": hid,
                "reason": reason,
                "placed_at_tx": tx_time,
                "expires_at_tx": expires_at_tx,
                "released_at_tx": None,
                "scope_fact_ids": scope,
                "schema_version": SCHEMA_VERSION,
                "created_at": utc_now_iso(),
            })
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
        with self._transaction() as session:
            holds = self._scoped(self._legal_holds, session)
            document = holds.find_one(
                {"tenant_id": self._tenant_id, "hold_id": hold_id}, {"_id": 0}
            )
            if document is None:
                raise KeyError(f"legal hold not found: {hold_id}")
            holds.update_one(
                {"tenant_id": self._tenant_id, "hold_id": hold_id},
                {"$set": {"released_at_tx": tx_time, "updated_at": utc_now_iso()}},
            )
        return {
            "hold_id": hold_id,
            "namespace": str(document["namespace_id"]),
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
        query: dict[str, Any] = {"tenant_id": self._tenant_id}
        if namespace is not None:
            query["namespace_id"] = namespace
        if active_only:
            query["released_at_tx"] = None
            if tx_time is not None:
                query["$or"] = [
                    {"expires_at_tx": None},
                    {"expires_at_tx": {"$gt": tx_time}},
                ]
        cursor = self._legal_holds.find(query, {"_id": 0}).sort(
            [("placed_at_tx", 1), ("hold_id", 1)]
        )
        return [self._legal_hold_row(document) for document in cursor]

    # -- promotion gate ------------------------------------------------------------------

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

        with self._transaction() as session:
            facts = self._scoped(self._facts, session)
            telemetry = self._scoped(self._telemetry, session)
            namespaces = self._scoped(self._namespaces, session)

            fact = facts.find_one(
                {**self._fact_filter(fact_id), "namespace_id": namespace}, {"_id": 0}
            )
            telemetry_row = (
                telemetry.find_one(self._fact_filter(fact_id), {"_id": 0}) or {}
            )
            if fact is None:
                raise KeyError(f"fact not found: {fact_id}")
            if fact["status"] != "ACTIVE":
                raise LedgerPolicyError(
                    f"cannot promote non-ACTIVE fact (status={fact['status']})"
                )

            current_tier = str(telemetry_row.get("tier"))
            salience = float(telemetry_row.get("salience_score") or 0.0)
            corroboration = int(telemetry_row.get("corroboration_count") or 0)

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
                session,
                namespace=namespace,
                op="PROMOTE",
                fact_id=fact_id,
                target_fact_id=fact_id,
                valid_from=int(fact["valid_from"]),
                valid_to=fact.get("valid_to"),
                tx_from=int(fact["tx_from"]),
                tx_to=fact.get("tx_to"),
                payload_commitment=str(fact["payload_commitment"]),
                policy_trace_hash=policy_trace_hash,
                actor_id=actor_id or ("human:signoff" if human_signoff else "governance:auto"),
                purpose_tag=f"promote:{current_tier}->{target_tier}",
            )

            telemetry.update_one(
                self._fact_filter(fact_id),
                {"$set": {"tier": target_tier, "updated_at_ms": now_ms}},
            )
            facts.update_one(self._fact_filter(fact_id), {"$set": {"updated_event_seq": seq}})

            new_root = IncrementalStateSMT.update_leaf_from(
                MongoSMTNodeStore(
                    self._scoped(self._smt, session), tenant_id=self._tenant_id
                ),
                namespace,
                fact_id,
                _smt_leaf_payload(
                    fact_id=fact_id,
                    status="ACTIVE",
                    payload_commitment=str(fact["payload_commitment"]),
                    valid_from=int(fact["valid_from"]),
                    valid_to=fact.get("valid_to"),
                    tx_from=int(fact["tx_from"]),
                    tx_to=fact.get("tx_to"),
                    event_seq=seq,
                ),
            )
            namespaces.update_one(
                self._namespace_filter(namespace),
                {
                    "$set": {
                        "chain_head_hash": event_hash,
                        "merkle_state_root": new_root,
                        "chain_seq": seq,
                        "updated_at_tx": tx_time,
                    }
                },
            )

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

    # -- tombstone erasure and reasoning-step verification -------------------------------

    def tombstone_fact(
        self,
        namespace: str,
        fact_id: str,
        *,
        tx_time: int,
        redaction_reason: str,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """Erase claim content and salt, preserving the commitment and SMT integrity."""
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

        now_iso = utc_now_iso()
        with self._transaction() as session:
            facts = self._scoped(self._facts, session)
            tombstones = self._scoped(self._vector_tombstones, session)
            namespaces = self._scoped(self._namespaces, session)

            fact = facts.find_one(
                {**self._fact_filter(fact_id), "namespace_id": namespace}, {"_id": 0}
            )
            if fact is None:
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
                session,
                namespace=namespace,
                op="TOMBSTONE",
                fact_id=fact_id,
                target_fact_id=fact_id,
                valid_from=int(fact["valid_from"]),
                valid_to=fact.get("valid_to"),
                tx_from=int(fact["tx_from"]),
                tx_to=tx_time,
                payload_commitment=str(fact["payload_commitment"]),
                policy_trace_hash=policy_trace_hash,
                actor_id=actor_id or "governance:erasure",
                purpose_tag=redaction_reason,
            )

            facts.update_one(
                self._fact_filter(fact_id),
                {
                    "$set": {
                        "claim_json": None,
                        "salt_hex": None,
                        "status": "TOMBSTONED",
                        "tx_to": tx_time,
                        "updated_event_seq": seq,
                    }
                },
            )

            new_root = IncrementalStateSMT.update_leaf_from(
                MongoSMTNodeStore(
                    self._scoped(self._smt, session), tenant_id=self._tenant_id
                ),
                namespace,
                fact_id,
                _smt_leaf_payload(
                    fact_id=fact_id,
                    status="TOMBSTONED",
                    payload_commitment=str(fact["payload_commitment"]),
                    valid_from=int(fact["valid_from"]),
                    valid_to=fact.get("valid_to"),
                    tx_from=int(fact["tx_from"]),
                    tx_to=tx_time,
                    event_seq=seq,
                ),
            )

            tombstones.update_one(
                {
                    "tenant_id": self._tenant_id,
                    "namespace_id": namespace,
                    "fact_id": fact_id,
                },
                {
                    "$max": {"recorded_at_tx": tx_time},
                    "$set": {"purge_all_versions": 1},
                    "$setOnInsert": {
                        "obsolete_up_to_ver": 0,
                        "schema_version": SCHEMA_VERSION,
                        "created_at": now_iso,
                    },
                },
                upsert=True,
            )

            namespaces.update_one(
                self._namespace_filter(namespace),
                {
                    "$set": {
                        "chain_head_hash": event_hash,
                        "merkle_state_root": new_root,
                        "chain_seq": seq,
                        "updated_at_tx": tx_time,
                    }
                },
            )

        return {
            "fact_id": fact_id,
            "namespace": namespace,
            "status": "TOMBSTONED",
            "payload_commitment_preserved": str(fact["payload_commitment"]),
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

        event = self._events.find_one(
            {**self._namespace_filter(namespace), "seq": event_seq}, {"_id": 0}
        )
        if event is None:
            return {
                "verified": False,
                "reason": f"event_seq {event_seq} not found in namespace {namespace!r}",
                "namespace": namespace,
                "trajectory_id": trajectory_id,
                "step_index": step_index,
                "event_seq": event_seq,
            }

        fact_id = str(event["fact_id"])
        fact = self._facts.find_one(
            {**self._fact_filter(fact_id), "namespace_id": namespace}, {"_id": 0}
        )
        if fact is None:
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
            status=str(fact["status"]),
            payload_commitment=str(fact["payload_commitment"]),
            valid_from=int(fact["valid_from"]),
            valid_to=fact.get("valid_to"),
            tx_from=int(fact["tx_from"]),
            tx_to=fact.get("tx_to"),
            event_seq=int(fact["updated_event_seq"]),
        )
        proof = IncrementalStateSMT.get_inclusion_proof_from(
            MongoSMTNodeStore(self._smt, tenant_id=self._tenant_id), namespace, fact_id
        )
        expected_root = str(ns_state["merkle_state_root"]) if ns_state else ""
        smt_valid = IncrementalStateSMT.verify_inclusion_proof(
            fact_id, leaf, proof, expected_root
        )

        status = str(fact["status"])
        if status == "TOMBSTONED":
            payload_valid = fact.get("claim_json") is None and fact.get("salt_hex") is None
        elif fact.get("claim_json") is None or fact.get("salt_hex") is None:
            payload_valid = False
        else:
            recomputed = compute_salted_payload_commitment(
                bytes.fromhex(str(fact["salt_hex"])),
                json.loads(str(fact["claim_json"])),
            )
            payload_valid = recomputed == str(fact["payload_commitment"])

        return {
            "verified": bool(chain_check.get("valid")) and smt_valid and payload_valid,
            "namespace": namespace,
            "trajectory_id": trajectory_id,
            "step_index": step_index,
            "event_seq": event_seq,
            "op": str(event["op"]),
            "fact_id": fact_id,
            "status": status,
            "chain_valid": bool(chain_check.get("valid")),
            "smt_valid": smt_valid,
            "payload_commitment_valid": payload_valid,
            "policy_trace_hash": str(event.get("policy_trace_hash") or ""),
            "merkle_state_root": expected_root,
        }
