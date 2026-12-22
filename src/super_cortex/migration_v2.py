"""Idempotent V1 -> V2 migration bridge for Super-Cortex Dual-Plane Bitemporal Ledger."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from .bitemporal_store import BitemporalLedger
from .crypto_v2 import compute_fact_id
from .store import ProvenanceStore

if TYPE_CHECKING:
    from .mongo.bitemporal import MongoBitemporalLedger
    from .mongo.store import MongoStore

_EPISODIC_CLASSES = frozenset({"fact", "decision", "rule"})


def _iso_to_epoch_ms(ts: str | None) -> int:
    if not ts:
        return 0
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except (ValueError, TypeError):
        return 0


def migrate_v1_to_v2(
    store: ProvenanceStore | MongoStore,
    ledger: BitemporalLedger | MongoBitemporalLedger | None = None,
) -> dict[str, Any]:
    """Deterministically backfill v1 `memories` and `relations` into v2 `cortex_facts` + `StateSMT`.

    Fully idempotent: facts whose deterministic `fact_id` already exists in `cortex_facts`
    are skipped without appending duplicate events or altering the hash chain.

    ``store`` and ``ledger`` may be either backend: the v1 rows are read through the
    store's plain-row API and the v2 facts are written through the ledger's public
    methods, so the same migration runs SQLite -> SQLite, MongoDB -> MongoDB, or
    across (for example SQLite v1 rows into an Atlas v2 ledger).
    """
    if ledger is None:
        db_path = getattr(store, "db_path", None)
        if db_path is None:
            raise ValueError("ledger is required when the store has no SQLite db_path")
        ledger = BitemporalLedger(db_path)

    memories_migrated = 0
    memories_skipped = 0
    relations_migrated = 0
    relations_skipped = 0
    touched_namespaces: set[str] = set()

    memory_rows = store.iter_memory_rows(exclude_lifecycle=(), order="created_asc")
    relation_rows = store.iter_relation_rows(order="created_asc")

    for row in memory_rows:
        namespace = str(row["namespace"] or "shared")
        mem_id = str(row["id"])
        epistemic_class = str(row["epistemic_class"] or "fact").lower()
        tier = "EPISODIC" if epistemic_class in _EPISODIC_CLASSES else "STAGING"
        salience = 0.75 if tier == "EPISODIC" else 0.40
        ts_ms = _iso_to_epoch_ms(row["created_at"])

        subject_id = f"memory:{mem_id}"
        predicate = f"epistemic:{epistemic_class}"
        object_id = str(row["content_hash"] or mem_id)

        expected_fact_id = compute_fact_id(namespace, subject_id, predicate, object_id, ts_ms, ts_ms)
        if ledger.get_fact(expected_fact_id) is not None:
            memories_skipped += 1
            continue

        metadata = row.get("metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}

        ledger.insert_fact(
            namespace=namespace,
            subject_id=subject_id,
            predicate=predicate,
            object_id=object_id,
            claim_data={
                "v1_memory_id": mem_id,
                "text": row["text"],
                "epistemic_class": epistemic_class,
                "lifecycle_status": row["lifecycle_status"],
                "metadata": metadata,
            },
            valid_from=ts_ms,
            tx_from=ts_ms,
            extractor_version="v1-migration-bridge",
            source_doc_hash=str(row["content_hash"] or ""),
            tier=tier,
            salience_score=salience,
            actor_id="migration:v1-to-v2",
            purpose_tag="v1_backfill",
        )
        memories_migrated += 1
        touched_namespaces.add(namespace)

    for row in relation_rows:
        namespace = "shared"
        ts_ms = _iso_to_epoch_ms(row["created_at"])
        subject_id = str(row["subject"])
        predicate = str(row["predicate"])
        object_id = str(row["object"])

        expected_fact_id = compute_fact_id(namespace, subject_id, predicate, object_id, ts_ms, ts_ms)
        if ledger.get_fact(expected_fact_id) is not None:
            relations_skipped += 1
            continue

        evidence = row.get("evidence_links") or []
        if not isinstance(evidence, list):
            evidence = []

        confidence = float(row["confidence"] if row["confidence"] is not None else 0.8)
        ledger.insert_fact(
            namespace=namespace,
            subject_id=subject_id,
            predicate=predicate,
            object_id=object_id,
            claim_data={
                "v1_relation_id": row["relation_id"],
                "confidence": confidence,
                "evidence_links": evidence,
            },
            valid_from=ts_ms,
            tx_from=ts_ms,
            extractor_version="v1-migration-bridge",
            source_doc_hash=str(row["relation_id"]),
            tier="EPISODIC",
            salience_score=max(0.0, min(1.0, confidence)),
            actor_id="migration:v1-to-v2",
            purpose_tag="v1_relation_backfill",
        )
        relations_migrated += 1
        touched_namespaces.add(namespace)

    return {
        "memories_migrated": memories_migrated,
        "memories_skipped": memories_skipped,
        "relations_migrated": relations_migrated,
        "relations_skipped": relations_skipped,
        "namespaces": sorted(touched_namespaces),
    }
