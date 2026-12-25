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
import re
from typing import Any
from uuid import uuid4

import httpx
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ValidationError
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from vuoro_client.client import SUPPORTED_SCHEMA_FEATURES, USER_AGENT, CredentialResolver
from vuoro_client.errors import ClientIncompatibleError, VuoroClientError
from vuoro_client.profile import StrictProfile
from vuoro_client.resources import ResourceChanges, ResourceSnapshot

try:
    from vuoro_contracts import (
        ContractBundle, ContractError, ErrorClassification, classify_error, parse_wire_json)
except ImportError as error:
    raise ImportError(
        "vuoro_client.strict needs vuoro-contracts with error classification (later than 0.2.0); "
        "install vuoro-client[strict]") from error

CLIENT_PROTOCOL = "2"
#: Digest of the reviewed contract data in strict_contract/.
CONTRACT_INTEGRITY_SHA256 = "c27fc389a64939a404c623ba0b87931b589e933a69bcb6978de408f8c8077bbd"
# The request certainly never left this process.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)
_REDISCOVER = {"stale-catalog", "catalog-revision-required", "catalog-revision-invalid"}


# RFC 6750 b64token is narrower; any other character cannot stand in a header.
_BEARER_TOKEN = re.compile(r"[\x21-\x7e]+")
# Applied to the same value as the schema that holds them.
_IN_PLACE = ("not", "if", "then", "else")
_IN_PLACE_LISTS = ("allOf", "anyOf", "oneOf")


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


def _validator(schema: dict[str, Any]) -> Draft202012Validator:
    # An empty registry never retrieves anything. The default one would fetch a
    # reference from the network or a file.
    return Draft202012Validator(schema, registry=Registry())


def _check_schema(schema: Any) -> None:
    """Raise unless every reference is local and evaluation ends."""
    in_place: dict[int, set[int]] = {}

    def visit(resource: Any, resolver: Any) -> None:
        contents = resource.contents
        if not isinstance(contents, dict) or id(contents) in in_place:
            return
        same = in_place[id(contents)] = {id(contents[key]) for key in _IN_PLACE if key in contents}
        same.update(id(item) for key in _IN_PLACE_LISTS for item in contents.get(key, ()))
        same.update(id(item) for item in contents.get("dependentSchemas", {}).values())
        for key in ("$ref", "$dynamicRef"):
            if key in contents:
                found = resolver.lookup(contents[key])
                # A pointer can name a place the metaschema does not look at.
                Draft202012Validator.check_schema(found.contents)
                same.add(id(found.contents))
                visit(DRAFT202012.create_resource(found.contents), found.resolver)
        for each in resource.subresources():
            visit(each, resolver.in_subresource(each))

    Draft202012Validator.check_schema(schema)
    root = DRAFT202012.create_resource(schema)
    visit(root, Registry().resolver_with_root(root))
    # What is left after removing every schema that ends is a cycle.
    while ended := [name for name, same in in_place.items() if not same & in_place.keys()]:
        for name in ended:
            del in_place[name]
    if in_place:
        raise ValueError("a schema applies itself to the same value")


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
        self._catalog: dict[str, Any] = {}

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
        for operation in catalog["operations"]:
            if not self._missing_features(operation):
                self._check_schemas(operation)
        self._operations = {operation["name"]: operation for operation in catalog["operations"]}
        self._catalog = catalog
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
        if missing := self._missing_features(operation):
            raise ClientIncompatibleError(
                f"operation {operation_name} requires unsupported schema features: {', '.join(missing)}")
        try:
            rejected = next(_validator(operation["input_schema"]).iter_errors(arguments), None)
            # A schema that is `false` rejects without naming a rule.
            rule = None if rejected is None else rejected.validator or "false"
        except Exception as error:  # noqa: BLE001 - the schema comes from the service
            rule = type(error).__name__
        if rule is not None:
            raise failure("schema-validation-failed", sent=False,
                          message=f"arguments do not satisfy the schema rule {rule}")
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
                          sent=missing_answer.sent) from None
        if status != 200:
            if body["request_id"] not in (request_id, None):
                # Without its status, which is also about the other request.
                raise failure(None, "the refusal belongs to another request")
            if body["error"]["code"] in _REDISCOVER and self._revision == revision:
                self._forget()
            raise failure(body["error"]["code"], body["error"]["message"], status=status,
                          details=body["error"].get("details"))
        if (body["request_id"], body["operation"], body["catalog_revision"]) != (
                request_id, operation_name, revision):
            raise failure(None, "the result belongs to another request", status=status)
        try:
            valid = _validator(operation["result_schema"]).is_valid(body["result"])
        except Exception:  # noqa: BLE001 - the schema comes from the service, and the call was sent
            valid = False
        if not valid:
            raise failure(None, "the result does not satisfy the operation's schema", status=status)
        return body["result"]

    async def snapshot(self, resource_kind: str, reference: str, *, repo_id: str | None = None,
                       deadline_seconds: float = 30.0) -> dict[str, Any]:
        """Read the owner's snapshot of one resource. `changes` starts at its `cursor`."""
        result = await self.invoke(
            self._observation(resource_kind, "snapshot_operation"), {"resource_ref": reference},
            repo_id=repo_id, deadline_seconds=deadline_seconds)
        return self._envelope(ResourceSnapshot, result, reference)

    async def changes(self, resource_kind: str, reference: str, cursor: str, *, wait_seconds: int = 0,
                      repo_id: str | None = None, deadline_seconds: float | None = None) -> dict[str, Any]:
        """Read the events after `cursor` and the cursor that follows them.

        The client keeps no cursor. Store `next_cursor` once the events are
        handled; after any error, call again with the cursor you hold. Delivery
        is at least once: use `event_id` to recognise an event seen before. On
        `cursor_expired` events are gone, and only a new snapshot can continue.
        """
        if type(wait_seconds) is not int or wait_seconds < 0:
            raise ValueError("wait_seconds must be a non-negative integer")
        operation = self._observation(resource_kind, "changes_operation")
        offered = [item.get("maximum_wait_seconds") for item in self._catalog["observation_transports"]
                   if item.get("transport") == "bounded-long-poll"]
        if wait_seconds > max((value for value in offered if type(value) is int), default=0):
            raise ClientIncompatibleError(f"bounded-long-poll does not support wait_seconds={wait_seconds}")
        result = await self.invoke(
            operation, {"resource_ref": reference, "cursor": cursor, "wait_seconds": wait_seconds},
            repo_id=repo_id,
            deadline_seconds=wait_seconds + 30.0 if deadline_seconds is None else deadline_seconds)
        return self._envelope(ResourceChanges, result, reference)

    def _observation(self, resource_kind: str, member: str) -> str:
        if self._revision is None:
            raise DiscoveryRequiredError("no catalog is bound; call discover() first")
        for item in self._catalog["resource_kinds"]:
            if item.get("resource_kind") == resource_kind:
                observation = item.get("observation")
                name = observation.get(member) if isinstance(observation, dict) else None
                if not isinstance(name, str):
                    raise ClientIncompatibleError(f"the catalog names no {member} for {resource_kind}")
                return name
        raise ClientIncompatibleError(f"resource kind is not advertised: {resource_kind}")

    @staticmethod
    def _envelope(model: type[BaseModel], result: Any, reference: str) -> dict[str, Any]:
        try:
            envelope = model.model_validate(result).model_dump(mode="json")
        except ValidationError:
            # Not chained: the error repeats what the owner sent.
            raise ClientIncompatibleError("the result is not a neutral resource envelope") from None
        if envelope["reference"] != reference:
            raise ClientIncompatibleError("the result does not bind the requested resource")
        return envelope

    def _forget(self) -> None:
        self._revision = None
        self._operations = {}
        self._catalog = {}

    def _missing_features(self, operation: Mapping[str, Any]) -> list[str]:
        return sorted(set(operation["required_client_schema_features"]) - self.supported_schema_features)

    @staticmethod
    def _check_schemas(operation: Mapping[str, Any]) -> None:
        for member in ("input_schema", "result_schema"):
            try:
                _check_schema(operation[member])
            except Exception as error:  # noqa: BLE001 - whatever the service sent, it is unusable
                reason = type(error).__name__
            else:
                continue
            raise ClientIncompatibleError(f"the {member} of {operation['name']} cannot be used ({reason})")

    def _headers(self, *, authenticated: bool) -> dict[str, str]:
        headers = {"X-Vuoro-Client-Protocol": CLIENT_PROTOCOL}
        if authenticated:
            token = self._credential_resolver(self.profile.target.credential_ref)
            # The HTTP library would repeat an unusable token in its error.
            if not isinstance(token, str) or not _BEARER_TOKEN.fullmatch(token):
                raise VuoroClientError("the credential has characters a bearer token cannot have")
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _read(self, operation: str, deadline_seconds: float) -> dict[str, Any]:
        code = message = None
        status, sent = None, True
        try:
            status, body = await self._exchange(
                operation, self._headers(authenticated=bool(self.profile.target.credential_ref)), deadline_seconds)
            if status == 200:
                return body
            code, message = body["error"]["code"], body["error"]["message"]
        except _NoAnswer as missing_answer:
            message, status, sent = str(missing_answer), missing_answer.status, missing_answer.sent
        raise StrictCallError(message, operation=operation, request_id=None, classification=classify_error(
            code, status, read_only=True, sent=sent))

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
            return status, self._contract.validate_response(
                operation, status, parse_wire_json(bytes(raw), max_bytes=limit))
        except _NoAnswer as error:
            failed = error
        except _NOT_SENT as error:
            failed = _NoAnswer(f"no connection to the service ({type(error).__name__})", sent=False)
        except TimeoutError:
            failed = _NoAnswer("no answer within the deadline", status=status)
        except ContractError as error:
            failed = _NoAnswer(f"the response does not satisfy the contract ({error.code})", status=status)
        except Exception as error:  # noqa: BLE001 - the request may have been sent, whatever failed
            failed = _NoAnswer(f"the exchange failed before a complete answer ({type(error).__name__})", status=status)
        # Raised here, so that it is not chained to an error that holds the request
        # and with it the credential.
        raise failed


__all__ = ["DiscoveryRequiredError", "StrictCallError", "StrictVuoroClient", "strict_contract"]
