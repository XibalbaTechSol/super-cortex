"""Response-cap tests for ``GET /api/contradictions``.

The scan stays complete so ``count`` is the full total; only the serialized
``contradictions`` list is capped by ``limit``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from super_cortex import api as api_module
from super_cortex.api import create_app
from super_cortex.config import SuperCortexConfig

# The default limit is 1000, so the corpus is just above it.
TOTAL = 1005


def _fake_contradictions(total: int) -> list[dict]:
    return [
        {
            "id": f"contra_{i}",
            "memory_a": f"mem-a-{i}",
            "memory_b": f"mem-b-{i}",
            "type": "polar_dialectic_opposition",
        }
        for i in range(total)
    ]


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Isolate the endpoint's response shaping from the (slow) real scan; the
    # scan itself is covered by tests/test_deterministic.py.
    monkeypatch.setattr(
        api_module,
        "detect_contradictions",
        lambda memories, relations=None: _fake_contradictions(TOTAL),
    )
    app = create_app(config=SuperCortexConfig(db_path=tmp_path / "contradictions.db"))
    with TestClient(app) as test_client:
        yield test_client


def test_default_limit_caps_list_but_count_is_full_total(client: TestClient) -> None:
    data = client.get("/api/contradictions").json()

    assert data["count"] == TOTAL
    assert data["returned"] == 1000
    assert len(data["contradictions"]) == 1000
    assert data["truncated"] is True
    assert data["status"] == "dialectic_conflict"


def test_custom_limit_caps_list_but_count_is_full_total(client: TestClient) -> None:
    data = client.get("/api/contradictions?limit=7").json()

    assert data["count"] == TOTAL
    assert data["returned"] == 7
    assert len(data["contradictions"]) == 7
    assert data["truncated"] is True
    assert data["status"] == "dialectic_conflict"


def test_limit_is_clamped_to_at_least_one(client: TestClient) -> None:
    data = client.get("/api/contradictions?limit=0").json()

    assert data["count"] == TOTAL
    assert data["returned"] == 1
    assert len(data["contradictions"]) == 1
    assert data["truncated"] is True


def test_no_truncation_when_total_is_below_limit(client: TestClient) -> None:
    data = client.get(f"/api/contradictions?limit={TOTAL + 1}").json()

    assert data["count"] == TOTAL
    assert data["returned"] == TOTAL
    assert len(data["contradictions"]) == TOTAL
    assert data["truncated"] is False
    assert data["status"] == "dialectic_conflict"
