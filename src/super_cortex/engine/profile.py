"""Namespace profile: what is known about a namespace at a glance (Supermemory `/profile` shape).

- `dynamic`: the most recent current memories, newest first, each prefixed with its date the way
  Supermemory does ("[2026-11-18] ..."), so agents reading the profile see recency. The date is when
  the newest attached source was recorded (`metadata.recordCreatedAt` or `metadata.createdAt`, if
  it is a date; else when the document arrived), never when extraction ran: a backfill extracts
  old records today, and dating them today would make stale facts look fresh.
- `static`: standing context that rarely changes: preferences and rules.
- `buckets`: memories of the kinds a bucket names. Unknown bucket names come back empty and are
  listed under `unsupportedBuckets`, not dropped silently.

Buckets select by the `kind` extraction assigns, never by embedding similarity: bge-small cannot
tell a preference from a fact on the same topic. Only `latest` memories appear; superseded,
candidate and forgotten ones never do. Every item keeps its provenance (it is metadata).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..mongo.engine_store import MongoEngineStore as EngineStore

BUCKET_KINDS: dict[str, tuple[str, ...]] = {
    "preferences": ("preference",),
    "rules": ("rule",),
    "goals": ("goal",),
    "decisions": ("decision",),
    "events": ("event",),
    "facts": ("fact",),
}
STATIC_KINDS = ("preference", "rule")
DEFAULT_BUCKETS = ("preferences",)
DYNAMIC_LIMIT = 100
BUCKET_LIMIT = 50


import re as _re

_DATE_PREFIX = _re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _latest_memories(store: EngineStore, namespace: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    page = 1
    while True:
        res = store.list_memories(namespace, status="latest", page=page, limit=100)
        out.extend(res["memories"])
        if page >= res["pagination"]["totalPages"]:
            return out
        page += 1


def _ids(store: EngineStore, namespace: str, kinds: tuple[str, ...] | None, limit: int) -> list[str]:
    rows = _latest_memories(store, namespace)
    if kinds:
        rows = [r for r in rows if r.get("kind") in kinds]
    rows.sort(key=lambda r: r["id"])
    rows.sort(key=lambda r: r.get("createdAt") or "", reverse=True)
    return [r["id"] for r in rows[:limit]]


def _source_time(doc: dict[str, Any] | None) -> str | None:
    """A source document's record time: client date metadata if date-looking, else arrival."""
    if not doc:
        return None
    metadata = doc.get("metadata") or {}
    for key in ("recordCreatedAt", "createdAt"):
        value = metadata.get(key)
        if isinstance(value, str) and _DATE_PREFIX.match(value):
            return value
    return doc.get("createdAt")


def _observed(store: EngineStore, namespace: str, limit: int) -> list[tuple[str, str]]:
    """Current memories newest-first by their newest attached source's record time."""
    rows = _latest_memories(store, namespace)
    docs: dict[str, dict[str, Any] | None] = {}
    observed: list[tuple[str, str]] = []
    for memory in rows:
        times = []
        for source in memory.get("sources") or []:
            doc_id = source.get("documentId")
            if doc_id not in docs:
                docs[doc_id] = store.get_document(namespace, doc_id)
            moment = _source_time(docs[doc_id])
            if moment:
                times.append(moment)
        observed.append((memory["id"], max(times) if times else memory.get("createdAt")))
    observed.sort(key=lambda kv: kv[0])
    observed.sort(key=lambda kv: kv[1] or "", reverse=True)
    return observed[:limit]


def _items(store: EngineStore, ids: list[str], observed: dict[str, str] | None = None) -> list[dict[str, Any]]:
    found = store.get_memories(ids)
    out = []
    for memory_id in ids:
        m = found.get(memory_id)
        if m is None:
            continue
        item = {"id": m["id"], "memory": m["memory"], "kind": m["kind"], "isInference": m["isInference"],
                "updatedAt": m["updatedAt"], "dataClass": m["dataClass"], "derivedFrom": m["derivedFrom"],
                "generator": m["generator"]}
        if observed is not None:
            item["observedAt"] = observed[memory_id]
            item["memory"] = f"[{observed[memory_id][:10]}] {m['memory']}"
        out.append(item)
    return out


def build_profile(store: EngineStore, namespace: str, buckets: list[str] | None = None,
                  dynamic_limit: int = DYNAMIC_LIMIT) -> dict[str, Any]:
    names = [str(b).strip().lower() for b in (buckets or DEFAULT_BUCKETS) if str(b).strip()]
    bucket_items = {name: _items(store, _ids(store, namespace, BUCKET_KINDS[name], BUCKET_LIMIT))
                    if name in BUCKET_KINDS else [] for name in names}
    dated = _observed(store, namespace, max(1, min(dynamic_limit, 500)))
    result: dict[str, Any] = {
        "profile": {
            "static": _items(store, _ids(store, namespace, STATIC_KINDS, BUCKET_LIMIT)),
            "dynamic": _items(store, [i for i, _ in dated], dict(dated)),
            "buckets": bucket_items,
        },
    }
    unsupported = [n for n in names if n not in BUCKET_KINDS]
    if unsupported:
        result["unsupportedBuckets"] = unsupported
    return result
