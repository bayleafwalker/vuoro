"""Issued repository authority, resolved on every request.

The work owner stores rows under a repository key chosen when a repository is
first enrolled. Granting access by that name alone means a renamed repository
loses its grants and a different repository that later takes the name inherits
them. An authority UUID is the permanent identity a grant names instead.

The issuer is whoever issues the principals for the deployment: the same
operator who mounts the identity registry mounts this file. Values in a
repository's own ``*.dispatch.json`` are caches of it and grant nothing.

This module only parses and resolves. It mints nothing, stores nothing and
never repairs a disagreement.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID

SCHEMA_VERSION = "vuoro-repository-authorities/v1"
_REPO_ID = re.compile(r"[A-Za-z0-9._-]+")


class RepositoryAuthorityError(ValueError):
    """The mounted authority map or a grant against it is not usable."""


@dataclass(frozen=True, slots=True)
class RepositoryAuthority:
    """One issued authority, its fixed storage key and its current names."""

    authority_repo_uuid: str
    owner_repo_id: str
    names: frozenset[str]


def _canonical_uuid(value: object, field: str) -> str:
    try:
        if isinstance(value, str) and str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise RepositoryAuthorityError(f"{field} must be a canonical lowercase UUID")


def _looks_like_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _repo_id(value: object, field: str) -> str:
    if not isinstance(value, str) or not _REPO_ID.fullmatch(value):
        raise RepositoryAuthorityError(f"{field} must be a repository name")
    return value


class RepositoryAuthorities:
    """An immutable snapshot of the authorities issued for one environment."""

    def __init__(self, authorities: Iterable[RepositoryAuthority]) -> None:
        self._by_uuid: dict[str, RepositoryAuthority] = {}
        self._by_name: dict[str, RepositoryAuthority] = {}
        owners: set[str] = set()
        for authority in authorities:
            if authority.authority_repo_uuid in self._by_uuid:
                raise RepositoryAuthorityError("authority_repo_uuid values must be unique")
            if authority.owner_repo_id in owners:
                raise RepositoryAuthorityError("owner_repo_id values must be unique")
            if self._by_name.keys() & authority.names:
                raise RepositoryAuthorityError("a repository name may route to only one authority")
            self._by_uuid[authority.authority_repo_uuid] = authority
            self._by_name.update(dict.fromkeys(authority.names, authority))
            owners.add(authority.owner_repo_id)
        # Results carry the storage key as repo_id. If that key routed to another
        # repository, a caller sending it back would reach the wrong one.
        if any(self.route(row.owner_repo_id) not in (None, row) for row in self._by_uuid.values()):
            raise RepositoryAuthorityError(
                "an owner_repo_id may not be another authority's name or UUID"
            )
        if not self._by_uuid:
            raise RepositoryAuthorityError("at least one repository authority is required")

    @classmethod
    def from_dict(cls, raw: object, *, environment: str) -> RepositoryAuthorities:
        if (
            not isinstance(raw, Mapping)
            or set(raw) != {"schema_version", "environment", "repositories"}
            or raw["schema_version"] != SCHEMA_VERSION
        ):
            raise RepositoryAuthorityError(f"repository authorities must use the {SCHEMA_VERSION} shape")
        if raw["environment"] != environment:
            raise RepositoryAuthorityError("repository authorities are not issued for this environment")
        rows = raw["repositories"]
        if not isinstance(rows, list):
            raise RepositoryAuthorityError("repositories must be an array")
        authorities = []
        for index, row in enumerate(rows):
            field = f"repositories[{index}]"
            if not isinstance(row, Mapping) or set(row) != {
                "authority_repo_uuid", "owner_repo_id", "names"
            }:
                raise RepositoryAuthorityError(f"{field} fields do not match the v1 contract")
            names = row["names"]
            # A retired repository keeps its row with no names, so that neither its
            # UUID nor its stored work can be issued to another repository.
            if not isinstance(names, list):
                raise RepositoryAuthorityError(f"{field}.names must be an array")
            parsed = [_repo_id(name, f"{field}.names") for name in names]
            if len(set(parsed)) != len(parsed):
                raise RepositoryAuthorityError(f"{field}.names must be unique")
            if any(_looks_like_uuid(name) for name in parsed):
                raise RepositoryAuthorityError(f"{field}.names must not look like a UUID")
            authorities.append(RepositoryAuthority(
                authority_repo_uuid=_canonical_uuid(
                    row["authority_repo_uuid"], f"{field}.authority_repo_uuid"
                ),
                owner_repo_id=_repo_id(row["owner_repo_id"], f"{field}.owner_repo_id"),
                names=frozenset(parsed),
            ))
        return cls(authorities)

    def route(self, reference: str) -> RepositoryAuthority | None:
        """Find the authority a caller names by UUID or current name.

        Routing is not authorization. A storage key that is no longer a name
        is not accepted.
        """

        return self._by_uuid.get(reference) or self._by_name.get(reference)

    @property
    def all_owner_repo_ids(self) -> frozenset[str]:
        """Every issued storage key, including retired repositories."""

        return frozenset(row.owner_repo_id for row in self._by_uuid.values())

    def require_issued_owners(self, owner_repo_ids: Iterable[str], field: str) -> None:
        """Refuse mounted configuration that names an unissued storage key."""

        if not self.all_owner_repo_ids.issuperset(owner_repo_ids):
            raise RepositoryAuthorityError(f"{field} names a storage key that was not issued")

    def owner_repo_ids(self, granted: Iterable[object]) -> frozenset[str]:
        """Translate granted UUIDs to storage keys, refusing anything else."""

        owners = set()
        for value in granted:
            authority = self._by_uuid.get(_canonical_uuid(value, "repository_authorities"))
            if authority is None:
                raise RepositoryAuthorityError("a grant names an authority that was not issued")
            owners.add(authority.owner_repo_id)
        return frozenset(owners)


__all__ = [
    "RepositoryAuthorities",
    "RepositoryAuthority",
    "RepositoryAuthorityError",
    "SCHEMA_VERSION",
]
