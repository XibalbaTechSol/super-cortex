"""MongoDB-backed implementation of the ``ProvenanceStore`` surface.

The SQLite ``ProvenanceStore`` is still the runtime while this class grows one
method group at a time. Every group lands here as a parity-tested port, and the
SQLite implementation is deleted once the surface is complete. Nothing in this
module imports ``sqlite3``.

The first group is the provenance event chain: ``append_event`` and
``verify_chain`` on top of :class:`ProvenanceRepository`, whose hash formula is
byte-compatible with the SQLite ledger (see ``provenance.py``).
"""

from __future__ import annotations

from typing import Any

from ..models import EventRecord
from .provenance import ProvenanceRepository
from .tenancy import TenantContext


class MongoStore:
    """Mongo-backed store. Currently covers the provenance event chain.

    ``TenantContext`` owns tenancy, so no method takes a raw filter. A single
    default namespace is resolved once: the explicit ``namespace_id`` when
    given, otherwise the context's only namespace. Ambiguity is an error rather
    than a guess.
    """

    def __init__(
        self,
        db: Any,
        ctx: TenantContext,
        *,
        namespace_id: str | None = None,
    ) -> None:
        self._db = db
        self._ctx = ctx
        self._provenance = ProvenanceRepository(db)
        if namespace_id is not None:
            self._default_namespace = ctx.require_namespace(namespace_id)
        else:
            candidates = sorted(ctx.namespace_ids)
            if len(candidates) != 1:
                raise ValueError(
                    "namespace_id is required when the context covers more than one namespace"
                )
            self._default_namespace = candidates[0]

    @property
    def default_namespace_id(self) -> str:
        return self._default_namespace

    def _namespace(self, namespace_id: str | None) -> str:
        if namespace_id is None:
            return self._default_namespace
        return self._ctx.require_namespace(namespace_id)

    # -- provenance events ------------------------------------------------------------------

    def append_event(
        self,
        actor: str,
        transition: str,
        payload: dict[str, Any],
        timestamp: str | None = None,
        *,
        namespace_id: str | None = None,
    ) -> EventRecord:
        """Append to this namespace's hash chain and return the SQLite-compatible record."""
        event = self._provenance.append_event(
            self._ctx,
            namespace_id=self._namespace(namespace_id),
            actor=actor,
            transition=transition,
            payload=payload,
            timestamp=timestamp,
        )
        return EventRecord(
            event_id=event.event_id,
            prior_hash=event.prior_hash,
            event_hash=event.event_hash,
            actor=event.actor,
            transition=event.transition,
            timestamp=event.timestamp,
            payload=event.payload,
        )

    def verify_chain(self, *, namespace_id: str | None = None) -> dict[str, Any]:
        """Verify this namespace's chain, with the same result shape as SQLite."""
        return self._provenance.verify_chain(self._ctx, namespace_id=self._namespace(namespace_id))
