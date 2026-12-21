"""The tenancy guard every MongoDB query goes through.

There is deliberately no public way to query a collection without a
``TenantContext``. A context names one tenant and the namespaces the caller may
read; the repository turns that into a mandatory pre-filter rather than
trusting a handler to remember one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class TenantContext:
    tenant_id: str
    namespace_ids: frozenset[str] = field(default_factory=frozenset)
    agent_id: str | None = None
    workspace_ids: frozenset[str] = field(default_factory=frozenset)
    principal_id: str | None = None
    account_id: str | None = None

    def __post_init__(self) -> None:
        tenant = (self.tenant_id or "").strip()
        if not tenant:
            raise ValueError("tenant_id is required")
        namespaces = frozenset(str(n).strip() for n in self.namespace_ids if str(n).strip())
        if not namespaces:
            raise ValueError(
                "at least one accessible namespace is required; tenant-wide reads are not implicit"
            )
        object.__setattr__(self, "tenant_id", tenant)
        object.__setattr__(self, "namespace_ids", namespaces)
        object.__setattr__(
            self, "workspace_ids", frozenset(str(w).strip() for w in self.workspace_ids if str(w).strip())
        )

    def scope_filter(self) -> dict[str, Any]:
        """The mandatory pre-filter. Always includes both tenant and namespaces."""
        return {
            "tenant_id": self.tenant_id,
            "namespace_id": {"$in": sorted(self.namespace_ids)},
        }

    def query_filter(self, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Scope filter combined with caller filters, never overridable.

        Caller keys named ``tenant_id`` or ``namespace_id`` are rejected rather
        than merged: silently ignoring them would hide a tenancy bug.
        """
        if extra:
            reserved = {"tenant_id", "namespace_id"} & set(extra)
            if reserved:
                raise ValueError(f"tenancy fields are owned by the context: {sorted(reserved)}")
        merged = self.scope_filter()
        if extra:
            merged.update(dict(extra))
        return merged

    def require_namespace(self, namespace_id: str) -> str:
        value = (namespace_id or "").strip()
        if value not in self.namespace_ids:
            raise PermissionError(f"namespace {value!r} is not in the caller's scope")
        return value

    def stamp(self, document: Mapping[str, Any]) -> dict[str, Any]:
        """Return a copy stamped with tenancy, refusing any conflicting value."""
        doc = dict(document)
        if doc.get("tenant_id") not in (None, self.tenant_id):
            raise PermissionError("document tenant does not match the caller")
        if doc.get("namespace_id") is not None:
            self.require_namespace(str(doc["namespace_id"]))
        doc["tenant_id"] = self.tenant_id
        return doc
