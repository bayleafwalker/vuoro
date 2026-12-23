"""Shared references, error classification and semantic digests (Python side).

packages/vuoro-contracts/domain_tests runs the same vectors in TypeScript and
checks them against the TypeSpec source and the pinned Sprintctl release.
"""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import httpx
import pytest

from vuoro_client import AsyncVuoroClient, Profile
from vuoro_client.errors import InvocationRejectedError
from vuoro_contracts import (
    DIALECT, ContractError, bind_semantics, canonical_json, check_attempt, check_continuation,
    check_domain_value, check_reference, classify_error, parse_json, semantic_sha256, verify_binding,
)
from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry, OperationRejectedError
from vuoro_service.contracts import OperationDefinition
from vuoro_service.identity import Identity

VECTORS = Path(__file__).resolve().parents[1] / "packages/vuoro-contracts/vectors"
SEMANTICS = json.loads((VECTORS / "semantics.json").read_text())
VALUES = json.loads((VECTORS / "domain-values.json").read_text())
ERRORS = json.loads((VECTORS / "errors.json").read_text())
DIGESTS = {item["name"]: item["semantic_sha256"] for item in SEMANTICS["valid"]}

ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
SCOPE = {"workspace_id": ULID, "authority_repo_uuid": "7155f083-7902-4522-88fa-ac0a3703ece3"}
OTHER_REPOSITORY = {**SCOPE, "authority_repo_uuid": "0b0e6f6e-1b1c-4a53-9d0c-6b7a3f1f2c11"}
OTHER_TENANT = {**SCOPE, "workspace_id": "01BX5ZZKBKACTAV9WEVGEMMVRZ"}


def named(items):
    return pytest.mark.parametrize("vector", items, ids=lambda item: item["name"])


def work(scope=SCOPE, item=2735):
    return {"kind": "work-item", "scope": scope, "work_item_id": item}


def run(last, scope=SCOPE):
    return {"kind": "run", "scope": scope, "run_id": "run_" + ULID[:-1] + last}


def attempt(last, harness, predecessor=None, **changes):
    return {"work": work(), "run": run(last), "harness_id": harness, "predecessor": predecessor, **changes}


@named(VALUES)
def test_domain_value(vector):
    if vector["valid"]:
        assert check_domain_value(vector["type"], vector["value"]) is vector["value"]
    else:
        with pytest.raises(ContractError):
            check_domain_value(vector["type"], vector["value"])


@pytest.mark.parametrize("scope", [OTHER_REPOSITORY, OTHER_TENANT, {**SCOPE, "workspace_id": None}])
def test_equal_local_ids_in_another_repository_or_tenant_are_refused(scope):
    assert check_reference(work(), kind="work-item", scope=SCOPE) == work()
    with pytest.raises(ContractError, match="reference_scope"):
        check_reference(work(scope), kind="work-item", scope=SCOPE)


def test_a_reference_of_another_kind_is_refused():
    with pytest.raises(ContractError, match="reference_kind"):
        check_reference(run("A"), kind="work-item", scope=SCOPE)


def test_continuation_across_providers_keeps_the_work_and_changes_the_run():
    first = attempt("A", "claude-code")
    assert check_continuation(first, attempt("B", "codex", run("A")), scope=SCOPE)["work"] == first["work"]


@pytest.mark.parametrize("following", [
    attempt("B", "codex", run("A"), work=work(item=2736)),
    attempt("A", "codex", run("A")),
    attempt("A", "codex"),
    attempt("B", "codex"),
    attempt("B", "codex", run("C")),
    attempt("B", "codex", run("A", OTHER_REPOSITORY)),
    attempt("B", "codex", run("A"), work=work(OTHER_TENANT)),
    attempt("B", "codex", run("A"), run={"kind": "run", "scope": SCOPE, "run_id": "req_" + ULID}),
], ids=["other-work", "self", "same-run", "no-predecessor", "other-predecessor",
        "other-repository", "other-tenant", "request-id-as-run"])
def test_a_continuation_that_changes_identity_is_refused(following):
    with pytest.raises(ContractError):
        check_continuation(attempt("A", "claude-code"), following, scope=SCOPE)


def test_a_continuation_cannot_return_to_the_run_before():
    second = attempt("B", "codex", run("A"))
    assert check_continuation(second, attempt("C", "claude-code", run("B")), scope=SCOPE)
    with pytest.raises(ContractError, match="continuation"):
        check_continuation(second, attempt("A", "claude-code", run("B")), scope=SCOPE)


@pytest.mark.parametrize("kind", ["sprintctl-event", "sprintctl-record", "auditctl-event"])
def test_an_event_of_another_owner_is_refused(kind):
    ids = {"sprintctl-event": 42, "sprintctl-record": SCOPE["authority_repo_uuid"], "auditctl-event": "ad:" + ULID}
    for other, event_id in ids.items():
        value = {"kind": other, "scope": SCOPE, "event_id": event_id}
        if other == kind:
            assert check_reference(value, kind=kind, scope=SCOPE) == value
        else:
            with pytest.raises(ContractError, match="reference_kind"):
                check_reference(value, kind=kind, scope=SCOPE)


def test_attempt_cannot_mix_scopes():
    with pytest.raises(ContractError):
        check_attempt(attempt("A", "codex", run=run("A", OTHER_REPOSITORY)), scope=SCOPE)


@named(ERRORS)
def test_error_classification(vector):
    result = classify_error(vector["code"], vector["http_status"], read_only=vector["read_only"],
                            idempotency_key=vector["idempotency_key"], sent=vector["sent"])
    assert (result.category, result.effect, result.retry) == (
        vector["category"], vector["effect"], vector["retry"])
    assert result.code == vector.get("reported_code", vector["code"])


def test_an_uncertain_effect_is_never_simply_retried_and_an_outage_is_never_absence():
    codes = [None, "transport-error", "brand-new-code", "work-not-found", "postgres-runtime-unavailable",
             "operation-handler-failed", "reservation-receipt-unavailable", "rate-limit-exceeded"]
    for code in codes:
        for status in [None, *range(200, 600)]:
            for keyed in (False, True):
                result = classify_error(code, status, read_only=False, idempotency_key=keyed)
                if result.effect == "unknown":
                    assert result.retry == ("resend-same-key" if keyed else "reconcile-first")
                if status is None or status >= 500:
                    assert result.category != "not-found" or code == "work-not-found"


@pytest.mark.parametrize("semantics,failure,expected", [
    ("write", RuntimeError("password=hunter2"), ("operation-handler-failed", "unknown-effect", "resend-same-key")),
    ("write", OperationRejectedError("revision-conflict", "stale"), ("revision-conflict", "stale-revision", "refresh-first")),
    ("read", OperationRejectedError("postgres-runtime-unavailable", "down", http_status=503),
     ("postgres-runtime-unavailable", "unavailable", "retry-later")),
    ("read", OperationRejectedError("work-not-found", "none", http_status=404),
     ("work-not-found", "not-found", "do-not-retry")),
])
def test_service_failure_reaches_the_client_and_classifies(semantics, failure, expected):
    keyed = semantics == "write"
    registry = CatalogRegistry()

    def handler(_arguments, _context):
        raise failure

    registry.register(OperationDefinition(
        name="work.example.run", owning_domain="work", execution_semantics=semantics,
        idempotency="required" if keyed else "not-allowed",
        input_schema={"$schema": DIALECT, "type": "object", "additionalProperties": False},
        result_schema={"$schema": DIALECT, "type": "object"}), handler)
    app = create_app(
        settings=ServiceSettings(environment_name="dev", environment_class="development"), registry=registry,
        identity_resolver=lambda _request: Identity(actor="a", environment="dev", authorities=frozenset()))

    async def call():
        async with AsyncVuoroClient(
            Profile("dev", "https://vuoro.example", "file:/credential", "dev"), lambda _reference: "token",
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        ) as client:
            await client.invoke("work.example.run", {}, idempotency_key="key-12345" if keyed else None)

    with pytest.raises(InvocationRejectedError) as caught:
        asyncio.run(call())
    assert "hunter2" not in str(caught.value)
    result = classify_error(caught.value.code, caught.value.status_code,
                            read_only=not keyed, idempotency_key=keyed)
    assert (result.code, result.category, result.retry) == expected


@named(SEMANTICS["valid"])
def test_semantic_golden_vector(vector):
    original = vector["original"].encode("utf-8")
    assert canonical_json(parse_json(original, max_bytes=4096)) == vector["canonical"].encode("utf-8")
    binding = bind_semantics(vector["domain"], original)
    assert binding["semantic_sha256"] == vector["semantic_sha256"]
    assert verify_binding(binding, domain=vector["domain"]) == original


def test_only_spelling_shares_a_digest():
    same = {frozenset(group) for group in SEMANTICS["same_meaning"]}
    for left in DIGESTS:
        for right in DIGESTS:
            if left != right:
                assert (DIGESTS[left] == DIGESTS[right]) == (frozenset((left, right)) in same), (left, right)


@named(SEMANTICS["invalid"])
def test_ambiguous_json_has_no_semantic_digest(vector):
    with pytest.raises(ContractError):
        bind_semantics("example.item/v1", base64.b64decode(vector["original_base64"]))


@pytest.mark.parametrize("domain", SEMANTICS["invalid_domains"])
def test_unversioned_or_ambiguous_domain_is_refused(domain):
    with pytest.raises(ContractError):
        semantic_sha256(domain, {})


@pytest.mark.parametrize("change", ["meaning", "spelling", "domain", "digest", "encoding", "extra"])
def test_a_changed_binding_is_refused(change):
    original = b'{ "action": "approve", "item": 7 }'
    binding = bind_semantics("example.item/v1", original)
    assert verify_binding(binding, domain="example.item/v1") == original
    changed = deepcopy(binding)
    if change in ("meaning", "spelling"):
        other = original.replace(b"approve", b"decline") if change == "meaning" else original.replace(b" ", b"")
        changed["original"] = base64.b64encode(other).decode()
        if change == "meaning":
            changed["original_sha256"] = sha256(other).hexdigest()
    elif change == "domain":
        changed["domain"] = "example.item/v2"
    elif change == "digest":
        changed["semantic_sha256"] = "0" * 64
    elif change == "encoding":
        changed["original"] = "%%%"
    else:
        changed["note"] = "x"
    with pytest.raises(ContractError):
        verify_binding(changed, domain="example.item/v1")


def test_a_valid_binding_for_another_domain_is_refused():
    with pytest.raises(ContractError, match="binding"):
        verify_binding(bind_semantics("example.item/v1", b"{}"), domain="example.other/v1")


def test_refusals_never_repeat_the_input():
    secret = "hunter2-secret"
    calls = [
        lambda: check_domain_value("RunId", secret),
        lambda: check_reference({"kind": secret, "scope": SCOPE}, kind="run", scope=SCOPE),
        lambda: check_reference({**run("A"), "scope": {**SCOPE, secret: 1}}, kind="run", scope=SCOPE),
        lambda: bind_semantics("example.item/v1", b'{"' + secret.encode() + b'":1.5}'),
        lambda: semantic_sha256(secret, {}),
    ]
    for call in calls:
        with pytest.raises(ContractError) as caught:
            call()
        error = caught.value
        assert secret not in f"{error!s}{error!r}{error.path}"
        assert error.__cause__ is None and (error.__context__ is None or error.__suppress_context__)
