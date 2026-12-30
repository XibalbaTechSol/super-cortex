"""MongoDB-backed engine store: documents, chunks, keyword index, vectors.

This is the MongoDB port of :class:`super_cortex.engine.store.EngineStore`. It
keeps the SQLite store's public method names, parameters and return shapes so
the runtime can be switched over later without touching callers. The SQLite
store stays the runtime until that cutover.

Design notes:

* One collection per concept (``engine_documents``, ``engine_chunks``, ...).
  Every document is stamped with ``tenant_id`` and ``namespace_id`` and every
  query goes through the caller's :class:`TenantContext`.
* Multi-write mutations use the same ``_transaction``/``_SessionScoped``
  pattern as ``mongo/bitemporal.py``: a real MongoDB transaction on Atlas
  replica sets, and a plain sequence of writes under mongomock (which has no
  sessions).
* The SQLite keyword index is FTS5 with the ``porter unicode61`` tokenizer.
  Since MongoDB has no equivalent synchronous index here, tokens are stored
  beside each row and ranked in Python with the exact FTS5 BM25 formula
  (including its ``1e-6`` IDF floor). The Atlas Search definitions for the
  same text live in ``search_indexes.py`` as the server-side alternative.
* Vectors are stored as arrays of float32-exact doubles and scored with the
  same exact dot product as the SQLite Python fallback. Embedders return
  L2-normalised vectors, so that dot product is the cosine similarity.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Any, Iterator

from ..engine.chunking import chunk_text
from ..engine.embedder import Embedder
from ..engine.policy import RetentionPolicy, build_policy, default_preset
from ..memory_model import (
    epistemic_class_for_kind,
    infer_memory_type,
    legacy_kind_for_epistemic,
    normalize_kind,
)
from .schema import SCHEMA_VERSION
from .tenancy import TenantContext

_STOPWORDS = frozenset(
    "a an and are as at be by did do does for from has have how i in is it its of on or that the "
    "their there this to was were what when where which who why will with you your we our".split()
)

#: Sentinel namespace for the tenant-wide LLM request counter. It is a
#: deployment budget, not namespace data, but keeping it tenant-scoped means
#: the tenancy guard still applies to every query.
TENANT_SCOPE = "__tenant__"

_SESSION_METHODS = frozenset({
    "aggregate", "bulk_write", "count_documents", "delete_many", "delete_one",
    "find", "find_one", "insert_one", "replace_one", "update_many", "update_one",
})


class _SessionScoped:
    """A collection that injects the active session into every operation."""

    def __init__(self, collection: Any, session: Any) -> None:
        self._collection = collection
        self._session = session

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._collection, name)
        if self._session is None or name not in _SESSION_METHODS:
            return attribute
        return partial(attribute, session=self._session)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _f32(value: float) -> float:
    """Round to the float32 the SQLite store persists, so scores match exactly."""
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


def quota_day() -> str:
    """Gemini's daily quotas reset at midnight Pacific, so the counter rolls over then too."""
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()


_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_NON_WORD = re.compile(r"[^0-9a-z]+")


def match_key(text: str) -> str:
    """Lowercased word sequence of the text as rendered: link text kept, markup and punctuation gone."""
    return _NON_WORD.sub(" ", _LINK.sub(r"\1", text).lower()).strip()


def content_hash(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ChunkHit:
    chunk_id: str
    doc_id: str
    namespace: str
    content: str
    ordinal: int


# -- FTS5-compatible tokenizer and BM25 -----------------------------------------------------


class _PorterStemmer:
    """Porter's original stemmer, matching FTS5's ``porter`` tokenizer.

    FTS5 drops the final ``s`` of a three-letter ``ies`` ("ies" -> "ie") instead
    of rewriting it to ``i``; the length guard in ``step1ab`` keeps that quirk.
    """

    def cons(self, i: int) -> bool:
        ch = self.b[i]
        if ch in "aeiou":
            return False
        if ch == "y":
            return True if i == self.k0 else not self.cons(i - 1)
        return True

    def m(self) -> int:
        n = 0
        i = self.k0
        while True:
            if i > self.j:
                return n
            if not self.cons(i):
                break
            i += 1
        i += 1
        while True:
            while True:
                if i > self.j:
                    return n
                if self.cons(i):
                    break
                i += 1
            i += 1
            n += 1
            while True:
                if i > self.j:
                    return n
                if not self.cons(i):
                    break
                i += 1
            i += 1

    def vowelinstem(self) -> bool:
        return any(not self.cons(i) for i in range(self.k0, self.j + 1))

    def doublec(self, j: int) -> bool:
        if j < self.k0 + 1 or self.b[j] != self.b[j - 1]:
            return False
        return self.cons(j)

    def cvc(self, i: int) -> bool:
        if i < self.k0 + 2 or not self.cons(i) or self.cons(i - 1) or not self.cons(i - 2):
            return False
        return self.b[i] not in "wxy"

    def ends(self, s: str) -> bool:
        length = len(s)
        if s[-1] != self.b[self.k] or length > (self.k - self.k0 + 1):
            return False
        if self.b[self.k - length + 1:self.k + 1] != s:
            return False
        self.j = self.k - length
        return True

    def setto(self, s: str) -> None:
        self.b = self.b[:self.j + 1] + s + self.b[self.k + 1:]
        self.k = self.j + len(s)

    def r(self, s: str) -> None:
        if self.m() > 0:
            self.setto(s)

    def step1ab(self) -> None:
        if self.b[self.k] == "s":
            if self.ends("sses"):
                self.k -= 2
            elif self.ends("ies") and self.k > 2:
                self.setto("i")
            elif self.b[self.k - 1] != "s":
                self.k -= 1
        if self.ends("eed"):
            if self.m() > 0:
                self.k -= 1
        elif (self.ends("ed") or self.ends("ing")) and self.vowelinstem():
            self.k = self.j
            if self.ends("at"):
                self.setto("ate")
            elif self.ends("bl"):
                self.setto("ble")
            elif self.ends("iz"):
                self.setto("ize")
            elif self.doublec(self.k):
                self.k -= 1
                if self.b[self.k] in "lsz":
                    self.k += 1
            elif self.m() == 1 and self.cvc(self.k):
                self.setto("e")

    def step1c(self) -> None:
        if self.ends("y") and self.vowelinstem():
            self.b = self.b[:self.k] + "i" + self.b[self.k + 1:]

    def step2(self) -> None:
        if self.k <= self.k0:
            return
        ch = self.b[self.k - 1]
        if ch == "a":
            if self.ends("ational"):
                                     self.r("ate")
            elif self.ends("tional"):
                                      self.r("tion")
        elif ch == "c":
            if self.ends("enci"):
                                  self.r("ence")
            elif self.ends("anci"):
                                    self.r("ance")
        elif ch == "e":
            if self.ends("izer"):
                                  self.r("ize")
        elif ch == "l":
            if self.ends("bli"):
                                 self.r("ble")
            elif self.ends("alli"):
                                    self.r("al")
            elif self.ends("entli"):
                                     self.r("ent")
            elif self.ends("eli"):
                                   self.r("e")
            elif self.ends("ousli"):
                                     self.r("ous")
        elif ch == "o":
            if self.ends("ization"):
                                     self.r("ize")
            elif self.ends("ation"):
                                     self.r("ate")
            elif self.ends("ator"):
                                    self.r("ate")
        elif ch == "s":
            if self.ends("alism"):
                                   self.r("al")
            elif self.ends("iveness"):
                                       self.r("ive")
            elif self.ends("fulness"):
                                       self.r("ful")
            elif self.ends("ousness"):
                                       self.r("ous")
        elif ch == "t":
            if self.ends("aliti"):
                                   self.r("al")
            elif self.ends("iviti"):
                                     self.r("ive")
            elif self.ends("biliti"):
                                      self.r("ble")
        elif ch == "g":
            if self.ends("logi"):
                                  self.r("log")

    def step3(self) -> None:
        ch = self.b[self.k]
        if ch == "e":
            if self.ends("icate"):
                                   self.r("ic")
            elif self.ends("ative"):
                                     self.r("")
            elif self.ends("alize"):
                                     self.r("al")
        elif ch == "i":
            if self.ends("iciti"):
                                   self.r("ic")
        elif ch == "l":
            if self.ends("ical"):
                                  self.r("ic")
            elif self.ends("ful"):
                                   self.r("")
        elif ch == "s":
            if self.ends("ness"):
                                  self.r("")

    def step4(self) -> None:
        if self.k <= self.k0 + 1:
            return
        ch = self.b[self.k - 1]
        if ch == "a":
            if not self.ends("al"):
                                    return
        elif ch == "c":
            if not (self.ends("ance") or self.ends("ence")):
                                                             return
        elif ch == "e":
            if not self.ends("er"):
                                    return
        elif ch == "i":
            if not self.ends("ic"):
                                    return
        elif ch == "l":
            if not (self.ends("able") or self.ends("ible")):
                                                             return
        elif ch == "n":
            if not (self.ends("ant") or self.ends("ement") or self.ends("ment") or self.ends("ent")):
                                                                                                      return
        elif ch == "o":
            if self.ends("ion") and self.b[self.j] in "st":
                pass
            elif self.ends("ou"):
                pass
            else:
                return
        elif ch == "s":
            if not self.ends("ism"):
                                     return
        elif ch == "t":
            if not (self.ends("ate") or self.ends("iti")):
                                                           return
        elif ch == "u":
            if not self.ends("ous"):
                                     return
        elif ch == "v":
            if not self.ends("ive"):
                                     return
        elif ch == "z":
            if not self.ends("ize"):
                                     return
        else:
            return
        if self.m() > 1:
            self.k = self.j

    def step5(self) -> None:
        self.j = self.k
        if self.b[self.k] == "e":
            a = self.m()
            if a > 1 or (a == 1 and not self.cvc(self.k - 1)):
                self.k -= 1
        if self.b[self.k] == "l" and self.doublec(self.k) and self.m() > 1:
            self.k -= 1

    def stem(self, word: str) -> str:
        self.b = word
        self.k = len(word) - 1
        self.k0 = 0
        if self.k > 1:
            self.step1ab()
            self.step1c()
            self.step2()
            self.step3()
            self.step4()
            self.step5()
        return self.b[:self.k + 1]


def _tokenize(text: str) -> list[str]:
    """The ``porter unicode61`` tokenizer: fold case, strip diacritics, split, stem."""
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch)).lower()
    words = "".join(ch if ch.isalnum() else " " for ch in folded).split()
    stemmer = _PorterStemmer()
    return [stemmer.stem(word) for word in words]


def _query_phrases(query: str) -> list[list[str]]:
    """The query as FTS5 phrases: content words OR'd together, each tokenized.

    Mirrors ``engine.store.fts_query``: lowercase word tokens, stopwords and
    one-letter tokens dropped, duplicates removed, then the FTS tokenizer turns
    each into a (possibly multi-token) phrase.
    """
    tokens = [t for t in re.findall(r"[\w-]+", query.lower()) if t not in _STOPWORDS and len(t) > 1]
    phrases: list[list[str]] = []
    for token in dict.fromkeys(tokens):
        stems = _tokenize(token)
        if stems:
            phrases.append(stems)
    return phrases


def _phrase_freq(tokens: list[str], phrase: list[str]) -> int:
    if not phrase:
        return 0
    if len(phrase) == 1:
        return tokens.count(phrase[0])
    count = 0
    i = 0
    width = len(phrase)
    while i <= len(tokens) - width:
        if tokens[i:i + width] == phrase:
            count += 1
            i += width
        else:
            i += 1
    return count


_BM25_K1 = 1.2
_BM25_B = 0.75
_BM25_IDF_FLOOR = 1e-6


def _bm25_rank(
    rows: list[dict[str, Any]],
    phrases: list[list[str]],
    k: int,
    *,
    keep: Any,
) -> list[str]:
    """Rank ``rows`` by FTS5's BM25, best first, then apply the caller's filter.

    ``rows`` is the whole tenant corpus (the SQLite FTS table contains every
    namespace and status); ``keep`` filters the candidate rows afterwards,
    exactly like the SQL ``WHERE namespace = ? AND status IN (...)`` clauses
    that run after ``MATCH``.
    """
    if not phrases or not rows:
        return []
    total = len(rows)
    total_tokens = sum(len(row["tokens"]) for row in rows)
    avgdl = total_tokens / total
    hit_counts = [
        sum(1 for row in rows if _phrase_freq(row["tokens"], phrase) > 0) for phrase in phrases
    ]
    scored: list[tuple[str, float]] = []
    for row in rows:
        if not keep(row):
            continue
        tokens = row["tokens"]
        length = len(tokens)
        score = 0.0
        matched = False
        for phrase, hits in zip(phrases, hit_counts):
            freq = _phrase_freq(tokens, phrase)
            if not freq:
                continue
            matched = True
            idf = math.log((total - hits + 0.5) / (hits + 0.5))
            if idf < _BM25_IDF_FLOOR:
                idf = _BM25_IDF_FLOOR
            score += idf * (freq * (_BM25_K1 + 1.0)) / (
                freq + _BM25_K1 * (1.0 - _BM25_B + _BM25_B * length / avgdl)
            )
        if matched:
            scored.append((row["row_id"], score))
    # SQLite orders by bm25() ascending, i.e. the largest score first.
    scored.sort(key=lambda item: item[1], reverse=True)
    return [row_id for row_id, _ in scored[:k]]


class MongoEngineStore:
    """MongoDB implementation of the engine store surface.

    ``ctx`` owns tenancy: every namespace argument is checked against it, and
    every query is pre-filtered by tenant and namespace.
    """

    def __init__(
        self,
        db: Any,
        ctx: TenantContext,
        embedder: Embedder,
        max_chunk_chars: int = 800,
        *,
        transactional: bool | None = None,
    ) -> None:
        self._db = db
        self._ctx = ctx
        self.embedder = embedder
        self.max_chunk_chars = max_chunk_chars
        self._documents = db["engine_documents"]
        self._chunks = db["engine_chunks"]
        self._document_versions = db["engine_document_versions"]
        self._claims = db["engine_claims"]
        self._memories = db["engine_memories"]
        self._memory_sources = db["engine_memory_sources"]
        self._llm_requests = db["engine_llm_requests"]
        self._policies = db["engine_policies"]
        client = getattr(db, "client", None)
        if transactional is None:
            transactional = client is not None and hasattr(client, "start_session")
        self._client = client if transactional else None
        # Exact search in Python, matching the SQLite fallback backend.
        self.vector_backend = "python"

    # -- session and tenancy plumbing -------------------------------------------------------

    @staticmethod
    def _scoped(collection: Any, session: Any) -> Any:
        return _SessionScoped(collection, session)

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        if self._client is None:
            yield None
            return
        try:
            session = self._client.start_session()
            transaction = session.start_transaction()
            transaction.__enter__()
        except NotImplementedError:
            # Drivers without session support (mongomock) run without one;
            # the contract tests still exercise every query and write.
            yield None
            return
        try:
            yield session
        finally:
            try:
                transaction.__exit__(None, None, None)
            finally:
                session.__exit__(None, None, None)

    def _namespace(self, namespace: str) -> str:
        return self._ctx.require_namespace(namespace)

    def _scope(self, namespace: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        query: dict[str, Any] = {
            "tenant_id": self._ctx.tenant_id,
            "namespace_id": self._namespace(namespace),
        }
        if extra:
            query.update(extra)
        return query

    def _tenant_scope(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        query: dict[str, Any] = {
            "tenant_id": self._ctx.tenant_id,
            "namespace_id": {"$in": sorted(self._ctx.namespace_ids)},
        }
        if extra:
            query.update(extra)
        return query

    def _stamp(self, namespace: str, document: dict[str, Any]) -> dict[str, Any]:
        return {
            "tenant_id": self._ctx.tenant_id,
            "namespace_id": namespace,
            "schema_version": SCHEMA_VERSION,
            **document,
        }

    @staticmethod
    def _first(cursor: Any) -> dict[str, Any] | None:
        return next(iter(cursor), None)

    # -- retention policy ------------------------------------------------------------------

    @staticmethod
    def _policy_from_row(row: dict[str, Any] | None) -> RetentionPolicy:
        if row is None:
            return build_policy(default_preset())
        preset = row["preset"]
        if preset == "audit":
            return build_policy("audit")
        stored = row["policy_json"]
        return build_policy(preset, {k: v for k, v in stored.items() if k != "preset"})

    def get_policy(self, namespace: str) -> RetentionPolicy:
        row = self._policies.find_one(self._scope(namespace), {"_id": 0})
        return self._policy_from_row(row)

    def set_policy(
        self, namespace: str, preset: str, overrides: dict[str, Any] | None = None
    ) -> RetentionPolicy:
        policy = build_policy(preset, overrides)
        current = self.get_policy(namespace)
        stored = self._stored_preset(namespace)
        if stored is not None and current.preset == "audit" and policy != current:
            raise PermissionError(
                "audit retention is a one-way lock; use a new namespace for a different policy"
            )
        with self._transaction() as session:
            self._write_policy(namespace, policy, session)
        return policy

    def _stored_preset(self, namespace: str) -> str | None:
        row = self._policies.find_one(self._scope(namespace), {"_id": 0, "preset": 1})
        return row["preset"] if row else None

    def _policy_tx(self, namespace: str, session: Any) -> RetentionPolicy:
        row = self._scoped(self._policies, session).find_one(self._scope(namespace), {"_id": 0})
        return self._policy_from_row(row)

    def _write_policy(self, namespace: str, policy: RetentionPolicy, session: Any = None) -> None:
        body = {k: v for k, v in policy.as_dict().items() if k != "locked"}
        now = _now()
        self._scoped(self._policies, session).update_one(
            self._scope(namespace),
            {
                "$set": {"preset": policy.preset, "policy_json": body, "set_at": now, "updated_at": now},
                "$setOnInsert": {"schema_version": SCHEMA_VERSION, "created_at": now},
            },
            upsert=True,
        )

    def _pin_policy(self, namespace: str, session: Any) -> RetentionPolicy:
        """First write stores the effective policy, so a later default change cannot rewrite history."""
        policies = self._scoped(self._policies, session)
        row = policies.find_one(self._scope(namespace), {"_id": 0})
        policy = self._policy_from_row(row)
        if row is None:
            self._write_policy(namespace, policy, session)
        return policy

    # -- documents -------------------------------------------------------------------------

    def upsert_document(
        self,
        namespace: str,
        content: str,
        doc_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        task_type: str = "memory",
        dreaming: str = "dynamic",
    ) -> dict[str, Any]:
        if task_type not in ("memory", "superrag"):
            raise ValueError("taskType must be memory or superrag")
        if dreaming not in ("dynamic", "instant"):
            raise ValueError("dreaming must be dynamic or instant")
        policy = self.get_policy(namespace)
        dream_status = "pending" if task_type == "memory" and policy.dreaming == "auto" else "skipped"
        content = content.strip()
        if not content:
            raise ValueError("content must not be empty")
        doc_id = doc_id or uuid.uuid4().hex
        digest = content_hash(content)
        meta_json = json.dumps(metadata or {}, sort_keys=True)
        existing = self._documents.find_one(
            self._scope(namespace, {"doc_id": doc_id}), {"_id": 0, "content_hash": 1, "metadata_json": 1}
        )
        if existing and existing["content_hash"] == digest and existing["metadata_json"] == meta_json:
            return {"id": doc_id, "status": "unchanged"}
        if existing and existing["content_hash"] == digest:
            with self._transaction() as session:
                now = _now()
                self._pin_policy(namespace, session)
                version = self._record_version(
                    namespace, doc_id, content, digest, meta_json, task_type, now, session
                )
                self._scoped(self._documents, session).update_one(
                    self._scope(namespace, {"doc_id": doc_id}),
                    {"$set": {"metadata_json": meta_json, "updated_at": now}},
                )
            return {"id": doc_id, "status": "updated", "version": version}
        chunks = chunk_text(content, self.max_chunk_chars)
        # Embed before the write transaction: a slow model call must not hold it.
        vectors = self.embedder.embed(chunks)
        now = _now()
        with self._transaction() as session:
            self._delete_chunks(namespace, [doc_id], session)
            self._pin_policy(namespace, session)
            self._detach_sources(namespace, [doc_id], session)
            version = self._record_version(
                namespace, doc_id, content, digest, meta_json, task_type, now, session
            )
            self._scoped(self._documents, session).update_one(
                self._scope(namespace, {"doc_id": doc_id}),
                {
                    "$set": {
                        "content": content,
                        "metadata_json": meta_json,
                        "content_hash": digest,
                        "updated_at": now,
                        "task_type": task_type,
                        "dreaming": dreaming,
                        "dream_status": dream_status,
                        "dream_attempts": 0,
                        "dream_claim": None,
                        "dream_claim_until": None,
                        "raw_dropped": 0,
                    },
                    "$setOnInsert": {"doc_id": doc_id, "schema_version": SCHEMA_VERSION, "created_at": now},
                },
                upsert=True,
            )
            chunks_collection = self._scoped(self._chunks, session)
            for ordinal, (chunk, vector) in enumerate(zip(chunks, vectors)):
                chunk_id = f"{doc_id}#{ordinal}"
                chunks_collection.insert_one(
                    self._stamp(
                        namespace,
                        {
                            "chunk_id": chunk_id,
                            "doc_id": doc_id,
                            "ordinal": ordinal,
                            "content": chunk,
                            "model_key": self.embedder.model_key,
                            "embedding": [_f32(value) for value in vector],
                            "tokens": _tokenize(chunk),
                            "created_at": now,
                            "updated_at": now,
                        },
                    )
                )
        return {
            "id": doc_id,
            "status": "updated" if existing else "created",
            "chunks": len(chunks),
            "version": version,
        }

    def _record_version(
        self,
        namespace: str,
        doc_id: str,
        content: str,
        digest: str,
        meta_json: str,
        task_type: str,
        now: str,
        session: Any,
    ) -> int:
        """Append a received version; mark the previous current one replaced."""
        versions = self._scoped(self._document_versions, session)
        last = self._first(
            versions.find(self._scope(namespace, {"doc_id": doc_id}), {"_id": 0, "version": 1})
            .sort("version", -1)
            .limit(1)
        )
        version = ((last or {}).get("version") or 0) + 1
        versions.update_many(
            self._scope(namespace, {"doc_id": doc_id, "replaced_at": None, "deleted_at": None}),
            {"$set": {"replaced_at": now}},
        )
        versions.insert_one(
            self._stamp(
                namespace,
                {
                    "doc_id": doc_id,
                    "version": version,
                    "content": content,
                    "content_hash": digest,
                    "metadata_json": meta_json,
                    "task_type": task_type,
                    "received_at": now,
                    "replaced_at": None,
                    "deleted_at": None,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        )
        policy = self._policy_tx(namespace, session)
        if policy.versions == "latest":
            versions.delete_many(self._scope(namespace, {"doc_id": doc_id, "version": {"$lt": version}}))
        elif policy.version_ttl_days is not None:
            cutoff = datetime.fromtimestamp(
                datetime.now(timezone.utc).timestamp() - policy.version_ttl_days * 86400,
                timezone.utc,
            ).isoformat()
            versions.delete_many(
                self._scope(
                    namespace, {"doc_id": doc_id, "replaced_at": {"$ne": None, "$lt": cutoff}}
                )
            )
        return version

    def current_version(self, namespace: str, doc_id: str) -> int | None:
        row = self._first(
            self._document_versions.find(
                self._scope(namespace, {"doc_id": doc_id, "deleted_at": None}),
                {"_id": 0, "version": 1},
            )
            .sort("version", -1)
            .limit(1)
        )
        return row["version"] if row else None

    def document_versions(self, namespace: str, doc_id: str) -> list[dict[str, Any]]:
        cursor = (
            self._document_versions.find(self._scope(namespace, {"doc_id": doc_id}), {"_id": 0})
            .sort("version", 1)
        )
        return [
            {
                "version": row["version"],
                "dataClass": "content",
                "content": row["content"],
                "contentHash": row["content_hash"],
                "metadata": json.loads(row["metadata_json"]),
                "taskType": row["task_type"],
                "receivedAt": row["received_at"],
                "replacedAt": row.get("replaced_at"),
                "deletedAt": row.get("deleted_at"),
            }
            for row in cursor
        ]

    def _detach_sources(self, namespace: str, doc_ids: list[str], session: Any) -> list[str]:
        """Remove ``doc_ids``' evidence; forget memories left with none."""
        sources = self._scoped(self._memory_sources, session)
        memories = self._scoped(self._memories, session)
        affected: list[str] = []
        for row in sources.find(
            self._scope(namespace, {"doc_id": {"$in": doc_ids}, "detached_at": None}),
            {"_id": 0, "memory_id": 1},
        ):
            if row["memory_id"] not in affected:
                affected.append(row["memory_id"])
        policy = self._policy_tx(namespace, session)
        if policy.preset == "audit":
            sources.update_many(
                self._scope(namespace, {"doc_id": {"$in": doc_ids}, "detached_at": None}),
                {"$set": {"detached_at": _now()}},
            )
        else:
            sources.delete_many(self._scope(namespace, {"doc_id": {"$in": doc_ids}}))
        forgotten: list[str] = []
        for memory_id in affected:
            remaining = sources.find_one(
                {
                    "tenant_id": self._ctx.tenant_id,
                    "namespace_id": namespace,
                    "memory_id": memory_id,
                    "detached_at": None,
                },
                {"_id": 1},
            )
            if remaining is None:
                memories.update_one(
                    {"tenant_id": self._ctx.tenant_id, "namespace_id": namespace, "memory_id": memory_id},
                    {"$set": {"status": "forgotten", "updated_at": _now()}},
                )
                forgotten.append(memory_id)
        return forgotten

    def _delete_chunks(self, namespace: str, doc_ids: list[str], session: Any) -> None:
        self._scoped(self._chunks, session).delete_many(
            self._scope(namespace, {"doc_id": {"$in": doc_ids}})
        )

    def get_document(self, namespace: str, doc_id: str) -> dict[str, Any] | None:
        row = self._documents.find_one(self._scope(namespace, {"doc_id": doc_id}), {"_id": 0})
        return self._doc_row(row) if row else None

    def delete_documents(self, namespace: str, doc_ids: list[str]) -> int:
        if not doc_ids:
            return 0
        with self._transaction() as session:
            self._delete_chunks(namespace, doc_ids, session)
            self._detach_sources(namespace, doc_ids, session)
            versions = self._scoped(self._document_versions, session)
            policy = self._policy_tx(namespace, session)
            if policy.on_delete == "tombstone":
                versions.update_many(
                    self._scope(namespace, {"doc_id": {"$in": doc_ids}, "deleted_at": None}),
                    {"$set": {"deleted_at": _now()}},
                )
            else:
                versions.delete_many(self._scope(namespace, {"doc_id": {"$in": doc_ids}}))
            result = self._scoped(self._documents, session).delete_many(
                self._scope(namespace, {"doc_id": {"$in": doc_ids}})
            )
        return int(result.deleted_count)

    def list_namespaces(self) -> list[str]:
        # Documents and memories are written by different paths, and a
        # namespace can exist in one without the other; list both.
        names: set[str] = set()
        for collection in (self._documents, self._memories):
            for row in collection.find(
                self._tenant_scope(), {"_id": 0, "namespace_id": 1}
            ):
                names.add(row["namespace_id"])
        return sorted(names)

    def list_documents(self, namespace: str, page: int = 1, limit: int = 10) -> dict[str, Any]:
        page, limit = max(1, page), max(1, min(limit, 100))
        query = self._scope(namespace)
        total = self._documents.count_documents(query)
        cursor = (
            self._documents.find(query, {"_id": 0})
            .sort([("updated_at", -1), ("doc_id", 1)])
            .skip((page - 1) * limit)
            .limit(limit)
        )
        return {
            "documents": [self._doc_row(row) for row in cursor],
            "pagination": {
                "currentPage": page,
                "limit": limit,
                "totalItems": total,
                "totalPages": max(1, -(-total // limit)),
            },
        }

    @staticmethod
    def _doc_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["doc_id"],
            "namespace": row["namespace_id"],
            "content": row["content"],
            "metadata": json.loads(row["metadata_json"]),
            "contentHash": row["content_hash"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "rawDropped": bool(row.get("raw_dropped", 0)),
            "dataClass": "content",
        }

    # -- retrieval channels ----------------------------------------------------------------

    def _corpus(self, collection: Any, fields: dict[str, int]) -> list[dict[str, Any]]:
        rows = []
        for row in collection.find(self._tenant_scope(), {"_id": 0, "tokens": 1, **fields}):
            rows.append(row)
        return rows

    def lexical_ranked(self, namespace: str, query: str, k: int) -> list[str]:
        namespace = self._namespace(namespace)
        phrases = _query_phrases(query)
        if not phrases:
            return []
        rows = self._corpus(self._chunks, {"chunk_id": 1, "namespace_id": 1})
        for row in rows:
            row["row_id"] = row["chunk_id"]
        return _bm25_rank(
            rows, phrases, k, keep=lambda row: row["namespace_id"] == namespace
        )

    @staticmethod
    def _dot(query_vector: list[float], vector: list[float]) -> float:
        return sum(a * b for a, b in zip(query_vector, vector))

    def vector_ranked(
        self, namespace: str, query_vector: list[float], k: int
    ) -> list[tuple[str, float]]:
        cursor = self._chunks.find(
            self._scope(namespace, {"model_key": self.embedder.model_key}),
            {"_id": 0, "chunk_id": 1, "embedding": 1},
        )
        scored = [(row["chunk_id"], self._dot(query_vector, row["embedding"])) for row in cursor]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:k]

    def similarities(self, chunk_ids: list[str], query_vector: list[float]) -> dict[str, float]:
        """Dot-product similarity for specific chunks -- gives keyword-only hits a real score."""
        if not chunk_ids:
            return {}
        cursor = self._chunks.find(
            self._tenant_scope({"chunk_id": {"$in": chunk_ids}}),
            {"_id": 0, "chunk_id": 1, "embedding": 1, "model_key": 1},
        )
        return {
            row["chunk_id"]: self._dot(query_vector, row["embedding"])
            for row in cursor
            if row["model_key"] == self.embedder.model_key
        }

    def chunks(self, chunk_ids: list[str]) -> dict[str, ChunkHit]:
        if not chunk_ids:
            return {}
        cursor = self._chunks.find(
            self._tenant_scope({"chunk_id": {"$in": chunk_ids}}),
            {"_id": 0, "chunk_id": 1, "doc_id": 1, "namespace_id": 1, "content": 1, "ordinal": 1},
        )
        return {
            row["chunk_id"]: ChunkHit(
                row["chunk_id"], row["doc_id"], row["namespace_id"], row["content"], row["ordinal"]
            )
            for row in cursor
        }

    def stale_vector_count(self) -> int:
        """Chunks embedded by a different model than the active one (need re-embedding)."""
        return int(
            self._chunks.count_documents(
                self._tenant_scope({"model_key": {"$ne": self.embedder.model_key}})
            )
        )

    # -- dreaming queue --------------------------------------------------------------------

    def pending_documents(
        self,
        limit: int = 200,
        max_attempts: int = 3,
        namespace: str | None = None,
    ) -> list[dict[str, Any]]:
        now = _now()
        scope: dict[str, Any]
        if namespace is not None:
            scope = self._scope(namespace)
        else:
            scope = self._tenant_scope()
        query = {
            **scope,
            "dream_status": "pending",
            "dream_attempts": {"$lt": max_attempts},
            "$or": [{"dream_claim_until": None}, {"dream_claim_until": {"$lte": now}}],
        }
        rows = list(
            self._documents.find(
                query,
                {
                    "_id": 0,
                    "namespace_id": 1,
                    "doc_id": 1,
                    "content": 1,
                    "metadata_json": 1,
                    "created_at": 1,
                    "dreaming": 1,
                    "dream_attempts": 1,
                },
            )
        )
        # ORDER BY (dreaming = 'instant') DESC, namespace, created_at, id
        rows.sort(
            key=lambda row: (
                0 if row.get("dreaming") == "instant" else 1,
                row["namespace_id"],
                row["created_at"],
                row["doc_id"],
            )
        )
        rows = rows[:limit]
        allowed: dict[str, bool] = {}
        out = []
        for row in rows:
            ns = row["namespace_id"]
            if ns not in allowed:
                allowed[ns] = self.get_policy(ns).dreaming != "off"
            if allowed[ns]:
                out.append(self._queued(row))
        return out

    @staticmethod
    def _queued(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "namespace": row["namespace_id"],
            "id": row["doc_id"],
            "content": row["content"],
            "metadata": json.loads(row["metadata_json"]),
            "created_at": row["created_at"],
            "dreaming": row["dreaming"],
            "attempts": row["dream_attempts"],
        }

    def lease_documents(
        self, namespace: str, doc_ids: list[str], holder: str, seconds: float
    ) -> list[str]:
        """Lease pending, unleased documents to ``holder``; returns the ids actually leased."""
        if not doc_ids:
            return []
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()
        until = (now + timedelta(seconds=seconds)).isoformat()
        leased: list[str] = []
        with self._transaction() as session:
            documents = self._scoped(self._documents, session)
            for doc_id in doc_ids:
                result = documents.update_one(
                    self._scope(
                        namespace,
                        {
                            "doc_id": doc_id,
                            "dream_status": "pending",
                            "$or": [
                                {"dream_claim_until": None},
                                {"dream_claim_until": {"$lte": now_iso}},
                            ],
                        },
                    ),
                    {"$set": {"dream_claim": holder, "dream_claim_until": until}},
                )
                if result.matched_count:
                    leased.append(doc_id)
        return leased

    def release_lease(self, namespace: str, doc_ids: list[str], holder: str) -> None:
        if not doc_ids:
            return
        with self._transaction() as session:
            self._scoped(self._documents, session).update_many(
                self._scope(namespace, {"doc_id": {"$in": doc_ids}, "dream_claim": holder}),
                {"$set": {"dream_claim": None, "dream_claim_until": None}},
            )

    def leased_documents(
        self, namespace: str, doc_ids: list[str], holder: str
    ) -> list[dict[str, Any]]:
        """The documents ``holder`` still holds an unexpired lease on, in ``doc_ids`` order."""
        if not doc_ids:
            return []
        cursor = self._documents.find(
            self._scope(
                namespace,
                {
                    "doc_id": {"$in": doc_ids},
                    "dream_status": "pending",
                    "dream_claim": holder,
                    "dream_claim_until": {"$gt": _now()},
                },
            ),
            {
                "_id": 0,
                "namespace_id": 1,
                "doc_id": 1,
                "content": 1,
                "metadata_json": 1,
                "created_at": 1,
                "dreaming": 1,
                "dream_attempts": 1,
            },
        )
        found = {row["doc_id"]: self._queued(row) for row in cursor}
        return [found[doc_id] for doc_id in doc_ids if doc_id in found]

    def save_claim(
        self,
        claim_id: str,
        namespace: str,
        doc_ids: list[str],
        related_ids: list[str],
        expires_at: str,
    ) -> None:
        now = _now()
        with self._transaction() as session:
            claims = self._scoped(self._claims, session)
            claims.insert_one(
                self._stamp(
                    namespace,
                    {
                        "claim_id": claim_id,
                        "doc_ids": list(doc_ids),
                        "related_ids": list(related_ids),
                        "created_at": now,
                        "expires_at": expires_at,
                    },
                )
            )
            # Claims are short-lived; drop ones that lapsed over a day ago.
            cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
            claims.delete_many(
                {"tenant_id": self._ctx.tenant_id, "expires_at": {"$lt": cutoff}}
            )

    def get_claim(self, claim_id: str) -> dict[str, Any] | None:
        row = self._claims.find_one(
            {"tenant_id": self._ctx.tenant_id, "claim_id": claim_id}, {"_id": 0}
        )
        if row is None:
            return None
        return {
            "id": row["claim_id"],
            "namespace": row["namespace_id"],
            "doc_ids": row["doc_ids"],
            "related_ids": row["related_ids"],
            "expires_at": row["expires_at"],
        }

    def delete_claim(self, claim_id: str) -> None:
        with self._transaction() as session:
            self._scoped(self._claims, session).delete_one(
                {"tenant_id": self._ctx.tenant_id, "claim_id": claim_id}
            )

    def mark_dreamed(self, namespace: str, doc_ids: list[str], status: str = "done") -> None:
        if not doc_ids:
            return
        with self._transaction() as session:
            policy = self._policy_tx(namespace, session)
            if status == "done" and policy.raw_after_dream == "drop" and policy.preset == "audit":
                raise PermissionError("audit namespace: document versions are append-only")
            documents = self._scoped(self._documents, session)
            documents.update_many(
                self._scope(namespace, {"doc_id": {"$in": doc_ids}}),
                {
                    "$set": {
                        "dream_status": status,
                        "dream_claim": None,
                        "dream_claim_until": None,
                    }
                },
            )
            if status == "done" and policy.raw_after_dream == "drop":
                # Memories (with their quotes) are what this namespace keeps; the raw text goes.
                self._delete_chunks(namespace, doc_ids, session)
                self._scoped(self._document_versions, session).delete_many(
                    self._scope(namespace, {"doc_id": {"$in": doc_ids}})
                )
                documents.update_many(
                    self._scope(namespace, {"doc_id": {"$in": doc_ids}}),
                    {"$set": {"content": "", "raw_dropped": 1}},
                )

    def record_dream_failure(
        self, namespace: str, doc_ids: list[str], max_attempts: int = 3
    ) -> None:
        if not doc_ids:
            return
        with self._transaction() as session:
            documents = self._scoped(self._documents, session)
            for doc_id in doc_ids:
                row = documents.find_one(
                    self._scope(namespace, {"doc_id": doc_id}),
                    {"_id": 0, "dream_attempts": 1, "dream_status": 1},
                )
                if row is None:
                    continue
                attempts = row["dream_attempts"] + 1
                documents.update_one(
                    self._scope(namespace, {"doc_id": doc_id}),
                    {
                        "$set": {
                            "dream_attempts": attempts,
                            "dream_claim": None,
                            "dream_claim_until": None,
                            "dream_status": "failed" if attempts >= max_attempts else row["dream_status"],
                        }
                    },
                )

    def dream_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in self._documents.find(
            self._tenant_scope(), {"_id": 0, "dream_status": 1}
        ):
            status = row["dream_status"]
            counts[status] = counts.get(status, 0) + 1
        return counts

    def chunk_for_quote(self, namespace: str, doc_id: str, quote: str) -> str | None:
        """The chunk of ``doc_id`` where ``quote`` appears, comparing rendered words."""
        needle = match_key(quote)
        if len(needle) < 8:
            return None
        rows = list(
            self._chunks.find(
                self._scope(namespace, {"doc_id": doc_id}),
                {"_id": 0, "chunk_id": 1, "content": 1},
            ).sort("ordinal", 1)
        )
        document = self._documents.find_one(
            self._scope(namespace, {"doc_id": doc_id}), {"_id": 0, "content": 1}
        )
        for row in rows:
            if needle in match_key(row["content"]):
                return row["chunk_id"]
        if document is None or needle not in match_key(document["content"]):
            return None
        head = " ".join(needle.split()[:4])
        for row in rows:
            if head in match_key(row["content"]):
                return row["chunk_id"]
        return rows[0]["chunk_id"] if rows else None

    # -- learned memories ------------------------------------------------------------------

    def insert_memory(
        self,
        namespace: str,
        content: str,
        sources: list[tuple[str, str | None, str]],
        *,
        confidence: float,
        status: str,
        extractor: str,
        is_inference: bool = False,
        supersedes_id: str | None = None,
        vector: list[float] | None = None,
        kind: str = "fact",
        epistemic_class: str | None = None,
        memory_type: str | None = None,
    ) -> str:
        """Insert a memory with its evidence; superseding ``supersedes_id`` in the same transaction."""
        if not sources or any(chunk_id is None for _, chunk_id, _ in sources):
            raise ValueError("a memory needs at least one source, each located in a chunk")
        vector = vector if vector is not None else self.embedder.embed([content])[0]
        kind = normalize_kind(
            kind if epistemic_class is None else legacy_kind_for_epistemic(epistemic_class)
        )
        memory_type = infer_memory_type(
            kind=kind, epistemic_class=epistemic_class, memory_type=memory_type
        )
        memory_id = "m_" + uuid.uuid4().hex[:20]
        now = _now()
        with self._transaction() as session:
            memories = self._scoped(self._memories, session)
            memories.insert_one(
                self._stamp(
                    namespace,
                    {
                        "memory_id": memory_id,
                        "content": content,
                        "status": status,
                        "is_inference": bool(is_inference),
                        "confidence": confidence,
                        "kind": kind,
                        "memory_type": memory_type,
                        "supersedes_id": supersedes_id,
                        "extractor": extractor,
                        "model_key": self.embedder.model_key,
                        "embedding": [_f32(value) for value in vector],
                        "tokens": _tokenize(content),
                        "created_at": now,
                        "updated_at": now,
                    },
                )
            )
            for doc_id, chunk_id, quote in sources:
                self._insert_source(memory_id, namespace, doc_id, chunk_id, quote, now, session)
            if supersedes_id and status == "latest":
                memories.update_one(
                    self._scope(
                        namespace, {"memory_id": supersedes_id, "status": "latest"}
                    ),
                    {"$set": {"status": "superseded", "updated_at": now}},
                )
        return memory_id

    def add_memory_source(
        self, memory_id: str, namespace: str, doc_id: str, chunk_id: str, quote: str
    ) -> None:
        with self._transaction() as session:
            self._insert_source(memory_id, namespace, doc_id, chunk_id, quote, _now(), session)

    def _insert_source(
        self,
        memory_id: str,
        namespace: str,
        doc_id: str,
        chunk_id: str,
        quote: str,
        now: str,
        session: Any,
    ) -> None:
        versions = self._scoped(self._document_versions, session)
        row = self._first(
            versions.find(
                self._scope(namespace, {"doc_id": doc_id, "deleted_at": None, "replaced_at": None}),
                {"_id": 0, "version": 1},
            )
            .sort("version", -1)
            .limit(1)
        )
        if row is None:
            raise ValueError(f"no current version of document {doc_id!r} to cite")
        self._scoped(self._memory_sources, session).update_one(
            self._scope(
                namespace,
                {"memory_id": memory_id, "doc_id": doc_id, "doc_version": row["version"]},
            ),
            {
                "$setOnInsert": {
                    "schema_version": SCHEMA_VERSION,
                    "memory_id": memory_id,
                    "doc_id": doc_id,
                    "doc_version": row["version"],
                    "chunk_id": chunk_id,
                    "quote": quote,
                    "detached_at": None,
                    "created_at": now,
                }
            },
            upsert=True,
        )

    def get_memories(self, memory_ids: list[str]) -> dict[str, dict[str, Any]]:
        if not memory_ids:
            return {}
        rows = list(
            self._memories.find(
                self._tenant_scope({"memory_id": {"$in": memory_ids}}), {"_id": 0}
            )
        )
        sources: dict[str, list[dict[str, Any]]] = {}
        detached: dict[str, list[dict[str, Any]]] = {}
        for row in self._memory_sources.find(
            self._tenant_scope({"memory_id": {"$in": memory_ids}}), {"_id": 0}
        ).sort("_id", 1):
            entry = {
                "documentId": row["doc_id"],
                "documentVersion": row["doc_version"],
                "chunkId": row["chunk_id"],
                "quote": row["quote"],
            }
            if row.get("detached_at") is None:
                sources.setdefault(row["memory_id"], []).append(entry)
            else:
                detached.setdefault(row["memory_id"], []).append(
                    {**entry, "detachedAt": row["detached_at"]}
                )
        return {
            row["memory_id"]: {
                "id": row["memory_id"],
                "namespace": row["namespace_id"],
                "memory": row["content"],
                "status": row["status"],
                "isLatest": row["status"] == "latest",
                "isInference": bool(row["is_inference"]),
                "confidence": row["confidence"],
                "kind": row["kind"],
                "epistemicClass": epistemic_class_for_kind(row["kind"]),
                "memoryType": row["memory_type"],
                "supersedes": row.get("supersedes_id"),
                "extractor": row["extractor"],
                "createdAt": row["created_at"],
                "updatedAt": row["updated_at"],
                "sources": sources.get(row["memory_id"], []),
                "detachedSources": detached.get(row["memory_id"], []),
                "dataClass": "metadata",
                "derivedFrom": [
                    {k: v for k, v in entry.items() if k != "chunkId"}
                    for entry in sources.get(row["memory_id"], [])
                ],
                "generator": {
                    "process": "extraction",
                    "model": row["extractor"],
                    "at": row["created_at"],
                    "embeddingModel": row["model_key"],
                },
            }
            for row in rows
        }

    def list_memories(
        self,
        namespace: str,
        status: str | None = "latest",
        page: int = 1,
        limit: int = 10,
    ) -> dict[str, Any]:
        page, limit = max(1, page), max(1, min(limit, 100))
        query = self._scope(namespace, {"status": status} if status else {})
        total = self._memories.count_documents(query)
        ids = [
            row["memory_id"]
            for row in self._memories.find(query, {"_id": 0, "memory_id": 1})
            .sort([("updated_at", -1), ("memory_id", 1)])
            .skip((page - 1) * limit)
            .limit(limit)
        ]
        found = self.get_memories(ids)
        return {
            "memories": [found[memory_id] for memory_id in ids if memory_id in found],
            "pagination": {
                "currentPage": page,
                "limit": limit,
                "totalItems": total,
                "totalPages": max(1, -(-total // limit)),
            },
        }

    def memory_lexical_ranked(
        self,
        namespace: str,
        query: str,
        k: int,
        statuses: tuple[str, ...] = ("latest",),
    ) -> list[str]:
        namespace = self._namespace(namespace)
        phrases = _query_phrases(query)
        if not phrases:
            return []
        rows = self._corpus(self._memories, {"memory_id": 1, "namespace_id": 1, "status": 1})
        for row in rows:
            row["row_id"] = row["memory_id"]
        return _bm25_rank(
            rows,
            phrases,
            k,
            keep=lambda row: row["namespace_id"] == namespace and row["status"] in statuses,
        )

    def memory_vector_ranked(
        self,
        namespace: str,
        query_vector: list[float],
        k: int,
        statuses: tuple[str, ...] = ("latest",),
    ) -> list[tuple[str, float]]:
        cursor = self._memories.find(
            self._scope(
                namespace,
                {"model_key": self.embedder.model_key, "status": {"$in": list(statuses)}},
            ),
            {"_id": 0, "memory_id": 1, "embedding": 1},
        )
        scored = [(row["memory_id"], self._dot(query_vector, row["embedding"])) for row in cursor]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:k]

    def memory_similarities(
        self, memory_ids: list[str], query_vector: list[float]
    ) -> dict[str, float]:
        if not memory_ids:
            return {}
        cursor = self._memories.find(
            self._tenant_scope({"memory_id": {"$in": memory_ids}}),
            {"_id": 0, "memory_id": 1, "embedding": 1, "model_key": 1},
        )
        return {
            row["memory_id"]: self._dot(query_vector, row["embedding"])
            for row in cursor
            if row["model_key"] == self.embedder.model_key
        }

    # -- LLM budget ------------------------------------------------------------------------

    def _llm_scope(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        query: dict[str, Any] = {
            "tenant_id": self._ctx.tenant_id,
            "namespace_id": TENANT_SCOPE,
        }
        if extra:
            query.update(extra)
        return query

    def llm_requests_today(self, model: str) -> int:
        row = self._llm_requests.find_one(
            self._llm_scope({"day": quota_day(), "model": model}), {"_id": 0, "requests": 1}
        )
        return row["requests"] if row else 0

    def record_llm_request(self, model: str) -> None:
        now = _now()
        self._llm_requests.update_one(
            self._llm_scope({"day": quota_day(), "model": model}),
            {
                "$inc": {"requests": 1},
                "$setOnInsert": {"schema_version": SCHEMA_VERSION, "created_at": now},
                "$set": {"updated_at": now},
            },
            upsert=True,
        )

    def close(self) -> None:
        """Nothing to release: pymongo owns pooling, so this mirrors the SQLite API."""
