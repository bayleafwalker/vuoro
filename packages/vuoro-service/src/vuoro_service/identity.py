"""Identity resolution interfaces for the reusable service shell."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from fastapi import Request

#: A minted principal identifier: ``<issuer>:<subject>:<epoch>``. The epoch is a
#: per-subject issuance counter that increments on any reissue -- a rename, a
#: credential re-mint, a decommission-and-reuse -- so a reissued actor is a
#: *different* principal by construction and inherits nothing. Ownership in the
#: federation authority turns on this string forever and there is no ownership
#: transfer operation, which is why it cannot be the display actor: an actor is
#: chosen for humans and is expected to change.
#:
#: The issuer may itself contain colons (it is often a URL), so the subject and
#: epoch are read from the right.
PRINCIPAL_ID = re.compile(r"^.+:[^:\s]+:(?:0|[1-9][0-9]*)$")

#: A reserved system principal, e.g. ActionQ's pinned ``federation-backfill/v1``.
#: Exempt from the minting rule by name: nothing issues it, and its whole
#: purpose is to be a fixed literal that makes machine-written changes
#: distinguishable from a person's.
SYSTEM_PRINCIPAL_ID = re.compile(r"^[a-z][a-z0-9-]*/v[1-9][0-9]*$")
_GATEWAY_SUBJECT = re.compile(r"^[A-Za-z0-9._-]+$")

#: An identity's ``repo_ids`` containing this sentinel is authorized for
#: every repository, not an enumerated set. Matches how the two production
#: identities today are bound to a host, not a single repository.
ALL_REPOS = "*"
MAX_SAFE_INTEGER = 9_007_199_254_740_991


class IdentityResolutionError(ValueError):
    #: The invocation error code and HTTP status the shell answers with.
    code = "identity-required"
    http_status = 401


class IdentityReplayedError(IdentityResolutionError):
    """A one-use credential (assertion jti, edge proof) was presented again."""

    code = "identity-replayed"


class IdentityReplayCapacityError(IdentityResolutionError):
    """Replay protection is at capacity; new credentials are refused."""

    code = "identity-replay-capacity"
    http_status = 503


@dataclass(frozen=True)
class Identity:
    actor: str
    environment: str
    authorities: frozenset[str] = frozenset()
    repo_ids: frozenset[str] = frozenset()
    workspace_id: str | None = None
    #: ``None`` means no stable principal was asserted, and it is not a default
    #: to fall back through: an identity without one cannot be bound to
    #: federation ownership at all. Both production resolvers require it; the
    #: field is optional here so that a caller with no federation involvement
    #: does not have to invent one.
    principal_id: str | None = None
    #: The OAuth client and grant the gateway minted this assertion under
    #: (the `/mcp` path).  ``None`` on paths without an OAuth grant, such as a
    #: workspace token.  Run handles bind to both when present.
    client_id: str | None = None
    grant_id: str | None = None
    # Optional, paired gateway transport provenance for admitted MCP writes.
    # These values are not authorities and are never minted by Vuoro.
    invocation_id: str | None = None
    attempt_id: str | None = None
    #: The verified gateway principal issuance epoch.  This is deliberately a
    #: separate field from ``principal_id`` so downstream owner adapters can
    #: bind correlation metadata without parsing a display/binding string.
    principal_epoch: int | None = None
    #: Verified parent credential expiry, when supplied by its authenticator.
    #: Domain owners use this bound when minting narrower child credentials.
    expires_at: datetime | None = None
    #: Source provenance only; these fields do not authenticate or grant scope.
    gateway_issuer: str | None = None
    gateway_subject: str | None = None
    #: Original OAuth resource/scopes only when verified in a gateway assertion.
    oauth_resource: str | None = None
    oauth_scopes: frozenset[str] | None = None
    #: Verified provenance for a dedicated workspace browser review request.
    browser_work_review: bool = False

    def __post_init__(self) -> None:
        if self.expires_at is not None and (
            not isinstance(self.expires_at, datetime) or self.expires_at.utcoffset() is None
        ):
            raise IdentityResolutionError("credential expiry must be an aware timestamp")
        if self.principal_id is not None and not (
            PRINCIPAL_ID.fullmatch(self.principal_id)
            or SYSTEM_PRINCIPAL_ID.fullmatch(self.principal_id)
        ):
            raise IdentityResolutionError(
                "principal_id must be <issuer>:<subject>:<epoch> or a reserved system principal"
            )
        if self.principal_epoch is not None and (
            isinstance(self.principal_epoch, bool)
            or not isinstance(self.principal_epoch, int)
            or self.principal_epoch < 0
            or self.principal_epoch > MAX_SAFE_INTEGER
        ):
            raise IdentityResolutionError(
                "principal_epoch must be a safe non-negative integer"
            )
        if self.principal_epoch is not None and (
            self.principal_id is None
            or not self.principal_id.endswith(f":{self.principal_epoch}")
        ):
            raise IdentityResolutionError("principal_epoch disagrees with principal_id")
        if self.gateway_issuer is not None or self.gateway_subject is not None:
            if (
                not isinstance(self.gateway_issuer, str)
                or not self.gateway_issuer
                or self.gateway_issuer != self.gateway_issuer.strip()
                or not isinstance(self.gateway_subject, str)
                or not _GATEWAY_SUBJECT.fullmatch(self.gateway_subject)
                or self.principal_epoch is None
                or self.principal_id
                != f"{self.gateway_issuer}:{self.gateway_subject}:{self.principal_epoch}"
            ):
                raise IdentityResolutionError("invalid gateway principal provenance")

        if self.oauth_resource is not None or self.oauth_scopes is not None:
            if (
                self.gateway_issuer is None or self.gateway_subject is None
                or not isinstance(self.client_id, str) or not self.client_id
                or not isinstance(self.grant_id, str) or not self.grant_id
                or not isinstance(self.oauth_resource, str)
                or not 1 <= len(self.oauth_resource) <= 2048
                or re.fullmatch(r"[\x21-\x7e]+", self.oauth_resource) is None
                or not isinstance(self.oauth_scopes, frozenset)
                or not 1 <= len(self.oauth_scopes) <= 32
                or any(not isinstance(scope, str) or not 1 <= len(scope) <= 128
                       or re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e]+", scope) is None
                       for scope in self.oauth_scopes)
            ):
                raise IdentityResolutionError("invalid gateway OAuth provenance")

    @property
    def authorized_repositories(self) -> tuple[str, ...]:
        """Expose the stable owner-adapter provenance spelling for repo scope."""

        return tuple(sorted(self.repo_ids))

    def authorizes_repo(self, repo_id: str) -> bool:
        return ALL_REPOS in self.repo_ids or repo_id in self.repo_ids


@dataclass(frozen=True)
class InvocationContext:
    identity: Identity
    request_id: str
    basis_revision: str | None
    catalog_revision: str
    idempotency_requirement: Literal["not-allowed", "optional", "required"]
    idempotency_key: str | None
    # Client-supplied, not identity-bound: the repository this invocation
    # targets. The identity only authorizes it (Identity.authorizes_repo);
    # it does not dictate it. None for operations outside the work domain.
    repo_id: str | None = None
    # The issued authority behind repo_id when the deployment mounts an authority
    # map. Correlation only: authorization has already used it.
    authority_repo_uuid: str | None = None


IdentityResolver = Callable[[Request], Identity | Awaitable[Identity]]


class StaticBearerIdentityResolver:
    """Test/evaluation resolver that maps opaque bearer tokens to identities."""

    def __init__(self, identities: Mapping[str, Identity]) -> None:
        self._identities = dict(identities)

    def __call__(self, request: Request) -> Identity:
        authorization = request.headers.get("authorization", "")
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or token not in self._identities:
            raise IdentityResolutionError("a valid bearer identity is required")
        return self._identities[token]


def deny_all_identities(_request: Request) -> Identity:
    raise IdentityResolutionError("no identity resolver is configured")
