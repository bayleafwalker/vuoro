"""Synthetic R1 authority-binding compatibility oracle.

This module is deliberately not wired into composition, gateway assertions, or
any request path.  It models only a *previously verified* experimental mapping
so the R1 contract can be qualified without choosing an issuer or issuing a
live authority UUID.  In particular, it does not parse or verify JWTs, mint,
adopt, persist, or grant an authority UUID.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID

_REPOSITORY_ID = re.compile(r"^[A-Za-z0-9._-]+$")
_BINDING_ID = re.compile(r"^[A-Za-z0-9._:-]+$")
_CLAIM_VERSION = "r1-experimental-1"


class AuthorityBindingRefusal(ValueError):
    """A candidate-map refusal with the contract's externally useful code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _uuid(value: object) -> str:
    if not isinstance(value, str):
        raise AuthorityBindingRefusal("repo-unknown")
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError) as error:
        raise AuthorityBindingRefusal("repo-unknown") from error
    if str(parsed) != value:
        raise AuthorityBindingRefusal("repo-unknown")
    return value


def _text(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise AuthorityBindingRefusal("repo-unknown")
    return value


@dataclass(frozen=True)
class ExperimentalAuthorityBinding:
    """One immutable binding's current routing name in a synthetic snapshot."""

    repository_id: str
    binding_id: str
    authority_repo_uuid: str


@dataclass(frozen=True)
class ManifestAuthorityDrift:
    """A reported cache difference; this oracle never repairs either value."""

    repository_id: str
    issued_authority_repo_uuid: str
    cached_authority_repo_uuid: str


class ExperimentalAuthorityMap:
    """Exact candidate mapping after an external assertion verifier accepted it.

    This is a test-only compatibility model.  Its ``from_verified_claim`` name
    is intentional: trust in the enclosing signature and issuer is a future
    R1 integration concern and cannot be supplied by this module.
    """

    def __init__(self, bindings: Iterable[ExperimentalAuthorityBinding]) -> None:
        by_repository: dict[str, ExperimentalAuthorityBinding] = {}
        by_binding: dict[str, ExperimentalAuthorityBinding] = {}
        by_uuid: dict[str, ExperimentalAuthorityBinding] = {}
        for binding in bindings:
            if (
                binding.repository_id in by_repository
                or binding.binding_id in by_binding
                or binding.authority_repo_uuid in by_uuid
            ):
                raise AuthorityBindingRefusal("repo-unknown")
            by_repository[binding.repository_id] = binding
            by_binding[binding.binding_id] = binding
            by_uuid[binding.authority_repo_uuid] = binding
        if not by_repository:
            raise AuthorityBindingRefusal("repo-unknown")
        self._by_repository = by_repository

    @classmethod
    def from_verified_claim(cls, claim: Mapping[str, object]) -> ExperimentalAuthorityMap:
        """Parse an exact experimental payload after another component verified it."""

        if set(claim) != {"version", "repository_authorities"}:
            raise AuthorityBindingRefusal("repo-unknown")
        if claim.get("version") != _CLAIM_VERSION:
            raise AuthorityBindingRefusal("repo-unknown")
        rows = claim.get("repository_authorities")
        if not isinstance(rows, list):
            raise AuthorityBindingRefusal("repo-unknown")
        bindings: list[ExperimentalAuthorityBinding] = []
        for row in rows:
            if not isinstance(row, Mapping) or set(row) != {
                "repository_id", "binding_id", "authority_repo_uuid"
            }:
                raise AuthorityBindingRefusal("repo-unknown")
            bindings.append(ExperimentalAuthorityBinding(
                repository_id=_text(row["repository_id"], _REPOSITORY_ID),
                binding_id=_text(row["binding_id"], _BINDING_ID),
                authority_repo_uuid=_uuid(row["authority_repo_uuid"]),
            ))
        return cls(bindings)

    def resolve(self, routing_hint: str, granted_authority_uuids: Iterable[str]) -> ExperimentalAuthorityBinding:
        """Resolve a display hint and refuse grants outside its exact binding."""

        binding = self._by_repository.get(routing_hint)
        if binding is None:
            raise AuthorityBindingRefusal("repo-unresolvable")
        grants = frozenset(granted_authority_uuids)
        if "*" in grants or binding.authority_repo_uuid not in grants:
            raise AuthorityBindingRefusal("repo-unauthorized")
        return binding

    def report_manifest_cache(self, repository_id: str, cached_authority_repo_uuid: str) -> ManifestAuthorityDrift | None:
        """Report a manifest cache disagreement without mutating the snapshot."""

        binding = self._by_repository.get(repository_id)
        if binding is None:
            raise AuthorityBindingRefusal("repo-unresolvable")
        cached = _uuid(cached_authority_repo_uuid)
        if cached == binding.authority_repo_uuid:
            return None
        return ManifestAuthorityDrift(
            repository_id=repository_id,
            issued_authority_repo_uuid=binding.authority_repo_uuid,
            cached_authority_repo_uuid=cached,
        )
