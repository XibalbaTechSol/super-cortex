"""The optimized contradiction scan must return exactly what the naive one did.

The naive O(N^2) implementation is kept here as an oracle: the production
function may only change how candidates are generated, never which
contradictions are reported or in which order.
"""

from __future__ import annotations

import random
import re

from super_cortex.deterministic import (
    AFFIRMATIVE_OPERATORS,
    NEGATIVE_OPERATORS,
    detect_contradictions,
)

TRIVIAL = {
    "this", "that", "with", "from", "have", "been", "will", "would", "should", "could"
}


def _tokenize(text: str) -> list[str]:
    return re.findall(r"\b[a-zA-Z0-9_\-\:]+\b", text.lower())


def _reference(memories: list[dict]) -> list[dict]:
    """The original pair loop, untouched, as the oracle."""
    contradictions: list[dict] = []
    active = [
        m for m in memories
        if m.get("lifecycle_status") not in {"archived", "superseded", "forgotten"}
    ]
    for i, m1 in enumerate(active):
        t1 = m1.get("text", "") or m1.get("content", "")
        tokens1 = set(_tokenize(t1))
        has_pos1 = bool(tokens1 & AFFIRMATIVE_OPERATORS)
        has_neg1 = bool(tokens1 & NEGATIVE_OPERATORS)
        for m2 in active[i + 1:]:
            t2 = m2.get("text", "") or m2.get("content", "")
            tokens2 = set(_tokenize(t2))
            has_pos2 = bool(tokens2 & AFFIRMATIVE_OPERATORS)
            has_neg2 = bool(tokens2 & NEGATIVE_OPERATORS)
            if not ((has_pos1 and has_neg2) or (has_neg1 and has_pos2)):
                continue
            content1 = tokens1 - AFFIRMATIVE_OPERATORS - NEGATIVE_OPERATORS
            content2 = tokens2 - AFFIRMATIVE_OPERATORS - NEGATIVE_OPERATORS
            overlap = content1 & content2
            meaningful = {w for w in overlap if len(w) > 3 and w not in TRIVIAL}
            if len(meaningful) >= 2:
                contradictions.append({
                    "id": f"contra_{m1['id']}_{m2['id']}",
                    "source_id": m1["id"],
                    "target_id": m2["id"],
                    "memory_a": m1["id"],
                    "memory_b": m2["id"],
                    "text_a": t1,
                    "text_b": t2,
                    "type": "polar_dialectic_opposition",
                    "severity": (
                        "critical"
                        if m1.get("epistemic_class", "fact") == "rule"
                        or m2.get("epistemic_class", "fact") == "rule"
                        else "high"
                    ),
                    "reason": None,  # checked separately below
                    "overlap_terms": None,
                })
    return contradictions


VOCAB = [
    "database", "backup", "retention", "policy", "user", "access", "token",
    "encryption", "rotation", "review", "audit", "network", "gateway",
]
OPERATORS = sorted(AFFIRMATIVE_OPERATORS | NEGATIVE_OPERATORS)
FILLER = ["the", "with", "from", "this", "that", "have", "been", "will"]


def _random_memories(rng: random.Random, size: int) -> list[dict]:
    memories = []
    for idx in range(size):
        words = [rng.choice(VOCAB) for _ in range(rng.randint(1, 5))]
        words += [rng.choice(FILLER) for _ in range(rng.randint(0, 3))]
        if rng.random() < 0.6:
            words.append(rng.choice(OPERATORS))
        if rng.random() < 0.2:
            words.append(rng.choice(OPERATORS))
        rng.shuffle(words)
        memories.append({
            "id": f"m{idx}",
            "text": " ".join(words),
            "epistemic_class": rng.choice(["fact", "rule", "decision", "inference"]),
            "lifecycle_status": rng.choice(["active", "active", "active", "archived", "superseded"]),
        })
    return memories


def test_optimized_scan_matches_the_naive_scan():
    rng = random.Random(1234)
    for size in (0, 1, 2, 8, 25, 60):
        memories = _random_memories(rng, size)
        expected = _reference(memories)
        actual = detect_contradictions(memories)
        assert [(c["id"], c["text_a"], c["text_b"], c["severity"]) for c in actual] == [
            (c["id"], c["text_a"], c["text_b"], c["severity"]) for c in expected
        ]
        for got in actual:
            assert got["reason"].startswith("Opposing directives on topic [")
            assert len(got["overlap_terms"]) >= 2


def test_optimized_scan_keeps_the_exact_overlap_sets():
    rng = random.Random(99)
    for _ in range(20):
        memories = _random_memories(rng, 30)
        actual = detect_contradictions(memories)
        by_id = {m["id"]: m for m in memories}
        for contradiction in actual:
            a = set(_tokenize(by_id[contradiction["memory_a"]]["text"]))
            b = set(_tokenize(by_id[contradiction["memory_b"]]["text"]))
            overlap = {
                w for w in (a & b) - AFFIRMATIVE_OPERATORS - NEGATIVE_OPERATORS
                if len(w) > 3 and w not in TRIVIAL
            }
            assert set(contradiction["overlap_terms"]) == overlap
            assert len(overlap) >= 2
