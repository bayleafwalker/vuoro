"""Gateway-signed identity assertions for hosted Vuoro runtimes."""

from __future__ import annotations

import binascii
import hashlib
import json
import re
from base64 import urlsafe_b64decode
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Request

from vuoro_service.budget_dispatch_identity import (
    AUTHORITY as BUDGET_DISPATCH_AUTHORITY,
    BudgetDispatchScopeVerifier,
    verify_claim,
)
from vuoro_service.edge_proof import (
    MAX_PROOFED_USES_PER_ASSERTION,
    PROOF_HEADER,
    EdgeProofError,
    EdgeProofReplayed,
    EdgeProofVerifier,
)
from vuoro_service.identity import (
    MAX_SAFE_INTEGER,
    Identity,
    IdentityReplayCapacityError,
    IdentityReplayedError,
    IdentityResolutionError,
)
from vuoro_service.replay import ReplayCache, ReplayCacheFull

_ULID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")
_INVOCATION_ID = re.compile(r"^inv_[0-9A-HJKMNP-TV-Z]{26}$")
_ATTEMPT_ID = re.compile(r"^att_[0-9A-HJKMNP-TV-Z]{26}$")
_REPO_ID = re.compile(r"^[A-Za-z0-9._-]+$")
_PRINCIPAL_SUBJECT = re.compile(r"^[A-Za-z0-9._-]+$")
#: The replay-cache key is a digest of (subject, jti), so the jti's format
#: does not matter to replay protection.  While the gateway still copies the
#: client's unvalidated X-Request-ID into it, anything it signs is accepted,
#: up to what fits in a request header anyway.
_JTI_MAX_LENGTH = 8192
_ROUTE_DIRECT = "direct"
_ROUTE_EDGE_PROOF = "edge-proof"
_NBF_CLOCK_SKEW_SECONDS = 2
#: The longest `exp - iat` accepted.  The replay cache holds each jti until
#: `exp` plus skew, and its 50,000-entry cap (`replay.DEFAULT_MAX_ENTRIES`)
#: is sized for this lifetime: a gateway minting longer-lived assertions
#: would pin cache slots for longer and exhaust it.
_MAX_ASSERTION_LIFETIME_SECONDS = 30
_REQUIRED_CLAIMS = (
    "actor",
    "aud",
    "authorities",
    "principal_epoch",
    "subject",
    "exp",
    "iat",
    "iss",
    "jti",
    "nbf",
    "repo_ids",
    "request_id",
    "sub",
    "workspace_id",
)


class GatewayAssertionConfigurationError(ValueError):
    """The mounted gateway verification key or trust configuration is invalid."""


class EdgeProofRequiredError(IdentityResolutionError):
    """An MCP-minted assertion arrived at the shell without an edge proof."""

    code = "identity-edge-proof-required"


class OAuthGrantRequiredError(IdentityResolutionError):
    """An assertion without an OAuth client and grant arrived at the edge."""

    code = "identity-oauth-grant-required"


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise IdentityResolutionError(f"gateway identity assertion has invalid {field}")
    return value


def _optional_text(value: Any, field: str) -> str | None:
    if value is None:
        return None
    return _required_text(value, field)


def _bounded_strings(value: Any, field: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise IdentityResolutionError(f"gateway identity assertion has invalid {field}")
    if not allow_empty and not value:
        raise IdentityResolutionError(f"gateway identity assertion has invalid {field}")
    result = tuple(_required_text(item, field) for item in value)
    if len(result) != len(set(result)):
        raise IdentityResolutionError(f"gateway identity assertion has duplicate {field}")
    return result


def _single_header(request: Request, name: str) -> str | None:
    values = [
        value.decode("latin-1")
        for key, value in request.scope.get("headers", [])
        if key.lower() == name.encode("ascii")
    ]
    if len(values) > 1:
        raise IdentityResolutionError(f"gateway identity request has duplicate {name}")
    return values[0] if values else None


def _decode_unverified_header(token: str) -> Mapping[str, Any]:
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise IdentityResolutionError("gateway identity assertion is not a compact JWT")
    try:
        padding = "=" * (-len(parts[0]) % 4)
        header = json.loads(urlsafe_b64decode(parts[0] + padding))
    except (ValueError, binascii.Error, json.JSONDecodeError) as error:
        raise IdentityResolutionError("gateway identity assertion header is invalid") from error
    if not isinstance(header, dict):
        raise IdentityResolutionError("gateway identity assertion header is invalid")
    return header


class GatewayAssertionIdentityResolver:
    """Resolve Cloud's short-lived Ed25519 assertion into service identity.

    The resolver trusts only the mounted public key.  The gateway remains the
    owner of external token and workspace state; Vuoro verifies the signed
    actor, authority, repository, and request scope before its normal service
    authorization checks run.

    Replay protection (agentops#2519).  A request is accepted on one of two
    routes:

    * **Direct** (no edge proof): this resolver is the assertion's first
      verifier, so it consumes ``(subject, jti)`` in `replay_cache` and a
      second presentation is `IdentityReplayedError`.  This is the gateway ->
      shell path, and the MCP edge's own inbound path.
    * **Edge proof** (only when `edge_proofs` is configured, i.e. in the
      runtime shell of a pod that runs the MCP edge): the edge already
      consumed the jti, and one tool call may reuse the assertion for several
      shell calls, so the jti is claimed for this route (up to a cap)
      rather than once.  Each call must also carry a one-use, body-bound
      edge proof (`vuoro_service.edge_proof`).  The assertion's audience on
      this route is `edge_audience`.

    While the edge and the shell share one audience, a direct request whose
    assertion carries ``client_id`` or ``grant_id`` (which only the gateway's
    OAuth ``/mcp`` path mints) is refused when `edge_proofs` is configured:
    an MCP assertion captured in the pod must not reach the shell without the
    edge.  Once the gateway mints a separate MCP audience this rule is
    unnecessary, and it switches off by itself.

    The mirror rule on the edge (`require_oauth_grant`): while the audiences
    are shared, the edge refuses an assertion without ``client_id`` and
    ``grant_id``, so a REST assertion cannot be replayed at ``/mcp``.

    The cache records which route claimed each jti.  A jti claimed directly
    is refused on the edge proof route, one claimed through proofs is refused
    directly, and the proof route accepts at most
    `MAX_PROOFED_USES_PER_ASSERTION` uses of one jti.
    """

    def __init__(
        self,
        public_key: Ed25519PublicKey,
        *,
        issuer: str,
        audience: str,
        environment: str,
        expected_workspace_id: str,
        allowed_repo_ids: frozenset[str],
        key_id: str,
        replay_cache: ReplayCache | None = None,
        replay_not_before: float | None = None,
        edge_proofs: EdgeProofVerifier | None = None,
        edge_audience: str | None = None,
        require_oauth_grant: bool = False,
        allow_budget_dispatch: bool = False,
        budget_dispatch_verifier: BudgetDispatchScopeVerifier | None = None,
    ) -> None:
        self._public_key = public_key
        self._issuer = issuer
        self._audience = audience
        self._environment_name = environment
        self._expected_workspace_id = expected_workspace_id
        self._allowed_repo_ids = allowed_repo_ids
        self._key_id = key_id
        self._replay_cache = (
            replay_cache if replay_cache is not None else ReplayCache(name="gateway-assertion")
        )
        # An assertion issued before this process started may have been
        # accepted by a previous instance whose cache is gone.
        self._replay_not_before = replay_not_before
        self._edge_proofs = edge_proofs
        self._edge_audience = edge_audience or audience
        self._require_oauth_grant = require_oauth_grant
        self._budget_dispatch_verifier = budget_dispatch_verifier if allow_budget_dispatch else None

    @classmethod
    def from_file(
        cls,
        path: Path,
        *,
        issuer: str,
        audience: str = "vuoro-service",
        environment: str,
        expected_workspace_id: str,
        allowed_repo_ids: frozenset[str],
        key_id: str = "gateway-2026-01",
        trusted_root: Path | None = None,
        replay_cache: ReplayCache | None = None,
        replay_not_before: float | None = None,
        edge_proofs: EdgeProofVerifier | None = None,
        edge_audience: str | None = None,
        require_oauth_grant: bool = False,
        allow_budget_dispatch: bool = False,
        budget_dispatch_verifier: BudgetDispatchScopeVerifier | None = None,
    ) -> GatewayAssertionIdentityResolver:
        if (
            not issuer
            or issuer != issuer.strip()
            or not audience
            or audience != audience.strip()
            or (edge_audience is not None and (
                not edge_audience or edge_audience != edge_audience.strip()
            ))
            or not environment
            or environment != environment.strip()
            or not key_id
            or key_id != key_id.strip()
            or not _ULID.fullmatch(expected_workspace_id)
            or not allowed_repo_ids
        ):
            raise GatewayAssertionConfigurationError(
                "gateway assertion trust configuration is invalid"
            )
        try:
            resolved = path.resolve(strict=True)
            if trusted_root is not None:
                root = trusted_root.resolve(strict=True)
                try:
                    resolved.relative_to(root)
                except ValueError as error:
                    raise GatewayAssertionConfigurationError(
                        "gateway assertion key resolves outside its trusted root"
                    ) from error
            key = serialization.load_pem_public_key(resolved.read_bytes())
        except (OSError, ValueError, TypeError) as error:
            raise GatewayAssertionConfigurationError(
                "cannot load gateway assertion verification key"
            ) from error
        if not isinstance(key, Ed25519PublicKey):
            raise GatewayAssertionConfigurationError(
                "gateway assertion verification key must be Ed25519"
            )
        return cls(
            key,
            issuer=issuer,
            audience=audience,
            environment=environment,
            expected_workspace_id=expected_workspace_id,
            allowed_repo_ids=allowed_repo_ids,
            key_id=key_id,
            replay_cache=replay_cache,
            replay_not_before=replay_not_before,
            edge_proofs=edge_proofs,
            edge_audience=edge_audience,
            require_oauth_grant=require_oauth_grant,
            allow_budget_dispatch=allow_budget_dispatch,
            budget_dispatch_verifier=budget_dispatch_verifier,
        )

    def __call__(self, request: Request) -> Identity:
        token = _single_header(request, "x-vuoro-identity")
        request_id = _single_header(request, "x-request-id")
        if not token or not request_id:
            raise IdentityResolutionError("gateway identity assertion is required")
        proof = _single_header(request, PROOF_HEADER) if self._edge_proofs else None
        audience = self._edge_audience if proof is not None else self._audience
        header = _decode_unverified_header(token)
        if (
            header.get("typ") != "JWT"
            or header.get("alg") != "EdDSA"
            or header.get("kid") != self._key_id
        ):
            raise IdentityResolutionError("gateway identity assertion header is invalid")
        try:
            # `aud` is checked against `self._audience` (RFC 8707 resource
            # parameter, minted per-surface by the gateway) and, since "aud"
            # is now in `_REQUIRED_CLAIMS`, an assertion with no audience
            # claim at all is refused the same as one minted for another
            # surface -- a token is never passed onward on the strength of
            # its signature alone (agentops#2464, E0 acceptance (e)).
            claims = jwt.decode(
                token,
                self._public_key,
                algorithms=["EdDSA"],
                audience=audience,
                issuer=self._issuer,
                leeway=_NBF_CLOCK_SKEW_SECONDS,
                options={"require": list(_REQUIRED_CLAIMS)},
            )
        except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError) as error:
            raise IdentityResolutionError("gateway identity assertion is invalid") from error
        if not isinstance(claims, dict):
            raise IdentityResolutionError("gateway identity assertion is invalid")

        actor = _required_text(claims.get("actor"), "actor")
        sub = _required_text(claims.get("sub"), "sub")
        if sub != actor:
            raise IdentityResolutionError("gateway identity actor and subject disagree")
        # The principal id is composed from `subject`, the opaque colon-free id
        # Vuoro Cloud mints per user/connector -- never from the actor string,
        # which contains a colon and would make `{iss}:{actor}:{epoch}` ambiguous
        # when parsed (vuoro-cloud principal_epoch backlog, D-2 / E-8).
        subject = _required_text(claims.get("subject"), "subject")
        if not _PRINCIPAL_SUBJECT.fullmatch(subject):
            raise IdentityResolutionError("gateway identity assertion has invalid subject")
        # The claim that makes ownership survivable. `iat` is per *request* on a
        # 30-second assertion, so nothing else in this claim set can distinguish
        # a reissued actor from the original -- and federation ownership is a
        # comparison against a stored principal id with no transfer operation.
        # An epoch that increments on reissue makes a reissued actor a different
        # principal by construction. Vuoro Cloud mints and persists it per
        # subject; this side only refuses an assertion without one.
        epoch = claims.get("principal_epoch")
        if (
            isinstance(epoch, bool)
            or not isinstance(epoch, int)
            or epoch < 0
            or epoch > MAX_SAFE_INTEGER
        ):
            raise IdentityResolutionError(
                "gateway identity assertion has invalid principal_epoch"
            )
        workspace_id = _required_text(claims.get("workspace_id"), "workspace_id")
        if not _ULID.fullmatch(workspace_id) or workspace_id != self._expected_workspace_id:
            raise IdentityResolutionError("gateway identity assertion has invalid workspace_id")
        authorities = _bounded_strings(claims.get("authorities"), "authorities")
        if any(authority == "*" for authority in authorities):
            raise IdentityResolutionError("gateway identity assertion has invalid authorities")
        repo_ids = _bounded_strings(claims.get("repo_ids"), "repo_ids", allow_empty=True)
        if (
            not repo_ids
            or any(repo_id == "*" or not _REPO_ID.fullmatch(repo_id) for repo_id in repo_ids)
            or not set(repo_ids) <= self._allowed_repo_ids
        ):
            raise IdentityResolutionError("gateway identity assertion has invalid repo_ids")
        signed_request_id = _required_text(claims.get("request_id"), "request_id")
        # The jti is the replay-protection key, and nothing else: it need not
        # equal request_id (the gateway will mint its own), and its format is
        # not checked, since the cache stores a fixed-size digest of it.
        signed_jti = _required_text(claims.get("jti"), "jti")
        if len(signed_jti) > _JTI_MAX_LENGTH:
            raise IdentityResolutionError("gateway identity assertion has invalid jti")
        invocation_request_id = getattr(
            request.state, "vuoro_invocation_request_id", None
        )
        if (
            signed_request_id != request_id
            or not isinstance(invocation_request_id, str)
            or signed_request_id != invocation_request_id
        ):
            raise IdentityResolutionError("gateway identity request correlation failed")
        for field in ("iat", "nbf", "exp"):
            value = claims.get(field)
            if type(value) not in (int, float) or not 0 < value <= 253402300799:
                raise IdentityResolutionError(f"gateway identity assertion has invalid {field}")
        if claims["exp"] <= datetime.now(UTC).timestamp():
            raise IdentityResolutionError("gateway identity assertion has expired")
        if (
            claims["nbf"] > claims["iat"]
            or claims["iat"] - claims["nbf"] > _NBF_CLOCK_SKEW_SECONDS
        ):
            raise IdentityResolutionError("gateway identity nbf skew is invalid")
        if (
            claims["exp"] <= claims["iat"]
            or claims["exp"] - claims["iat"] > _MAX_ASSERTION_LIFETIME_SECONDS
        ):
            raise IdentityResolutionError("gateway identity assertion lifetime is invalid")
        # Optional: only an OAuth-minted assertion (the `/mcp` path) carries
        # them.  When present they must be well-formed, never silently dropped:
        # run handles bind to them.
        client_id = _optional_text(claims.get("client_id"), "client_id")
        grant_id = _optional_text(claims.get("grant_id"), "grant_id")
        oauth_scopes = None
        oauth_resource = None
        if "oauth_scopes" in claims or "oauth_resource" in claims:
            if "oauth_scopes" not in claims or "oauth_resource" not in claims:
                raise IdentityResolutionError("gateway OAuth provenance must be paired")
            oauth_scopes = frozenset(_bounded_strings(claims["oauth_scopes"], "oauth_scopes"))
            oauth_resource = _required_text(claims["oauth_resource"], "oauth_resource")
            if (
                client_id is None or grant_id is None
                or len(oauth_scopes) > 32
                or any(len(scope) > 128 or re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e]+", scope) is None
                       for scope in oauth_scopes)
                or len(oauth_resource) > 2048
                or re.fullmatch(r"[\x21-\x7e]+", oauth_resource) is None
            ):
                raise IdentityResolutionError("gateway OAuth provenance is invalid")
        browser_work_review = claims.get("browser_work_review") is True
        if (
            ("browser_work_review" in claims and not browser_work_review)
            or ("work:review.accept" in authorities) != browser_work_review
            or browser_work_review and (
                set(authorities) != {"work:review.accept"}
                or len(repo_ids) != 1
                or client_id is not None or grant_id is not None
                or oauth_resource is not None or oauth_scopes is not None
                or proof is not None
                or "invocation_id" in claims or "attempt_id" in claims
            )
        ):
            raise IdentityResolutionError("gateway work review provenance is invalid")
        invocation_present = "invocation_id" in claims
        attempt_present = "attempt_id" in claims
        if invocation_present != attempt_present:
            raise IdentityResolutionError(
                "gateway identity invocation correlation claims must be paired"
            )
        invocation_id = (
            _required_text(claims["invocation_id"], "invocation_id")
            if invocation_present
            else None
        )
        attempt_id = (
            _required_text(claims["attempt_id"], "attempt_id")
            if attempt_present
            else None
        )
        if invocation_id is not None and (
            not _INVOCATION_ID.fullmatch(invocation_id)
            or not _ATTEMPT_ID.fullmatch(attempt_id or "")
        ):
            raise IdentityResolutionError(
                "gateway identity assertion has invalid invocation correlation"
            )
        identity_fields = dict(
            actor=actor,
            environment=self._environment_name,
            authorities=frozenset(authorities),
            repo_ids=frozenset(repo_ids),
            workspace_id=workspace_id,
            principal_id=f"{self._issuer}:{subject}:{epoch}",
            principal_epoch=epoch,
            gateway_issuer=self._issuer,
            gateway_subject=subject,
            oauth_resource=oauth_resource,
            oauth_scopes=oauth_scopes,
            browser_work_review=browser_work_review,
            client_id=client_id,
            grant_id=grant_id,
            invocation_id=invocation_id,
            attempt_id=attempt_id,
            expires_at=datetime.fromtimestamp(claims["exp"], UTC),
        )

        budget_claim = "budget_dispatch" in claims
        if budget_claim != (BUDGET_DISPATCH_AUTHORITY in authorities):
            raise IdentityResolutionError("budget dispatch identity is unavailable")
        identity = (verify_claim(claims["budget_dispatch"], identity_fields, request,
                                 verifier=self._budget_dispatch_verifier, proof=proof)
                    if budget_claim else Identity(**identity_fields))

        # Last, so only a fully verified assertion reaches the cache: a forged
        # or malformed one can neither fill it nor burn someone else's jti.
        replay_key = hashlib.sha256(
            f"{subject}\x00{signed_jti}".encode()
        ).digest()
        replay_expires_at = claims["exp"] + _NBF_CLOCK_SKEW_SECONDS
        if self._require_oauth_grant and (client_id is None or grant_id is None):
            raise OAuthGrantRequiredError(
                "gateway identity assertion carries no OAuth client and grant"
            )
        try:
            if proof is not None:
                # The per-jti use count is in memory too: without the
                # watermark a shell-only restart would reset it, and a leaked
                # pod key (the emptyDir survives) could mint another cap's
                # worth of uses.  The edge forwards assertions only while a
                # tool call is running, so this refuses just a tool call that
                # spans a shell restart.  Checked before the proof, so a
                # refusal does not spend its nonce.
                self._refuse_before_replay_window(claims)
                self._verify_edge_proof(request, proof, token)
                if not self._replay_cache.claim(
                    replay_key,
                    replay_expires_at,
                    route=_ROUTE_EDGE_PROOF,
                    max_uses=MAX_PROOFED_USES_PER_ASSERTION,
                ):
                    raise IdentityReplayedError(
                        "gateway identity assertion was already used directly, "
                        "or more times than one tool call needs"
                    )
            else:
                if (
                    self._edge_proofs is not None
                    and self._edge_audience == self._audience
                    and (client_id is not None or grant_id is not None)
                    and not budget_claim
                ):
                    raise EdgeProofRequiredError(
                        "an MCP gateway assertion is accepted here only through the MCP edge"
                    )
                self._refuse_before_replay_window(claims)
                if not self._replay_cache.claim(
                    replay_key, replay_expires_at, route=_ROUTE_DIRECT
                ):
                    raise IdentityReplayedError(
                        "gateway identity assertion was already used"
                    )
        except ReplayCacheFull as error:
            raise IdentityReplayCapacityError(
                "gateway identity replay protection is at capacity"
            ) from error
        return identity

    def _refuse_before_replay_window(self, claims: Mapping[str, Any]) -> None:
        if self._replay_not_before is not None and claims["iat"] < self._replay_not_before:
            raise IdentityReplayedError(
                "gateway identity assertion predates this verifier's replay window"
            )

    def _verify_edge_proof(self, request: Request, proof: str, token: str) -> None:
        assert self._edge_proofs is not None
        body = getattr(request.state, "vuoro_invocation_body", None)
        method = request.scope.get("method")
        path = request.scope.get("path")
        if not isinstance(body, bytes) or not isinstance(method, str) or not isinstance(path, str):
            raise IdentityResolutionError("edge proof cannot be bound to this request")
        try:
            self._edge_proofs.verify(
                proof, method=method, path=path, assertion=token, body=body
            )
        except EdgeProofReplayed as error:
            raise IdentityReplayedError(str(error)) from error
        except EdgeProofError as error:
            raise IdentityResolutionError(str(error)) from error
