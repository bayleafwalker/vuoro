"""The strict client sends one request per call and never hides what is not known."""
from __future__ import annotations

import ast
import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import traceback

import httpx
import pytest

from vuoro_client import (AsyncVuoroClient, ClientIncompatibleError, Profile, ProfileError, StrictProfile,
                          load_profile, load_strict_profile)
from vuoro_client import strict
from vuoro_client.errors import VuoroClientError
from vuoro_client.strict import DiscoveryRequiredError, StrictCallError, StrictVuoroClient, strict_contract

SCHEMA = "https://json-schema.org/draft/2020-12/schema"
REVISION, OTHER = "a" * 64, "b" * 64
READ, WRITE, KEYLESS = "demo.item.get-v1", "demo.item.put-v1", "demo.item.run-v1"
PROFILE = StrictProfile(Profile("dev", "https://vuoro.example", "file:/credential", "dev"))
DESCRIPTION = {"name": "strict-transport/v1", "contract_id": "vuoro-service/strict-transport/v1",
               "contract_version": "1.0.0", "client_protocol": 2, "invocation_schema": "strict-invocation/v1",
               "result_schema": "strict-invocation-result/v1"}


def operation(name, semantics, idempotency, **changes):
    return {"name": name, "owning_domain": "demo", "required_authority": None, "repo_scoped": False,
            "execution_semantics": semantics, "idempotency": idempotency,
            "required_client_schema_features": ["json-schema-draft-2020-12"],
            "input_schema": {"$schema": SCHEMA, "type": "object", "properties": {"value": {"type": "integer"}}},
            "result_schema": {"$schema": SCHEMA, "type": "object", "required": ["ok"]}, **changes}


class Service:
    """Answers discovery; `answer` decides about invocations. Every request is recorded."""

    def __init__(self, answer=None, *, revision=REVISION, environment="dev", operations=None):
        self.answer, self.revision, self.environment = answer or self.accept, revision, environment
        self.operations = operations or [
            operation(READ, "read", "not-allowed"), operation(WRITE, "write", "optional"),
            operation(KEYLESS, "enqueue", "not-allowed")]
        self.requests: list[httpx.Request] = []

    def __call__(self, request):
        self.requests.append(request)
        if request.url.path == "/api/strict/v1/handshake":
            return httpx.Response(200, json={
                "schema_version": "strict-handshake/v1", "profile": DESCRIPTION, "catalog_revision": self.revision,
                "environment": {"name": self.environment, "environment_class": "development",
                                "constraints": [], "runbook_refs": []},
                "service_release": {"distribution": "vuoro-service", "version": "1"},
                "compatibility": {"state": "compatible", "domains": {}}})
        if request.url.path == "/api/strict/v1/catalog":
            return httpx.Response(200, json={
                "schema_version": "strict-catalog/v1", "revision": self.revision, "profile": DESCRIPTION,
                "operations": self.operations, "resource_kinds": [], "observation_transports": []})
        return self.answer(request)

    @staticmethod
    def accept(request, **changes):
        sent = json.loads(request.content)
        return httpx.Response(200, json={
            "schema_version": "strict-invocation-result/v1", "status": "accepted", "result": {"ok": True},
            **{name: sent[name] for name in ("request_id", "operation", "catalog_revision")}, **changes})

    @property
    def invocations(self):
        return [request for request in self.requests if request.method == "POST"]


def refuse(code, http_status, **changes):
    return lambda request: httpx.Response(http_status, json={
        "schema_version": "strict-invocation-result/v1", "status": "rejected",
        "request_id": json.loads(request.content)["request_id"], "operation": None, "catalog_revision": OTHER,
        "error": {"code": code, "message": "no"}, **changes})


def client_for(service):
    return StrictVuoroClient(PROFILE, lambda _: "token", transport=httpx.MockTransport(service))


def call(service, name=WRITE, arguments=None, **options):
    async def run():
        async with client_for(service) as client:
            await client.discover()
            return await client.invoke(name, arguments or {"value": 1}, **options)
    return asyncio.run(run())


def failed(service, name=WRITE, arguments=None, **options):
    with pytest.raises(StrictCallError) as caught:
        call(service, name, arguments, **options)
    return caught.value


def test_a_call_carries_the_discovered_revision_and_the_strict_envelope():
    service = Service()
    assert call(service, request_id="req-1", idempotency_key="k", repo_id="r", basis_revision="b") == {"ok": True}
    request, = service.invocations
    assert request.url.path == "/api/strict/v1/invoke"
    assert request.headers["x-vuoro-client-protocol"] == "2" and request.headers["x-request-id"] == "req-1"
    assert {sent.headers["authorization"] for sent in service.requests} == {"Bearer token"}
    assert {sent.headers["accept-encoding"] for sent in service.requests} == {"identity"}
    assert json.loads(request.content) == {
        "schema_version": "strict-invocation/v1", "request_id": "req-1", "operation": WRITE,
        "arguments": {"value": 1}, "catalog_revision": REVISION, "basis_revision": "b",
        "idempotency_key": "k", "repo_id": "r"}


def test_nothing_is_sent_without_discovery():
    service = Service()

    async def run():
        async with client_for(service) as client:
            with pytest.raises(DiscoveryRequiredError):
                await client.invoke(READ, {})
    asyncio.run(run())
    assert not service.requests


def boom(error):
    def answer(request):
        raise error
    return answer


ANSWERS = {
    "stale": refuse("stale-catalog", 409),
    "500": refuse("operation-handler-failed", 500, status="error"),
    "502": lambda request: httpx.Response(502, text="<html>bad gateway</html>"),
    "503": lambda request: httpx.Response(503, text="overloaded", headers={"Retry-After": "0"}),
    "429": refuse("rate-limit-exceeded", 429),
    "redirect": lambda request: httpx.Response(307, headers={"Location": "/api/invoke/v1"}),
    "404": lambda request: httpx.Response(404, json={"detail": "Not Found"}),
    "426": lambda request: httpx.Response(426, json={}),
    "read timeout": boom(httpx.ReadTimeout("t")),
    "connect timeout": boom(httpx.ConnectTimeout("t")),
    "refused connection": boom(httpx.ConnectError("t")),
    "lost connection": boom(httpx.RemoteProtocolError("t")),
    "empty": lambda request: httpx.Response(200, content=b""),
}


@pytest.mark.parametrize("answer", ANSWERS)
@pytest.mark.parametrize("name,key", [(READ, None), (WRITE, None), (WRITE, "key-1")])
def test_no_failure_causes_a_second_request_or_another_route(answer, name, key):
    service = Service(ANSWERS[answer])
    error = failed(service, name, idempotency_key=key)
    assert len(service.invocations) == 1 and len(service.requests) == 3
    assert all(request.url.path.startswith("/api/strict/v1/") for request in service.requests)
    assert error.operation == name and error.request_id


def test_a_stale_refusal_goes_to_the_caller_who_must_discover_again():
    service = Service(refuse("stale-catalog", 409))

    async def run():
        async with client_for(service) as client:
            await client.discover()
            with pytest.raises(StrictCallError) as caught:
                await client.invoke(READ, {})
            assert caught.value.code == "stale-catalog"
            assert caught.value.classification.retry == "refresh-first"
            assert client.catalog_revision is None
            # A flow of several calls stops here instead of going on with a new catalog.
            with pytest.raises(DiscoveryRequiredError):
                await client.invoke(READ, {})
            assert len(service.requests) == 3
            service.revision, service.answer = OTHER, service.accept
            await client.discover()
            assert await client.invoke(READ, {}) == {"ok": True}
    asyncio.run(run())
    assert [json.loads(request.content)["catalog_revision"] for request in service.invocations] == [REVISION, OTHER]


def test_a_failed_discovery_leaves_no_catalog_bound():
    service = Service()

    async def run():
        async with client_for(service) as client:
            await client.discover()
            service.environment = "other"
            with pytest.raises(ClientIncompatibleError, match="expects environment"):
                await client.discover()
            assert client.catalog_revision is None
    asyncio.run(run())


def test_a_stale_refusal_does_not_drop_a_newer_catalog():
    """Another task discovered again while this call was under way."""
    class Rediscovers(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.method == "POST":
                service.revision = OTHER
                await client.discover()
                return refuse("stale-catalog", 409)(request)
            return service(request)

    service = Service()
    client = StrictVuoroClient(PROFILE, lambda _: "token", transport=Rediscovers())

    async def run():
        async with client:
            await client.discover()
            with pytest.raises(StrictCallError, match="stale-catalog"):
                await client.invoke(READ, {})
            assert client.catalog_revision == OTHER
    asyncio.run(run())


@pytest.mark.parametrize("member", ["revision", "profile"])
def test_a_service_that_changes_during_discovery_is_not_bound(member):
    class Changing(Service):
        def __call__(self, request):
            response = super().__call__(request)
            if request.url.path.endswith("/catalog"):
                body = response.json()
                body[member] = OTHER if member == "revision" else {**DESCRIPTION, "contract_version": "1.0.1"}
                return httpx.Response(200, json=body)
            return response

    async def run():
        async with client_for(Changing()) as client:
            with pytest.raises(ClientIncompatibleError, match="changed during discovery"):
                await client.discover()
            assert client.catalog_revision is None
    asyncio.run(run())


# -- schemas come from the service -------------------------------------------------

LOOP = {"$defs": {"a": {"allOf": [{"$ref": "#/$defs/b"}]}, "b": {"$ref": "#/$defs/a"}}, "$ref": "#/$defs/a"}
UNUSABLE = {
    "unknown type": {"type": "nope"}, "bad pattern": {"properties": {"ok": {"pattern": "("}}},
    "missing local reference": {"$ref": "#/$defs/none"}, "itself": {"$ref": "#"}, "loop": LOOP,
    "nested missing reference": {"properties": {"ok": {"items": {"$ref": "#/$defs/none"}}}},
    "file": {"$ref": "file:///etc/hostname"}, "relative": {"$ref": "other.json"},
    "reference to a bad place": {"$ref": "#/examples/0", "examples": [{"type": "nope"}]},
    "reference to a loop in an example": {"$ref": "#/examples/0", "examples": [{"$ref": "#/examples/0"}]},
}


@pytest.mark.parametrize("member", ["input_schema", "result_schema"])
@pytest.mark.parametrize("name", UNUSABLE)
def test_an_unusable_schema_is_refused_at_discovery(member, name):
    service = Service(operations=[operation(WRITE, "write", "optional", **{member: UNUSABLE[name]})])
    with pytest.raises(ClientIncompatibleError, match=f"the {member} of {WRITE} cannot be used"):
        call(service)
    assert not service.invocations


@pytest.mark.parametrize("member", ["input_schema", "result_schema"])
@pytest.mark.parametrize("checked", [True, False])
def test_a_schema_reference_is_never_fetched(member, checked, monkeypatch):
    """Not at discovery, and not in the call if discovery missed it."""
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_args):
            pass

    if not checked:
        monkeypatch.setattr(strict, "_check_schema", lambda schema: None)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        service = Service(operations=[operation(WRITE, "write", "optional", **{
            member: {"$ref": f"http://127.0.0.1:{server.server_port}/schema"}})])
        with pytest.raises(ClientIncompatibleError if checked else StrictCallError) as caught:
            call(service)
        server.shutdown()
    assert not hits
    if not checked:
        assert caught.value.classification.effect == ("unknown" if service.invocations else "none")
        assert len(service.invocations) == (member == "result_schema")


@pytest.mark.parametrize("name", UNUSABLE)
def test_a_schema_that_fails_after_sending_leaves_the_effect_unknown(name, monkeypatch):
    monkeypatch.setattr(strict, "_check_schema", lambda schema: None)
    service = Service(lambda request: Service.accept(request, result={"ok": ["x"]}), operations=[
        operation(WRITE, "write", "optional", result_schema={"required": ["none"], **UNUSABLE[name]})])
    error = failed(service)
    assert error.classification.effect == "unknown" and len(service.invocations) == 1


def test_ordinary_references_and_recursion_are_accepted():
    tree = {"$defs": {"node": {"$anchor": "node", "type": "object", "properties": {
        "ok": {}, "children": {"type": "array", "items": {"$ref": "#node"}}}}}, "$ref": "#/$defs/node"}
    embedded = {"$defs": {"x": {"$id": "https://example.org/x", "$defs": {"y": {"type": "boolean"}},
                                "properties": {"ok": {"$ref": "#/$defs/y"}}}},
                "allOf": [{"$ref": "https://example.org/x"}, {"$ref": "https://example.org/x"}]}
    for schema in (tree, embedded):
        assert call(Service(operations=[operation(WRITE, "write", "optional", result_schema=schema)])) == {"ok": True}


# -- the credential ----------------------------------------------------------------


@pytest.mark.parametrize("token", ["SECRET\nx", "SECRET\r\nX-Other: 1", "SECR\u00c9T", "SECRET x", " SECRET", "", None])
def test_an_unusable_credential_is_refused_without_repeating_it(token, caplog):
    service = Service()

    async def run():
        async with StrictVuoroClient(PROFILE, lambda _: token, transport=httpx.MockTransport(service)) as client:
            await client.discover()
    with caplog.at_level(0), pytest.raises(VuoroClientError, match="characters a bearer token cannot have") as caught:
        asyncio.run(run())
    assert not service.requests
    assert "SECR" not in "".join(traceback.format_exception(caught.value)) + caplog.text


def chain(error):
    while error is not None:
        yield error
        error = error.__cause__ or error.__context__


@pytest.mark.parametrize("answer", ["read timeout", "refused connection", "lost connection", "redirect", "empty"])
@pytest.mark.parametrize("where", ["discover", "invoke"])
def test_no_error_or_log_holds_the_credential(answer, where, caplog):
    """An httpx error holds its request, and the request holds the token."""
    def fail(request):
        if where == "discover" or request.method == "POST":
            return ANSWERS[answer](request)
        return service(request)

    service = Service()

    async def run():
        async with StrictVuoroClient(PROFILE, lambda _: "SECRET", transport=httpx.MockTransport(fail)) as client:
            await client.discover()
            await client.invoke(WRITE, {"value": 1})
    with caplog.at_level(0), pytest.raises(StrictCallError) as caught:
        asyncio.run(run())
    errors = list(chain(caught.value))
    assert not [error for error in errors if isinstance(error, httpx.HTTPError) or hasattr(error, "request")]
    assert "SECRET" not in "".join(traceback.format_exception(caught.value)) + caplog.text
    assert "SECRET" not in repr([vars(error) for error in errors])


def test_an_unexpected_failure_of_the_transport_is_an_unknown_effect():
    error = failed(Service(boom(ZeroDivisionError("inside the transport"))))
    assert error.classification.effect == "unknown" and error.code is None


# -- what the caller may conclude ----------------------------------------------------

UNKNOWN = ["500", "502", "503", "redirect", "404", "read timeout", "lost connection", "empty"]


@pytest.mark.parametrize("answer", UNKNOWN)
@pytest.mark.parametrize("name,key,retry", [
    (WRITE, None, "reconcile-first"), (WRITE, "key-1", "resend-same-key"), (KEYLESS, None, "reconcile-first"),
    # A key the operation does not honour protects nothing.
    (KEYLESS, "key-1", "reconcile-first"),
])
def test_an_uncertain_write_is_never_called_safe_to_retry(answer, name, key, retry):
    found = failed(Service(ANSWERS[answer]), name, idempotency_key=key).classification
    assert (found.category, found.effect, found.retry) == ("unknown-effect", "unknown", retry)


@pytest.mark.parametrize("answer,category,retry", [
    ("refused connection", "unavailable", "retry-later"), ("connect timeout", "unavailable", "retry-later"),
    ("429", "limit", "retry-later"), ("stale", "stale-revision", "refresh-first"),
    ("426", "unsupported", "do-not-retry"),
])
def test_a_write_that_did_not_happen_says_so(answer, category, retry):
    found = failed(Service(ANSWERS[answer])).classification
    assert (found.category, found.effect, found.retry) == (category, "none", retry)


@pytest.mark.parametrize("answer", ["502", "read timeout", "404"])
def test_a_missing_answer_to_a_read_is_unavailable_and_not_absence(answer):
    found = failed(Service(ANSWERS[answer]), READ).classification
    assert (found.category, found.effect) == ("unavailable", "none")


@pytest.mark.parametrize("changes", [
    {"status": "scheduled"}, {"status": "rejected"}, {"note": "x"}, {"request_id": "other"},
    {"operation": READ}, {"catalog_revision": OTHER}, {"result": {"ok": 2**53}}, {"result": {}}, {"result": None},
    {"schema_version": "invocation-result/v1"},
])
def test_a_success_the_client_cannot_verify_is_an_unknown_effect(changes):
    error = failed(Service(lambda request: Service.accept(request, **changes)))
    assert error.code is None and error.classification.effect == "unknown"


def test_a_refusal_of_another_request_proves_nothing():
    for code, status in (("item-not-found", 404), ("authority-required", 403), ("identity-required", 401)):
        assert failed(Service(refuse(code, status, request_id="other"))).classification.effect == "unknown"
    assert failed(Service(refuse("item-not-found", 404, request_id=None))).classification.effect == "none"


def test_a_slow_answer_ends_at_the_deadline_with_an_unknown_effect():
    class Slow(httpx.AsyncBaseTransport):
        calls = 0

        async def handle_async_request(self, request):
            if request.method == "POST":
                Slow.calls += 1
                await asyncio.sleep(30)
            return Service()(request)

    async def run():
        async with StrictVuoroClient(PROFILE, lambda _: "token", transport=Slow()) as client:
            await client.discover()
            with pytest.raises(StrictCallError) as caught:
                await client.invoke(WRITE, {}, deadline_seconds=0.05)
            return caught.value.classification
    assert asyncio.run(run()).effect == "unknown" and Slow.calls == 1


@pytest.mark.parametrize("response,reason", [
    (lambda: httpx.Response(200, content=b" " * (4 * 1024 * 1024 + 1)), "larger"),
    (lambda: httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=b"\x1f\x8b"), "compressed"),
])
def test_an_answer_is_read_only_within_its_bounds(response, reason):
    def raw(request):
        answer = response()
        return httpx.Response(200, headers=answer.headers, stream=httpx.ByteStream(
            b" " * (4 * 1024 * 1024 + 1) if reason == "larger" else b"\x1f\x8b"))
    with pytest.raises(StrictCallError, match=reason):
        call(Service(raw))


@pytest.mark.parametrize("name,arguments,options,code", [
    ("demo.item.gone-v1", {}, {}, "unknown-operation"),
    (WRITE, {"value": "typed-by-caller"}, {}, "schema-validation-failed"),
    (WRITE, {"value": 1, "big": 2**53}, {}, "invalid-invocation-envelope"),
    (WRITE, {}, {"request_id": "two words"}, "invalid-invocation-envelope"),
])
def test_a_call_the_catalog_or_contract_refuses_is_not_sent(name, arguments, options, code):
    service = Service()
    error = failed(service, name, arguments or {"value": 1}, **options)
    assert error.code == code and error.classification.effect == "none" and not service.invocations
    assert "typed-by-caller" not in str(error)


@pytest.mark.parametrize("schema", [
    {"properties": {"value": False}}, {"patternProperties": {"^v": False}}, {"allOf": [False]},
    {"if": True, "then": False},
])
def test_a_value_refused_by_a_false_schema_is_not_sent(schema):
    """Such a schema rejects without naming a rule."""
    service = Service(operations=[operation(WRITE, "write", "optional", input_schema=schema)])
    error = failed(service, WRITE, {"value": 1})
    assert error.code == "schema-validation-failed" and error.classification.effect == "none"
    assert not service.invocations


def test_an_unsupported_schema_feature_is_refused_before_sending():
    service = Service(operations=[operation(WRITE, "write", "optional",
                                            required_client_schema_features=["wake-v1"])])
    with pytest.raises(ClientIncompatibleError, match="wake-v1"):
        call(service)
    assert not service.invocations


# -- selection ---------------------------------------------------------------------------


def document(**changes):
    return {"schema_version": "vuoro-client-profile/v2", "transport": "strict-transport/v1", "id": "dev",
            "revision": 1, "source_environment_id": "dev", "credential_ref": "file:/credential",
            "required_authorities": ["work:read"], "production_endpoint_denied": False,
            "target": {"environment_id": "dev", "environment_class": "development",
                       "endpoint": "https://vuoro.example"}, **changes}


def test_a_profile_document_selects_exactly_one_transport(tmp_path):
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(document()))
    assert load_strict_profile(path) == PROFILE
    with pytest.raises(ProfileError):
        load_profile(path)
    old = document(schema_version="vuoro-client-profile/v1")
    for wrong in (old, {k: v for k, v in old.items() if k != "transport"}, document(transport="v1"),
                  {k: v for k, v in document().items() if k != "transport"}):
        path.write_text(json.dumps(wrong))
        with pytest.raises(ProfileError):
            load_strict_profile(path)


def test_neither_client_accepts_the_profile_of_the_other():
    with pytest.raises(AttributeError):
        AsyncVuoroClient(PROFILE, lambda _: "token")
    with pytest.raises(TypeError):
        StrictVuoroClient(PROFILE.target, lambda _: "token")


def test_the_default_client_needs_neither_the_extra_nor_the_strict_module():
    program = ("import sys\nsys.modules['vuoro_contracts'] = None\nimport vuoro_client\n"
               "assert 'vuoro_client.strict' not in sys.modules\n"
               "try:\n    import vuoro_client.strict\n"
               "except ImportError as error:\n    assert 'vuoro-client[strict]' in str(error)\n"
               "else:\n    raise SystemExit('imported')")
    subprocess.run([sys.executable, "-c", program], check=True)


def test_the_strict_module_names_no_v1_route():
    source = Path(sys.modules[StrictVuoroClient.__module__].__file__).read_text()
    texts = [node.value for node in ast.walk(ast.parse(source))
             if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    assert not [text for text in texts if text.startswith("/api/")]
    assert {item["path"] for item in strict_contract().manifest["operations"].values()} == {
        f"/api/strict/v1/{name}" for name in ("handshake", "catalog", "invoke")}


def test_the_contract_data_is_the_generated_sdk_data():
    repository = Path(__file__).resolve().parents[3]
    generated, = (repository / "packages/vuoro-service/generated/clients/python").glob("*_client/data")
    carried = Path(sys.modules[StrictVuoroClient.__module__].__file__).with_name("strict_contract")
    files = {path.relative_to(generated) for path in generated.rglob("*") if path.is_file()}
    assert files == {path.relative_to(carried) for path in carried.rglob("*") if path.is_file()}
    assert all((generated / name).read_bytes() == (carried / name).read_bytes() for name in files)
