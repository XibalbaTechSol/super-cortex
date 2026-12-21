"""Search stages carry the tenancy filter inside the stage, never after it."""

from __future__ import annotations

import pytest

from super_cortex.mongo import TenantContext
from super_cortex.mongo.search import (
    atlas_search_stage,
    rank_fusion_pipeline,
    reciprocal_rank_fusion,
    vector_search_stage,
)

CTX = TenantContext(tenant_id="tenant-a", namespace_ids=frozenset({"agent:hermes"}))


def test_vector_stage_prefilters_tenant_namespace_and_extras():
    stage = vector_search_stage(
        ctx=CTX, index="mem_vec", query_vector=[0.1, 0.2], extra_filter={"memory_type": "semantic"}
    )
    body = stage["$vectorSearch"]
    assert body["filter"] == {
        "tenant_id": "tenant-a",
        "namespace_id": {"$in": ["agent:hermes"]},
        "memory_type": "semantic",
    }
    assert body["queryVector"] == [0.1, 0.2]
    assert body["numCandidates"] >= body["limit"]


def test_vector_stage_rejects_a_tenancy_override():
    with pytest.raises(ValueError, match="tenancy fields"):
        vector_search_stage(
            ctx=CTX, index="mem_vec", query_vector=[0.1], extra_filter={"tenant_id": "tenant-b"}
        )


def test_search_stage_uses_a_compound_filter():
    stage = atlas_search_stage(ctx=CTX, index="mem_text", query="design review")
    compound = stage["$search"]["compound"]
    assert compound["must"] == [{"text": {"query": "design review", "path": "text"}}]
    assert {"equals": {"path": "tenant_id", "value": "tenant-a"}} in compound["filter"]
    assert {"in": {"path": "namespace_id", "value": ["agent:hermes"]}} in compound["filter"]


def test_search_stage_requires_a_query():
    with pytest.raises(ValueError):
        atlas_search_stage(ctx=CTX, index="mem_text", query="   ")


def test_rank_fusion_pipeline_prefilters_both_legs():
    pipeline = rank_fusion_pipeline(
        ctx=CTX,
        vector_index="mem_vec",
        search_index="mem_text",
        query_vector=[0.1],
        query_text="design review",
        limit=5,
    )
    assert "$rankFusion" in pipeline[0]
    legs = pipeline[0]["$rankFusion"]["input"]["pipelines"]
    assert legs["vector"][0]["$vectorSearch"]["filter"]["tenant_id"] == "tenant-a"
    assert legs["search"][0]["$search"]["compound"]["filter"][0]["equals"]["value"] == "tenant-a"
    assert pipeline[-1] == {"$unset": ["embedding"]}


def test_rrf_orders_by_combined_rank():
    vector_hits = [{"_id": "a"}, {"_id": "b"}]
    text_hits = [{"_id": "b"}, {"_id": "c"}]
    fused = reciprocal_rank_fusion(vector_hits, text_hits)
    assert [item["_id"] for item in fused][0] == "b"
    assert {item["_id"] for item in fused} == {"a", "b", "c"}
    assert fused[0]["_rrf_score"] > fused[-1]["_rrf_score"]
