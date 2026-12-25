"""The strict transport: discovery and invocation with a mandatory catalog revision.

The contract is generated from packages/vuoro-service/contracts. This module
serves it beside the /v1 routes and decides everything that comes before
identity: framing, protocol, revision and operation name. What comes after is
the dispatch the /v1 route uses, passed in by `vuoro_service.app`.

See docs/architecture/strict-transport.md.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from importlib.resources import files
import json
import math
from pathlib import Path
from typing import Any, Protocol

from fastapi import FastAPI, Request
from fastapi.responses import Response
from jsonschema import Draft202012Validator
from pydantic_core import to_jsonable_python
from referencing import Registry, Resource

from vuoro_service.catalog import CatalogRegistry, RegisteredOperation
from vuoro_service.request_log import note_operation

CONTRACT_ID = "vuoro-service/strict-transport/v1"
CONTRACT_VERSION = "1.0.0"
#: The bytes that were reviewed. A regenerated contract needs new values here.
MANIFEST_SHA256 = "a1443ef64e70990e72d83beee212bdd21af4360c374434e3fbdcfbbf21d00358"
SCHEMA_SHA256 = "e2e9ba53c56f38fdbb1b3e49cb098ec242e43e2f2fa5a0fcc05258c96770b0ec"

HANDSHAKE_PATH = "/api/strict/v1/handshake"
CATALOG_PATH = "/api/strict/v1/catalog"
INVOKE_PATH = "/api/strict/v1/invoke"
CLIENT_PROTOCOL = 2
INVOCATION_SCHEMA = "strict-invocation/v1"
RESULT_SCHEMA = "strict-invocation-result/v1"
PROFILE = {
    "name": "strict-transport/v1",
    "contract_id": CONTRACT_ID,
    "contract_version": CONTRACT_VERSION,
    "client_protocol": CLIENT_PROTOCOL,
    "invocation_schema": INVOCATION_SCHEMA,
    "result_schema": RESULT_SCHEMA,
}
_REVISION_DOMAIN = b"vuoro-strict-catalog/v1"

# Limits every generated client applies to JSON (vuoro_contracts.validation). A
# body outside them would be refused by the client after the effect.
_MAX_SAFE_INTEGER = 9_007_199_254_740_991
_MAX_DEPTH = 64
_MAX_NODES = 100_000


class StrictTransportError(ValueError):
    """The strict transport cannot be served from this artifact or composition."""


class WireValueError(ValueError):
    """A JSON value that the contract's clients would refuse. Names no value."""


def check_wire_value(value: Any) -> None:
    nodes = 0
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if depth > _MAX_DEPTH or nodes > _MAX_NODES:
            raise WireValueError("JSON structure is too large")
        if item is None or type(item) is bool:
            continue
        if type(item) is str:
            _check_text(item)
        elif type(item) is int:
            if abs(item) > _MAX_SAFE_INTEGER:
                raise WireValueError("integer is not exact in every client")
        elif type(item) is float:
            if not math.isfinite(item) or (item.is_integer() and abs(item) > _MAX_SAFE_INTEGER):
                raise WireValueError("number is not exact in every client")
        elif type(item) is list:
            pending.extend((child, depth + 1) for child in item)
        elif type(item) is dict:
            for key, child in item.items():
                if type(key) is not str:
                    raise WireValueError("object names must be text")
                _check_text(key)
                pending.append((child, depth + 1))
        else:
            raise WireValueError("not a JSON value")


_SCHEMA = ("additionalProperties", "contains", "contentSchema", "else", "if", "items", "not", "propertyNames",
           "then", "unevaluatedItems", "unevaluatedProperties")
_SCHEMA_LIST = ("allOf", "anyOf", "oneOf", "prefixItems")
_SCHEMA_BY_NAME = ("$defs", "definitions", "dependentSchemas", "patternProperties", "properties")
_COUNT = ("maxContains", "maxItems", "maxLength", "maxProperties",
          "minContains", "minItems", "minLength", "minProperties")


def _within_wire_bounds(schema: Any) -> Any:
    """Replace schema bounds beyond the safe integers, e.g. 2**63-1, by the last safe one.

    `check_wire_value` admits no number beyond the safe integers and no text or
    list that long, so the result accepts exactly the same documents. Only
    keywords are read: a property may be called "maximum" or "default", and a
    value under "const" is data, which the check then refuses.
    """
    if not isinstance(schema, dict):
        return schema
    result = dict(schema)
    for key in _SCHEMA:
        if key in schema:
            result[key] = _within_wire_bounds(schema[key])
    for key in _SCHEMA_LIST:
        if isinstance(schema.get(key), list):
            result[key] = [_within_wire_bounds(item) for item in schema[key]]
    for key in _SCHEMA_BY_NAME:
        if isinstance(schema.get(key), dict):
            result[key] = {name: _within_wire_bounds(item) for name, item in schema[key].items()}
    for key in _COUNT:
        if _beyond(schema.get(key)):
            result[key] = _MAX_SAFE_INTEGER
    for inclusive, exclusive, last in (("maximum", "exclusiveMaximum", _MAX_SAFE_INTEGER),
                                       ("minimum", "exclusiveMinimum", -_MAX_SAFE_INTEGER)):
        # The inclusive bound last: it may be the one that admits none.
        for key in (exclusive, inclusive):
            bound = schema.get(key)
            if not _beyond(bound):
                continue
            del result[key]
            if (bound > 0) == (last > 0):
                result.setdefault(inclusive, last)  # admits every number
            else:
                result[exclusive] = -last  # admits none
    return result


def _beyond(bound: Any) -> bool:
    # math.isfinite cannot take every integer.
    return (type(bound) is int or type(bound) is float and math.isfinite(bound)) and abs(bound) > _MAX_SAFE_INTEGER


def _check_text(text: str) -> None:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise WireValueError("text is not valid Unicode") from None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise WireValueError("duplicate object name")
    return result


def parse_wire(raw: bytes) -> Any:
    """Decode one JSON body, refusing what clients of the contract would refuse."""
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except WireValueError:
        raise
    except (ValueError, RecursionError):
        raise WireValueError("body is not JSON") from None
    check_wire_value(value)
    return value


def canonical_json(value: Any) -> str:
    """RFC 8785 text of a value that passed `check_wire_value`."""
    if value is None or type(value) is bool or type(value) is str:
        return json.dumps(value, ensure_ascii=False)
    if type(value) in (int, float):
        return _number(value)
    if type(value) is list:
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    names = sorted(value, key=lambda name: name.encode("utf-16-be"))
    return "{" + ",".join(f"{canonical_json(name)}:{canonical_json(value[name])}" for name in names) + "}"


def _number(value: int | float) -> str:
    """ECMAScript number text. Python writes small exponents and whole floats differently."""
    if type(value) is int or value.is_integer():
        return str(int(value))
    text = repr(value)
    mantissa, _, exponent = text.partition("e")
    if not exponent:
        return text
    return f"{Decimal(text):f}" if int(exponent) >= -6 else f"{mantissa}e{int(exponent)}"


class StrictContract:
    """The generated contract, loaded only when its bytes are the reviewed ones."""

    def __init__(self) -> None:
        root = files("vuoro_service").joinpath("strict_contract")
        if not root.is_dir():
            # A source checkout keeps the generated tree outside src.
            root = Path(__file__).resolve().parents[2] / "generated"
        manifest = _reviewed(root, "operation-manifest.json", MANIFEST_SHA256)
        schemas = _reviewed(root, "schema/contract.schema.json", SCHEMA_SHA256)
        if manifest["contractId"] != CONTRACT_ID or manifest["contractVersion"] != CONTRACT_VERSION:
            raise StrictTransportError("strict transport contract identity does not match the service")
        self._operations = manifest["operations"]
        named = {schema["$id"]: schema for schema in schemas["$defs"].values()}
        registry = Registry().with_resources(
            (name, Resource.from_contents(schema)) for name, schema in named.items())
        self._validators = {name: Draft202012Validator(schema, registry=registry)
                            for name, schema in named.items()}
        # The guard answers for these two members itself, each with its own code.
        invocation = named[self._operations["invoke"]["request"]]
        guarded = {"schema_version", "catalog_revision"}
        self._frame = Draft202012Validator(
            {**invocation,
             "properties": invocation["properties"] | {name: {} for name in guarded},
             "required": [name for name in invocation["required"] if name not in guarded]},
            registry=registry)

    @property
    def request_max_bytes(self) -> int:
        return self._operations["invoke"]["requestMaxBytes"]

    def statuses(self, operation: str) -> set[int]:
        return {int(status) for status in self._operations[operation]["responses"]}

    def is_frame(self, value: Any) -> bool:
        return self._frame.is_valid(value)

    def is_revision(self, value: Any) -> bool:
        return self._validators["CatalogRevision.json"].is_valid(value)

    def encode(self, operation: str, status: int, body: Mapping[str, Any]) -> bytes:
        """Encode a response, or raise WireValueError when a client would refuse it."""
        entry = self._operations[operation]
        try:
            # The conversion /v1 applies: an owner may return a date or a tuple.
            raw = json.dumps(to_jsonable_python(body), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            raise WireValueError("response is not JSON") from None
        if len(raw) > entry["responseMaxBytes"][str(status)]:
            raise WireValueError("response is too large")
        if not self._validators[entry["responses"][str(status)]].is_valid(parse_wire(raw)):
            raise WireValueError("response does not match the contract")
        return raw


def _reviewed(root: Any, name: str, digest: str) -> Any:
    raw = root.joinpath(name).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise StrictTransportError(f"strict transport {name} is not the reviewed file")
    return json.loads(raw)


@dataclass(frozen=True)
class StrictCatalog:
    """The catalog of one composition, fixed when the application is created."""

    revision: str
    body: bytes
    operations: Mapping[str, RegisteredOperation]

    @classmethod
    def build(cls, registry: CatalogRegistry, contract: StrictContract) -> StrictCatalog:
        listed = registry.catalog()
        source = listed.model_dump(mode="json")
        described = {
            "profile": PROFILE,
            "operations": source["operations"],
            "resource_kinds": source.get("resource_kinds") or [],
            "observation_transports": source.get("observation_transports") or [],
        }
        try:
            for definition, served in zip(listed.operations, described["operations"], strict=True):
                for name in ("input_schema", "result_schema"):
                    # Not from the JSON dump, which turns a non-finite number into null.
                    served[name] = _within_wire_bounds(getattr(definition, name))
            check_wire_value(described)
            revision = sha256(
                _REVISION_DOMAIN + b"\x00" + canonical_json(described).encode("utf-8")).hexdigest()
            body = contract.encode("catalog", 200, {
                "schema_version": "strict-catalog/v1", "revision": revision, **described})
        except WireValueError as error:
            raise StrictTransportError(f"the catalog cannot be served strictly: {error}") from None
        operations = {}
        for definition in listed.operations:
            operation = registry.get(definition.name)
            assert operation is not None
            operations[definition.name] = operation
        return cls(revision, body, operations)


def _refusal(code: str, message: str, *, request_id: str | None = None, operation: str | None = None,
             revision: str | None = None, status: str = "rejected", details: object = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"schema_version": RESULT_SCHEMA, "request_id": request_id, "operation": operation,
            "catalog_revision": revision, "status": status, "error": error}


#: Sent before the body is read, so it repeats nothing from the request.
BODY_TOO_LARGE = _refusal("request-too-large", "invocation body exceeds the service limit")
_NO_STORE = {"Cache-Control": "no-store"}


class StrictResponder:
    """Writes the outcome of one invocation in the contract's envelope."""

    def __init__(self, contract: StrictContract, *, request_id: str | None, operation: str | None,
                 revision: str) -> None:
        self._contract = contract
        self._statuses = contract.statuses("invoke")
        self._about = {"request_id": request_id, "operation": operation, "revision": revision}

    def __call__(self, *, status: str, result: object = None, error_code: str | None = None,
                 error_message: str | None = None, error_details: object = None,
                 http_status: int = 200) -> Response:
        if error_code is None:
            try:
                return self._send(200, {
                    "schema_version": RESULT_SCHEMA, "request_id": self._about["request_id"],
                    "operation": self._about["operation"], "catalog_revision": self._about["revision"],
                    "status": "accepted", "result": result})
            except WireValueError:
                # The handler has run. A 500 with this code says so: a client
                # then treats the effect of a write as unknown.
                return self(status="error", error_code="adapter-result-invalid", http_status=500,
                            error_message="operation returned a result this contract cannot carry")
        if http_status < 400 or http_status not in self._statuses:
            # An owner may choose a status the contract does not list. 409 says
            # that nothing happened, so it stands only for a status that says so
            # too. 408 does not (vuoro_contracts.classify_error).
            http_status = 409 if 400 <= http_status < 500 and http_status != 408 else 500
        try:
            return self._send(http_status, _refusal(
                error_code, error_message or error_code, status=status, details=error_details, **self._about))
        except WireValueError:
            pass
        try:
            return self._send(http_status, _refusal(
                error_code, "the owner's explanation cannot be carried by this contract",
                status=status, **self._about))
        except WireValueError:
            # Not even the code can be carried, so nothing says what happened.
            return self._send(500, _refusal(
                "adapter-result-invalid", "the owner's refusal cannot be carried by this contract",
                status="error", **self._about))

    def not_found(self) -> Response:
        """The constant answer for a resource whose existence must not be disclosed."""
        return self._send(404, _refusal("resource_not_found", "resource not found"))

    def _send(self, http_status: int, body: Mapping[str, Any]) -> Response:
        return Response(self._contract.encode("invoke", http_status, body), status_code=http_status,
                        media_type="application/json", headers=_NO_STORE)


class Admit(Protocol):
    """Identity, authority, catalog validation and the handler; shared with /v1."""

    def __call__(self, request: Request, *, operation: RegisteredOperation, operation_name: str,
                 arguments: object, request_id: str, revision: str, basis_revision: str | None,
                 idempotency_key: str | None, repo_id: str | None,
                 respond: StrictResponder) -> Awaitable[Response]: ...


Metered = Callable[[Request, Any, Callable[[], Awaitable[Response]]], Awaitable[Response]]


def mount_strict_routes(app: FastAPI, *, contract: StrictContract, catalog: StrictCatalog,
                        handshake: Mapping[str, Any], admit: Admit, metered: Metered) -> None:
    """Serve the contract. ``handshake`` holds the members that describe the deployment."""
    handshake_body = contract.encode("handshake", 200, {
        "schema_version": "strict-handshake/v1", "profile": PROFILE, **handshake,
        "catalog_revision": catalog.revision})

    def speaks_strict(request: Request) -> bool:
        return request.headers.getlist("x-vuoro-client-protocol") == [str(CLIENT_PROTOCOL)]

    def discovery(request: Request, body: bytes, headers: dict[str, str]) -> Response:
        if not speaks_strict(request):
            return _incompatible(StrictResponder(contract, request_id=None, operation=None,
                                                 revision=catalog.revision))
        return Response(body, media_type="application/json", headers=headers)

    # The contract has its own OpenAPI document; the /v1 one stays as it is.
    @app.get(HANDSHAKE_PATH, include_in_schema=False)
    async def strict_handshake(request: Request) -> Response:
        return discovery(request, handshake_body, {})

    @app.get(CATALOG_PATH, include_in_schema=False)
    async def strict_catalog(request: Request) -> Response:
        return discovery(request, catalog.body, {"ETag": f'"{catalog.revision}"'})

    @app.post(INVOKE_PATH, include_in_schema=False)
    async def strict_invoke(request: Request) -> Response:
        try:
            # Nothing here expands a body, so an encoded one is not read as JSON,
            # even when its bytes happen to be.
            if any(coding.strip().lower() != "identity"
                   for coding in request.headers.getlist("content-encoding")):
                raise WireValueError("body is encoded")
            envelope = parse_wire(await request.body())
        except WireValueError:
            envelope = None
        if not contract.is_frame(envelope):
            return StrictResponder(contract, request_id=None, operation=None, revision=catalog.revision)(
                status="rejected", error_code="invalid-invocation-envelope",
                error_message="invocation envelope is invalid", http_status=400)
        respond = StrictResponder(contract, request_id=envelope["request_id"],
                                  operation=envelope["operation"], revision=catalog.revision)
        if envelope["operation"] in catalog.operations:
            note_operation(request.state, envelope["operation"])

        async def guarded() -> Response:
            if not speaks_strict(request) or envelope.get("schema_version") != INVOCATION_SCHEMA:
                return _incompatible(respond)
            revision = envelope.get("catalog_revision")
            if revision is None or revision == "":
                return respond(status="rejected", error_code="catalog-revision-required", http_status=400,
                               error_message="catalog_revision is required; read the strict catalog first")
            if not contract.is_revision(revision):
                return respond(status="rejected", error_code="catalog-revision-invalid", http_status=400,
                               error_message="catalog_revision must be 64 lowercase hexadecimal characters")
            if revision != catalog.revision:
                return respond(status="rejected", error_code="stale-catalog", http_status=409,
                               error_message="catalog revision changed; rediscover and decide again")
            operation = catalog.operations.get(envelope["operation"])
            if operation is None:
                return respond(status="rejected", error_code="unknown-operation", http_status=404,
                               error_message="operation is not present in the active catalog")
            return await admit(
                request, operation=operation, operation_name=envelope["operation"],
                arguments=envelope["arguments"], request_id=envelope["request_id"],
                revision=catalog.revision, basis_revision=envelope.get("basis_revision"),
                idempotency_key=envelope.get("idempotency_key"), repo_id=envelope.get("repo_id"),
                respond=respond)

        return await metered(request, respond, guarded)


def _incompatible(respond: StrictResponder) -> Response:
    return respond(status="rejected", error_code="client-protocol-incompatible", http_status=400,
                   error_message=f"this route needs client protocol {CLIENT_PROTOCOL} and {INVOCATION_SCHEMA}")


__all__ = [
    "BODY_TOO_LARGE",
    "CATALOG_PATH",
    "HANDSHAKE_PATH",
    "INVOKE_PATH",
    "StrictCatalog",
    "StrictContract",
    "StrictTransportError",
    "mount_strict_routes",
]
