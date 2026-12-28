"""Fleet, account and control projections (xibalba-ontology v0.8).

Three questions stay separate:

    membership   where does an agent serve?      xb:FleetMembership (xb:memberOf -> xb:Tenant)
    control      whose authority does it carry?  xb:controlledBy
    account      who is signed in?               xb:Account -- xb:represents -> principal,
                                                   linked to tenants via xb:AccountMembership

An account is not a tenant. A membership is not control. A DID is a credential
pointer whose form is stated honestly, never a claim of trustworthiness.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Iterable

DID_SUBJECT_PATTERN = r"^did:integrity:agent:[a-z2-7]{26}$"
DID_KEY_PATTERN = r"^did:integrity:[0-9a-f]{64}$"

_DID_SUBJECT = re.compile(DID_SUBJECT_PATTERN)
_DID_KEY = re.compile(DID_KEY_PATTERN)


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


class DidClass(str, Enum):
    """Which trust model a DID belongs to. A form, not a rank."""

    SUBJECT = "subject_id"  # durable did:integrity:agent:<26 base32>
    LEGACY_KEY = "legacy_key_id"  # did:integrity:<64 hex>; cannot survive rotation


def classify_did(did: str) -> DidClass:
    value = (did or "").strip()
    if _DID_SUBJECT.match(value):
        return DidClass.SUBJECT
    if _DID_KEY.match(value):
        return DidClass.LEGACY_KEY
    raise ValueError(f"not an integrity DID: {value!r}")


class Harness(str, Enum):
    ANTIGRAVITY = "antigravity"
    CLAUDE_CODE = "claude code"
    CODEX = "codex"
    HERMES = "hermes"
    DAEMON = "daemon"
    CUSTOM = "custom"


class AgentRole(str, Enum):
    ORCHESTRATOR = "orchestrator"
    ENGINEERING_HARNESS = "engineering harness"
    ENDPOINT_ENFORCER = "endpoint enforcer"
    CLOUD_REASONER = "cloud reasoner"
    DOMAIN_AGENT = "domain agent"
    QUANT_AGENT = "quant agent"


class DeploymentScope(str, Enum):
    DEDICATED_LOCAL = "dedicated_local"
    SHARED_CLOUD = "shared_cloud"


class RegistrationState(str, Enum):
    REGISTERED = "registered"
    PENDING_VERIFICATION = "pending_verification"
    EXPIRED = "expired"


class LivenessState(str, Enum):
    ACTIVE = "active"
    IDLE = "idle"
    ENFORCING = "enforcing"
    QUARANTINED = "quarantined"
    UNKNOWN = "unknown"


class AssertionSource(str, Enum):
    """Which authority produced a membership or control edge."""

    LOCAL_CONTROL_PLANE = "local-control-plane"
    ORACLE_DIRECTORY = "oracle-directory"
    SHIELD_STORE = "shield-store"
    CORTEX_ROSTER = "cortex-roster"
    USERAPI_OWNERSHIP = "userapi-ownership"


@dataclass(frozen=True)
class FleetAgent:
    agent_id: str
    did: str
    display_name: str
    did_class: DidClass
    handle: str | None = None
    harness: Harness = Harness.CUSTOM
    agent_role: AgentRole = AgentRole.DOMAIN_AGENT
    agent_class: str = "custom-agent"
    synthetic: bool = False
    deployment_scope: DeploymentScope = DeploymentScope.DEDICATED_LOCAL
    controlled_by_operator_id: str | None = None
    asserted_by: AssertionSource = AssertionSource.LOCAL_CONTROL_PLANE

    def __post_init__(self) -> None:
        if not self.agent_id.strip():
            raise ValueError("agent_id is required")
        observed = classify_did(self.did)
        try:
            declared = DidClass(self.did_class)
        except ValueError as exc:
            raise ValueError(f"unknown did_class {self.did_class!r}") from exc
        if observed is not declared:
            raise ValueError(
                f"did_class {declared.value!r} does not match DID form {observed.value!r}"
            )
        object.__setattr__(self, "did_class", declared)


@dataclass(frozen=True)
class FleetMembership:
    agent_id: str
    tenant_id: str
    asserted_by: AssertionSource
    registration_state: RegistrationState = RegistrationState.REGISTERED
    liveness_state: LivenessState = LivenessState.UNKNOWN
    deployment_scope: DeploymentScope | None = None
    enrolled_at: datetime | None = None
    last_seen_at: datetime | None = None
    observed_on: str | None = None

    def __post_init__(self) -> None:
        if not self.agent_id.strip() or not self.tenant_id.strip():
            raise ValueError("agent_id and tenant_id are required")
        try:
            source = AssertionSource(self.asserted_by)
        except ValueError as exc:
            raise ValueError(
                "asserted_by is required: a roster row without evidence is a constant"
            ) from exc
        object.__setattr__(self, "asserted_by", source)
        object.__setattr__(self, "enrolled_at", _as_datetime(self.enrolled_at))
        object.__setattr__(self, "last_seen_at", _as_datetime(self.last_seen_at))

    @property
    def key(self) -> tuple[str, str]:
        return (self.agent_id, self.tenant_id)


@dataclass(frozen=True)
class Operator:
    operator_id: str
    display_name: str

    def __post_init__(self) -> None:
        if not self.operator_id.strip():
            raise ValueError("operator_id is required")


@dataclass(frozen=True)
class Account:
    """The authenticated login identity. It administers tenants; it is not one."""

    account_id: str
    operator_id: str
    tenant_ids: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.account_id.strip():
            raise ValueError("account_id is required")
        if not self.operator_id.strip():
            raise ValueError("operator_id is required")


@dataclass(frozen=True)
class FleetContext:
    """What a caller may project: one operator, an explicit tenant set."""

    operator_id: str
    tenant_ids: frozenset[str]
    account_id: str | None = None

    def __post_init__(self) -> None:
        if not self.operator_id.strip():
            raise ValueError("operator_id is required")
        tenants = frozenset(t for t in self.tenant_ids if str(t).strip())
        if not tenants:
            raise ValueError("at least one tenant is required; fleet-wide reads are not implicit")
        object.__setattr__(self, "tenant_ids", tenants)

    def tenant_filter(self) -> dict[str, object]:
        return {"tenant_id": {"$in": sorted(self.tenant_ids)}}


def account_fleet(
    agents: Iterable[FleetAgent],
    memberships: Iterable[FleetMembership],
    *,
    tenant_ids: Iterable[str],
) -> list[FleetAgent]:
    """Agents serving any tenant the account administers."""
    allowed = set(tenant_ids)
    agent_ids = {m.agent_id for m in memberships if m.tenant_id in allowed}
    return [a for a in agents if a.agent_id in agent_ids]


def operator_fleet(agents: Iterable[FleetAgent], operator_id: str) -> list[FleetAgent]:
    """Agents controlled by one operator. Never answered from membership."""
    return [a for a in agents if a.controlled_by_operator_id == operator_id]


def agent_tenants(memberships: Iterable[FleetMembership], agent_id: str) -> set[str]:
    return {m.tenant_id for m in memberships if m.agent_id == agent_id}


def fleet_invariants(
    agents: Iterable[FleetAgent],
    memberships: Iterable[FleetMembership],
) -> list[str]:
    """Structural defects a roster must not hide. Empty means consistent."""
    agents = list(agents)
    memberships = list(memberships)
    by_id = {a.agent_id: a for a in agents}
    problems: list[str] = []

    controllers: dict[str, set[str]] = {}
    for agent in agents:
        if agent.controlled_by_operator_id:
            controllers.setdefault(agent.agent_id, set()).add(agent.controlled_by_operator_id)
    for agent_id, operators in controllers.items():
        if len(operators) > 1:
            problems.append(f"{agent_id}: controlled by more than one operator {sorted(operators)}")

    seen: set[tuple[str, str]] = set()
    for membership in memberships:
        agent = by_id.get(membership.agent_id)
        if agent is None:
            problems.append(f"{membership.agent_id}: membership for an unknown agent")
            continue
        if membership.key in seen:
            problems.append(f"{membership.agent_id}@{membership.tenant_id}: duplicate membership")
        seen.add(membership.key)
        if agent.synthetic and membership.asserted_by is AssertionSource.ORACLE_DIRECTORY:
            problems.append(
                f"{agent.agent_id}: synthetic agent asserted by the oracle directory"
            )
        if membership.liveness_state is LivenessState.ACTIVE and membership.last_seen_at is None:
            problems.append(f"{agent.agent_id}@{membership.tenant_id}: active without an observation")
    return problems
