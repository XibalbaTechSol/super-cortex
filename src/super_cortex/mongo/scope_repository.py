"""Scope-aware reads: namespace policy, shares, publication and grants.

The repository never decides containment from a record's own visibility field.
It loads the namespace policy and the supporting evidence, then delegates to
``scope_model.effective_visibility``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..fleet_model import DidClass
from ..memory_model import VisibilityScope
from ..scope_model import (
    ActionClass,
    AgentIdentity,
    AuthorityGrant,
    MemoryShare,
    NamespacePolicy,
    NamespaceScope,
    PublicationRecord,
    authorize_action,
    effective_visibility,
)
from .tenancy import TenantContext


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ScopeRepository:
    def __init__(self, db: Any) -> None:
        self._namespaces = db["namespaces"]
        self._shares = db["memory_shares"]
        self._publications = db["publication_records"]
        self._grants = db["authority_grants"]
        self._identities = db["agent_identities"]
        self._instances = db["agent_instances"]

    # -- identity --------------------------------------------------------------------------

    def append_identity(self, identity: AgentIdentity) -> str:
        """Identities are append-only: rotation adds a row, it never rewrites one."""
        self._identities.insert_one(
            {
                "identity_id": identity.identity_id,
                "agent_id": identity.agent_id,
                "subject_id": identity.subject_id,
                "did": identity.did,
                "did_class": identity.did_class.value,
                "key_algorithm": identity.key_algorithm,
                "public_key_fingerprint": identity.public_key_fingerprint,
                "valid_from": identity.valid_from.isoformat(),
                "valid_until": identity.valid_until.isoformat() if identity.valid_until else None,
                "revoked_at": identity.revoked_at.isoformat() if identity.revoked_at else None,
                "supersedes_identity_id": identity.supersedes_identity_id,
                "schema_version": 1,
                "created_at": _now(),
            }
        )
        return identity.identity_id

    def active_identity(
        self, agent_id: str, now: datetime | str | None = None
    ) -> AgentIdentity | None:
        rows = self._identities.find({"agent_id": agent_id}).sort("valid_from", -1)
        for row in rows:
            identity = AgentIdentity(
                identity_id=row["identity_id"],
                agent_id=row["agent_id"],
                subject_id=row["subject_id"],
                did=row["did"],
                did_class=DidClass(row["did_class"]),
                key_algorithm=row["key_algorithm"],
                public_key_fingerprint=row["public_key_fingerprint"],
                valid_from=row["valid_from"],
                valid_until=row.get("valid_until"),
                revoked_at=row.get("revoked_at"),
                supersedes_identity_id=row.get("supersedes_identity_id"),
            )
            if identity.is_active(now):
                return identity
        return None

    def open_instances(self, agent_id: str) -> list[dict[str, Any]]:
        return list(self._instances.find({"agent_id": agent_id, "ended_at": None}, {"_id": 0}))

    # -- containment -----------------------------------------------------------------------

    def namespace_policy(self, namespace_id: str) -> NamespacePolicy | None:
        row = self._namespaces.find_one({"namespace_id": namespace_id}, {"_id": 0})
        if row is None:
            return None
        raw_scope = row.get("scope") or (
            "single_agent" if row.get("scope_type") == "single_agent" else "tenant"
        )
        scope = NamespaceScope.AGENT_PRIVATE if raw_scope == "single_agent" else NamespaceScope(raw_scope)
        return NamespacePolicy(
            namespace_id=row["namespace_id"],
            tenant_id=row["tenant_id"],
            scope=scope,
            bound_agent_id=row.get("bound_agent_id") or row.get("agent_id"),
            workspace_id=row.get("workspace_id"),
        )

    def shares_for(
        self,
        *,
        memory_id: str | None,
        namespace_id: str | None,
        now: datetime | str | None = None,
    ) -> list[MemoryShare]:
        conditions: list[dict[str, Any]] = []
        if memory_id:
            conditions.append({"shared_memory_id": memory_id})
        if namespace_id:
            conditions.append({"namespace_id": namespace_id})
        if not conditions:
            return []
        shares: list[MemoryShare] = []
        for row in self._shares.find({"$or": conditions}):
            share = MemoryShare(
                share_id=row.get("share_id") or str(row["_id"]),
                from_tenant_id=row.get("from_tenant_id") or row["tenant_id"],
                recipient_id=row["recipient_id"],
                purpose=row["purpose"],
                expires_at=row["expires_at"],
                memory_id=row.get("shared_memory_id"),
                namespace_id=row.get("namespace_id"),
                recipient_kind=row.get("recipient_kind", "tenant"),
                revoked_at=row.get("revoked_at"),
            )
            if share.is_active(now=now):
                shares.append(share)
        return shares

    def publication_for(
        self, memory_id: str, now: datetime | str | None = None
    ) -> PublicationRecord | None:
        row = self._publications.find_one(
            {
                "memory_id": memory_id,
                "$or": [{"revoked_at": None}, {"revoked_at": {"$exists": False}}],
            }
        )
        if row is None:
            return None
        publication = PublicationRecord(
            publication_id=row["publication_id"],
            memory_id=row["memory_id"],
            tenant_id=row["tenant_id"],
            published_by=row["published_by"],
            published_at=row["published_at"],
            revoked_at=row.get("revoked_at"),
        )
        return publication if publication.is_active(now) else None

    def can_read(
        self,
        ctx: TenantContext,
        *,
        memory_id: str | None,
        namespace_id: str,
        asserted: VisibilityScope,
        now: datetime | str | None = None,
    ) -> VisibilityScope:
        """Effective visibility, or ``PermissionError``. Never a silent empty result."""
        ctx.require_namespace(namespace_id)
        policy = self.namespace_policy(namespace_id)
        if policy is None:
            raise PermissionError(f"namespace {namespace_id!r} has no policy")
        return effective_visibility(
            policy=policy,
            asserted=asserted,
            requester_agent_id=ctx.agent_id or "",
            requester_tenant_id=ctx.tenant_id,
            requester_workspace_ids=ctx.workspace_ids,
            shares=self.shares_for(memory_id=memory_id, namespace_id=namespace_id, now=now),
            publication=self.publication_for(memory_id, now) if memory_id else None,
            memory_id=memory_id,
            now=now,
        )

    # -- authority -------------------------------------------------------------------------

    def grants_for(self, agent_id: str, tenant_id: str) -> list[AuthorityGrant]:
        return [
            AuthorityGrant(
                grant_id=row["grant_id"],
                principal_id=row["principal_id"],
                agent_id=row["agent_id"],
                tenant_id=row["tenant_id"],
                action_class=ActionClass(row["action_class"]),
                valid_from=row["valid_from"],
                valid_until=row["valid_until"],
                revoked_at=row.get("revoked_at"),
            )
            for row in self._grants.find({"agent_id": agent_id, "tenant_id": tenant_id})
        ]

    def can_act(
        self,
        *,
        agent_id: str,
        tenant_id: str,
        action_class: ActionClass | str,
        now: datetime | str | None = None,
    ) -> bool:
        return authorize_action(
            self.grants_for(agent_id, tenant_id),
            agent_id=agent_id,
            tenant_id=tenant_id,
            action_class=action_class,
            now=now,
        )
