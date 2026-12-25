"""One memory vocabulary across the provenance and engine storage planes."""

from __future__ import annotations

from pathlib import Path

import pytest

from super_cortex.engine import EngineStore, HashingEmbedder
from super_cortex.memory_model import (
    EPISTEMIC_CLASSES,
    LEGACY_KINDS,
    MEMORY_TYPES,
    MemoryAxes,
    epistemic_class_for_kind,
    infer_memory_type,
    legacy_kind_for_epistemic,
    normalize_kind,
)
from super_cortex.models import MemoryRecord
from support_mongo import make_engine_store
from support_mongo import make_store

NS = "test-ns"


def test_legacy_kind_maps_onto_the_canonical_eight():
    assert epistemic_class_for_kind("preference") == "belief"
    assert epistemic_class_for_kind("event") == "observation"
    assert epistemic_class_for_kind("fact") == "fact"
    assert epistemic_class_for_kind("nonsense") == "fact"
    assert set(EPISTEMIC_CLASSES) == {
        "fact", "inference", "assumption", "belief",
        "goal", "observation", "rule", "decision",
    }


def test_epistemic_class_maps_back_to_a_storable_kind():
    assert legacy_kind_for_epistemic("belief") == "preference"
    assert legacy_kind_for_epistemic("observation") == "event"
    assert legacy_kind_for_epistemic("inference") == "fact"
    assert legacy_kind_for_epistemic("unknown") == "fact"


def test_kind_normalization_is_total():
    assert normalize_kind(None) == "fact"
    assert normalize_kind(" EVENT ") == "event"
    assert normalize_kind("bogus") == "fact"


def test_memory_type_defaults_are_hints_not_equivalences():
    assert infer_memory_type(kind="rule") == "procedural"
    assert infer_memory_type(kind="event") == "episodic"
    assert infer_memory_type(kind="decision") == "episodic"
    assert infer_memory_type(kind="preference") == "semantic"
    assert infer_memory_type(kind="fact", memory_type="taxonomic") == "taxonomic"
    assert infer_memory_type(kind="fact", memory_type="bogus") == "semantic"
    assert set(MEMORY_TYPES) == {"semantic", "episodic", "procedural", "taxonomic", "thought"}


def test_axes_validate_every_value():
    MemoryAxes().validate()
    MemoryAxes(memory_type="episodic", epistemic_class="observation",
               lifecycle_status="superseded", visibility="shared").validate()
    with pytest.raises(ValueError, match="memory_type"):
        MemoryAxes(memory_type="made-up").validate()
    with pytest.raises(ValueError, match="visibility"):
        MemoryAxes(visibility="everyone").validate()


def test_axes_from_legacy_kind():
    axes = MemoryAxes.from_legacy_kind("preference")
    assert axes.epistemic_class == "belief"
    assert axes.memory_type == "semantic"
    assert axes.visibility == "private"


def test_engine_store_exposes_canonical_axes(tmp_path: Path):
    store = make_engine_store(HashingEmbedder(), namespace=NS)
    try:
        text = "Priya prefers dark roast coffee."
        store.upsert_document(NS, text, "d1", task_type="memory")
        chunk = store.chunk_for_quote(NS, "d1", text)
        memory_id = store.insert_memory(
            NS, text, [("d1", chunk, text)],
            confidence=0.9, status="latest", extractor="test", kind="preference",
        )
        record = store.get_memories([memory_id])[memory_id]
        assert record["kind"] == "preference"  # deprecated alias
        assert record["epistemicClass"] == "belief"
        assert record["memoryType"] == "semantic"
    finally:
        store.close()


def test_engine_store_accepts_epistemic_class_directly():
    store = make_engine_store(HashingEmbedder(), namespace=NS)
    try:
        text = "All servers must run Linux."
        store.upsert_document(NS, text, "d2", task_type="memory")
        chunk = store.chunk_for_quote(NS, "d2", text)
        memory_id = store.insert_memory(
            NS, text, [("d2", chunk, text)],
            confidence=0.95, status="latest", extractor="test",
            epistemic_class="rule",
        )
        record = store.get_memories([memory_id])[memory_id]
        assert record["kind"] == "rule"
        assert record["epistemicClass"] == "rule"
        assert record["memoryType"] == "procedural"
    finally:
        store.close()


def test_provenance_store_round_trips_memory_type(tmp_path: Path):
    store = make_store(namespace=NS)
    record = MemoryRecord(
        id="mem-1",
        text="The design review moved to Friday.",
        epistemic_class="observation",
        memory_type="episodic",
        content_hash="a" * 64,
        namespace=NS,
    )
    store.save_memory(record)
    assert store.get_memory("mem-1").memory_type == "episodic"

    store.update_memory_content("mem-1", memory_type="semantic")
    assert store.get_memory("mem-1").memory_type == "semantic"


def test_legacy_kinds_are_the_storage_compatibility_set():
    assert LEGACY_KINDS == ("fact", "preference", "goal", "decision", "rule", "event")
