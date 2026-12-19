"""Per-namespace principals for the engine HTTP API.

Why this module exists
----------------------

Before this, the engine authenticated *transport* and nothing else: one global
bearer key, and whatever namespace string the caller put in the URL path. Every
harness on a host therefore held the same credential and only differed by a default
namespace in its own config, so any process that could read one shared secret could
read every agent's corpus, and no request said who asked. `super_cortex.scope`
constrains cooperative clients inside the process the agent controls; it is not a
boundary and it never ran in the daemon.

This module moves the decision into the daemon: a token identifies a *principal*, and
a principal carries a fixed set of namespaces. The token is the scope, so no argument
can widen it.

Boundary statement, because it is easy to overclaim
---------------------------------------------------

The engine runs as the same Unix user as the agents it serves. An agent that can
execute code can read this file, the database, and any other token on the host.
**This is enforcement against accidental and parameter-level cross-reads, plus an
audit trail. It is not an isolation boundary.** Isolation requires the daemon to run
as a different user holding the principals file at mode 0600, so that a client can
present only its own token.

Config file
-----------

``SUPER_CORTEX_ENGINE_PRINCIPALS`` (default ``~/.super-cortex/principals.json``)::

    {"version": 1,
     "shared": ["shared"],
     "principals": [
       {"id": "agy", "role": "agent", "subject": "did:integrity:agent:...",
        "token_sha256": "<64 hex>", "namespaces": ["agent-agy", "shared"]},
       {"id": "operator", "role": "operator", "token_sha256": "<64 hex>",
        "namespaces": ["*"]}
     ]}

Tokens are stored hashed, never in plaintext. Validation is fail-closed: a missing,
corrupt, or contradictory file denies every guarded request rather than falling back to
"allow", and the error explains which rule failed.

A namespace named in the top-level `shared` list may be listed by more than one agent
principal -- that is what shared means. Every other namespace belongs to one agent
principal, so two agents cannot both claim `agent-agy` and silently pool their corpora.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..scope import subject_namespace

PRINCIPALS_ENV = "SUPER_CORTEX_ENGINE_PRINCIPALS"
ROLE_AGENT = "agent"
ROLE_OPERATOR = "operator"
WILDCARD = "*"

# Reserved path segment: the engine resolves it to the caller's own subject namespace. A real
# namespace with this name would be unreachable, so it cannot be configured either.
RESERVED_SELF = "self"

# A namespace is one path segment. `fullmatch` matters: with `match` and a `$` anchor,
# "agent-agy\n" is accepted, and a trailing newline is enough to create a namespace that
# looks identical in a listing and compares unequal in an allowlist.
NAMESPACE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")

_PRINCIPAL_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_ALLOWED_KEYS = {"id", "role", "subject", "token_sha256", "namespaces", "note"}


class PrincipalError(Exception):
    """The principals file could not be trusted, so nothing may be authorized."""

    code = "principals_invalid"


@dataclass(frozen=True)
class Principal:
    id: str
    role: str
    subject: str | None
    namespaces: tuple[str, ...]

    @property
    def is_operator(self) -> bool:
        return self.role == ROLE_OPERATOR

    def allows(self, namespace: str) -> bool:
        if self.is_operator:
            return True
        if namespace in self.namespaces:
            return True
        # A subject principal always owns the namespace derived from its own subject; that is
        # what the `self` path segment resolves to, and asking the file to name it would let a
        # copy-pasted digest silently point at a different corpus.
        return bool(self.subject) and namespace == subject_namespace(self.subject)


def token_digest(token: str) -> str:
    """The only form of a token that is ever stored or compared."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def default_path() -> Path:
    override = os.getenv(PRINCIPALS_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".super-cortex" / "principals.json"


class PrincipalRegistry:
    """token digest -> Principal, re-read when the file changes."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path).expanduser() if path else default_path()
        self._lock = threading.Lock()
        self._cache: dict[str, Principal] | None = None
        self._stamp: tuple[int, int] | None = None

    @property
    def path(self) -> Path:
        return self._path

    # ── loading ────────────────────────────────────────────────────────────

    def _stamp_of(self) -> tuple[int, int] | None:
        try:
            info = self._path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def principals(self) -> dict[str, Principal]:
        """Digest -> Principal. Raises PrincipalError when the file is untrustworthy."""
        stamp = self._stamp_of()
        if stamp is None:
            raise PrincipalError(f"principals file {self._path} does not exist")
        with self._lock:
            if self._cache is None or self._stamp != stamp:
                self._cache = _parse(self._path)
                self._stamp = stamp
            return self._cache

    def configured(self) -> bool:
        """True when a principals file is present, without loading it."""
        return self._stamp_of() is not None

    def authenticate(self, header: str) -> Principal | None:
        """The principal for an ``Authorization`` header, or None.

        Raises PrincipalError when the file is unusable: an unreadable authority must
        deny, not fall through to "nobody authenticated so allow".
        """
        if not header.startswith("Bearer "):
            return None
        presented = header[len("Bearer "):].strip()
        if not presented:
            return None
        return self.principals().get(token_digest(presented))

    def self_namespace(self, principal: Principal) -> str | None:
        """The namespace derived from the principal's subject, if it has one."""
        if principal.is_operator or not principal.subject:
            return None
        return subject_namespace(principal.subject)


def _parse(path: Path) -> dict[str, Principal]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PrincipalError(f"principals file {path} is unreadable: {exc}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PrincipalError(f"principals file {path} is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise PrincipalError(f"principals file {path} must contain a JSON object")
    if payload.get("version") != 1:
        raise PrincipalError(f"principals file {path} must declare version 1")
    entries = payload.get("principals")
    if not isinstance(entries, list) or not entries:
        raise PrincipalError(f"principals file {path} must list at least one principal")

    shared = payload.get("shared", [])
    if not isinstance(shared, list) or not all(isinstance(ns, str) for ns in shared):
        raise PrincipalError(f"principals file {path} 'shared' must be a list of namespace strings")
    for namespace in shared:
        if not NAMESPACE_RE.fullmatch(namespace):
            raise PrincipalError(f"principals file {path} 'shared' has an invalid namespace {namespace!r}")
        if namespace == RESERVED_SELF:
            raise PrincipalError(
                f"principals file {path} names {RESERVED_SELF!r} as shared, but that segment is "
                "reserved for the per-principal self resolution"
            )
    shared_set = set(shared)

    registry: dict[str, Principal] = {}
    ids: set[str] = set()
    subjects: dict[str, str] = {}
    owner_of: dict[str, str] = {}

    for index, entry in enumerate(entries):
        where = f"{path}: principals[{index}]"
        if not isinstance(entry, dict):
            raise PrincipalError(f"{where} must be an object")
        unknown = set(entry) - _ALLOWED_KEYS
        if unknown:
            raise PrincipalError(f"{where} has unknown field(s): {', '.join(sorted(unknown))}")

        pid = entry.get("id")
        if not isinstance(pid, str) or not _PRINCIPAL_ID_RE.fullmatch(pid):
            raise PrincipalError(f"{where} needs an id matching [a-z0-9][a-z0-9._-]{{0,63}}")
        if pid in ids:
            raise PrincipalError(f"{where} repeats the id {pid!r}")
        ids.add(pid)

        role = entry.get("role")
        if role not in (ROLE_AGENT, ROLE_OPERATOR):
            raise PrincipalError(f"{where} role must be {ROLE_AGENT!r} or {ROLE_OPERATOR!r}")

        digest = entry.get("token_sha256")
        if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
            raise PrincipalError(f"{where} token_sha256 must be 64 lowercase hex characters")
        if digest in registry:
            raise PrincipalError(f"{where} reuses a token_sha256 already assigned to {registry[digest].id!r}")

        subject = entry.get("subject")
        if role == ROLE_AGENT:
            if not isinstance(subject, str) or not subject.startswith("did:integrity:"):
                raise PrincipalError(f"{where} an agent principal needs a did:integrity: subject")
            if subject in subjects:
                raise PrincipalError(
                    f"{where} reuses the subject already bound to {subjects[subject]!r}; two tokens "
                    "must not share one subject's memory"
                )
            subjects[subject] = pid
        elif subject not in (None, ""):
            raise PrincipalError(f"{where} an operator principal must not name a subject")

        namespaces = entry.get("namespaces")
        if not isinstance(namespaces, list) or not all(isinstance(ns, str) for ns in namespaces):
            raise PrincipalError(f"{where} namespaces must be a list of strings")
        if not namespaces:
            raise PrincipalError(f"{where} namespaces must name at least one namespace")
        if len(set(namespaces)) != len(namespaces):
            raise PrincipalError(f"{where} namespaces has a duplicate entry")
        if role == ROLE_AGENT:
            for namespace in namespaces:
                if namespace == WILDCARD:
                    raise PrincipalError(
                        f"{where} an agent principal may not use {WILDCARD!r}; name each namespace"
                    )
                if not NAMESPACE_RE.fullmatch(namespace):
                    raise PrincipalError(f"{where} {namespace!r} is not a valid namespace")
                if namespace == RESERVED_SELF:
                    raise PrincipalError(
                        f"{where} {namespace!r} is reserved for the per-principal self resolution "
                        "and cannot be assigned"
                    )
                if namespace in shared_set:
                    continue  # shared on purpose; more than one agent may list it
                claimed = owner_of.get(namespace)
                if claimed is not None:
                    raise PrincipalError(
                        f"{where} namespace {namespace!r} is already assigned to {claimed!r}; "
                        "one namespace belongs to one agent principal"
                    )
                owner_of[namespace] = pid
        else:
            if WILDCARD not in namespaces:
                for namespace in namespaces:
                    if not NAMESPACE_RE.fullmatch(namespace):
                        raise PrincipalError(f"{where} {namespace!r} is not a valid namespace")

        registry[digest] = Principal(
            id=pid,
            role=role,
            subject=subject or None,
            namespaces=tuple(namespaces),
        )

    if not any(p.is_operator for p in registry.values()):
        raise PrincipalError(
            f"principals file {path} defines no operator principal; mirror and backfill "
            "workers cannot be authorized"
        )
    bootstrap = os.getenv("SUPER_CORTEX_ENGINE_API_KEY", "").strip()
    if bootstrap and token_digest(bootstrap) in registry:
        holder = registry[token_digest(bootstrap)].id
        raise PrincipalError(
            f"principals file {path} gives the engine's own SUPER_CORTEX_ENGINE_API_KEY to "
            f"{holder!r}; that bootstrap secret sits in files every harness on this host can read, "
            "so it must be retired rather than assigned to a principal"
        )
    # A derived namespace is implicitly owned, so naming it in another principal's list would
    # be a silent grant. Two passes, because it takes every subject to know every digest.
    for principal in registry.values():
        if not principal.subject:
            continue
        own = subject_namespace(principal.subject)
        for other in registry.values():
            if other.id == principal.id or other.is_operator:
                continue
            if own in other.namespaces:
                raise PrincipalError(
                    f"principals file {path}: {other.id!r} lists {own!r}, which is derived from "
                    f"{principal.id!r}'s subject; a subject namespace cannot be granted away"
                )
    return registry


def describe(registry: PrincipalRegistry) -> dict[str, Any]:
    """A principal-count summary for /healthz: never ids, never digests, never tokens."""
    try:
        principals = registry.principals()
    except PrincipalError as exc:
        return {"mode": "configured", "ok": False, "error": str(exc)}
    return {"mode": "configured", "ok": True, "principals": len(principals)}
