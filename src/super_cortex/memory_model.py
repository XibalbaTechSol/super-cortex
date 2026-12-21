"""Canonical memory axes shared by the provenance and engine storage planes.

One record, five orthogonal axes:

    memory_type      shape and retrieval use
    epistemic_class  warrant for the claim
    lifecycle_status what happened to the record
    visibility       who may read it
    bitemporal       when it was true / when we knew

Memory type describes shape. It never grants authority and never widens
visibility. The vocabulary is mirrored in ``xibalba-ontology`` 0.4.0.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class MemoryType(str, Enum):
    """MongoDB-aligned long-term memory shapes."""

    SEMANTIC = "semantic"
    EPISODIC = "episodic"
    PROCEDURAL = "procedural"
    TAXONOMIC = "taxonomic"
    THOUGHT = "thought"


class EpistemicClass(str, Enum):
    """Warrant for a claim. Orthogonal to memory type."""

    FACT = "fact"
    INFERENCE = "inference"
    ASSUMPTION = "assumption"
    BELIEF = "belief"
    GOAL = "goal"
    OBSERVATION = "observation"
    RULE = "rule"
    DECISION = "decision"


class LifecycleStatus(str, Enum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    CONTRADICTED = "contradicted"
    QUARANTINED = "quarantined"
    FORGOTTEN = "forgotten"


class VisibilityScope(str, Enum):
    """Ordered containment ladder. Private is the default."""

    PRIVATE = "private"
    NAMESPACE = "namespace"
    TENANT = "tenant"
    SHARED = "shared"
    PUBLIC = "public"


MEMORY_TYPES: tuple[str, ...] = tuple(t.value for t in MemoryType)
EPISTEMIC_CLASSES: tuple[str, ...] = tuple(e.value for e in EpistemicClass)
LIFECYCLE_STATUSES: tuple[str, ...] = tuple(s.value for s in LifecycleStatus)
VISIBILITY_SCOPES: tuple[str, ...] = tuple(v.value for v in VisibilityScope)

#: The engine's historical ``kind`` enum. Deprecated as an API surface; kept
#: as a storage-compatible alias so existing rows and extractor prompts work.
LEGACY_KIND_TO_EPISTEMIC: dict[str, str] = {
    "fact": EpistemicClass.FACT.value,
    "preference": EpistemicClass.BELIEF.value,
    "goal": EpistemicClass.GOAL.value,
    "decision": EpistemicClass.DECISION.value,
    "rule": EpistemicClass.RULE.value,
    "event": EpistemicClass.OBSERVATION.value,
}

LEGACY_KINDS: tuple[str, ...] = tuple(LEGACY_KIND_TO_EPISTEMIC)

_EPISTEMIC_TO_LEGACY_KIND: dict[str, str] = {
    EpistemicClass.FACT.value: "fact",
    EpistemicClass.INFERENCE.value: "fact",
    EpistemicClass.ASSUMPTION.value: "fact",
    EpistemicClass.BELIEF.value: "preference",
    EpistemicClass.GOAL.value: "goal",
    EpistemicClass.OBSERVATION.value: "event",
    EpistemicClass.RULE.value: "rule",
    EpistemicClass.DECISION.value: "decision",
}


def normalize_kind(kind: str | None) -> str:
    """Return a valid legacy kind, defaulting to ``fact``."""
    value = str(kind or "").strip().lower()
    return value if value in LEGACY_KIND_TO_EPISTEMIC else "fact"


def epistemic_class_for_kind(kind: str | None) -> str:
    """Map the deprecated engine ``kind`` onto the canonical epistemic class."""
    return LEGACY_KIND_TO_EPISTEMIC[normalize_kind(kind)]


def legacy_kind_for_epistemic(epistemic_class: str | None) -> str:
    """Map a canonical epistemic class back to a storage-compatible kind."""
    value = str(epistemic_class or "").strip().lower()
    return _EPISTEMIC_TO_LEGACY_KIND.get(value, "fact")


def infer_memory_type(
    *,
    kind: str | None = None,
    epistemic_class: str | None = None,
    memory_type: str | None = None,
) -> str:
    """Default a record's memory type.

    This is a hint for extractors, not an equivalence: a semantic memory can
    be a belief, and an episodic memory can contain facts. An explicit valid
    value always wins.
    """
    explicit = str(memory_type or "").strip().lower()
    if explicit in MEMORY_TYPES:
        return explicit

    normalized_kind = normalize_kind(kind)
    epistemic = str(epistemic_class or epistemic_class_for_kind(normalized_kind)).strip().lower()

    if normalized_kind == "rule" or epistemic == EpistemicClass.RULE.value:
        return MemoryType.PROCEDURAL.value
    if normalized_kind in ("event", "decision") or epistemic in (
        EpistemicClass.OBSERVATION.value,
        EpistemicClass.DECISION.value,
    ):
        return MemoryType.EPISODIC.value
    return MemoryType.SEMANTIC.value


@dataclass(frozen=True)
class MemoryAxes:
    """A validated bundle of the four categorical axes."""

    memory_type: str = MemoryType.SEMANTIC.value
    epistemic_class: str = EpistemicClass.FACT.value
    lifecycle_status: str = LifecycleStatus.ACTIVE.value
    visibility: str = VisibilityScope.PRIVATE.value

    def validate(self) -> "MemoryAxes":
        if self.memory_type not in MEMORY_TYPES:
            raise ValueError(f"unknown memory_type {self.memory_type!r}")
        if self.epistemic_class not in EPISTEMIC_CLASSES:
            raise ValueError(f"unknown epistemic_class {self.epistemic_class!r}")
        if self.lifecycle_status not in LIFECYCLE_STATUSES:
            raise ValueError(f"unknown lifecycle_status {self.lifecycle_status!r}")
        if self.visibility not in VISIBILITY_SCOPES:
            raise ValueError(f"unknown visibility {self.visibility!r}")
        return self

    @classmethod
    def from_legacy_kind(cls, kind: str | None, **overrides: str) -> "MemoryAxes":
        return cls(
            memory_type=overrides.get("memory_type") or infer_memory_type(kind=kind),
            epistemic_class=overrides.get("epistemic_class") or epistemic_class_for_kind(kind),
            lifecycle_status=overrides.get("lifecycle_status", LifecycleStatus.ACTIVE.value),
            visibility=overrides.get("visibility", VisibilityScope.PRIVATE.value),
        ).validate()
