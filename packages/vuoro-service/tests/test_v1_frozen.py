"""The /v1 bytes recorded before the strict transport existed, with it off and on.

The record was made by running `record()` against the shell of commit 9de4895.
A deliberate change to /v1 needs a new record; a side effect must fail here.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from vuoro_service import __version__
from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry, OperationRejectedError, ResourceNotFoundDisclosure
from vuoro_service.contracts import DomainCompatibility, OperationDefinition
from vuoro_service.identity import Identity, StaticBearerIdentityResolver
from vuoro_service.rate_limit import RateLimiter

RECORD = Path(__file__).with_name("fixtures") / "v1-frozen-responses.json"
SCHEMA = "https://json-schema.org/draft/2020-12/schema"
GET, PUT = "demo.item.get-v1", "demo.item.put-v1"


def shell(*, limiter=None, **settings):
    def handler(arguments, context):
        match arguments["value"]:
            case 1:
                return {"ok": True, "note": "\u20ac", "count": 2**60}
            case 2:
                raise OperationRejectedError("item-conflict", "taken", details={"expected": 3})
            case 3:
                raise OperationRejectedError("odd-refusal", "odd", http_status=412)
            case 4:
                raise ResourceNotFoundDisclosure
            case 5:
                raise RuntimeError("secret")
            case _:
                return "not an object"

    registry = CatalogRegistry()
    for name, semantics, idempotency in ((PUT, "write", "required"), (GET, "read", "not-allowed")):
        registry.register(OperationDefinition(
            name=name, owning_domain="demo", execution_semantics=semantics, idempotency=idempotency,
            required_authority=f"demo:{semantics}", repo_scoped=semantics == "write",
            input_schema={"$schema": SCHEMA, "type": "object", "required": ["value"],
                          "properties": {"value": {"type": "integer"}}},
            result_schema={"$schema": SCHEMA, "type": "object"}), handler)
    return TestClient(create_app(
        settings=ServiceSettings(
            environment_name="test", compatibility_state="compatible", environment_constraints=("fixture",),
            domains={"demo": DomainCompatibility(api_version="demo/v1", schema_version="demo/1",
                                                 state="compatible")}, **settings),
        registry=registry, rate_limiter=limiter,
        identity_resolver=StaticBearerIdentityResolver({
            "good": Identity(actor="tester", environment="test",
                             authorities=frozenset({"demo:read", "demo:write"}), repo_ids=frozenset({"r"})),
            "reader": Identity(actor="reader", environment="test", authorities=frozenset({"demo:read"})),
            "elsewhere": Identity(actor="tester", environment="other")})))


def record(**settings):
    client = shell(**settings)
    revision = client.app.state.registry.revision
    strict = {"X-Vuoro-Client-Protocol": "2"}
    base = {"request_id": "req-1", "operation": GET, "arguments": {"value": 1}}
    put = {**base, "operation": PUT, "idempotency_key": "k", "repo_id": "r"}
    calls = {
        "handshake": ("GET", "/api/meta/v1/handshake", {}, None),
        "catalog": ("GET", "/api/catalog/v1", {}, None),
        "catalog-not-modified": ("GET", "/api/catalog/v1", {"If-None-Match": f'"{revision}"'}, None),
        "catalog-protocol-2": ("GET", "/api/catalog/v1", strict, None),
        "revision-omitted": ("POST", None, {}, base),
        "revision-null": ("POST", None, {}, {**base, "catalog_revision": None}),
        "revision-empty": ("POST", None, {}, {**base, "catalog_revision": ""}),
        "revision-current": ("POST", None, {}, {**base, "catalog_revision": revision}),
        "revision-stale": ("POST", None, {}, {**base, "catalog_revision": "0" * 64}),
        "protocol-2": ("POST", None, strict, base),
        "strict-envelope": ("POST", None, {}, {**base, "schema_version": "strict-invocation/v1"}),
        "extra-member": ("POST", None, {}, {**base, "actor": "x"}),
        "not-json": ("POST", None, {}, b"{"),
        "too-large": ("POST", None, {}, b" " * 5000),
        "unknown-operation": ("POST", None, {}, {**base, "operation": "demo.item.gone-v1"}),
        "bad-arguments": ("POST", None, {}, {**base, "arguments": {"value": "x"}}),
        "no-identity": ("POST", None, {"Authorization": ""}, base),
        "other-environment": ("POST", None, {"Authorization": "Bearer elsewhere"}, base),
        "no-authority": ("POST", None, {"Authorization": "Bearer reader"}, put),
        "no-key": ("POST", None, {}, {**put, "idempotency_key": None}),
        "key-not-allowed": ("POST", None, {}, {**base, "idempotency_key": "k"}),
        "no-repo": ("POST", None, {}, {**put, "repo_id": None}),
        "other-repo": ("POST", None, {}, {**put, "repo_id": "s"}),
        **{f"write-{value}": ("POST", None, {}, {**put, "arguments": {"value": value}}) for value in range(1, 7)},
    }
    found = {}
    for name, (method, path, headers, body) in calls.items():
        raw = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        response = client.request(method, path or "/api/invoke/v1", content=raw, headers={
            "X-Vuoro-Client-Protocol": "1", "Authorization": "Bearer good",
            "Content-Type": "application/json", **headers})
        found[name] = [response.status_code, sorted(response.headers.items()),
                       response.content.decode().replace(__version__, "<version>")]
        found[name][1] = [[key, value] for key, value in found[name][1] if key != "content-length"]
    limited = shell(limiter=RateLimiter(capacity=1, refill_per_second=0.001), **settings)
    for name in ("first", "limited"):
        response = limited.post("/api/invoke/v1", json=base, headers={
            "X-Vuoro-Client-Protocol": "1", "Authorization": "Bearer good"})
        found[name] = [response.status_code, response.content.decode()]
    return found


@pytest.mark.parametrize("strict", [False, True])
def test_v1_answers_the_recorded_bytes(strict):
    recorded = json.loads(RECORD.read_text(encoding="utf-8"))
    found = record(invoke_body_limit_bytes=4000, strict_transport=strict)
    assert found.keys() == recorded.keys()
    for name, answer in recorded.items():
        assert found[name] == answer, name


def test_the_published_v1_openapi_does_not_mention_the_strict_routes():
    off, on = (shell(strict_transport=strict).get("/openapi.json").content for strict in (False, True))
    assert off == on and b"strict" not in on
