"""The strict transport client: one request per call, bound to one discovered catalog.

It never retries, never refreshes and resends, and never falls back to the /v1
routes. A caller reads the catalog with `discover()`, and does so again after a
stale-catalog refusal, because the new catalog may describe another operation.

Needs the `strict` extra, which adds vuoro-contracts. The default client does not.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
import json
from typing import Any
from uuid import uuid4

import httpx
from jsonschema import Draft202012Validator

from vuoro_client.client import SUPPORTED_SCHEMA_FEATURES, USER_AGENT, CredentialResolver
from vuoro_client.errors import ClientIncompatibleError, VuoroClientError
from vuoro_client.profile import StrictProfile

try:
    from vuoro_contracts import (
        ContractBundle, ContractError, ErrorClassification, classify_error, parse_wire_json)
except ImportError as error:
    raise ImportError(
        "vuoro_client.strict needs vuoro-contracts with error classification (later than 0.2.0); "
        "install vuoro-client[strict]") from error

CLIENT_PROTOCOL = "2"
#: Digest of the reviewed contract data in strict_contract/.
CONTRACT_INTEGRITY_SHA256 = "262c2a30a7a39ca04b6ddaab5cb96f659e73e2ee419885a3143cb6cf54c61f48"
# The request certainly never left this process.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)
_REDISCOVER = {"stale-catalog", "catalog-revision-required", "catalog-revision-invalid"}


@cache
def strict_contract() -> ContractBundle:
    return ContractBundle.load(files("vuoro_client").joinpath("strict_contract"),
                               integrity_sha256=CONTRACT_INTEGRITY_SHA256)


class DiscoveryRequiredError(VuoroClientError):
    """No catalog is bound: call `discover()`, then decide whether to call again."""


class StrictCallError(VuoroClientError):
    """One call failed. `classification` says what the caller may conclude.

    `effect` is "unknown" when a write may have happened. Then `retry` is never
    "retry-later", and only the owner's state can tell.
    """

    def __init__(self, message: str, *, classification: ErrorClassification, operation: str,
                 request_id: str | None, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(f"{classification.code or classification.category}: {message}")
        self.classification = classification
        self.operation = operation
        self.request_id = request_id
        self.details = details

    @property
    def code(self) -> str | None:
        return self.classification.code


class _NoAnswer(Exception):
    """No response that satisfies the contract arrived."""

    def __init__(self, reason: str, *, status: int | None = None, sent: bool = True) -> None:
        super().__init__(reason)
        self.status = status
        self.sent = sent


class StrictVuoroClient:
    def __init__(
        self,
        profile: StrictProfile,
        credential_resolver: CredentialResolver,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        supported_schema_features: frozenset[str] = SUPPORTED_SCHEMA_FEATURES,
    ) -> None:
        if not isinstance(profile, StrictProfile):
            raise TypeError("the strict client needs a StrictProfile")
        self.profile = profile
        self.supported_schema_features = supported_schema_features
        self._contract = strict_contract()
        self._credential_resolver = credential_resolver
        # httpx neither retries nor follows redirects unless told to.
        self._http = httpx.AsyncClient(
            base_url=profile.target.endpoint, transport=transport, follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
        self._revision: str | None = None
        self._operations: dict[str, dict[str, Any]] = {}

    async def __aenter__(self) -> StrictVuoroClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    @property
    def catalog_revision(self) -> str | None:
        """The revision every following call carries, or None before discovery."""
        return self._revision

    async def discover(self, *, deadline_seconds: float = 30.0) -> dict[str, Any]:
        """Read the handshake and the catalog, and bind later calls to its revision."""
        self._forget()
        handshake = await self._read("handshake", deadline_seconds)
        expected = self.profile.target.expected_environment
        if expected and handshake["environment"]["name"] != expected:
            raise ClientIncompatibleError(
                f"profile expects environment {expected!r}, got {handshake['environment']['name']!r}")
        catalog = await self._read("catalog", deadline_seconds)
        if catalog["revision"] != handshake["catalog_revision"] or catalog["profile"] != handshake["profile"]:
            raise ClientIncompatibleError("the service changed during discovery; discover again")
        self._operations = {operation["name"]: operation for operation in catalog["operations"]}
        self._revision = catalog["revision"]
        return catalog

    async def invoke(
        self,
        operation_name: str,
        arguments: Mapping[str, Any],
        *,
        request_id: str | None = None,
        basis_revision: str | None = None,
        idempotency_key: str | None = None,
        repo_id: str | None = None,
        deadline_seconds: float = 30.0,
    ) -> Any:
        """Send one invocation once and return the owner's result.

        The deadline ends the wait, not the operation. Cancelling this call does
        not undo a request that was sent.
        """
        revision = self._revision
        if revision is None:
            raise DiscoveryRequiredError("no catalog is bound; call discover() first")
        operation = self._operations.get(operation_name)
        request_id = request_id or str(uuid4())
        read_only = operation is not None and operation["execution_semantics"] == "read"
        keyed = (idempotency_key is not None and operation is not None
                 and operation["idempotency"] != "not-allowed")

        def failure(code: str | None, message: str, *, status: int | None = None, sent: bool = True,
                    details: Mapping[str, Any] | None = None) -> StrictCallError:
            return StrictCallError(
                message, operation=operation_name, request_id=request_id, details=details,
                classification=classify_error(code, status, read_only=read_only,
                                              idempotency_key=keyed, sent=sent))

        if operation is None:
            raise failure("unknown-operation", "operation is not in the discovered catalog", sent=False)
        missing = sorted(set(operation["required_client_schema_features"]) - self.supported_schema_features)
        if missing:
            raise ClientIncompatibleError(
                f"operation {operation_name} requires unsupported schema features: {', '.join(missing)}")
        rejected = next(Draft202012Validator(operation["input_schema"]).iter_errors(arguments), None)
        if rejected is not None:
            raise failure("schema-validation-failed", sent=False,
                          message=f"arguments do not satisfy the schema rule {rejected.validator}")
        payload = {"schema_version": "strict-invocation/v1", "request_id": request_id,
                   "operation": operation_name, "arguments": arguments, "catalog_revision": revision}
        payload |= {name: value for name, value in (
            ("basis_revision", basis_revision), ("idempotency_key", idempotency_key), ("repo_id", repo_id))
            if value is not None}
        try:
            self._contract.validate_request("invoke", payload)
        except ContractError as error:
            raise failure("invalid-invocation-envelope", f"the contract refuses the request ({error.code})",
                          sent=False) from None

        try:
            status, body = await self._exchange(
                "invoke", self._headers(authenticated=True) | {
                    "X-Request-ID": request_id, "Content-Type": "application/json"},
                deadline_seconds, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        except _NoAnswer as missing_answer:
            raise failure(None, str(missing_answer), status=missing_answer.status,
                          sent=missing_answer.sent) from missing_answer.__cause__
        if status != 200:
            if body["request_id"] not in (request_id, None):
                raise failure(None, "the refusal belongs to another request", status=status)
            if body["error"]["code"] in _REDISCOVER and self._revision == revision:
                self._forget()
            raise failure(body["error"]["code"], body["error"]["message"], status=status,
                          details=body["error"].get("details"))
        if (body["request_id"], body["operation"], body["catalog_revision"]) != (
                request_id, operation_name, revision):
            raise failure(None, "the result belongs to another request", status=status)
        if not Draft202012Validator(operation["result_schema"]).is_valid(body["result"]):
            raise failure(None, "the result does not satisfy the operation's schema", status=status)
        return body["result"]

    def _forget(self) -> None:
        self._revision = None
        self._operations = {}

    def _headers(self, *, authenticated: bool) -> dict[str, str]:
        headers = {"X-Vuoro-Client-Protocol": CLIENT_PROTOCOL}
        if authenticated:
            headers["Authorization"] = f"Bearer {self._credential_resolver(self.profile.target.credential_ref)}"
        return headers

    async def _read(self, operation: str, deadline_seconds: float) -> dict[str, Any]:
        code = message = None
        status, sent, cause = None, True, None
        try:
            status, body = await self._exchange(
                operation, self._headers(authenticated=bool(self.profile.target.credential_ref)), deadline_seconds)
            if status == 200:
                return body
            code, message = body["error"]["code"], body["error"]["message"]
        except _NoAnswer as missing_answer:
            message, status, sent = str(missing_answer), missing_answer.status, missing_answer.sent
            cause = missing_answer.__cause__
        raise StrictCallError(message, operation=operation, request_id=None, classification=classify_error(
            code, status, read_only=True, sent=sent)) from cause

    async def _exchange(self, operation: str, headers: dict[str, str], deadline_seconds: float,
                        content: bytes | None = None) -> tuple[int, dict[str, Any]]:
        """Send exactly one request; return a status and a body that satisfy the contract."""
        bound = self._contract.manifest["operations"][operation]
        status: int | None = None
        try:
            async with asyncio.timeout(deadline_seconds):
                async with self._http.stream(bound["method"], bound["path"], headers=headers, content=content,
                                             timeout=deadline_seconds) as response:
                    status = response.status_code
                    limit = bound["responseMaxBytes"].get(str(status))
                    if limit is None:
                        raise _NoAnswer("the response status is not in the contract", status=status)
                    if response.headers.get("content-encoding", "identity") != "identity":
                        raise _NoAnswer("the response is compressed, which was not requested", status=status)
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        raw += chunk
                        if len(raw) > limit:
                            raise _NoAnswer("the response is larger than the contract allows", status=status)
        except _NOT_SENT as error:
            raise _NoAnswer("no connection to the service", sent=False) from error
        except TimeoutError as error:
            raise _NoAnswer("no answer within the deadline", status=status) from error
        except httpx.HTTPError as error:
            raise _NoAnswer("the connection failed before the answer was complete", status=status) from error
        try:
            return status, self._contract.validate_response(
                operation, status, parse_wire_json(bytes(raw), max_bytes=limit))
        except ContractError as error:
            raise _NoAnswer(f"the response does not satisfy the contract ({error.code})", status=status) from None


__all__ = ["DiscoveryRequiredError", "StrictCallError", "StrictVuoroClient", "strict_contract"]
