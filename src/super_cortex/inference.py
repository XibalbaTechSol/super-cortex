from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from .models import ProviderRecord, ProviderType
from .ssrf_guard import hosted_mode_from_env, validate_provider_base_url, validate_url
from .pii_redactor import DeterministicPiiPhiRedactor
from .store import SuperCortexStore

logger = logging.getLogger(__name__)

# LLM-egress minimization caps. Context sent to a provider is a bounded,
# retrieval-relevant slice of the graph, never the whole graph.
MAX_CONTEXT_MEMORIES = 100
MAX_CONTEXT_RELATIONS = 200
MAX_CONTEXT_ENTITIES = 200
MAX_CONTEXT_THOUGHTS = 10
MAX_CONTEXT_MEMORY_CHARS = 1000
MAX_CONTEXT_TOPOLOGY_CHARS = 48_000

# Patterns the shared redactors do not cover but that must never leave in a
# prompt, log line, or client-facing error: Cortex tenant/session keys, bare
# bearer tokens, and credential-bearing URL query parameters (e.g. the old
# Gemini ``?key=...`` form).
_EXTRA_EGRESS_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsc_(?:live|test)_[A-Za-z0-9_\-]{8,}\b"), "[REDACTED:CORTEX_API_KEY]"),
    (re.compile(r"\bcxs_[A-Za-z0-9_\-]{8,}\b"), "[REDACTED:SESSION_TOKEN]"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]{12,}"), "Bearer [REDACTED:BEARER_TOKEN]"),
    (
        re.compile(r"(?i)([?&](?:key|api[_-]?key|access_token|token|password|secret)=)[^&\s\"']+"),
        r"\1[REDACTED]",
    ),
]


def _scrub_text(
    text: Any,
    redactor: DeterministicPiiPhiRedactor,
    *,
    namespace: str = "shared",
) -> str:
    """Redact secrets + PII/PHI (existing redactors) plus egress-only patterns."""
    if not text:
        return ""
    scrubbed = redactor.scrub(str(text), namespace=namespace).scrubbed_text
    for pattern, replacement in _EXTRA_EGRESS_PATTERNS:
        scrubbed = pattern.sub(replacement, scrubbed)
    return scrubbed


def scrub_error_text(text: Any, secrets: tuple[str, ...] = ()) -> str:
    """Scrub an exception/log string so it can never carry a credential.

    Removes exact secret values first, then applies the secret/PII/PHI
    redactors and the egress patterns above (key-bearing URLs included).
    """
    scrubbed = str(text or "")
    for secret in secrets:
        if secret:
            scrubbed = scrubbed.replace(secret, "[REDACTED]")
    return _scrub_text(scrubbed, DeterministicPiiPhiRedactor(), namespace="errors")


def extract_json_array(text: str) -> list[dict[str, Any]]:
    """Robustly extract a JSON array from model output."""
    text = text.strip()
    # 1. Try direct json.loads
    try:
        val = json.loads(text)
        if isinstance(val, list):
            return val
    except Exception:
        pass

    # 2. Try markdown code fence
    fence_match = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", text, re.DOTALL)
    if fence_match:
        try:
            val = json.loads(fence_match.group(1))
            if isinstance(val, list):
                return val
        except Exception:
            pass

    # 3. Try finding brackets
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end > start:
        try:
            val = json.loads(text[start : end + 1])
            if isinstance(val, list):
                return val
        except Exception:
            pass

    return []


async def call_llm(
    prompt: str,
    system_prompt: str = "",
    provider: ProviderRecord | None = None,
    model: str | None = None,
    timeout: float = 90.0,
    response_mime_type: str | None = None,
) -> dict[str, Any]:
    """Execute an LLM completion request against any configured provider (Claude, Gemini, OpenAI, etc.).

    Defense in depth: prompt/system text is secret/PII/PHI-redacted here even
    if a caller already scrubbed it (pseudonyms from an earlier pass do not
    re-match). Provider errors are generic — upstream bodies and
    credential-bearing URLs never reach logs or clients.
    """
    if not provider:
        raise ValueError("No inference provider configured or active.")

    _redactor = DeterministicPiiPhiRedactor()
    prompt = _scrub_text(prompt, _redactor, namespace="llm-egress")
    system_prompt = _scrub_text(system_prompt, _redactor, namespace="llm-egress")

    chosen_model = model or provider.default_model
    start_time = time.perf_counter()

    # SSRF guard: a caller-chosen base_url receives the stored API key, so
    # it must be https-public or (local mode only) loopback, and every DNS
    # answer must be public before anything is sent. Raises SSRFError
    # (a ValueError) on violation.
    if provider.base_url:
        _local = not hosted_mode_from_env()
        validate_provider_base_url(provider.base_url, local_mode=_local)
        await validate_url(provider.base_url, local_mode=_local)

    async def _post(client: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return await client.post(url, **kwargs)
        except httpx.HTTPError:
            # httpx exception strings embed the request URL; never propagate.
            raise RuntimeError("Inference provider request failed.") from None

    def _json(resp: httpx.Response) -> dict[str, Any]:
        try:
            data = resp.json()
        except ValueError:
            raise RuntimeError("Inference provider returned an invalid response.") from None
        return data if isinstance(data, dict) else {}

    async with httpx.AsyncClient(timeout=timeout) as client:
        # 1. ANTHROPIC CLAUDE
        if provider.provider_type == ProviderType.ANTHROPIC.value:
            key = provider.api_key or os.getenv("ANTHROPIC_API_KEY") or ""
            if not key:
                raise ValueError("Anthropic API key is required. Please configure it in Provider Settings.")
            api_url = f"{provider.base_url.rstrip('/')}/messages" if not provider.base_url.endswith("/messages") else provider.base_url
            headers = {
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            }
            payload: dict[str, Any] = {
                "model": chosen_model or "claude-3-7-sonnet-20250219",
                "max_tokens": provider.settings.get("max_tokens", 2048),
                "messages": [{"role": "user", "content": prompt}],
            }
            if system_prompt:
                payload["system"] = system_prompt

            resp = await _post(client, api_url, headers=headers, json=payload)
            if not resp.is_success:
                raise RuntimeError(f"Anthropic API error ({resp.status_code}).")

            data = _json(resp)
            content_blocks = data.get("content", [])
            text_parts = [b.get("text", "") for b in content_blocks if b.get("type") == "text"]
            result_text = "".join(text_parts)
            usage = data.get("usage", {})
            tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)

        # 2. GOOGLE GEMINI
        elif provider.provider_type == ProviderType.GEMINI.value:
            key = provider.api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
            if not key:
                raise ValueError("Google Gemini API key is required. Please configure it in Provider Settings.")
            gemini_model = chosen_model or "gemini-2.5-flash"
            base = provider.base_url.rstrip("/") if provider.base_url else "https://generativelanguage.googleapis.com/v1beta"
            api_url = f"{base}/models/{quote(gemini_model, safe='')}:generateContent"
            headers = {"content-type": "application/json", "x-goog-api-key": key}
            generation_config: dict[str, Any] = {
                "temperature": 0.2,
                "maxOutputTokens": 8192,
                "thinkingConfig": {"thinkingBudget": 1024},
            }
            if response_mime_type:
                generation_config["responseMimeType"] = response_mime_type

            payload: dict[str, Any] = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": generation_config,
            }
            if system_prompt:
                payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

            max_retries = 3
            resp = None
            for attempt in range(max_retries):
                resp = await _post(client, api_url, headers=headers, json=payload)
                if resp.status_code == 503 and attempt < max_retries - 1:
                    wait_time = 2.0 * (attempt + 1)
                    logger.warning(
                        "Gemini API 503 (high demand), retrying in %.1fs (attempt %d/%d)...",
                        wait_time,
                        attempt + 1,
                        max_retries,
                    )
                    await asyncio.sleep(wait_time)
                    continue
                elif resp.status_code == 429 and gemini_model != "gemini-3.5-flash":
                    logger.warning(
                        "Gemini model %s quota exceeded (429). Gracefully falling back to gemini-3.5-flash...",
                        gemini_model,
                    )
                    gemini_model = "gemini-3.5-flash"
                    chosen_model = gemini_model
                    api_url = f"{base}/models/{quote(gemini_model, safe='')}:generateContent"
                    continue
                break

            if resp is None or not resp.is_success:
                raise RuntimeError(
                    f"Gemini API error ({resp.status_code if resp else 'no response'})."
                )

            data = _json(resp)
            candidates = data.get("candidates", [])
            if not candidates:
                raise RuntimeError("Gemini returned empty candidate list.")
            parts = candidates[0].get("content", {}).get("parts", [])
            result_text = "".join(p.get("text", "") for p in parts)
            usage_meta = data.get("usageMetadata", {})
            tokens = usage_meta.get("totalTokenCount", 0)

        # 3. OPENAI / GROQ / OPENROUTER / OLLAMA / CUSTOM
        else:
            base = provider.base_url.rstrip("/") if provider.base_url else "https://api.openai.com/v1"
            api_url = f"{base}/chat/completions"
            headers = {"Content-Type": "application/json"}
            key = provider.api_key or (os.getenv("OPENAI_API_KEY") if provider.provider_type == "openai" else os.getenv("GROQ_API_KEY") if provider.provider_type == "groq" else "")
            if key:
                headers["Authorization"] = f"Bearer {key}"

            messages: list[dict[str, str]] = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": prompt})

            payload = {
                "model": chosen_model or "gpt-4o",
                "messages": messages,
            }
            if "max_tokens" in provider.settings:
                payload["max_tokens"] = provider.settings["max_tokens"]

            resp = await _post(client, api_url, headers=headers, json=payload)
            if not resp.is_success:
                raise RuntimeError(f"OpenAI-compatible provider error ({resp.status_code}).")

            data = _json(resp)
            choices = data.get("choices", [])
            if not choices:
                raise RuntimeError("Provider returned empty choices array.")
            result_text = choices[0].get("message", {}).get("content", "")
            usage = data.get("usage", {})
            tokens = usage.get("total_tokens", 0)

    elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
    return {
        "text": result_text,
        "model": chosen_model,
        "provider": provider.name,
        "provider_type": provider.provider_type,
        "elapsed_ms": elapsed_ms,
        "tokens": tokens,
    }


async def test_provider_connection(provider: ProviderRecord) -> dict[str, Any]:
    """Test connectivity and latency for a given provider configuration."""
    test_prompt = "Super-Cortex health check. Reply in one short sentence confirming online status."
    try:
        res = await call_llm(
            prompt=test_prompt,
            system_prompt="You are a health check responder.",
            provider=provider,
            timeout=12.0,
        )
        return {
            "success": True,
            "provider_id": provider.id,
            "provider_name": provider.name,
            "model": res["model"],
            "reply": res["text"][:120].strip(),
            "elapsed_ms": res["elapsed_ms"],
        }
    except Exception as e:
        logger.error("Provider test failed for %s: %s", provider.id, scrub_error_text(e))
        return {
            "success": False,
            "provider_id": provider.id,
            "provider_name": provider.name,
            "error": scrub_error_text(e),
        }


def _scrub_value(value: Any, redactor: DeterministicPiiPhiRedactor, *, namespace: str) -> Any:
    """Recursively scrub every string in a JSON-shaped value."""
    if isinstance(value, str):
        return _scrub_text(value, redactor, namespace=namespace)
    if isinstance(value, dict):
        return {k: _scrub_value(v, redactor, namespace=namespace) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_value(v, redactor, namespace=namespace) for v in value]
    return value


def _relevance_tokens(query: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(t) >= 3]


def _relevance_score(text: str, tokens: list[str]) -> int:
    if not tokens:
        return 0
    haystack = text.lower()
    return sum(haystack.count(tok) for tok in tokens)


def assemble_full_graph_context(
    store: SuperCortexStore,
    scope: str = "all",
    *,
    tenant_id: str | None = None,
    include_legacy: bool = False,
    query: str = "",
    max_memories: int = MAX_CONTEXT_MEMORIES,
    max_relations: int = MAX_CONTEXT_RELATIONS,
    max_entities: int = MAX_CONTEXT_ENTITIES,
    max_thoughts: int = MAX_CONTEXT_THOUGHTS,
    _redactor: DeterministicPiiPhiRedactor | None = None,
) -> dict[str, Any]:
    """Assemble a bounded, redacted graph context for LLM egress.

    Tenant isolation (hosted mode): when ``tenant_id`` is given — always from
    the authenticated identity, never from client fields — only memories
    stamped with that tenant are eligible (plus unstamped legacy rows iff
    ``include_legacy``, i.e. the configured legacy-claim tenant). The
    client-supplied ``scope`` can only narrow within the tenant: ``"all"``
    means the whole tenant, a plain scope matches its tenant-prefixed form,
    and another tenant's scope matches nothing. Relations/entities have no
    tenant column, so in tenant mode they are admitted only when their
    evidence links point at an eligible memory (fail-closed for unattributed
    rows); chain-of-thought only from tenant-prefixed sessions/scopes.

    Local mode (``tenant_id=None``) keeps the previous unfiltered behavior.
    In both modes the context is minimized (caps, retrieval-relevant first)
    and every string is secret/PII/PHI-redacted before it can reach a
    provider.
    """
    tenant_id = (tenant_id or "").strip() or None
    scope = (scope or "all").strip() or "all"
    redactor = _redactor or DeterministicPiiPhiRedactor()
    namespace = tenant_id or "local"
    tokens = _relevance_tokens(query)
    tenant_prefix = f"tenant:{tenant_id}:" if tenant_id else ""

    def scrub(text: Any, limit: int | None = None) -> str:
        out = _scrub_text(text, redactor, namespace=namespace)
        if limit is not None and len(out) > limit:
            out = out[:limit].rstrip() + " …[truncated]"
        return out

    def display_scope(value: Any) -> str:
        text = str(value or "shared")
        if tenant_prefix and text.startswith(tenant_prefix):
            text = text[len(tenant_prefix):] or "shared"
        return scrub(text, 120)

    # Client scope narrowing. Returns the set of stored scope values that
    # match, or None for "no narrowing". Another tenant's scope -> empty set.
    def scope_match_set() -> set[str] | None:
        if scope == "all":
            return None
        if not tenant_id:
            return {scope}
        if scope.startswith("tenant:"):
            if not scope.startswith(tenant_prefix):
                return set()
            suffix = scope[len(tenant_prefix):]
            return {scope, suffix} if suffix else {scope}
        return {scope, tenant_prefix + scope}

    allowed_scopes = scope_match_set()

    with store._get_conn() as conn:
        scopes = [dict(r) for r in conn.execute(
            "SELECT scope_id, name, scope_type FROM scopes").fetchall()]
        agents = [dict(r) for r in conn.execute(
            "SELECT agent_id, name, default_scope_id, status FROM agents").fetchall()]

        mem_sql = (
            "SELECT id, text, epistemic_class, lifecycle_status, metadata_json, created_at "
            "FROM memories WHERE lifecycle_status != 'forgotten'"
        )
        mem_params: list[Any] = []
        if tenant_id:
            if include_legacy:
                mem_sql += (" AND (json_extract(metadata_json, '$.tenant_id') = ?"
                            " OR json_extract(metadata_json, '$.tenant_id') IS NULL)")
            else:
                mem_sql += " AND json_extract(metadata_json, '$.tenant_id') = ?"
            mem_params.append(tenant_id)
        mem_sql += " ORDER BY created_at DESC"
        raw_mems = conn.execute(mem_sql, mem_params).fetchall()

        raw_rels = conn.execute(
            "SELECT relation_id, subject, predicate, object, confidence, "
            "evidence_links_json, created_at FROM relations ORDER BY rowid ASC"
        ).fetchall()
        raw_entity_rows = conn.execute(
            "SELECT entity_id, label, evidence_links_json FROM entities ORDER BY rowid ASC"
        ).fetchall()

        th_sql = (
            "SELECT exchange_id, session_id, agent_id, thinking_text, prompt_text, "
            "response_text, created_at, scope_id FROM exchanges WHERE thinking_text != ''"
        )
        th_params: list[Any] = []
        if tenant_id:
            like = tenant_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            th_sql += " AND (session_id LIKE ? ESCAPE '\\' OR scope_id LIKE ? ESCAPE '\\')"
            th_params.extend([like, like])
        th_sql += " ORDER BY rowid DESC LIMIT 50"
        raw_thoughts = conn.execute(th_sql, th_params).fetchall()

    # --- Memories: tenant filter already in SQL; apply scope narrowing. ---
    eligible: list[dict[str, Any]] = []
    for m in raw_mems:
        try:
            meta = json.loads(m["metadata_json"])
        except Exception:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        if tenant_id:
            owner = meta.get("tenant_id")
            # Belt-and-braces re-check of the SQL filter.
            if owner != tenant_id and not (owner is None and include_legacy):
                continue
        m_scope = str(meta.get("scope") or "shared")
        if allowed_scopes is not None and m_scope not in allowed_scopes:
            continue
        eligible.append({
            "id": m["id"],
            "text": scrub(m["text"], MAX_CONTEXT_MEMORY_CHARS),
            "epistemic_class": m["epistemic_class"],
            "scope": display_scope(m_scope),
            "agent_id": scrub(meta.get("agent_id"), 120) or None,
            "para": _scrub_value(meta.get("para", {}), redactor, namespace=namespace),
            "triples": _scrub_value(meta.get("triples", []), redactor, namespace=namespace),
            "created_at": m["created_at"],
            "_score": _relevance_score(str(m["text"]), tokens),
        })

    epistemic_priority = {
        "rule": 0, "decision": 1, "goal": 2, "fact": 3,
        "belief": 4, "inference": 5, "observation": 6,
    }
    # raw_mems is newest-first; stable sort keeps recency within a rank.
    eligible.sort(key=lambda item: (
        -item["_score"],
        epistemic_priority.get(str(item["epistemic_class"]).lower(), 3),
    ))
    eligible_ids = {item["id"] for item in eligible}
    memories = eligible[:max(0, max_memories)]
    for item in memories:
        item.pop("_score", None)

    epistemic_buckets: dict[str, list[dict[str, Any]]] = {
        "rule": [], "decision": [], "fact": [], "goal": [],
        "belief": [], "inference": [], "observation": [],
    }
    for item in memories:
        ep_key = str(item["epistemic_class"]).lower()
        epistemic_buckets[ep_key if ep_key in epistemic_buckets else "fact"].append(item)

    # --- Relations / entities: evidence-gated in tenant mode. ---
    def evidence_ids(raw: Any) -> set[str]:
        try:
            parsed = json.loads(raw or "[]")
        except Exception:
            return set()
        return {str(v) for v in parsed} if isinstance(parsed, list) else set()

    relations: list[dict[str, Any]] = []
    for r in raw_rels:
        if tenant_id and not (evidence_ids(r["evidence_links_json"]) & eligible_ids):
            continue
        relations.append({
            "relation_id": r["relation_id"],
            "subject": scrub(r["subject"], 300),
            "predicate": scrub(r["predicate"], 300),
            "object": scrub(r["object"], 300),
            "confidence": r["confidence"],
            "created_at": r["created_at"],
            "_score": _relevance_score(
                f"{r['subject']} {r['predicate']} {r['object']}", tokens),
        })
    relations_available = len(relations)
    relations.sort(key=lambda rel: (-rel["_score"], -(rel["confidence"] or 0)))
    relations = relations[:max(0, max_relations)]
    for rel in relations:
        rel.pop("_score", None)

    entity_labels: list[str] = []
    seen_entities: set[str] = set()
    for row in raw_entity_rows:
        if tenant_id and not (evidence_ids(row["evidence_links_json"]) & eligible_ids):
            continue
        label = scrub(row["label"], 300)
        if label and label not in seen_entities:
            seen_entities.add(label)
            entity_labels.append(label)
    if tenant_id:
        # Entities named by admitted relations are tenant-derived too.
        for rel in relations:
            for label in (rel["subject"], rel["object"]):
                if label and label not in seen_entities:
                    seen_entities.add(label)
                    entity_labels.append(label)
    entities_available = len(entity_labels)
    entity_labels.sort(key=lambda label: (-_relevance_score(label, tokens), label.lower()))
    entity_labels = entity_labels[:max(0, max_entities)]

    # --- Chain-of-thought: tenant-prefixed sessions/scopes only. ---
    thoughts: list[dict[str, Any]] = []
    for th in raw_thoughts:
        if tenant_id:
            session_id = str(th["session_id"] or "")
            th_scope = str(th["scope_id"] or "")
            if not (session_id.startswith(tenant_prefix) or th_scope.startswith(tenant_prefix)):
                continue
            if allowed_scopes is not None and th_scope not in allowed_scopes:
                continue
        thoughts.append({
            "exchange_id": th["exchange_id"],
            "agent_id": scrub(th["agent_id"], 120),
            "thinking_text": scrub(th["thinking_text"], 280),
            "created_at": th["created_at"],
            "_score": _relevance_score(str(th["thinking_text"]), tokens),
        })
    thoughts_available = len(thoughts)
    thoughts.sort(key=lambda t: -t["_score"])  # stable: recency within rank
    thoughts = thoughts[:max(0, max_thoughts)]
    for t in thoughts:
        t.pop("_score", None)

    # --- Scopes / agents: tenant-owned or referenced by included memories. ---
    if tenant_id:
        included_scopes = {item["scope"] for item in memories}
        included_agents = {item["agent_id"] for item in memories if item["agent_id"]}
        scopes = [
            s for s in scopes
            if str(s["scope_id"]).startswith(tenant_prefix)
            or display_scope(s["scope_id"]) in included_scopes
        ]
        agents = [
            a for a in agents
            if str(a["default_scope_id"] or "").startswith(tenant_prefix)
            or a["agent_id"] in included_agents
        ]
    scopes = [{
        "scope_id": display_scope(s["scope_id"]),
        "name": scrub(s["name"], 200),
        "scope_type": s["scope_type"],
    } for s in scopes]
    agents = [{
        "agent_id": scrub(a["agent_id"], 120),
        "name": scrub(a["name"], 200),
        "default_scope_id": display_scope(a["default_scope_id"]),
        "status": a["status"],
    } for a in agents]

    # --- Formatted topology (redacted, capped). ---
    topo_lines: list[str] = []
    topo_lines.append(f"## KNOWLEDGE GRAPH CONTEXT (Scope: {display_scope(scope)})")
    topo_lines.append(
        "- Tenant-scoped, secret/PII/PHI-redacted, minimized context"
        if tenant_id else
        "- Secret/PII/PHI-redacted, minimized context"
    )
    topo_lines.append(f"- Memories included: {len(memories)} of {len(eligible)} eligible")
    topo_lines.append(f"- Relational links included: {len(relations)} of {relations_available} eligible")
    topo_lines.append(f"- Knowledge entities included: {len(entity_labels)} of {entities_available} eligible")
    topo_lines.append(f"- Registered scopes: {len(scopes)}")
    topo_lines.append(f"- Agents: {len(agents)}")

    rules = epistemic_buckets.get("rule", [])
    topo_lines.append(f"\n### 1. GOVERNANCE RULES & INVARIANTS ({len(rules)} nodes):")
    for r in rules:
        topo_lines.append(f"- [{r['id']}] (Scope: {r['scope']}): {r['text']}")

    decisions = epistemic_buckets.get("decision", [])
    topo_lines.append(f"\n### 2. ARCHITECTURAL DECISIONS ({len(decisions)} nodes):")
    for d in decisions:
        topo_lines.append(f"- [{d['id']}] (Scope: {d['scope']}): {d['text']}")

    facts = (
        epistemic_buckets.get("goal", []) + epistemic_buckets.get("fact", [])
        + epistemic_buckets.get("belief", []) + epistemic_buckets.get("inference", [])
        + epistemic_buckets.get("observation", [])
    )
    topo_lines.append(f"\n### 3. GROUNDED FACTS & KNOWLEDGE ({len(facts)} nodes):")
    for f in facts:
        topo_lines.append(f"- [{f['id']}] (Scope: {f['scope']}): {f['text']}")

    topo_lines.append(f"\n### 4. RELATIONAL PROPOSITIONS ({len(relations)} edges):")
    for rel in relations:
        topo_lines.append(
            f"- [{rel['subject']}] ──({rel['predicate']})──▶ [{rel['object']}] "
            f"(Conf: {rel.get('confidence', 0.95)})"
        )

    topo_lines.append(f"\n### 5. KNOWLEDGE ENTITY CATALOG ({len(entity_labels)} vertices):")
    topo_lines.append(", ".join(entity_labels))

    if thoughts:
        topo_lines.append(f"\n### 6. RECENT AGENT CHAIN-OF-THOUGHT REASONING ({len(thoughts)} deliberated turns):")
        for th in thoughts:
            preview = th["thinking_text"].replace("\n", " ")
            topo_lines.append(f"- Agent {th['agent_id']} ({str(th['created_at'])[:19]}): {preview}")

    formatted_topology = "\n".join(topo_lines)
    if len(formatted_topology) > MAX_CONTEXT_TOPOLOGY_CHARS:
        cut = formatted_topology.rfind("\n", 0, MAX_CONTEXT_TOPOLOGY_CHARS)
        formatted_topology = (
            formatted_topology[:cut if cut > 0 else MAX_CONTEXT_TOPOLOGY_CHARS]
            + "\n…[context truncated]"
        )

    return {
        "scopes": scopes,
        "agents": agents,
        "memories": memories,
        "epistemic_buckets": epistemic_buckets,
        "relations": relations,
        "entities": entity_labels,
        "thoughts": thoughts,
        "formatted_topology": formatted_topology,
        "stats": {
            "total_memories": len(memories),
            "total_relations": len(relations),
            "total_entities": len(entity_labels),
            "total_scopes": len(scopes),
            "total_agents": len(agents),
            "memories_available": len(eligible),
            "relations_available": relations_available,
            "entities_available": entities_available,
            "thoughts_available": thoughts_available,
            "truncated": (
                len(memories) < len(eligible)
                or len(relations) < relations_available
                or len(entity_labels) < entities_available
                or len(thoughts) < thoughts_available
            ),
        },
    }


async def run_graph_synthesis(
    store: SuperCortexStore,
    scope: str = "all",
    focus: str = "",
    provider: ProviderRecord | None = None,
    *,
    tenant_id: str | None = None,
    include_legacy: bool = False,
) -> dict[str, Any]:
    """Synthesize patterns/insights over the caller's tenant-scoped, redacted, capped graph context."""
    if not provider:
        raise ValueError("An active inference provider (Claude, Gemini, or OpenAI) is required for graph synthesis.")

    redactor = DeterministicPiiPhiRedactor()
    graph_ctx = assemble_full_graph_context(
        store, scope=scope, tenant_id=tenant_id, include_legacy=include_legacy,
        query=focus, _redactor=redactor,
    )
    safe_focus = _scrub_text(focus, redactor, namespace=tenant_id or "local")
    safe_scope = _scrub_text(scope, redactor, namespace=tenant_id or "local")

    system_prompt = (
        "You are the Super-Cortex Cognitive Architect. You have visibility over a tenant-scoped, "
        "redacted, minimized slice of the knowledge graph dataset of autonomous AI agents. "
        "Formulate rigorous, mathematically grounded strategic summaries, highlight "
        "governance invariant compliance, and formulate actionable new knowledge axioms."
    )
    user_prompt = (
        f"You have been provided with the knowledge graph context below for scope '{safe_scope}'.\n"
        f"{f'User Operational Focus / Goal: {safe_focus}' if safe_focus else ''}\n\n"
        f"{graph_ctx['formatted_topology']}\n\n"
        "Please provide a comprehensive analytical report covering:\n"
        "1. **Core Architectural Insights**: Synthesis of overarching operational themes, policies, and active capabilities.\n"
        "2. **Risk & Governance Boundaries**: Verification of stop-losses, scope boundaries, and AIS invariants.\n"
        "3. **Proposed New Graph Axioms**: 3 concise, high-value propositions with epistemic classes (rule or fact) "
        "that should be committed into the 3D graph to bridge disparate concepts."
    )

    result = await call_llm(prompt=user_prompt, system_prompt=system_prompt, provider=provider)
    return {
        "scope": scope,
        "synthesis": result["text"],
        "model": result["model"],
        "provider": result["provider"],
        "elapsed_ms": result["elapsed_ms"],
        "tokens": result["tokens"],
        "stats": graph_ctx["stats"],
    }


async def run_link_discovery(
    store: SuperCortexStore,
    scope: str = "all",
    provider: ProviderRecord | None = None,
    *,
    tenant_id: str | None = None,
    include_legacy: bool = False,
) -> dict[str, Any]:
    """Use the LLM over the caller's tenant-scoped, redacted, capped graph context to discover latent links."""
    if not provider:
        raise ValueError("An active inference provider is required for link discovery.")

    graph_ctx = assemble_full_graph_context(
        store, scope=scope, tenant_id=tenant_id, include_legacy=include_legacy,
    )
    entities = graph_ctx["entities"]
    relations = graph_ctx["relations"]
    memories = graph_ctx["memories"]

    if not entities and not memories:
        return {"discovered_links": [], "count": 0, "provider": provider.name}

    entity_list_str = ", ".join(f'"{e}"' for e in entities)
    existing_rels_str = "\n".join(f"- {r['subject']} ──({r['predicate']})──▶ {r['object']}" for r in relations)

    system_prompt = (
        "You are the Super-Cortex Relational Graph Engine. You have access to a tenant-scoped, "
        "redacted, minimized slice of the knowledge graph. "
        "Your mission is to discover latent, non-obvious, high-confidence semantic relationships (Subject-Object-Predicate triples) "
        "between existing entities and concepts.\n"
        "Output ONLY a valid JSON array of objects with the exact schema:\n"
        '[{"subject": "Entity A", "predicate": "relation_verb", "object": "Entity B", "confidence": 0.95, "rationale": "one sentence explanation"}]'
    )
    user_prompt = (
        f"Current Graph Entities ({len(entities)} vertices):\n{entity_list_str}\n\n"
        f"Existing Graph Relations ({len(relations)} edges):\n{existing_rels_str}\n\n"
        f"Graph Context Summary:\n{graph_ctx['formatted_topology']}\n\n"
        "Discover 6 to 12 new, high-value relational edges that connect previously unlinked or isolated entities. "
        "Ensure subjects and objects match or clearly map to existing knowledge entities. Output ONLY the JSON array."
    )

    res = await call_llm(
        prompt=user_prompt,
        system_prompt=system_prompt,
        provider=provider,
        response_mime_type="application/json",
    )
    raw_text = res["text"].strip()

    # Extract JSON array
    discovered_links: list[dict[str, Any]] = extract_json_array(raw_text)
    if not discovered_links:
        logger.warning(
            "Failed to parse discovered links from model response: %s",
            scrub_error_text(raw_text[:300]),
        )

    return {
        "discovered_links": discovered_links,
        "count": len(discovered_links),
        "model": res["model"],
        "provider": res["provider"],
        "elapsed_ms": res["elapsed_ms"],
        "stats": graph_ctx["stats"],
    }


async def run_graph_rag_query(
    store: SuperCortexStore,
    query: str,
    scope: str = "all",
    provider: ProviderRecord | None = None,
    *,
    tenant_id: str | None = None,
    include_legacy: bool = False,
) -> dict[str, Any]:
    """Grounded QA over the caller's tenant-scoped, redacted, retrieval-ranked graph context."""
    if not provider:
        raise ValueError("An active inference provider is required for graph query.")

    redactor = DeterministicPiiPhiRedactor()
    graph_ctx = assemble_full_graph_context(
        store, scope=scope, tenant_id=tenant_id, include_legacy=include_legacy,
        query=query, _redactor=redactor,
    )
    # Same redactor/namespace as the context, so a PII value in the query
    # pseudonymizes identically to the same value inside a memory.
    safe_query = _scrub_text(query, redactor, namespace=tenant_id or "local")

    system_prompt = (
        "You are the Super-Cortex Grounded Graph Oracle. You have access to a tenant-scoped, "
        "redacted, minimized slice of the knowledge graph "
        "(memory nodes, epistemic rules, decisions, facts, and relational edges). "
        "Answer user queries strictly grounded in the provided graph evidence. "
        "Always cite specific memory IDs (e.g. `[mem_...]`) when asserting rules or facts."
    )
    user_prompt = (
        f"User Query: {safe_query}\n\n"
        f"--- GRAPH EVIDENCE DATASET ---\n"
        f"{graph_ctx['formatted_topology']}\n\n"
        "Provide an authoritative, clear answer grounded in the verified graph evidence above."
    )

    res = await call_llm(prompt=user_prompt, system_prompt=system_prompt, provider=provider)

    # Detect cited memory IDs in response
    cited_ids = list(set(re.findall(r"mem_[a-f0-9]{12,16}", res["text"])))

    return {
        "query": query,
        "answer": res["text"],
        "cited_ids": cited_ids,
        "model": res["model"],
        "provider": res["provider"],
        "elapsed_ms": res["elapsed_ms"],
        "tokens": res["tokens"],
        "stats": graph_ctx["stats"],
    }
