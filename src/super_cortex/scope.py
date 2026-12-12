"""Subject-scoped memory for Cortex: one checkpoint, default deny.

Boundary statement, because it is the whole point and must not be softened:

    This enforcement runs in the same process the agent controls, under the same
    UID, with the ledger and the engine key readable by that process. It confines
    cooperative clients and produces an audit record. It is NOT an isolation
    boundary, and nothing that describes it may claim to be one.

What it does do, precisely:

* A subject is bound once per process from `SUPER_CORTEX_SUBJECT_ID`. Tool
  arguments cannot widen it — that is the difference between a scope and a label.
* The namespace is derived from the subject, never accepted from the caller, so
  `memory_remember(namespace="agent-agy")` cannot write into another agent's
  corpus.
* An unowned namespace is denied by default. Legacy namespaces stay unreadable
  until a human explicitly claims them for a subject, and the claim is recorded
  with who claimed it and when.
* A namespace owned by another subject is denied, with the attempted namespace
  named in the error so the refusal is diagnosable.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SUBJECT_ENV = "SUPER_CORTEX_SUBJECT_ID"
REGISTRY_ENV = "SUPER_CORTEX_SCOPE_REGISTRY"

ATTESTED = "verified-subject"
UNBOUND = "unbound-local"


class ScopeError(Exception):
    """A memory operation was attempted outside the caller's subject scope."""

    code = "scope_denied"


@dataclass(frozen=True)
class MemoryScope:
    """The scope a tool call is allowed to touch."""

    subject: str | None
    namespace: str
    attestation: str

    @property
    def attested(self) -> bool:
        return self.attestation == ATTESTED


def bound_subject() -> str | None:
    """The subject this process is bound to, or None.

    Kept environment-only on purpose: a model must not be able to widen its own
    scope through a tool call, a document, or a recalled memory.
    """
    value = os.getenv(SUBJECT_ENV, "").strip()
    return value or None


def subject_namespace(subject: str) -> str:
    """Deterministic namespace for a subject.

    Derived, so two processes bound to the same subject agree without a lookup, and
    a caller cannot choose a friendlier name that collides with someone else's.
    """
    if not subject:
        raise ScopeError("subject identifier is required to derive a namespace")
    digest = hashlib.sha256(subject.encode("utf-8")).hexdigest()[:32]
    return f"subject-{digest}"


class ScopeRegistry:
    """namespace -> subject ownership, persisted as JSON next to the ledger.

    Deliberately a small file rather than a schema change: ownership is read on
    every memory call, changes rarely, and a reviewer can read the whole thing.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        default_namespace: str = "xibalba",
        shared_namespace: str = "xibalba-solutions",
    ) -> None:
        self._path = Path(path).expanduser() if path else self._default_path()
        self._default_namespace = default_namespace
        self._shared_namespace = shared_namespace
        self._lock = threading.Lock()

    @staticmethod
    def _default_path() -> Path:
        override = os.getenv(REGISTRY_ENV)
        if override:
            return Path(override).expanduser()
        return Path.home() / ".super-cortex" / "scopes.json"

    # ── persistence ────────────────────────────────────────────────────────

    def _load(self) -> dict[str, Any]:
        if not self._path.exists():
            return {"namespaces": {}, "claims": []}
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raise ScopeError(f"scope registry at {self._path} is unreadable or corrupt")
        payload.setdefault("namespaces", {})
        payload.setdefault("claims", [])
        return payload

    def _save(self, payload: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self._path)

    # ── ownership ──────────────────────────────────────────────────────────

    def bind(self, subject: str) -> MemoryScope:
        """Allocate (or confirm) this subject's own namespace."""
        namespace = subject_namespace(subject)
        with self._lock:
            payload = self._load()
            entry = payload["namespaces"].get(namespace)
            if entry is None:
                payload["namespaces"][namespace] = {
                    "subject": subject,
                    "assigned_at": int(time.time()),
                    "source": "derived",
                }
                self._save(payload)
            elif entry.get("subject") != subject:
                raise ScopeError(
                    f"namespace {namespace} is bound to a different subject "
                    f"({entry.get('subject')!r}); refusing to reuse it"
                )
        return MemoryScope(subject=subject, namespace=namespace, attestation=ATTESTED)

    def owner_of(self, namespace: str) -> str | None:
        payload = self._load()
        entry = payload["namespaces"].get(namespace)
        return None if entry is None else entry.get("subject")

    def claim_legacy(
        self,
        namespace: str,
        subject: str,
        *,
        note: str = "",
        claimed_by: str = "",
        now: int | None = None,
    ) -> MemoryScope:
        """Explicitly attach a pre-existing namespace to a subject.

        This is the only way legacy data becomes readable again. It is recorded with
        the claimer and a note, because the claim is an assertion by a human that
        those rows belong to that agent — the ledger cannot prove it.
        """
        if not namespace or not subject:
            raise ScopeError("both namespace and subject are required to claim a legacy namespace")
        if namespace == subject_namespace(subject):
            return self.bind(subject)
        with self._lock:
            payload = self._load()
            existing = payload["namespaces"].get(namespace)
            if existing is not None and existing.get("subject") != subject:
                raise ScopeError(
                    f"namespace {namespace} is already owned by {existing.get('subject')!r}"
                )
            payload["namespaces"][namespace] = {
                "subject": subject,
                "assigned_at": int(now if now is not None else time.time()),
                "source": "claimed_legacy",
            }
            payload["claims"].append(
                {
                    "namespace": namespace,
                    "subject": subject,
                    "claimed_by": claimed_by,
                    "note": note,
                    "claimed_at": int(now if now is not None else time.time()),
                }
            )
            self._save(payload)
        return MemoryScope(subject=subject, namespace=namespace, attestation=ATTESTED)

    # ── the checkpoint ─────────────────────────────────────────────────────

    def resolve(self, subject: str | None, requested: str | None = None) -> MemoryScope:
        """Return the scope this call may use, or raise ScopeError.

        Default deny. A caller that names nobody gets only the legacy default and
        shared namespaces, marked unattested. A caller that names a subject gets its
        own namespace, and anything else is refused.

        `"shared"` is accepted as an alias of the configured shared namespace, because
        that is the spelling every existing caller and document uses.
        """
        if requested == "shared":
            requested = self._shared_namespace
        if subject is None:
            if requested in (None, "", self._default_namespace, self._shared_namespace):
                return MemoryScope(
                    subject=None,
                    namespace=requested or self._default_namespace,
                    attestation=UNBOUND,
                )
            raise ScopeError(
                f"no subject is bound to this process ({SUBJECT_ENV} is unset), so "
                f"namespace {requested!r} cannot be used; only "
                f"{self._default_namespace!r} and {self._shared_namespace!r} are reachable "
                "without a subject binding"
            )

        own = self.bind(subject)
        if requested in (None, ""):
            return own
        if requested == self._shared_namespace:
            # The shared fabric is shared on purpose; a bound subject may still use it.
            return MemoryScope(subject=subject, namespace=requested, attestation=ATTESTED)
        if requested == own.namespace:
            return own
        owner = self.owner_of(requested)
        if owner is None:
            raise ScopeError(
                f"namespace {requested!r} has no owning subject; it must be claimed "
                "explicitly (a claim is a human assertion, recorded as such) before it "
                "can be read or written"
            )
        if owner != subject:
            raise ScopeError(
                f"namespace {requested!r} belongs to another subject; a subject may only "
                "touch its own namespace"
            )
        return MemoryScope(subject=subject, namespace=requested, attestation=ATTESTED)

    def namespaces_for(self, subject: str | None) -> list[str]:
        """Every namespace this subject may read, for callers that must filter globally."""
        payload = self._load()
        if subject is None:
            return [self._default_namespace, self._shared_namespace]
        owned = [ns for ns, entry in payload["namespaces"].items() if entry.get("subject") == subject]
        return sorted(set(owned) | {subject_namespace(subject), self._shared_namespace})
