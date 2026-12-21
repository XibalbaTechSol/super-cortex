"""Integrity agent identity projected through xibalba-ontology.

Registration and ingest are the two places an actor is named. Both carry the
same three facts or they carry none:

    one canonical DID     did:integrity:agent:<26 base32>  (subject)
                          did:integrity:<64 hex>           (legacy key)
    one display name      1-120 characters
    one tenant            xb:Tenant

The ontology shape is the gate. This module is the only place that turns a
payload into the graph it validates, so a caller cannot validate a different
graph from the one it stores.

The dependency is optional for the core store. A caller that asserts an
Integrity identity gets an explicit ``IdentityOntologyUnavailable`` instead of
a silent pass when the package (or its ``[shacl]`` extra) is missing.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable, Mapping
from typing import Any

# Mirrors xibalba_ontology.namespaces.DID_PATTERN. Kept local so a malformed
# DID is rejected with our message even when the ontology is not installed.
_SUBJECT_DID = re.compile(r"^did:integrity:agent:[a-z2-7]{26}$")
_LEGACY_KEY_DID = re.compile(r"^did:integrity:[0-9a-f]{64}$")

SURFACES = ("shield", "cortex", "console", "oracle", "local")


class IdentityOntologyError(ValueError):
    """An identity payload cannot be projected as a conforming graph."""


class IdentityOntologyUnavailable(IdentityOntologyError):
    """The ontology package or its SHACL extra is not installed."""


def _load() -> tuple[Any, Any, Any]:
    try:
        from xibalba_ontology import validate
        from xibalba_ontology.adapters import agent_to_graph, membership_to_graph
    except ImportError as exc:  # pragma: no cover - dependency hint
        raise IdentityOntologyUnavailable(
            "identity validation requires xibalba-ontology v0.7 with the [shacl] extra"
        ) from exc
    return validate, agent_to_graph, membership_to_graph


def canonical_did(did: Any) -> str:
    """The one accepted DID, or a message that says both accepted forms."""
    value = str(did or "").strip()
    if _SUBJECT_DID.fullmatch(value) or _LEGACY_KEY_DID.fullmatch(value):
        return value
    raise IdentityOntologyError(
        "agent DID must be did:integrity:agent:<26 base32> (durable subject) "
        f"or did:integrity:<64 lowercase hex> (legacy key); got {value!r}"
    )


def _as_mapping(payload: Any) -> dict[str, Any]:
    if isinstance(payload, Mapping):
        return dict(payload)
    dumper = getattr(payload, "model_dump", None)  # pydantic v2
    if callable(dumper):
        return dict(dumper())
    if dataclasses.is_dataclass(payload) and not isinstance(payload, type):
        return dataclasses.asdict(payload)
    legacy = getattr(payload, "dict", None)  # pydantic v1
    if callable(legacy):
        try:
            return dict(legacy())
        except TypeError:
            pass
    raise IdentityOntologyError(f"cannot read an identity payload from {type(payload).__name__}")


def _tenant_id(value: Any) -> Any:
    """A tenant may arrive as an id or as a record that names one."""
    if isinstance(value, Mapping):
        for key in ("tenant_id", "tenantId", "id"):
            if value.get(key) not in (None, ""):
                return value[key]
    return value


def _one(payload: Mapping[str, Any], names: tuple[str, ...], label: str) -> Any:
    """Exactly one value across aliases; conflicting aliases are an error."""
    present = [(name, payload[name]) for name in names if payload.get(name) not in (None, "")]
    values = {str(_tenant_id(value) if label == "tenant" else value).strip()
              for _, value in present}
    if len(values) > 1:
        detail = ", ".join(f"{name}={payload[name]!r}" for name, _ in present)
        raise IdentityOntologyError(f"agent registration carries conflicting {label}: {detail}")
    if not present:
        return None
    return _tenant_id(present[0][1]) if label == "tenant" else present[0][1]


def normalize_registration(payload: Any, *, tenant: Any = None) -> dict[str, str]:
    """Exactly one DID, display name and tenant, or an error naming the gap."""
    data = _as_mapping(payload)

    did = _one(data, ("did", "agent_did", "agentDid"), "DID")
    display_name = _one(data, ("display_name", "displayName", "name"), "display name")
    tenant_id = _one(data, ("tenant_id", "tenantId", "tenant"), "tenant")

    if tenant not in (None, "") and tenant_id not in (None, "") and str(tenant) != str(tenant_id):
        raise IdentityOntologyError(
            f"agent registration names two tenants: payload {tenant_id!r}, caller {tenant!r}"
        )
    tenant_id = tenant if tenant not in (None, "") else tenant_id

    if not did:
        raise IdentityOntologyError("agent registration requires a DID")
    if not display_name:
        raise IdentityOntologyError("agent registration requires exactly one display name")
    if not tenant_id:
        raise IdentityOntologyError("agent registration requires exactly one tenant")

    name = str(display_name).strip()
    if not name or len(name) > 120:
        raise IdentityOntologyError("agent display name must be 1-120 characters")

    return {
        "did": canonical_did(did),
        "display_name": name,
        "tenant_id": str(tenant_id).strip(),
    }


def _rejection(shape: str, result: Any) -> IdentityOntologyError:
    reasons = "; ".join(result.messages()) or (result.report_text or "").strip() or "shape not satisfied"
    return IdentityOntologyError(f"{shape}: {reasons}")


def validate_agent_registration(payload: Any, *, tenant: Any = None) -> dict[str, str]:
    """Project one registration payload and enforce the ``agent-registration`` shape.

    Returns the normalized identity that was validated, so the caller stores
    exactly what the gate saw.
    """
    normalized = normalize_registration(payload, tenant=tenant)
    validate, agent_to_graph, _ = _load()
    graph = agent_to_graph(normalized, tenant=normalized["tenant_id"])
    result = validate(graph, "agent-registration")
    if not result.conforms:
        raise _rejection("agent-registration", result)
    return normalized


def validate_membership_projection(
    agents: Iterable[Any],
    *,
    tenant: Any,
    surface: str,
    state: Any = None,
    asserted_by: str | None = None,
) -> list[dict[str, str]]:
    """Project one surface's fleet listing and enforce ``fleet-projection``.

    ``surface`` is where the listing was observed (shield/cortex/console/
    oracle/local); ``asserted_by`` is the evidence source and defaults to the
    ontology adapter's canonical source for that surface.
    """
    if surface not in SURFACES:
        raise IdentityOntologyError(
            f"unknown fleet surface {surface!r}; expected one of: {', '.join(SURFACES)}"
        )
    normalized = [normalize_registration(agent, tenant=tenant) for agent in agents]
    if not normalized:
        raise IdentityOntologyError("fleet projection requires at least one agent")
    validate, _, membership_to_graph = _load()
    graph = membership_to_graph(
        normalized,
        tenant=tenant,
        surface=surface,
        state=state,
        asserted_by=asserted_by,
    )
    result = validate(graph, "fleet-projection")
    if not result.conforms:
        raise _rejection("fleet-projection", result)
    return normalized


__all__ = [
    "IdentityOntologyError",
    "IdentityOntologyUnavailable",
    "SURFACES",
    "canonical_did",
    "normalize_registration",
    "validate_agent_registration",
    "validate_membership_projection",
]
