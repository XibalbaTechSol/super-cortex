"""Build an evaluation corpus and known-item queries from our own memory stores.

Corpus: a seeded sample of memories, read from MongoDB through a tenancy context (never across
tenants), with anything that looks like a credential dropped before it can be sent to an LLM or
a search engine.

Queries: for a subset of corpus documents, an LLM writes the question a teammate would later
ask whose answer is in that document ("known-item" queries). The prompt forbids copying
distinctive phrases, because a query that quotes its passage is a keyword lookup and would
flatter the keyword channel. Each query's single relevant document is the one it was written
from; near-duplicate documents are a known source of under-counting, reported, not hidden.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Callable, Sequence

import httpx

from ..mongo.tenancy import TenantContext

SECRET_PATTERNS = re.compile(
    r"(sm_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|sk_(live|test)_[A-Za-z0-9]{10,}|rk_(live|test)_|whsec_[A-Za-z0-9]{10,}"
    r"|ghp_[A-Za-z0-9]{20,}|github_pat_|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|eyJhbGciOi[A-Za-z0-9_-]{20,}|postgres(ql)?://[^:@\s]+:[^@\s]{6,}@|0x[0-9a-fA-F]{64}\b)"
)


def looks_secret(text: str) -> bool:
    return bool(SECRET_PATTERNS.search(text))


def sample_cortex_corpus(
    db: Any,
    size: int,
    seed: int = 42,
    min_chars: int = 150,
    max_chars: int = 1500,
    statuses: Sequence[str] = ("active", "confirmed", "candidate"),
    *,
    ctx: TenantContext,
) -> list[dict[str, Any]]:
    """Sample memories from MongoDB ``memories`` for an evaluation corpus.

    Every read is scoped by ``ctx``: the corpus later goes to an LLM and a
    search engine, so pulling in another tenant's or namespace's memories would
    be a containment breach, not just a noisy dataset. Character bounds are
    applied after the scoped read because they are a cheap local filter and
    ``$strLenCP`` is not available under mongomock.
    """
    if int(size) < 0:
        raise ValueError("size must be non-negative")
    if int(min_chars) < 0 or int(max_chars) < int(min_chars):
        raise ValueError("invalid character bounds")
    wanted = [str(s) for s in statuses if str(s).strip()]
    if not wanted:
        raise ValueError("at least one lifecycle status is required")

    cursor = db["memories"].find(
        ctx.query_filter({"lifecycle_status": {"$in": wanted}}),
        {"_id": 0, "memory_id": 1, "text": 1, "content_hash": 1, "created_at": 1},
    )
    seen: set[str] = set()
    pool: list[dict[str, Any]] = []
    for row in cursor:
        text = row.get("text") or ""
        if not (int(min_chars) <= len(text) <= int(max_chars)):
            continue
        digest = row.get("content_hash") or hashlib.sha256(text.encode("utf-8")).hexdigest()
        if digest in seen or looks_secret(text):
            continue
        seen.add(digest)
        pool.append(
            {
                "id": f"eval-{row['memory_id']}",
                "content": text,
                "metadata": {"source": "cortex", "created_at": row.get("created_at", "")},
            }
        )
    pool.sort(key=lambda d: d["id"])  # sample from a stable order so the seed is reproducible
    random.Random(seed).shuffle(pool)
    return pool[: int(size)]


QUESTION_PROMPT = """You are building a search test set for an engineering team's memory system.
For each numbered passage below, write ONE question a teammate might ask weeks later, whose
answer is in that passage. Rules:
- Paraphrase. Do not copy distinctive phrases, identifiers, or rare words from the passage.
- Ask about the substance (a decision, result, cause, number, or next step), not its wording.
- One sentence, under 25 words. The question must make sense without seeing the passage.
Return a JSON array of objects: {"n": <passage number>, "question": "<text>"}.

"""


AMD_MODEL = "DeepSeek-V4.1-Flash"
AMD_BASE_URL = "https://api.tokenlab.amd.com/v1"


def amd_api_key() -> str:
    return os.getenv("AMD_TOKENLAB_API_KEY") or os.getenv("TOKENLAB_API_KEY") or ""


def amd_generate(prompt: str, api_key: str | None = None, model: str | None = None,
                 timeout: float = 120.0) -> str:
    """One chat completion against AMD TokenLab (OpenAI-compatible), with JSON-mode retries."""
    key = api_key or amd_api_key()
    if not key:
        raise RuntimeError("AMD_TOKENLAB_API_KEY (or TOKENLAB_API_KEY) is required to generate queries")
    base = (os.getenv("TOKENLAB_BASE_URL") or AMD_BASE_URL).rstrip("/")
    body = {
        "model": model or os.getenv("SUPER_CORTEX_DREAM_MODEL", AMD_MODEL),
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
    }
    for attempt in range(6):
        resp = httpx.post(f"{base}/chat/completions", json=body,
                          headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
        if resp.status_code in (429, 500, 503):
            time.sleep(min(60, 8 * 2**attempt))  # back off on rate limits instead of failing the run
            continue
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]
    raise RuntimeError("AMD kept refusing (rate limited); rerun later -- generation resumes")


# Backwards-compatible alias: the pre-AMD name for the same generation call.
gemini_generate = amd_generate


def generate_queries(
    docs: list[dict[str, Any]],
    out_path: str | Path,
    generate: Callable[[str], str] | None = None,
    batch_size: int = 15,
    pause_seconds: float = 7.0,
) -> list[dict[str, Any]]:
    """Write one known-item query per doc to `out_path` (JSONL), resuming if it exists."""
    if generate is None:
        key = amd_api_key()
        if not key:
            raise RuntimeError("set AMD_TOKENLAB_API_KEY (or TOKENLAB_API_KEY) to generate queries")
        generate = lambda prompt: amd_generate(prompt, key)  # noqa: E731
    out_path = Path(out_path)
    done: dict[str, dict[str, Any]] = {}
    if out_path.exists():
        for line in out_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                done[row["relevant"][0]] = row
    todo = [d for d in docs if d["id"] not in done]
    with out_path.open("a", encoding="utf-8") as fh:
        for start in range(0, len(todo), batch_size):
            batch = todo[start : start + batch_size]
            prompt = QUESTION_PROMPT + "\n\n".join(
                f"[{i}] {d['content'][:1500]}" for i, d in enumerate(batch, 1)
            )
            try:
                items = json.loads(generate(prompt))
            except json.JSONDecodeError:
                continue  # malformed batch is skipped; a rerun resumes and retries it
            for item in items if isinstance(items, list) else []:
                try:
                    doc = batch[int(item["n"]) - 1]
                except (KeyError, ValueError, IndexError, TypeError):
                    continue
                question = str(item.get("question", "")).strip()
                if not question or doc["id"] in done:
                    continue
                row = {"qid": f"q-{doc['id']}", "query": question, "relevant": [doc["id"]]}
                done[doc["id"]] = row
                fh.write(json.dumps(row) + "\n")
            fh.flush()
            if start + batch_size < len(todo):
                time.sleep(pause_seconds)
    order = {d["id"]: i for i, d in enumerate(docs)}
    return sorted((r for r in done.values() if r["relevant"][0] in order), key=lambda r: order[r["relevant"][0]])


def lexical_overlap(query: str, passage: str) -> float:
    """Share of the query's content words that appear verbatim in its passage.

    A high average means the queries leak their answers' wording and the test mostly measures
    keyword matching. Reported with every dataset so that bias is visible.
    """
    words = {w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 3}
    if not words:
        return 0.0
    text = passage.lower()
    return sum(1 for w in words if w in text) / len(words)


def write_jsonl(rows: list[dict[str, Any]], path: str | Path) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
