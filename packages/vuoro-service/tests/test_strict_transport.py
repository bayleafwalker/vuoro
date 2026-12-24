"""The strict routes of a real shell: what is refused, in which order, and what was not reached."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import random
import subprocess
import sys
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from strict_shell import (CATALOG, HANDSHAKE, INVOKE, READ, SCHEMA, WRITE, Shell, definition, reject,
                          undisclosed)
from vuoro_contracts import ContractBundle, classify_error
from vuoro_service import strict_transport
from vuoro_service.rate_limit import RateLimiter
from vuoro_service.strict_transport import StrictCatalog, StrictContract, StrictTransportError, canonical_json

GENERATED = Path(__file__).resolve().parents[1] / "generated"
STALE = "0" * 64


@pytest.fixture
def shell(monkeypatch):
    return Shell(monkeypatch)


@pytest.fixture(scope="module")
def bundle():
    """The reference runtime judges every response; the service has its own encoder."""
    return ContractBundle.load(GENERATED)


def refused(response, bundle, status, code):
    body = bundle.validate_response("invoke", response.status_code, response.json())
    assert (response.status_code, body["error"]["code"]) == (status, code), response.text
    return body


# -- discovery ----------------------------------------------------------------


def test_discovery_follows_the_contract_and_names_one_revision(shell, bundle):
    headers = {"X-Vuoro-Client-Protocol": "2"}
    handshake = shell.http.get(HANDSHAKE, headers=headers)
    catalog = shell.http.get(CATALOG, headers=headers)
    bundle.validate_response("handshake", 200, handshake.json())
    bundle.validate_response("catalog", 200, catalog.json())
    assert handshake.json()["catalog_revision"] == catalog.json()["revision"]
    assert catalog.headers["etag"] == f'"{catalog.json()["revision"]}"'
    assert handshake.json()["profile"] == catalog.json()["profile"] == strict_transport.PROFILE
    assert [item["name"] for item in catalog.json()["operations"]] == [READ, WRITE]
    assert not shell.calls


@pytest.mark.parametrize("path", [HANDSHAKE, CATALOG])
@pytest.mark.parametrize("headers", [{}, {"X-Vuoro-Client-Protocol": "1"}, {"X-Vuoro-Client-Protocol": "02"}])
def test_discovery_refuses_another_protocol(shell, bundle, path, headers):
    response = shell.http.get(path, headers=headers)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "client-protocol-incompatible"
    bundle.validate_response("catalog", 400, response.json())


def test_the_routes_are_off_by_default(monkeypatch):
    shell = Shell(monkeypatch, strict=False)
    assert shell.http.get(CATALOG, headers={"X-Vuoro-Client-Protocol": "2"}).status_code == 404
    assert shell.post({}).status_code == 404
    from vuoro_service.app import ServiceSettings
    assert ServiceSettings().strict_transport is False


# -- the guard ----------------------------------------------------------------

MISSING, INVALID = (400, "catalog-revision-required"), (400, "catalog-revision-invalid")


@pytest.mark.parametrize("operation", [READ, WRITE])
@pytest.mark.parametrize("revision,expected", [
    (..., MISSING), (None, MISSING), ("", MISSING),
    (7, INVALID), (True, INVALID), ([], INVALID), ({}, INVALID), (0, INVALID), (False, INVALID),
    ("a" * 63, INVALID), ("a" * 65, INVALID), ("A" * 64, INVALID), ("g" * 64, INVALID),
    ("a" * 64 + "\n", INVALID), (" " + "a" * 64, INVALID),
    (STALE, (409, "stale-catalog")),
])
def test_a_wrong_revision_is_refused_before_anything_else(shell, bundle, operation, revision, expected):
    # Everything after the guard is wrong as well, and is not reported.
    response = shell.post(
        shell.envelope(operation=operation, catalog_revision=revision, arguments={"value": "x"}),
        headers={"Authorization": "Bearer bad"})
    body = refused(response, bundle, *expected)
    assert body["catalog_revision"] == shell.revision and body["request_id"] == "req-1"
    assert not shell.calls and not shell.ledger


def test_the_current_revision_in_upper_case_is_not_normalized(shell, bundle):
    refused(shell.post(shell.envelope(catalog_revision=shell.revision.upper())), bundle, *INVALID)
    assert not shell.calls


def test_the_v1_revision_is_stale_here(shell, bundle):
    refused(shell.post(shell.envelope(catalog_revision=shell.registry.revision)), bundle, 409, "stale-catalog")
    assert not shell.calls


def test_faults_are_reported_in_a_fixed_order(shell, bundle):
    faults = [  # each entry repairs one fault, first reported first
        ({"extra": ...}, {}, (400, "invalid-invocation-envelope")),
        ({}, {"X-Vuoro-Client-Protocol": "2"}, (400, "client-protocol-incompatible")),
        ({"schema_version": "strict-invocation/v1"}, {}, (400, "client-protocol-incompatible")),
        ({"catalog_revision": "A" * 64}, {}, MISSING),
        ({"catalog_revision": STALE}, {}, INVALID),
        ({"catalog_revision": shell.revision}, {}, (409, "stale-catalog")),
        ({"operation": WRITE}, {}, (404, "unknown-operation")),
        ({}, {"Authorization": "Bearer good"}, (401, "identity-required")),
        ({"arguments": {"value": 1}}, {}, (422, "schema-validation-failed")),
    ]
    envelope = shell.envelope(extra=1, schema_version="invocation/v1", catalog_revision=None,
                              operation="demo.item.gone-v1", arguments={"value": "x"})
    headers = {"X-Vuoro-Client-Protocol": "1", "Authorization": "Bearer bad"}
    for repair, header, expected in faults:
        if expected[1] == "identity-required":
            assert not shell.calls
        refused(shell.post(envelope, headers=headers), bundle, *expected)
        envelope = {name: value for name, value in (envelope | repair).items() if value is not ...}
        headers |= header
    assert shell.post(envelope, headers=headers).status_code == 200
    assert shell.calls["handler"] == 1


@pytest.mark.parametrize("raw", [
    b"", b"[]", b"null", b"{", b'"text"', b"\xff", b"[" * 100_000,
    b'{"schema_version":"strict-invocation/v1","schema_version":"strict-invocation/v1"}',
])
def test_a_malformed_body_is_refused_and_repeats_nothing(shell, bundle, raw):
    body = refused(shell.post(raw), bundle, 400, "invalid-invocation-envelope")
    assert body["request_id"] is body["operation"] is None
    assert not shell.calls


def test_a_repeated_name_is_refused_in_an_otherwise_good_body(shell, bundle):
    good = json.dumps(shell.envelope())
    assert shell.post(good.encode()).status_code == 200
    shell.calls.clear()
    for repeated in (good.replace('"value": 1', '"value": 1, "value": 1'),
                     good.replace('"request_id"', '"request_id": "req-1", "request_id"')):
        assert repeated != good
        refused(shell.post(repeated.encode()), bundle, 400, "invalid-invocation-envelope")
    assert not shell.calls


@pytest.mark.parametrize("largest,larger", [
    # Besides its elements the body holds eight values, one of them the list, at depth two.
    ([0] * (100_000 - 8), [0] * (100_000 - 7)),
    (json.loads("[" * 62 + "]" * 62), json.loads("[" * 63 + "0" + "]" * 63)),
])
def test_a_body_is_bounded_in_values_and_depth(monkeypatch, bundle, largest, larger):
    shell = Shell(monkeypatch, definitions=[definition(READ, "read", "not-allowed", input_schema={
        "$schema": SCHEMA, "type": "object"})])
    call = shell.envelope(operation=READ, idempotency_key=...)
    assert shell.post({**call, "arguments": {"value": largest}}).status_code == 200
    refused(shell.post({**call, "arguments": {"value": larger}}), bundle, 400, "invalid-invocation-envelope")
    assert shell.calls["handler"] == 1


@pytest.mark.parametrize("change", [
    {"request_id": ...}, {"request_id": ""}, {"request_id": "x" * 257}, {"request_id": "a b"},
    {"operation": ...}, {"operation": ""}, {"operation": 7}, {"arguments": ...}, {"arguments": []},
    {"idempotency_key": ""}, {"repo_id": 7}, {"actor": "someone"},
    {"arguments": {"value": 2**53}}, {"arguments": {"value": 1, "note": "\ud800"}},
])
def test_an_envelope_outside_the_contract_is_refused(shell, bundle, change):
    response = shell.post(shell.envelope(**change))
    refused(response, bundle, 400, "invalid-invocation-envelope")
    assert "someone" not in response.text and not shell.calls


def test_a_repeated_protocol_header_is_refused(shell):
    response = shell.http.post(INVOKE, json=shell.envelope(), headers=[
        ("X-Vuoro-Client-Protocol", "2"), ("X-Vuoro-Client-Protocol", "1")])
    assert response.json()["error"]["code"] == "client-protocol-incompatible"
    assert not shell.calls


def test_an_oversized_body_is_refused_unread(monkeypatch, bundle):
    shell = Shell(monkeypatch, settings={"invoke_body_limit_bytes": 2000})
    refused(shell.post(shell.envelope(arguments={"value": "x" * 2000})), bundle, 413, "request-too-large")
    assert not shell.calls


def test_the_contract_limit_holds_when_the_service_allows_more(shell, bundle):
    refused(shell.post(b" " * (4 * 1024 * 1024 + 1)), bundle, 413, "request-too-large")


def test_the_rate_limit_is_answered_in_the_contract(monkeypatch, bundle):
    shell = Shell(monkeypatch, rate_limiter=RateLimiter(capacity=1, refill_per_second=0.001))
    assert shell.post(shell.envelope()).status_code == 200
    refused(shell.post(shell.envelope()), bundle, 429, "rate-limit-exceeded")
    assert shell.calls["handler"] == 1


# -- after the guard: the catalog and the owner still decide --------------------


def test_an_accepted_call_reaches_the_owner_once(shell, bundle):
    response = shell.post(shell.envelope())
    body = bundle.validate_response("invoke", 200, response.json())
    assert body["status"] == "accepted" and body["result"] == {"ok": True}
    assert response.headers["cache-control"] == "no-store"
    assert shell.calls == {"identity": 1, "arguments": 2, "handler": 1, "ledger": 1}
    assert shell.ledger == {"key-1": {"value": 1}}


def test_the_owner_receives_the_basis_and_the_revision_of_the_call(shell):
    assert shell.post(shell.envelope(basis_revision="basis-7")).status_code == 200
    seen = shell.context
    assert (seen.basis_revision, seen.catalog_revision) == ("basis-7", shell.revision)
    assert (seen.request_id, seen.idempotency_key, seen.repo_id) == ("req-1", "key-1", "repo-a")
    assert shell.post(shell.envelope()).status_code == 200
    assert shell.context.basis_revision is None


@pytest.mark.parametrize("change,headers,status,code", [
    ({"operation": "demo.item.gone-v1"}, {}, 404, "unknown-operation"),
    ({"operation": "execute"}, {}, 404, "unknown-operation"),
    ({"arguments": {}}, {}, 422, "schema-validation-failed"),
    ({"arguments": {"value": 1, "type": "sql"}}, {}, 422, "schema-validation-failed"),
    ({"operation": READ}, {}, 400, "idempotency-key-not-allowed"),
    ({"repo_id": None}, {}, 400, "repo-id-required"),
    ({"repo_id": "repo-b"}, {}, 403, "repo-unauthorized"),
    ({}, {"Authorization": "Bearer bad"}, 401, "identity-required"),
])
def test_the_catalog_still_refuses(shell, bundle, change, headers, status, code):
    refused(shell.post(shell.envelope(**change), headers=headers), bundle, status, code)
    assert not shell.calls["handler"] and not shell.ledger


def test_authority_is_still_required(monkeypatch, bundle):
    shell = Shell(monkeypatch, authorities=("demo:read",))
    refused(shell.post(shell.envelope()), bundle, 403, "authority-required")
    assert not shell.calls["handler"]


def test_a_refusal_does_not_repeat_the_rejected_value(shell):
    response = shell.post(shell.envelope(arguments={"value": "typed-by-caller"}))
    assert response.status_code == 422 and "typed-by-caller" not in response.text


def test_a_resource_that_must_not_be_disclosed_gets_the_constant_answer(shell, bundle):
    shell.outcome = undisclosed
    first = shell.post(shell.envelope())
    refused(first, bundle, 404, "resource_not_found")
    second = shell.post(shell.envelope(request_id="req-2"))
    assert first.content == second.content and dict(first.headers) == dict(second.headers)


# -- errors ---------------------------------------------------------------------


def broken():
    raise RuntimeError("secret detail")


@pytest.mark.parametrize("outcome,status,code,effect", [
    (broken, 500, "operation-handler-failed", "unknown"),
    (lambda: "not an object", 500, "adapter-result-invalid", "unknown"),
    (lambda: {"count": 2**53}, 500, "adapter-result-invalid", "unknown"),
    (lambda: {"ratio": float("nan")}, 500, "adapter-result-invalid", "unknown"),
    (lambda: {"text": "\ud800"}, 500, "adapter-result-invalid", "unknown"),
    (lambda: {"items": [0] * 100_001}, 500, "adapter-result-invalid", "unknown"),
    (lambda: {"tree": json.loads("[" * 70 + "]" * 70)}, 500, "adapter-result-invalid", "unknown"),
    (reject("", 409), 500, "adapter-result-invalid", "unknown"),
    (lambda: {"text": "x" * 4 * 1024 * 1024}, 500, "adapter-result-invalid", "unknown"),
    (reject("item-conflict", 409), 409, "item-conflict", "none"),
    (reject("unsupported-backend", 501), 501, "unsupported-backend", "none"),
    (reject("odd-refusal", 412), 409, "odd-refusal", "none"),
    (reject("odd-failure", 507), 500, "odd-failure", "unknown"),
])
def test_a_failed_write_says_whether_it_may_have_happened(shell, bundle, outcome, status, code, effect):
    shell.outcome = outcome
    response = shell.post(shell.envelope())
    refused(response, bundle, status, code)
    assert "secret detail" not in response.text
    for key, retry in ((False, "reconcile-first"), (True, "resend-same-key")):
        found = classify_error(code, response.status_code, read_only=False, idempotency_key=key)
        assert found.effect == effect
        if effect == "unknown":
            assert (found.category, found.retry) == ("unknown-effect", retry)
    assert shell.calls["handler"] == 1


def test_no_status_hides_that_a_write_may_have_happened(shell, bundle):
    """Every status an owner can choose, judged by the shared classification before and after."""
    codes = ("odd-refusal", "item-not-found", "owner-capability-unavailable", "reservation-receipt-unavailable")
    call = shell.envelope()
    for code in codes:
        for status in range(200, 600):
            shell.outcome = reject(code, status)
            response = shell.post(call)
            bundle.validate_response("invoke", response.status_code, response.json())
            assert response.json()["error"]["code"] == code
            chosen, served = (classify_error(code, value, read_only=False) for value in (status, response.status_code))
            assert served.effect == chosen.effect, (code, status, response.status_code)
            assert served.effect == "none" or served.retry == "reconcile-first"


@pytest.mark.parametrize("value", [
    datetime(2026, 1, 2, tzinfo=timezone.utc), date(2026, 1, 2), (1, 2), {3}, b"text", UUID(int=7), Decimal("1.50"),
    {1: "a"},
])
def test_a_loosely_typed_result_is_the_same_as_on_v1(shell, value):
    shell.outcome = lambda: {"value": value}
    v1, strict = shell.post_v1(), shell.post(shell.envelope())
    assert v1.status_code == strict.status_code == 200
    assert v1.json()["result"] == strict.json()["result"]


def test_owner_details_are_kept_or_replaced_by_a_statement(shell, bundle):
    shell.outcome = reject("item-conflict", 409, details={"expected": 3})
    assert refused(shell.post(shell.envelope()), bundle, 409, "item-conflict")["error"]["details"] == {"expected": 3}
    shell.outcome = reject("item-conflict", 409, details={"expected": 2**60})
    error = refused(shell.post(shell.envelope()), bundle, 409, "item-conflict")["error"]
    assert "details" not in error and "cannot be carried" in error["message"]


@pytest.mark.parametrize("code,status,category", [
    ("catalog-revision-required", 400, "validation"), ("catalog-revision-invalid", 400, "validation"),
    ("stale-catalog", 409, "stale-revision"), ("client-protocol-incompatible", 400, "unsupported"),
    ("unknown-operation", 404, "unsupported"), ("invalid-invocation-envelope", 400, "validation"),
    ("request-too-large", 413, "limit"),
])
def test_the_guard_uses_classified_codes_without_effect(code, status, category):
    found = classify_error(code, status, read_only=False, idempotency_key=True)
    assert (found.category, found.effect) == (category, "none")
    assert found.retry in ("do-not-retry", "refresh-first")


# -- the revision -----------------------------------------------------------------


def revision_of(monkeypatch, *definitions):
    return Shell(monkeypatch, definitions=list(definitions)).revision


def test_the_revision_covers_the_composition_and_not_its_order(monkeypatch):
    read, write = definition(READ, "read", "not-allowed"), definition(WRITE, "write", "optional")
    base = revision_of(monkeypatch, read, write)
    assert base == revision_of(monkeypatch, write, read)
    described = definition(READ, "read", "not-allowed", input_schema={
        **read.input_schema, "description": "One item."})
    assert len({base, revision_of(monkeypatch, read), revision_of(monkeypatch, described, write),
                revision_of(monkeypatch, read, definition(WRITE, "write", "required"))}) == 4
    monkeypatch.setitem(strict_transport.PROFILE, "contract_version", "1.0.1")
    assert revision_of(monkeypatch, read, write) != base


def test_another_process_computes_the_same_revision(shell):
    program = ("from strict_shell import *\nimport _pytest.monkeypatch as m\n"
               "print(Shell(m.MonkeyPatch(), definitions=[definition(READ, 'read', 'not-allowed'),"
               " definition(WRITE, 'write', 'optional')]).revision)")
    result = subprocess.run([sys.executable, "-c", program], cwd=Path(__file__).parent, text=True,
                            capture_output=True, check=True, env={"PYTHONHASHSEED": "7"})
    assert result.stdout.strip() == shell.revision


def test_the_revision_is_the_documented_digest(shell):
    from hashlib import sha256

    from vuoro_contracts import canonical_json as reference
    catalog = shell.http.get(CATALOG, headers={"X-Vuoro-Client-Protocol": "2"}).json()
    covered = {name: value for name, value in catalog.items() if name not in ("schema_version", "revision")}
    assert catalog["revision"] == sha256(b"vuoro-strict-catalog/v1\0" + reference(covered)).hexdigest()


def test_an_operation_registered_later_is_neither_listed_nor_served(shell, bundle):
    shell.registry.register(definition("demo.item.late-v1", "read", "not-allowed"), lambda a, c: {})
    before = shell.revision
    refused(shell.post(shell.envelope(operation="demo.item.late-v1", catalog_revision=before)),
            bundle, 404, "unknown-operation")


@pytest.mark.parametrize("bound", [2**53, float("inf"), 1e300, "\ud800"])
def test_a_catalog_no_client_can_read_exactly_stops_the_start(monkeypatch, bound):
    schema = {"$schema": SCHEMA, "type": "object", "properties": {"value": {"const": bound}}}
    with pytest.raises(StrictTransportError, match="cannot be served strictly"):
        Shell(monkeypatch, definitions=[definition(READ, "read", "not-allowed", result_schema=schema)])


def test_a_bound_no_number_can_reach_is_served_as_the_transport_bound(monkeypatch, bundle):
    """An owner may allow 64-bit integers; the transport refuses them, so clients read its bound."""
    value = {"type": "integer", "minimum": -2**63, "maximum": 2**63 - 1}
    schema = {"$schema": SCHEMA, "type": "object", "properties": {"value": value, "maximum": value}}
    shell = Shell(monkeypatch, definitions=[definition(READ, "read", "not-allowed", input_schema=schema)])
    served = shell.http.get(CATALOG, headers={"X-Vuoro-Client-Protocol": "2"}).json()["operations"][0]
    lowered = {"type": "integer", "minimum": 1 - 2**53, "maximum": 2**53 - 1}
    assert served["input_schema"]["properties"] == {"value": lowered, "maximum": lowered}
    # The owner's schema is unchanged, and so is /v1.
    assert shell.registry.catalog().operations[0].input_schema == schema
    call = shell.envelope(operation=READ, idempotency_key=...)
    assert shell.post({**call, "arguments": {"value": 2**53 - 1}}).status_code == 200
    refused(shell.post({**call, "arguments": {"value": 2**53}}), bundle, 400, "invalid-invocation-envelope")


@pytest.mark.parametrize("name", ["maximum", "default", "enum", "const", "examples", "properties", "$defs"])
def test_a_property_may_have_the_name_of_a_keyword(monkeypatch, name):
    schema = {"$schema": SCHEMA, "type": "object", "properties": {name: {"type": "integer", "maximum": 2**63 - 1}}}
    shell = Shell(monkeypatch, definitions=[definition(READ, "read", "not-allowed", input_schema=schema)])
    served = shell.http.get(CATALOG, headers={"X-Vuoro-Client-Protocol": "2"}).json()["operations"][0]
    assert served["input_schema"]["properties"] == {name: {"type": "integer", "maximum": 2**53 - 1}}


def test_a_lowered_schema_accepts_the_same_values():
    from jsonschema import Draft202012Validator
    source, last = random.Random(2**53), 2**53 - 1
    bounds = [2**63 - 1, -2**63, 10**400, -10**400, 1e18, -1e18, 2**53, -2**53, last, -last, 5, 0, -5, 0.5]
    values = [last, -last, last - 1, 1 - last, 5, 6, 0, -5, -6, 0.5, 0.25]
    names = ("maximum", "exclusiveMaximum", "minimum", "exclusiveMinimum")
    for _ in range(5000):
        schema = {name: source.choice(bounds) for name in names if source.random() < 0.5}
        lowered = strict_transport._within_wire_bounds(schema)
        strict_transport.check_wire_value(lowered)
        for value in values:
            assert (Draft202012Validator(schema).is_valid(value)
                    == Draft202012Validator(lowered).is_valid(value)), (schema, lowered, value)
    for name in ("maxLength", "minLength", "maxItems", "minItems"):
        schema = {"anyOf": [{"items": {name: 2**63}}], "$defs": {"a": {"not": {name: 1e18}}}}
        lowered = strict_transport._within_wire_bounds(schema)
        assert lowered == {"anyOf": [{"items": {name: last}}], "$defs": {"a": {"not": {name: last}}}}


def test_canonical_text_follows_rfc_8785():
    assert canonical_json([1.0, -0.0, 0.1, 1e-6, 1.5e-5, 1e-7, 1.25e-9, 4.5, -3]) == (
        "[1,0,0.1,0.000001,0.000015,1e-7,1.25e-9,4.5,-3]")
    # U+1F600 is a surrogate pair in UTF-16 and therefore sorts before U+FB33.
    value = {"\ufb33": 1, "\U0001f600": 2, "é": "\u20ac\u000f\n\"\\", "a": [True, None]}
    assert canonical_json(value) == (
        '{"a":[true,null],"é":"\u20ac\\u000f\\n\\"\\\\","\U0001f600":2,"\ufb33":1}')


def test_canonical_text_agrees_with_the_shared_runtime():
    from vuoro_contracts import canonical_json as reference
    source = random.Random(8785)

    def value(depth=0):
        kind = source.randrange(6 if depth < 4 else 4)
        if kind == 4:
            return [value(depth + 1) for _ in range(source.randrange(4))]
        if kind == 5:
            return {chr(source.choice([source.randrange(1, 0xD800), source.randrange(0xE000, 0x11000)])):
                    value(depth + 1) for _ in range(source.randrange(5))}
        return (None, source.random() < 0.5, source.randrange(-2**53 + 1, 2**53),
                "".join(chr(source.randrange(1, 0x300)) for _ in range(source.randrange(6))))[kind]
    for _ in range(300):
        sample = value()
        assert canonical_json(sample).encode() == reference(sample)


# -- the reviewed contract --------------------------------------------------------


def test_only_reviewed_contract_bytes_are_served(monkeypatch):
    StrictContract()
    for name in ("MANIFEST_SHA256", "SCHEMA_SHA256"):
        with monkeypatch.context() as patch:
            patch.setattr(strict_transport, name, "0" * 64)
            with pytest.raises(StrictTransportError, match="not the reviewed file"):
                StrictContract()


def test_the_service_serves_exactly_the_contract_routes(shell, bundle):
    served = {(method, route.path) for route in shell.app.routes if "/strict/" in route.path
              for method in route.methods}
    assert served == {(item["method"], item["path"]) for item in bundle.manifest["operations"].values()}


def test_the_composed_catalog_fits_the_contract():
    """The pinned work owner, when installed, is the largest catalog there is."""
    import os
    if os.getenv("REQUIRE_PINNED_OWNER") != "1":
        pytest.importorskip("sprintctl", reason="requires the pinned work owner wheel")
    from sprintctl.vuoro_adapter import register_work_catalog
    from vuoro_service.catalog import CatalogRegistry
    registry = CatalogRegistry()
    application = MagicMock(maintenance_resource_schema_available=lambda: True)
    application.store.remote_schema_version = 10**6
    register_work_catalog(registry, application)
    catalog = StrictCatalog.build(registry, StrictContract())
    assert len(catalog.operations) > 50 and json.loads(catalog.body)["revision"] == catalog.revision
