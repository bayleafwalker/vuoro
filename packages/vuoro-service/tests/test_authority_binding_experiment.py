"""Synthetic qualification for the R1 authority UUID binding contract.

The experimental map is not accepted on a service request path.  These tests
qualify only the compatibility/refusal behavior that a future, selected issuer
must preserve before live issuance is authorized.
"""

from __future__ import annotations

import pytest

from vuoro_service.authority_binding_experiment import (
    AuthorityBindingRefusal,
    ExperimentalAuthorityMap,
)

AUTHORITY_A = "11111111-1111-4111-8111-111111111111"
AUTHORITY_B = "22222222-2222-4222-8222-222222222222"
AUTHORITY_FORGED = "33333333-3333-4333-8333-333333333333"


def _claim(*rows: dict[str, str]) -> dict[str, object]:
    return {"version": "r1-experimental-1", "repository_authorities": list(rows)}


def _binding(repository_id: str, binding_id: str, authority_uuid: str) -> dict[str, str]:
    return {
        "repository_id": repository_id,
        "binding_id": binding_id,
        "authority_repo_uuid": authority_uuid,
    }


def test_two_independent_bindings_scope_the_principal_to_its_exact_uuid() -> None:
    bindings = ExperimentalAuthorityMap.from_verified_claim(_claim(
        _binding("repo-a", "binding-a", AUTHORITY_A),
        _binding("repo-b", "binding-b", AUTHORITY_B),
    ))

    assert bindings.resolve("repo-a", {AUTHORITY_A}).binding_id == "binding-a"
    assert bindings.resolve("repo-b", {AUTHORITY_B}).binding_id == "binding-b"
    with pytest.raises(AuthorityBindingRefusal, match="repo-unauthorized"):
        bindings.resolve("repo-b", {AUTHORITY_A})


def test_rename_and_shared_worktree_preserve_one_binding_and_grant() -> None:
    before = ExperimentalAuthorityMap.from_verified_claim(_claim(
        _binding("repo-a", "binding-a", AUTHORITY_A),
    ))
    after = ExperimentalAuthorityMap.from_verified_claim(_claim(
        _binding("repo-a-renamed", "binding-a", AUTHORITY_A),
    ))

    # Two worktrees supply the same routing hint; neither gets a second tenant.
    assert before.resolve("repo-a", {AUTHORITY_A}).authority_repo_uuid == AUTHORITY_A
    assert before.resolve("repo-a", {AUTHORITY_A}).binding_id == "binding-a"
    assert after.resolve("repo-a-renamed", {AUTHORITY_A}).binding_id == "binding-a"
    with pytest.raises(AuthorityBindingRefusal, match="repo-unresolvable"):
        after.resolve("repo-a", {AUTHORITY_A})


def test_cross_repository_and_forged_routing_input_refuse() -> None:
    bindings = ExperimentalAuthorityMap.from_verified_claim(_claim(
        _binding("repo-a", "binding-a", AUTHORITY_A),
        _binding("repo-b", "binding-b", AUTHORITY_B),
    ))

    with pytest.raises(AuthorityBindingRefusal, match="repo-unauthorized"):
        bindings.resolve("repo-b", {AUTHORITY_A})
    with pytest.raises(AuthorityBindingRefusal, match="repo-unresolvable"):
        bindings.resolve(AUTHORITY_FORGED, {AUTHORITY_FORGED})
    with pytest.raises(AuthorityBindingRefusal, match="repo-unauthorized"):
        bindings.resolve("repo-a", {"*"})


def test_manifest_cache_drift_is_reported_without_repair() -> None:
    bindings = ExperimentalAuthorityMap.from_verified_claim(_claim(
        _binding("repo-a", "binding-a", AUTHORITY_A),
    ))

    drift = bindings.report_manifest_cache("repo-a", AUTHORITY_B)

    assert drift is not None
    assert drift.issued_authority_repo_uuid == AUTHORITY_A
    assert drift.cached_authority_repo_uuid == AUTHORITY_B
    assert bindings.resolve("repo-a", {AUTHORITY_A}).authority_repo_uuid == AUTHORITY_A


@pytest.mark.parametrize("claim", [
    {"version": "r1-experimental-2", "repository_authorities": []},
    _claim(_binding("repo-a", "binding-a", AUTHORITY_A),
           _binding("repo-b", "binding-b", AUTHORITY_A)),
    _claim(_binding("repo-a", "binding-a", AUTHORITY_A),
           _binding("repo-b", "binding-a", AUTHORITY_B)),
    {"version": "r1-experimental-1", "repository_authorities": [
        {**_binding("repo-a", "binding-a", AUTHORITY_A), "forged": True}
    ]},
])
def test_candidate_map_refuses_ambiguous_or_nonexact_claims(claim: dict[str, object]) -> None:
    with pytest.raises(AuthorityBindingRefusal, match="repo-unknown"):
        ExperimentalAuthorityMap.from_verified_claim(claim)
