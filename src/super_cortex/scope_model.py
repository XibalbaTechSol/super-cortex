"""Scope chain, identity, delegation and containment (unified ontology scope model).

The v0.5 fleet model answers "whose fleet is this?". This module separates the
five questions that answer bundled together, without removing the v0.5 fields:

    subject      who the durable actor is
    identity     what credential proves it now
    membership   where it serves
    principal    under whose authority it acts
    instance     what is running

No relation is inferred from another. Membership is not control, control is
not delegation, and an instance is not an identity.

Containment is derived, not asserted: a record's effective visibility comes
from its namespace scope, active shares, and publication record. An agent
cannot widen it by writing a larger value into the record.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Iterable

from .fleet_model import DidClass
from .memory_model import VisibilityScope

_DID_PREFIX = "did:integrity:"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_datetime(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(
        str(value).strip().replace("Z", "+00:00")
    )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class NamespaceScope(str, Enum):
    """How widely a namespace's contents may be read."""

    AGENT_PRIVATE = "agent_private"
    WORKSPACE = "workspace"
    TENANT = "tenant"
    SHARED_EXTERNAL = "shared_external"
    PUBLIC = "public"


class PrincipalKind(str, Enum):
    PERSON = "person"
    ORGANIZATION = "organization"
    SERVICE_ACCOUNT = "service_account"


class MembershipRole(str, Enum):
    OWNER = "owner"
    ADMIN = "admin"
    OPERATOR = "operator"
    AGENT = "agent"
    READER = "reader"


class MembershipState(str, Enum):
    INVITED = "invited"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REMOVED = "removed"


class ActionClass(str, Enum):
    READ = "read"
    DRAFT = "draft"
    EXECUTE = "execute"
    ESCALATE = "escalate"

    @property
    def rank(self) -> int:
        return _ACTION_RANK[self]


_ACTION_RANK = {
    ActionClass.READ: 0,
    ActionClass.DRAFT: 1,
    ActionClass.EXECUTE: 2,
    ActionClass.ESCALATE: 3,
}

_VISIBILITY_RANK = {
    VisibilityScope.PRIVATE: 0,
    VisibilityScope.NAMESPACE: 1,
    VisibilityScope.TENANT: 2,
    VisibilityScope.SHARED: 3,
    VisibilityScope.PUBLIC: 4,
}


@dataclass(frozen=True)
class ScopeRef:
    """One position in organization -> tenant -> workspace -> namespace."""

    organization_id: str
    tenant_id: str
    workspace_id: str | None = None
    namespace_id: str | None = None

    def __post_init__(self) -> None:
        if not (self.organization_id or "").strip():
            raise ValueError("organization_id is required")
        if not (self.tenant_id or "").strip():
            raise ValueError("tenant_id is required")

    def chain(self) -> tuple[str, ...]:
        parts = [self.organization_id, self.tenant_id]
        if self.workspace_id:
            parts.append(self.workspace_id)
        if self.namespace_id:
            parts.append(self.namespace_id)
        return tuple(parts)


@dataclass(frozen=True)
class AgentIdentity:
    """A key-bearing credential. Rotation appends; it never rewrites."""

    identity_id: str
    agent_id: str
    subject_id: str
    did: str
    did_class: DidClass
    key_algorithm: str
    public_key_fingerprint: str
    valid_from: datetime
    valid_until: datetime | None = None
    revoked_at: datetime | None = None
    supersedes_identity_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("identity_id", "agent_id", "subject_id"):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"{name} is required")
        if not self.did.startswith(_DID_PREFIX):
            raise ValueError(f"agent DID must start with {_DID_PREFIX}")
        object.__setattr__(self, "did_class", DidClass(self.did_class))
        object.__setattr__(self, "valid_from", _as_datetime(self.valid_from))
        object.__setattr__(self, "valid_until", _as_datetime(self.valid_until))
        object.__setattr__(self, "revoked_at", _as_datetime(self.revoked_at))

    def is_active(self, now: datetime | str | None = None) -> bool:
        moment = _as_datetime(now) or _now()
        if self.revoked_at is not None and self.revoked_at <= moment:
            return False
        if self.valid_from > moment:
            return False
        return self.valid_until is None or self.valid_until > moment


@dataclass(frozen=True)
class AccountMembership:
    """A login's role in one tenant. The account is not the tenant."""

    account_id: str
    principal_id: str
    tenant_id: str
    role: MembershipRole
    state: MembershipState = MembershipState.ACTIVE

    def __post_init__(self) -> None:
        object.__setattr__(self, "role", MembershipRole(self.role))
        object.__setattr__(self, "state", MembershipState(self.state))

    def may_operate(self) -> bool:
        return self.state is MembershipState.ACTIVE and self.role in {
            MembershipRole.OWNER,
            MembershipRole.ADMIN,
            MembershipRole.OPERATOR,
        }


@dataclass(frozen=True)
class AuthorityGrant:
    """A delegated permission. Expiry is mandatory; revocation is a timestamp."""

    grant_id: str
    principal_id: str
    agent_id: str
    tenant_id: str
    action_class: ActionClass
    valid_from: datetime
    valid_until: datetime
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.valid_until is None:
            raise ValueError("valid_until is required: an open-ended grant is a permanent capability")
        object.__setattr__(self, "action_class", ActionClass(self.action_class))
        object.__setattr__(self, "valid_from", _as_datetime(self.valid_from))
        object.__setattr__(self, "valid_until", _as_datetime(self.valid_until))
        object.__setattr__(self, "revoked_at", _as_datetime(self.revoked_at))

    def is_active(
        self,
        *,
        agent_id: str,
        tenant_id: str,
        action_class: ActionClass | str,
        now: datetime | str | None = None,
    ) -> bool:
        moment = _as_datetime(now) or _now()
        requested = ActionClass(action_class)
        if self.agent_id != agent_id or self.tenant_id != tenant_id:
            return False
        if self.revoked_at is not None and self.revoked_at <= moment:
            return False
        if not (self.valid_from <= moment < self.valid_until):
            return False
        return self.action_class.rank >= requested.rank


@dataclass(frozen=True)
class MemoryShare:
    """An expiring grant of read access to one memory or one namespace."""

    share_id: str
    from_tenant_id: str
    recipient_id: str
    purpose: str
    expires_at: datetime
    memory_id: str | None = None
    namespace_id: str | None = None
    recipient_kind: str = "tenant"
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        if bool(self.memory_id) == bool(self.namespace_id):
            raise ValueError("a share targets exactly one of memory_id or namespace_id")
        if len((self.purpose or "").strip()) < 8:
            raise ValueError("a share states its purpose")
        if self.expires_at is None:
            raise ValueError("expires_at is required: an open-ended share is a permanent capability")
        if self.recipient_kind not in {"tenant", "agent"}:
            raise ValueError("recipient_kind must be tenant or agent")
        object.__setattr__(self, "expires_at", _as_datetime(self.expires_at))
        object.__setattr__(self, "revoked_at", _as_datetime(self.revoked_at))

    def is_active(
        self,
        *,
        recipient_id: str | None = None,
        now: datetime | str | None = None,
    ) -> bool:
        moment = _as_datetime(now) or _now()
        if self.revoked_at is not None and self.revoked_at <= moment:
            return False
        if self.expires_at <= moment:
            return False
        return recipient_id is None or self.recipient_id == recipient_id

    def covers(self, *, memory_id: str | None, namespace_id: str | None) -> bool:
        if self.memory_id:
            return memory_id is not None and self.memory_id == memory_id
        return namespace_id is not None and self.namespace_id == namespace_id


@dataclass(frozen=True)
class PublicationRecord:
    """Explicit publication for public visibility. Never implied by a type."""

    publication_id: str
    memory_id: str
    tenant_id: str
    published_by: str
    published_at: datetime
    revoked_at: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "published_at", _as_datetime(self.published_at))
        object.__setattr__(self, "revoked_at", _as_datetime(self.revoked_at))

    def is_active(self, now: datetime | str | None = None) -> bool:
        moment = _as_datetime(now) or _now()
        return self.revoked_at is None or self.revoked_at > moment


@dataclass(frozen=True)
class NamespacePolicy:
    """The containment policy one namespace declares."""

    namespace_id: str
    tenant_id: str
    scope: NamespaceScope
    bound_agent_id: str | None = None
    workspace_id: str | None = None

    def __post_init__(self) -> None:
        if not self.namespace_id.strip() or not self.tenant_id.strip():
            raise ValueError("namespace_id and tenant_id are required")
        object.__setattr__(self, "scope", NamespaceScope(self.scope))
        if self.scope is NamespaceScope.AGENT_PRIVATE and not (self.bound_agent_id or "").strip():
            raise ValueError("an agent-private namespace must name its bound agent")


def authorize_action(
    grants: Iterable[AuthorityGrant],
    *,
    agent_id: str,
    tenant_id: str,
    action_class: ActionClass | str,
    now: datetime | str | None = None,
) -> bool:
    """True when any unexpired, unrevoked grant covers the action in that tenant."""
    return any(
        grant.is_active(agent_id=agent_id, tenant_id=tenant_id, action_class=action_class, now=now)
        for grant in grants
    )


def effective_visibility(
    *,
    policy: NamespacePolicy,
    asserted: VisibilityScope,
    requester_agent_id: str,
    requester_tenant_id: str,
    requester_workspace_ids: frozenset[str] = frozenset(),
    shares: Iterable[MemoryShare] = (),
    publication: PublicationRecord | None = None,
    memory_id: str | None = None,
    now: datetime | str | None = None,
) -> VisibilityScope:
    """Resolve what a requester may actually see.

    The record's asserted visibility is a ceiling, never a floor: the result is
    the more restrictive of the assertion and what the namespace, shares and
    publication actually support. A denial raises ``PermissionError`` rather
    than returning ``private``, so callers cannot mistake "denied" for "empty".
    """
    moment = _as_datetime(now) or _now()
    asserted = VisibilityScope(asserted)
    same_tenant = requester_tenant_id == policy.tenant_id

    active_share = any(
        share.is_active(recipient_id=requester_tenant_id, now=moment)
        and share.covers(memory_id=memory_id, namespace_id=policy.namespace_id)
        for share in shares
    )

    if policy.scope is NamespaceScope.AGENT_PRIVATE:
        if not same_tenant or requester_agent_id != policy.bound_agent_id:
            raise PermissionError("agent-private namespace is not readable by this agent")
        derived = VisibilityScope.PRIVATE
    elif policy.scope is NamespaceScope.WORKSPACE:
        if not same_tenant or policy.workspace_id not in requester_workspace_ids:
            raise PermissionError("workspace namespace is not readable outside the workspace")
        derived = VisibilityScope.NAMESPACE
    elif policy.scope is NamespaceScope.TENANT:
        if not same_tenant:
            raise PermissionError("tenant namespace is not readable across tenants")
        derived = VisibilityScope.TENANT
    elif policy.scope is NamespaceScope.SHARED_EXTERNAL:
        if not active_share:
            raise PermissionError("shared namespace requires an unexpired share")
        derived = VisibilityScope.SHARED
    elif policy.scope is NamespaceScope.PUBLIC:
        if publication is None or not publication.is_active(moment):
            raise PermissionError("public namespace requires an active publication record")
        derived = VisibilityScope.PUBLIC
    else:  # pragma: no cover - exhaustive enum
        raise PermissionError("unknown namespace scope")

    if not same_tenant and not active_share and derived is not VisibilityScope.PUBLIC:
        raise PermissionError("cross-tenant read requires a share")

    return min(asserted, derived, key=_VISIBILITY_RANK.__getitem__)
