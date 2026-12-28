"""Identity payloads pass the v0.8 ontology gate or are rejected with a reason."""

from __future__ import annotations

import pytest

from super_cortex.identity_ontology import (
    IdentityOntologyError,
    canonical_did,
    did_class_for,
    normalize_registration,
    validate_agent_registration,
    validate_erc8004_binding,
    validate_membership_projection,
)

SUBJECT_DID = "did:integrity:agent:" + "a" * 26
KEY_DID = "did:integrity:" + "b" * 64
TENANT = "jacob-v-universe-org"


def test_subject_registration_conforms_and_normalizes():
    identity = validate_agent_registration(
        {"did": SUBJECT_DID, "display_name": "hermes", "tenant_id": TENANT}
    )
    assert identity == {"did": SUBJECT_DID, "display_name": "hermes", "tenant_id": TENANT}


def test_legacy_key_did_is_accepted_but_not_promoted():
    identity = validate_agent_registration(
        {"did": KEY_DID, "display_name": "legacy", "tenant_id": TENANT}
    )
    assert identity["did"] == KEY_DID


def test_camel_case_aliases_are_one_value_each():
    identity = normalize_registration(
        {"agentDid": SUBJECT_DID, "displayName": "agy", "tenantId": TENANT}
    )
    assert identity["did"] == SUBJECT_DID
    assert identity["display_name"] == "agy"
    assert identity["tenant_id"] == TENANT


@pytest.mark.parametrize(
    "did",
    ["did:integrity:muse-jacob", "did:integrity:agent:short", "did:example:123"],
)
def test_noncanonical_did_says_both_accepted_forms(did):
    with pytest.raises(IdentityOntologyError, match="did:integrity:agent:<26 base32>"):
        canonical_did(did)


def test_conflicting_display_names_are_not_a_choice():
    with pytest.raises(IdentityOntologyError, match="conflicting display name"):
        normalize_registration(
            {"did": SUBJECT_DID, "display_name": "hermes", "name": "agy", "tenant_id": TENANT}
        )


def test_two_tenants_are_rejected():
    with pytest.raises(IdentityOntologyError, match="names two tenants"):
        normalize_registration(
            {"did": SUBJECT_DID, "display_name": "hermes", "tenant_id": TENANT},
            tenant="someone-else",
        )


def test_missing_tenant_is_rejected_before_the_shape():
    with pytest.raises(IdentityOntologyError, match="exactly one tenant"):
        normalize_registration({"did": SUBJECT_DID, "display_name": "hermes"})


def test_missing_display_name_is_a_shape_violation():
    with pytest.raises(IdentityOntologyError, match="display name"):
        validate_agent_registration({"did": SUBJECT_DID, "tenant_id": TENANT})


def test_membership_projection_conforms_for_a_named_surface():
    agents = [
        {"did": SUBJECT_DID, "display_name": "hermes", "tenant_id": TENANT},
        {"did": KEY_DID, "display_name": "legacy", "tenant_id": TENANT},
    ]
    normalized = validate_membership_projection(agents, tenant=TENANT, surface="cortex")
    assert [a["display_name"] for a in normalized] == ["hermes", "legacy"]


def test_duplicate_membership_is_a_projection_defect():
    agent = {"did": SUBJECT_DID, "display_name": "hermes", "tenant_id": TENANT}
    with pytest.raises(IdentityOntologyError, match="Duplicate fleet membership"):
        validate_membership_projection([agent, agent], tenant=TENANT, surface="shield")


def test_unknown_surface_is_rejected():
    with pytest.raises(IdentityOntologyError, match="unknown fleet surface"):
        validate_membership_projection(
            [{"did": SUBJECT_DID, "display_name": "hermes"}],
            tenant=TENANT,
            surface="somewhere",
        )


def test_did_class_for_distinguishes_subject_and_legacy():
    assert did_class_for(SUBJECT_DID) == "DidClassSubject"
    assert did_class_for(KEY_DID) == "DidClassKey"


def test_erc8004_binding_conforms_when_verified_with_timestamp():
    norm = validate_erc8004_binding(
        {
            "chain_id": 84532,
            "identity_registry_address": "0x8004A818BFB912233c491871b3d84c89A494BD9e",
            "agent_token_id": "11428",
            "binding_status": "verified",
            "verified_at": "2026-12-19T21:24:26Z",
            "nft_owner_address": "0x3a2eb29da70fac3222acd703bebdc6241854eeed",
            "registration_sha256": "c" * 64,
        },
        subject_did=SUBJECT_DID,
    )
    assert norm["token_id"] == "11428"
    assert norm["binding_state"] == "BindingVerified"


def test_erc8004_binding_rejects_verified_without_timestamp():
    with pytest.raises(IdentityOntologyError, match="erc8004-binding"):
        validate_erc8004_binding(
            {
                "chain_id": 84532,
                "registry": "0x8004A818BFB912233c491871b3d84c89A494BD9e",
                "token_id": "11428",
                "binding_state": "BindingVerified",
            },
            subject_did=SUBJECT_DID,
        )
