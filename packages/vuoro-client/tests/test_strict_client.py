"""The strict client sends one request per call and never hides what is not known."""
from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from vuoro_client import (AsyncVuoroClient, ClientIncompatibleError, Profile, ProfileError, StrictProfile,
                          load_profile, load_strict_profile)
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
    assert request.headers["authorization"] == "Bearer token"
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
    assert failed(Service(refuse("item-not-found", 404, request_id="other"))).classification.effect == "unknown"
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
