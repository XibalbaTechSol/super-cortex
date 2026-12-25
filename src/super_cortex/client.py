from __future__ import annotations

import logging
import math
import re
from collections import Counter
from typing import Any
import httpx

from .config import SuperCortexConfig

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _cosine_lexical(q_tokens: list[str], d_tokens: list[str]) -> float:
    if not q_tokens or not d_tokens:
        return 0.0
    qc = Counter(q_tokens)
    dc = Counter(d_tokens)
    dot = sum(qc[t] * dc[t] for t in qc if t in dc)
    if dot == 0:
        return 0.0
    q_norm = math.sqrt(sum(v * v for v in qc.values()))
    d_norm = math.sqrt(sum(v * v for v in dc.values()))
    return float(dot) / max(1e-9, q_norm * d_norm)


class LocalCortexClient:
    """Native in-process memory & hybrid search engine backed by ProvenanceStore.

    Replaces the legacy external Supermemory daemon (:6767) with zero external
    process dependencies and sub-millisecond deterministic local retrieval.
    """

    def __init__(self, store: Any, config: SuperCortexConfig | None = None) -> None:
        self.store = store
        self.config = config or SuperCortexConfig()
        self.base_url = "native://local-sqlite"

    async def ping(self) -> bool:
        return True

    async def list_namespaces(self) -> list[str]:
        mems = self.store.list_memories()
        namespaces = sorted({
            (m.namespace if hasattr(m, "namespace") else m.get("namespace")) or "shared"
            for m in mems
        })
        return namespaces or [self.config.shared_namespace]

    async def ingest_document(
        self,
        namespace: str,
        content: str,
        doc_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "id": doc_id,
            "namespace": namespace,
            "status": "native_local",
            "engine": "super_cortex_native",
            "metadata": metadata or {},
        }

    async def get_document(self, namespace: str, doc_id: str) -> dict[str, Any]:
        mem = self.store.get_memory(doc_id)
        if not mem:
            raise SupermemoryClientError(f"Document '{doc_id}' not found in local store")
        return {
            "id": mem.id,
            "namespace": mem.namespace,
            "content": mem.text,
            "metadata": mem.metadata,
        }

    async def delete_documents(self, namespace: str, doc_ids: list[str]) -> dict[str, Any]:
        deleted = 0
        for did in doc_ids:
            if self.store.get_memory(did):
                self.store.update_memory_status(did, "forgotten")
                deleted += 1
        return {"deleted": deleted, "namespace": namespace, "status": "native_local"}

    async def search(
        self,
        namespace: str,
        query: str,
        filter_expr: dict[str, Any] | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        q_tokens = _tokenize(query)
        q_lower = (query or "").lower().strip()
        mems = self.store.list_memories()
        scored: list[tuple[float, Any]] = []
        for m in mems:
            m_ns = (m.namespace if hasattr(m, "namespace") else m.get("namespace")) or ""
            m_status = (m.lifecycle_status if hasattr(m, "lifecycle_status") else m.get("lifecycle_status")) or "active"
            if m_status in ("forgotten", "tombstoned"):
                continue
            if namespace and namespace not in ("all", "*") and m_ns and m_ns != namespace:
                continue
            text = (m.text if hasattr(m, "text") else m.get("text")) or ""
            d_tokens = _tokenize(text)
            sim = _cosine_lexical(q_tokens, d_tokens)
            if q_lower and q_lower in text.lower():
                sim = min(1.0, sim + 0.35)
            if sim > 0.0 or not q_lower:
                scored.append((round(sim, 4), m))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        out: list[dict[str, Any]] = []
        for sim, m in scored[:limit]:
            mid = m.id if hasattr(m, "id") else m.get("id")
            text = (m.text if hasattr(m, "text") else m.get("text")) or ""
            meta = (m.metadata if hasattr(m, "metadata") else m.get("metadata")) or {}
            out.append({
                "id": mid,
                "documentId": mid,
                "chunk": text,
                "memory": text,
                "similarity": sim,
                "metadata": meta,
                "included": {"document": {"id": mid, "content": text}},
            })
        return out

    async def get_profile(
        self,
        namespace: str,
        filter_expr: dict[str, Any] | None = None,
        buckets: list[str] | None = None,
    ) -> dict[str, Any]:
        mems = self.store.list_memories()
        profile_buckets: dict[str, list[dict[str, Any]]] = {
            "static": [],
            "dynamic": [],
            "rules": [],
            "goals": [],
        }
        for m in mems:
            m_ns = (m.namespace if hasattr(m, "namespace") else m.get("namespace")) or ""
            if namespace and namespace not in ("all", "*") and m_ns and m_ns != namespace:
                continue
            ep = (m.epistemic_class if hasattr(m, "epistemic_class") else m.get("epistemic_class")) or "fact"
            entry = {
                "id": m.id if hasattr(m, "id") else m.get("id"),
                "text": (m.text if hasattr(m, "text") else m.get("text")) or "",
                "epistemic_class": ep,
            }
            if ep == "rule":
                profile_buckets["rules"].append(entry)
                profile_buckets["static"].append(entry)
            elif ep == "goal":
                profile_buckets["goals"].append(entry)
                profile_buckets["dynamic"].append(entry)
            elif ep in ("fact", "decision"):
                profile_buckets["static"].append(entry)
            else:
                profile_buckets["dynamic"].append(entry)
        return {
            "namespace": namespace,
            "engine": "super_cortex_native",
            "profile": profile_buckets,
        }


class SupermemoryClientError(Exception):
    """Base exception for memory client errors."""


class SupermemoryClient:
    """Async HTTP client for the Supermemory Local REST API."""

    def __init__(self, config: SuperCortexConfig | None = None) -> None:
        self.config = config or SuperCortexConfig()
        self.base_url = self.config.supermemory_url.rstrip("/")
        self.api_key = self.config.supermemory_api_key

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def ping(self) -> bool:
        """Check if Supermemory Local is alive and accepting requests."""
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{self.base_url}/namespaces", headers=self._headers())
                return resp.status_code == 200
        except Exception:
            return False

    async def list_namespaces(self) -> list[str]:
        """List all active namespaces in Supermemory Local."""
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{self.base_url}/namespaces", headers=self._headers())
            if resp.status_code != 200:
                raise SupermemoryClientError(
                    f"Failed to list namespaces: {resp.status_code} {resp.text}"
                )
            data = resp.json()
            return [
                ns.get("namespace") or ns.get("name") or str(ns)
                if isinstance(ns, dict)
                else str(ns)
                for ns in data.get("namespaces", [])
            ]

    async def ingest_document(
        self,
        namespace: str,
        content: str,
        doc_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Ingest a document/memory into Supermemory Local."""
        payload: dict[str, Any] = {"content": content}
        if doc_id:
            payload["id"] = doc_id
        if metadata:
            payload["metadata"] = metadata

        url = f"{self.base_url}/ns/{namespace}/document"
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, json=payload, headers=self._headers())
            if resp.status_code not in (200, 201, 202):
                raise SupermemoryClientError(
                    f"Ingest document failed: {resp.status_code} {resp.text}"
                )
            return resp.json()

    async def get_document(self, namespace: str, doc_id: str) -> dict[str, Any]:
        """Retrieve a document by ID."""
        url = f"{self.base_url}/ns/{namespace}/document/{doc_id}"
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=self._headers())
            if resp.status_code != 200:
                raise SupermemoryClientError(
                    f"Get document '{doc_id}' failed: {resp.status_code} {resp.text}"
                )
            return resp.json()

    async def delete_documents(self, namespace: str, doc_ids: list[str]) -> dict[str, Any]:
        """Delete documents from a namespace."""
        url = f"{self.base_url}/ns/{namespace}/document"
        async with httpx.AsyncClient(timeout=10.0) as client:
            req = client.build_request("DELETE", url, json={"ids": doc_ids}, headers=self._headers())
            resp = await client.send(req)
            if resp.status_code != 200:
                raise SupermemoryClientError(
                    f"Delete documents failed: {resp.status_code} {resp.text}"
                )
            return resp.json()

    async def search(
        self,
        namespace: str,
        query: str,
        filter_expr: dict[str, Any] | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Semantic search against Supermemory Local.

        `limit` is sent to the server (its default is 10, which used to cap every request), and
        source documents are requested so a hit can be traced to the memory it came from: a
        hit's own `id` names a chunk or learned memory, not the document.
        """
        payload: dict[str, Any] = {"query": query, "limit": limit, "include": {"documents": True}}
        if filter_expr:
            payload["filter"] = filter_expr

        url = f"{self.base_url}/ns/{namespace}/search"
        # Engine hybrid search embeds on CPU and takes ~12s on provisioned corpora;
        # a 15s client timeout truncated those calls into silent empty results.
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, json=payload, headers=self._headers())
            if resp.status_code != 200:
                raise SupermemoryClientError(
                    f"Search failed: {resp.status_code} {resp.text}"
                )
            data = resp.json()
            results = data.get("results", [])
            return results[:limit]

    async def get_profile(
        self,
        namespace: str,
        filter_expr: dict[str, Any] | None = None,
        buckets: list[str] | None = None,
    ) -> dict[str, Any]:
        """Retrieve synthesized profile buckets for a namespace."""
        payload: dict[str, Any] = {}
        if filter_expr:
            payload["filter"] = filter_expr
        if buckets:
            payload["buckets"] = buckets

        url = f"{self.base_url}/ns/{namespace}/profile"
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, json=payload, headers=self._headers())
            if resp.status_code != 200:
                raise SupermemoryClientError(
                    f"Get profile failed: {resp.status_code} {resp.text}"
                )
            return resp.json()

    # -- session extraction (SuperCortex engine only) ----------------------------------------

    async def _extraction_post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, json=payload, headers=self._headers())
        if resp.status_code == 404:
            raise SupermemoryClientError(
                "session extraction needs the SuperCortex engine; this backend does not serve it "
                f"({self.base_url})"
            )
        if resp.status_code != 200:
            raise SupermemoryClientError(f"Extraction request failed: {resp.status_code} {resp.text}")
        return resp.json()

    async def claim_extraction(self, namespace: str, limit: int = 5) -> dict[str, Any]:
        """Lease pending documents and get the extractor prompt to run on the caller's model."""
        return await self._extraction_post(f"/ns/{namespace}/extraction/claim", {"limit": limit})

    async def submit_extraction(
        self,
        claim_id: str,
        model: str,
        documents: list[dict[str, Any]] | None = None,
        proposals: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Submit the caller's extraction for a claim; the engine grounds and stores it."""
        payload: dict[str, Any] = {"model": model}
        if documents is not None:
            payload["documents"] = documents
        if proposals is not None:
            payload["proposals"] = proposals
        return await self._extraction_post(f"/extraction/claims/{claim_id}/submit", payload)

    async def release_extraction(self, claim_id: str) -> dict[str, Any]:
        """Give a claim back unfinished; its documents return to the queue."""
        return await self._extraction_post(f"/extraction/claims/{claim_id}/release", {})
