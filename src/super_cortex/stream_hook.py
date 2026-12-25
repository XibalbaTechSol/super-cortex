"""Async stream ingestion hook for Claude SSE thinking deltas and Gemini thought chunks."""
from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterable, Iterable
from dataclasses import dataclass, field
from typing import Any

from .mongo.bitemporal import MongoBitemporalLedger as BitemporalLedger
from .classifier import extract_triples
from .pii_redactor import DeterministicPiiPhiRedactor
from .staging_ring import BoundedStagingRing, EvictionReport


@dataclass
class StreamIngestionSummary:
    namespace: str
    trajectory_id: str
    provider: str
    chunks_ingested: int
    facts_inserted: list[str] = field(default_factory=list)
    total_redactions: int = 0
    redaction_categories: dict[str, int] = field(default_factory=dict)
    candidate_triples: list[dict[str, Any]] = field(default_factory=list)
    last_eviction: EvictionReport | None = None


async def _aiter(stream: AsyncIterable[Any] | Iterable[Any]) -> AsyncIterable[Any]:
    if hasattr(stream, "__aiter__"):
        async for item in stream:  # type: ignore[union-attr]
            yield item
    else:
        for item in stream:  # type: ignore[union-attr]
            yield item


def parse_claude_sse_line(line: str) -> str | None:
    """Extract `delta.thinking` from a single Claude Messages SSE `data:` frame."""
    raw = line.strip()
    if not raw or not raw.startswith("data:"):
        return None
    payload_str = raw[5:].strip()
    if not payload_str or payload_str == "[DONE]":
        return None
    try:
        event = json.loads(payload_str)
    except json.JSONDecodeError:
        return None
    if not isinstance(event, dict) or event.get("type") != "content_block_delta":
        return None
    delta = event.get("delta")
    if not isinstance(delta, dict) or delta.get("type") != "thinking_delta":
        return None
    thinking = delta.get("thinking")
    if isinstance(thinking, str) and thinking:
        return thinking
    return None


def parse_gemini_thought_chunk(chunk: dict[str, Any] | str) -> list[str]:
    """Extract all `thought: true` text parts from a Gemini response chunk."""
    if isinstance(chunk, str):
        raw = chunk.strip()
        if raw.startswith("data:"):
            raw = raw[5:].strip()
        if not raw or raw == "[DONE]":
            return []
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return []
    else:
        obj = chunk

    if not isinstance(obj, dict):
        return []

    thoughts: list[str] = []
    for candidate in obj.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content") or {}
        if not isinstance(content, dict):
            continue
        for part in content.get("parts") or []:
            if isinstance(part, dict) and part.get("thought") is True:
                text = part.get("text")
                if isinstance(text, str) and text:
                    thoughts.append(text)
    return thoughts


class AsyncCortexStreamHook:
    """Captures live model reasoning tokens, scrubs PII/PHI/secrets, and stages into BoundedStagingRing."""

    def __init__(
        self,
        ledger: BitemporalLedger,
        redactor: DeterministicPiiPhiRedactor,
        staging_ring: BoundedStagingRing | None = None,
    ) -> None:
        self.ledger = ledger
        self.redactor = redactor
        self.staging_ring = staging_ring or BoundedStagingRing(ledger)

    def _stage_thought(
        self,
        *,
        namespace: str,
        trajectory_id: str,
        provider: str,
        chunk_index: int,
        raw_text: str,
        valid_time: int,
        tx_time: int,
        extract_triples_enabled: bool,
        actor_id: str | None,
    ) -> tuple[str, int, dict[str, int], list[dict[str, Any]], EvictionReport]:
        redacted = self.redactor.scrub(raw_text, namespace=namespace)
        triples = extract_triples(redacted.scrubbed_text) if extract_triples_enabled else []
        source_hash = hashlib.sha256(
            f"{provider}:{trajectory_id}:{chunk_index}:{redacted.redaction_digest}".encode("utf-8")
        ).hexdigest()

        inserted = self.ledger.insert_fact(
            namespace=namespace,
            subject_id=f"trajectory:{trajectory_id}",
            predicate=f"thought:{provider}",
            object_id=f"chunk:{chunk_index}:{redacted.redaction_digest[:12]}",
            claim_data={
                "provider": provider,
                "trajectory_id": trajectory_id,
                "chunk_index": chunk_index,
                "text": redacted.scrubbed_text,
                "redaction_count": redacted.redaction_count,
                "redaction_categories": redacted.categories,
                "candidate_triples": triples,
            },
            valid_from=valid_time,
            tx_from=tx_time + chunk_index,
            extractor_version=f"stream-hook-{provider}-v2",
            source_doc_hash=source_hash,
            tier="STAGING",
            salience_score=0.40,
            actor_id=actor_id or f"stream:{provider}",
            purpose_tag="reasoning_capture",
        )
        eviction = self.staging_ring.enforce_capacity(namespace)
        return inserted["fact_id"], redacted.redaction_count, redacted.categories, triples, eviction

    async def ingest_claude_sse(
        self,
        stream: AsyncIterable[str] | Iterable[str],
        namespace: str,
        trajectory_id: str,
        *,
        valid_time: int,
        tx_time: int,
        extract_triples_enabled: bool = True,
        actor_id: str | None = None,
    ) -> StreamIngestionSummary:
        summary = StreamIngestionSummary(
            namespace=namespace,
            trajectory_id=trajectory_id,
            provider="claude",
            chunks_ingested=0,
        )
        chunk_idx = 0
        async for line in _aiter(stream):
            if not isinstance(line, str):
                continue
            thought = parse_claude_sse_line(line)
            if not thought or not thought.strip():
                continue
            fact_id, rcount, rcats, triples, eviction = self._stage_thought(
                namespace=namespace,
                trajectory_id=trajectory_id,
                provider="claude",
                chunk_index=chunk_idx,
                raw_text=thought,
                valid_time=valid_time,
                tx_time=tx_time,
                extract_triples_enabled=extract_triples_enabled,
                actor_id=actor_id,
            )
            chunk_idx += 1
            summary.chunks_ingested += 1
            summary.facts_inserted.append(fact_id)
            summary.total_redactions += rcount
            for k, v in rcats.items():
                summary.redaction_categories[k] = summary.redaction_categories.get(k, 0) + v
            summary.candidate_triples.extend(triples)
            summary.last_eviction = eviction
        return summary

    async def ingest_gemini_stream(
        self,
        stream: AsyncIterable[dict[str, Any] | str] | Iterable[dict[str, Any] | str],
        namespace: str,
        trajectory_id: str,
        *,
        valid_time: int,
        tx_time: int,
        extract_triples_enabled: bool = True,
        actor_id: str | None = None,
    ) -> StreamIngestionSummary:
        summary = StreamIngestionSummary(
            namespace=namespace,
            trajectory_id=trajectory_id,
            provider="gemini",
            chunks_ingested=0,
        )
        chunk_idx = 0
        async for raw_chunk in _aiter(stream):
            for thought in parse_gemini_thought_chunk(raw_chunk):
                if not thought.strip():
                    continue
                fact_id, rcount, rcats, triples, eviction = self._stage_thought(
                    namespace=namespace,
                    trajectory_id=trajectory_id,
                    provider="gemini",
                    chunk_index=chunk_idx,
                    raw_text=thought,
                    valid_time=valid_time,
                    tx_time=tx_time,
                    extract_triples_enabled=extract_triples_enabled,
                    actor_id=actor_id,
                )
                chunk_idx += 1
                summary.chunks_ingested += 1
                summary.facts_inserted.append(fact_id)
                summary.total_redactions += rcount
                for k, v in rcats.items():
                    summary.redaction_categories[k] = summary.redaction_categories.get(k, 0) + v
                summary.candidate_triples.extend(triples)
                summary.last_eviction = eviction
        return summary
