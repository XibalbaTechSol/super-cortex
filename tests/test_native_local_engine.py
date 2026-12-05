"""Verify Super-Cortex operates 100% standalone without external Supermemory daemon."""
from __future__ import annotations

from pathlib import Path
import pytest

from super_cortex.client import LocalCortexClient
from super_cortex.config import SuperCortexConfig
from super_cortex.memory import SuperCortex


@pytest.mark.asyncio
async def test_native_local_cortex_replaces_supermemory_end_to_end(tmp_path: Path) -> None:
    cfg = SuperCortexConfig(db_path=tmp_path / "standalone.db")
    assert cfg.engine_mode == "native_local"

    cortex = SuperCortex(config=cfg)
    assert isinstance(cortex.client, LocalCortexClient)
    assert await cortex.client.ping() is True

    # Remember -> Search -> Profile -> Recall all execute natively with zero external HTTP calls
    m1 = await cortex.remember(
        text="Clinical guideline: EGFR-mutant NSCLC requires CNS-penetrant third-generation TKI.",
        epistemic_class="rule",
        scope="shared",
        agent_id="agy",
    )
    assert m1["supermemory_status"] == "native_local"

    m2 = await cortex.remember(
        text="Goal: Identify Phase III clinical trials for EGFR-mutant NSCLC.",
        epistemic_class="goal",
        scope="shared",
        agent_id="agy",
    )

    retrieved = await cortex.hybrid_retrieve(query="EGFR NSCLC guideline", scope="shared", limit=5)
    assert retrieved["count"] >= 1
    assert any(r["id"] == m1["memory_id"] for r in retrieved["results"])
    assert retrieved["results"][0]["provenance"]["anchored"] is True

    profile = await cortex.get_profile(namespace=cfg.shared_namespace)
    assert profile["engine"] == "super_cortex_native"
    assert len(profile["profile"]["rules"]) >= 1
    assert len(profile["profile"]["goals"]) >= 1
    assert await cortex.recall(m2["memory_id"]) is not None
