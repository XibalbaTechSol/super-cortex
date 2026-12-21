"""Atlas Search / Vector Search stages and application-side RRF.

Every stage builder takes a ``TenantContext`` and puts the tenancy filter
inside the search stage itself. A post-filter would read other tenants' rows
before discarding them, which is both a leak and a latency tax.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from .tenancy import TenantContext


def _equals_filters(ctx: TenantContext, extra: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    filters: list[dict[str, Any]] = [
        {"equals": {"path": "tenant_id", "value": ctx.tenant_id}},
        {"in": {"path": "namespace_id", "value": sorted(ctx.namespace_ids)}},
    ]
    for key, value in (extra or {}).items():
        if key in {"tenant_id", "namespace_id"}:
            raise ValueError(f"tenancy fields are owned by the context: {key}")
        if isinstance(value, Mapping):
            raise ValueError("Atlas Search extras must be simple equality values")
        filters.append({"equals": {"path": key, "value": value}})
    return filters


def vector_search_stage(
    *,
    ctx: TenantContext,
    index: str,
    query_vector: Sequence[float],
    path: str = "embedding",
    limit: int = 10,
    num_candidates: int | None = None,
    extra_filter: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One ``$vectorSearch`` stage with a mandatory pre-filter."""
    if not query_vector:
        raise ValueError("query_vector is required")
    if limit < 1:
        raise ValueError("limit must be positive")
    return {
        "$vectorSearch": {
            "index": index,
            "path": path,
            "queryVector": [float(v) for v in query_vector],
            "limit": int(limit),
            "numCandidates": int(num_candidates or max(limit * 10, 100)),
            "filter": ctx.query_filter(extra_filter),
        }
    }


def atlas_search_stage(
    *,
    ctx: TenantContext,
    index: str,
    query: str,
    path: str = "text",
    extra_filter: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One ``$search`` stage with a compound tenancy filter."""
    text = (query or "").strip()
    if not text:
        raise ValueError("query is required")
    return {
        "$search": {
            "index": index,
            "compound": {
                "must": [{"text": {"query": text, "path": path}}],
                "filter": _equals_filters(ctx, extra_filter),
            },
        }
    }


def rank_fusion_pipeline(
    *,
    ctx: TenantContext,
    vector_index: str,
    search_index: str,
    query_vector: Sequence[float],
    query_text: str,
    limit: int = 10,
    vector_path: str = "embedding",
    text_path: str = "text",
    extra_filter: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Native hybrid search for MongoDB 8.0+ (``$rankFusion``).

    Sub-pipelines may only contain search stages and match/sort/skip/limit;
    projection happens at the root after fusion.
    """
    return [
        {
            "$rankFusion": {
                "input": {
                    "pipelines": {
                        "vector": [
                            vector_search_stage(
                                ctx=ctx,
                                index=vector_index,
                                query_vector=query_vector,
                                path=vector_path,
                                limit=limit,
                                extra_filter=extra_filter,
                            )
                        ],
                        "search": [
                            atlas_search_stage(
                                ctx=ctx,
                                index=search_index,
                                query=query_text,
                                path=text_path,
                                extra_filter=extra_filter,
                            )
                        ],
                    }
                }
            }
        },
        {"$limit": int(limit)},
        {"$unset": ["embedding"]},
    ]


def reciprocal_rank_fusion(
    *result_lists: Iterable[Mapping[str, Any]],
    k: int = 60,
    id_key: str = "_id",
) -> list[dict[str, Any]]:
    """Application-side RRF for servers without ``$rankFusion``.

    Scores are rank-based, so vector distances and BM25 scores never need to
    share a scale.
    """
    scores: dict[str, float] = {}
    documents: dict[str, dict[str, Any]] = {}
    for results in result_lists:
        for rank, document in enumerate(results, start=1):
            doc = dict(document)
            key = doc.get(id_key) or doc.get("memory_id")
            if key is None:
                continue
            key = str(key)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            documents.setdefault(key, doc)
    fused = [
        {**documents[key], "_rrf_score": score}
        for key, score in sorted(scores.items(), key=lambda item: item[1], reverse=True)
    ]
    return fused
