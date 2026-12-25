"""MongoDB-backed fleet, account and control reads.

Fleet reads are scoped by an explicit ``FleetContext``: one operator and the
tenants that operator may project. There is no method that reads the whole
collection. Account fleet and operator fleet are separate methods because they
answer separate questions, and neither is allowed to answer the other's.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..fleet_model import Account, FleetAgent, FleetContext, FleetMembership, Operator
from .schema import SCHEMA_VERSION


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dt(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


class FleetRepository:
    def __init__(self, db: Any) -> None:
        self._agents = db["agents"]
        self._memberships = db["fleet_memberships"]
        self._accounts = db["accounts"]
        self._operators = db["operators"]
        self._account_memberships = db["account_memberships"]

    # -- writes -----------------------------------------------------------------------------

    def upsert_operator(self, operator: Operator) -> str:
        self._operators.update_one(
            {"operator_id": operator.operator_id},
            {"$set": {"operator_id": operator.operator_id, "display_name": operator.display_name,
                      "updated_at": _now()}, "$setOnInsert": {"schema_version": SCHEMA_VERSION, "created_at": _now()}},
            upsert=True,
        )
        return operator.operator_id

    def upsert_account(self, account: Account) -> str:
        self._accounts.update_one(
            {"account_id": account.account_id},
            {"$set": {"account_id": account.account_id, "operator_id": account.operator_id,
                      "updated_at": _now()}, "$setOnInsert": {"schema_version": SCHEMA_VERSION, "created_at": _now()}},
            upsert=True,
        )
        for tenant_id in sorted(account.tenant_ids):
            self._account_memberships.update_one(
                {"account_id": account.account_id, "tenant_id": tenant_id},
                {"$set": {"account_id": account.account_id, "tenant_id": tenant_id,
                          "role": "owner", "state": "active", "updated_at": _now()},
                 "$setOnInsert": {"schema_version": SCHEMA_VERSION, "created_at": _now()}},
                upsert=True,
            )
        return account.account_id

    def upsert_agent(self, agent: FleetAgent) -> str:
        self._agents.update_one(
            {"agent_id": agent.agent_id},
            {"$set": {
                "agent_id": agent.agent_id,
                "did": agent.did,
                "did_class": agent.did_class.value,
                "display_name": agent.display_name,
                "handle": agent.handle,
                "harness": agent.harness.value,
                "agent_role": agent.agent_role.value,
                "agent_class": agent.agent_class,
                "synthetic": agent.synthetic,
                "deployment_scope": agent.deployment_scope.value,
                "controlled_by_operator_id": agent.controlled_by_operator_id,
                "asserted_by": agent.asserted_by.value,
                "updated_at": _now(),
            }, "$setOnInsert": {"schema_version": SCHEMA_VERSION, "created_at": _now()}},
            upsert=True,
        )
        return agent.agent_id

    _SURFACE_BY_SOURCE = {
        "local-control-plane": "local",
        "oracle-directory": "oracle",
        "shield-store": "shield",
        "cortex-roster": "cortex",
        "userapi-ownership": "console",
    }

    def upsert_membership(self, membership: FleetMembership) -> tuple[str, str]:
        # A membership is a projection, so validate the graph it claims to be
        # before writing it: one registration (DID, name, tenant) and one
        # membership per (agent, tenant), with its evidence source stated.
        from ..identity_ontology import (
            validate_agent_registration,
            validate_membership_projection,
        )

        agent = self._agents.find_one({"agent_id": membership.agent_id}, {"_id": 0})
        if agent is not None:
            validate_agent_registration(agent, tenant=membership.tenant_id)
            surface = (
                membership.observed_on
                or self._SURFACE_BY_SOURCE.get(membership.asserted_by.value, "local")
            )
            validate_membership_projection(
                [agent],
                tenant=membership.tenant_id,
                surface=surface,
                state=membership.registration_state.value,
                asserted_by=membership.asserted_by.value,
            )
        fields = {
            "agent_id": membership.agent_id,
            "tenant_id": membership.tenant_id,
            "asserted_by": membership.asserted_by.value,
            "registration_state": membership.registration_state.value,
            "liveness_state": membership.liveness_state.value,
            "enrolled_at": _dt(membership.enrolled_at),
            "last_seen_at": _dt(membership.last_seen_at),
            "observed_on": membership.observed_on,
            "updated_at": _now(),
        }
        # An unstated scope stays unset rather than null: validators deployed
        # before the nullable enum reject null here.
        if membership.deployment_scope is not None:
            fields["deployment_scope"] = membership.deployment_scope.value
        self._memberships.update_one(
            {"agent_id": membership.agent_id, "tenant_id": membership.tenant_id},
            {"$set": fields, "$setOnInsert": {"schema_version": SCHEMA_VERSION, "created_at": _now()}},
            upsert=True,
        )
        return membership.key

    # -- reads ------------------------------------------------------------------------------

    def tenant_fleet(self, ctx: FleetContext, tenant_id: str) -> list[dict[str, Any]]:
        if tenant_id not in ctx.tenant_ids:
            raise PermissionError(f"tenant {tenant_id!r} is not in the caller's fleet scope")
        return list(self._memberships.find({"tenant_id": tenant_id}, {"_id": 0}))

    def operator_fleet(self, ctx: FleetContext) -> list[dict[str, Any]]:
        """Agents this operator controls. Never answered from membership."""
        return list(
            self._agents.find({"controlled_by_operator_id": ctx.operator_id}, {"_id": 0})
        )

    def account_fleet(self, ctx: FleetContext, account_id: str) -> list[dict[str, Any]]:
        """Agents serving tenants the account administers, within ctx scope."""
        account = self._accounts.find_one({"account_id": account_id}, {"_id": 0})
        if account is None or account.get("operator_id") != ctx.operator_id:
            raise PermissionError("account is not visible to this operator")
        tenants = {
            row["tenant_id"]
            for row in self._account_memberships.find({"account_id": account_id}, {"tenant_id": 1})
        } & set(ctx.tenant_ids)
        if not tenants:
            return []
        agent_ids = {
            row["agent_id"]
            for row in self._memberships.find({"tenant_id": {"$in": sorted(tenants)}}, {"agent_id": 1})
        }
        return list(self._agents.find({"agent_id": {"$in": sorted(agent_ids)}}, {"_id": 0}))
