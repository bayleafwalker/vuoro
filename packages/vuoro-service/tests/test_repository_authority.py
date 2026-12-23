"""Repository grants name an issued authority, never a name that can move."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry
from vuoro_service.composition import (
    CompositionError,
    _load_work_resource_observation_authorizer,
    _repository_authorities_for_composition,
    create_composed_app,
    load_identities,
    load_repository_authorities,
)
from vuoro_service.contracts import OperationDefinition
from vuoro_service.identity import Identity, StaticBearerIdentityResolver
from vuoro_service.repository_authority import RepositoryAuthorities, RepositoryAuthorityError

A = "aaaaaaaa-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
UNISSUED = "33333333-3333-4333-8333-333333333333"
TOKEN_A, TOKEN_B = "a" * 40, "b" * 40


def _map(*rows):
    return {
        "schema_version": "vuoro-repository-authorities/v1",
        "environment": "test",
        "repositories": [
            {"authority_repo_uuid": uuid, "owner_repo_id": owner, "names": list(names)}
            for uuid, owner, names in rows
        ],
    }


TWO = _map((A, "repo-a", ["repo-a"]), (B, "repo-b", ["repo-b"]))


def _registry(tmp_path, grant_a, authorities, *, field="repository_authorities"):
    path = tmp_path / "identities.json"
    base = {"environment": "test", "authorities": ["work:read"]}
    path.write_text(json.dumps({"schema_version": "vuoro-identities/v1", "identities": {
        TOKEN_A: {**base, "actor": "a", "principal_id": "op:a:0", field: grant_a},
        TOKEN_B: {**base, "actor": "b", "principal_id": "op:b:0", "repository_authorities": [B]},
    }}))
    return load_identities(path, environment="test", repository_authorities=authorities)


def _schema(model):
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **model.model_json_schema()}


class _Empty(BaseModel):
    pass


class _Scope(BaseModel):
    repo_id: str | None
    authority: str | None


def _client(tmp_path, document=TWO, grant_a=(A,)):
    authorities = RepositoryAuthorities.from_dict(document, environment="test")
    calls = []

    def handler(_arguments, context):
        calls.append(context)
        return {"repo_id": context.repo_id, "authority": context.authority_repo_uuid}

    registry = CatalogRegistry()
    for name, scoped in (("work.read.scoped", True), ("work.project.all", False)):
        registry.register(OperationDefinition(
            name=name, owning_domain="work", execution_semantics="read",
            required_authority="work:read", idempotency="not-allowed", repo_scoped=scoped,
            input_schema=_schema(_Empty), result_schema=_schema(_Scope),
        ), handler)
    app = create_app(
        settings=ServiceSettings(environment_name="test"), registry=registry,
        identity_resolver=_registry(tmp_path, list(grant_a), authorities),
        repository_authorities=authorities,
    )
    client = TestClient(app)

    def invoke(token, repo_id, operation="work.read.scoped"):
        body = {"request_id": "r", "operation": operation, "arguments": {}}
        if repo_id is not None:
            body["repo_id"] = repo_id
        return client.post("/api/invoke/v1", json=body, headers={
            "Authorization": f"Bearer {token}", "X-Vuoro-Client-Protocol": "1"})

    invoke.calls = calls
    return invoke


def test_each_principal_reaches_only_its_issued_repository(tmp_path) -> None:
    invoke = _client(tmp_path)
    for reference in ("repo-a", A):
        response = invoke(TOKEN_A, reference)
        assert response.json()["result"] == {"repo_id": "repo-a", "authority": A}
    assert invoke(TOKEN_B, "repo-b").json()["result"]["repo_id"] == "repo-b"

    before = len(invoke.calls)
    refusals = [invoke(TOKEN_A, ref) for ref in ("repo-b", B, "nowhere", UNISSUED, "*", A.upper(), "repo-a ")]
    # A foreign repository and a nonexistent one must look identical.
    assert {(r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]) for r in refusals} == {
        (403, "repo-unauthorized", "identity is not authorized for this repo_id")
    }
    assert invoke(TOKEN_A, None).json()["error"]["code"] == "repo-id-required"
    assert len(invoke.calls) == before


def test_rename_keeps_grant_and_rows_and_the_storage_key_routes_nowhere(tmp_path) -> None:
    renamed = _map((A, "repo-a", ["new-name"]), (B, "key-b", ["repo-b"]))
    invoke = _client(tmp_path, renamed)

    assert invoke(TOKEN_A, "new-name").json()["result"] == {"repo_id": "repo-a", "authority": A}
    # The result's repo_id is the storage key. Sent back, it is refused; it never
    # reaches another repository, because no map can give it to one as a name.
    for token, key in ((TOKEN_A, "repo-a"), (TOKEN_B, "repo-a"), (TOKEN_B, "key-b")):
        assert invoke(token, key).status_code == 403
    for names in (["new-name"], []):
        with pytest.raises(RepositoryAuthorityError, match="another authority's name or UUID"):
            RepositoryAuthorities.from_dict(
                _map((A, "repo-a", names), (B, "key-b", ["repo-a"])), environment="test")


@pytest.mark.parametrize("rows", [
    [(A, B, ["repo-a"]), (B, "key-b", ["repo-b"])],
    [(B, "key-b", ["repo-b"]), (A, B, ["repo-a"])],
    [(A, B, ["repo-a"]), (B, A, ["repo-b"])],
    [(A, "key-a", [B]), (B, "key-b", ["repo-b"])],
    [(A, "key-a", [B.upper()]), (B, "key-b", ["repo-b"])],
])
def test_no_storage_key_or_name_may_be_another_authoritys_uuid(rows) -> None:
    with pytest.raises(RepositoryAuthorityError, match="UUID"):
        RepositoryAuthorities.from_dict(_map(*rows), environment="test")


def test_a_storage_key_may_route_to_its_own_authority() -> None:
    # A deployment may use the UUID itself as the key, or keep the old name as an alias.
    for key, names in ((A, ["repo-a"]), ("repo-a", ["new-name", "repo-a"])):
        authorities = RepositoryAuthorities.from_dict(
            _map((A, key, names), (B, "key-b", ["repo-b"])), environment="test")
        assert authorities.route(key).authority_repo_uuid == A


def test_a_freed_name_that_is_no_storage_key_can_move_and_carries_no_grant(tmp_path) -> None:
    invoke = _client(tmp_path, _map((A, "key-a", ["new-name"]), (B, "key-b", ["old-name"])))
    assert invoke(TOKEN_B, "old-name").json()["result"] == {"repo_id": "key-b", "authority": B}
    assert invoke(TOKEN_A, "old-name").status_code == 403


def test_unscoped_operation_never_receives_an_unchecked_repository(tmp_path) -> None:
    invoke = _client(tmp_path)
    response = invoke(TOKEN_A, "repo-b", operation="work.project.all")
    assert response.json()["result"] == {"repo_id": None, "authority": None}


def test_unscoped_operation_drops_repository_without_an_authority_map() -> None:
    seen = []
    registry = CatalogRegistry()
    registry.register(OperationDefinition(
        name="audit.stream.read", owning_domain="audit", execution_semantics="read",
        required_authority=None, idempotency="not-allowed",
        input_schema=_schema(_Empty), result_schema=_schema(_Empty),
    ), lambda _arguments, context: seen.append(context.repo_id) or {})
    client = TestClient(create_app(
        settings=ServiceSettings(environment_name="test"), registry=registry,
        identity_resolver=StaticBearerIdentityResolver({"t": Identity(actor="a", environment="test")}),
    ))
    response = client.post("/api/invoke/v1", headers={
        "Authorization": "Bearer t", "X-Vuoro-Client-Protocol": "1"}, json={
        "request_id": "r", "operation": "audit.stream.read", "arguments": {}, "repo_id": "foreign"})
    assert response.status_code == 200
    assert seen == [None]


@pytest.mark.parametrize("grant", [["*"], ["repo-a"], [UNISSUED], [A.upper()], [1], []])
def test_registry_refuses_grants_that_are_not_issued_authorities(tmp_path, grant) -> None:
    with pytest.raises(CompositionError, match="identity registry"):
        _client(tmp_path, grant_a=grant)


def test_registry_cannot_mix_name_grants_with_an_authority_map(tmp_path) -> None:
    authorities = RepositoryAuthorities.from_dict(TWO, environment="test")
    with pytest.raises(CompositionError, match="unsupported identity fields"):
        _registry(tmp_path, ["repo-a"], authorities, field="repo_ids")
    with pytest.raises(CompositionError, match="unsupported identity fields"):
        _registry(tmp_path, [A], None)


def _broken(change):
    document = deepcopy(TWO)
    change(document)
    return document


@pytest.mark.parametrize("document", [
    _broken(lambda d: d.update(schema_version="vuoro-repository-authorities/v2")),
    _broken(lambda d: d.update(environment="other")),
    _broken(lambda d: d.update(repositories=[])),
    _broken(lambda d: d.update(extra=1)),
    _broken(lambda d: d["repositories"][0].update(extra=1)),
    _broken(lambda d: d["repositories"][1].update(authority_repo_uuid=A)),
    _broken(lambda d: d["repositories"][1].update(owner_repo_id="repo-a")),
    _broken(lambda d: d["repositories"][1].update(names=["repo-a"])),
    _broken(lambda d: d["repositories"][0].update(names="repo-a")),
    _broken(lambda d: d["repositories"][0].update(names=["repo-a", "repo-a"])),
    _broken(lambda d: d["repositories"][0].update(names=[B])),
    _broken(lambda d: d["repositories"][0].update(names=["*"])),
    _broken(lambda d: d["repositories"][0].update(authority_repo_uuid=A.replace("-", ""))),
    None,
])
def test_ambiguous_or_foreign_maps_are_refused(document) -> None:
    with pytest.raises(RepositoryAuthorityError):
        RepositoryAuthorities.from_dict(document, environment="test")


def test_mounted_map_refuses_duplicate_keys_and_bad_files(tmp_path) -> None:
    path = tmp_path / "map.json"
    for text in ("{", '{"environment": "test", "environment": "test"}', "[]"):
        path.write_text(text)
        with pytest.raises(CompositionError, match="repository authorities"):
            load_repository_authorities(path, environment="test")
    with pytest.raises(CompositionError, match="cannot load"):
        load_repository_authorities(tmp_path / "absent.json", environment="test")
    path.write_text(json.dumps(TWO))
    assert load_repository_authorities(path, environment="test").route(A).owner_repo_id == "repo-a"


def test_composition_loads_the_map_only_for_operator_issued_identities(tmp_path) -> None:
    path = tmp_path / "map.json"
    path.write_text(json.dumps(TWO))
    environ = {"VUORO_REPOSITORY_AUTHORITIES_FILE": str(path)}
    def compose(environ, gateway=False):
        return _repository_authorities_for_composition(
            environ, environment="test", gateway_key_configured=gateway)

    assert compose(environ).route("repo-b").authority_repo_uuid == B
    assert compose({}) is None and compose({}, gateway=True) is None
    with pytest.raises(CompositionError, match="gateway assertion"):
        compose(environ, gateway=True)
    for value in ("map.json", ""):
        with pytest.raises(CompositionError, match="absolute path"):
            compose({"VUORO_REPOSITORY_AUTHORITIES_FILE": value})


def test_retired_row_routes_no_name_and_still_reserves_its_uuid_and_rows() -> None:
    retired = (A, "repo-a", [])
    authorities = RepositoryAuthorities.from_dict(
        _map(retired, (B, "repo-b", ["repo-b"])), environment="test")
    assert authorities.route("repo-a") is None
    for reuse in ((A, "other", ["x"]), (B, "repo-a", ["x"])):
        with pytest.raises(RepositoryAuthorityError, match="unique"):
            RepositoryAuthorities.from_dict(_map(retired, reuse), environment="test")


@pytest.mark.parametrize("authority,grants,accepted", [
    ("audit.observation.read", [A], False),
    ("audit.observation.read", [A, B], True),
    ("audit.observation.submit", [A], True),
])
def test_audit_reads_need_every_issued_authority(tmp_path, authority, grants, accepted) -> None:
    # The second repository is retired; its receipts are still in the ledger.
    authorities = RepositoryAuthorities.from_dict(
        _map((A, "repo-a", ["repo-a"]), (B, "repo-b", [])), environment="test")
    path = tmp_path / "identities.json"
    path.write_text(json.dumps({"schema_version": "vuoro-identities/v1", "identities": {TOKEN_A: {
        "environment": "test", "authorities": ["work:read", authority], "actor": "a",
        "principal_id": "op:a:0", "repository_authorities": grants}}}))
    if accepted:
        load_identities(path, environment="test", repository_authorities=authorities)
    else:
        with pytest.raises(CompositionError, match="every issued repository authority"):
            load_identities(path, environment="test", repository_authorities=authorities)


def test_observer_policy_must_name_issued_storage_keys(tmp_path) -> None:
    authorities = RepositoryAuthorities.from_dict(
        _map((A, "key-a", ["repo-a"])), environment="test")
    path = tmp_path / "observers.json"
    for key, accepted in (("key-a", True), ("repo-a", False), (A, False)):
        path.write_text(json.dumps({"schema_version": "vuoro-work-resource-observers/v1",
                                    "grants": [{"actor": "a", "repo_ids": [key]}]}))
        if accepted:
            _load_work_resource_observation_authorizer(path, repository_authorities=authorities)
        else:
            with pytest.raises(CompositionError, match="not issued"):
                _load_work_resource_observation_authorizer(path, repository_authorities=authorities)


def test_composition_wires_the_map_into_the_gateway_and_observer_checks(tmp_path, monkeypatch) -> None:
    from vuoro_service import composition

    monkeypatch.setattr(composition.CompositionManifest, "load", lambda _path: object())
    monkeypatch.setattr(composition, "verify_adapter_artifacts", lambda *_: None)
    monkeypatch.setattr(composition, "verify_installed_composition", lambda *_: None)
    authorities, observers = tmp_path / "map.json", tmp_path / "observers.json"
    authorities.write_text(json.dumps(TWO))
    observers.write_text(json.dumps({"schema_version": "vuoro-work-resource-observers/v1",
                                     "grants": [{"actor": "a", "repo_ids": ["unissued"]}]}))
    environ = {
        "VUORO_ENVIRONMENT_NAME": "test", "VUORO_ENVIRONMENT_CLASS": "development",
        "VUORO_COMPOSITION_MANIFEST": "unused", "VUORO_ADAPTER_WHEEL_DIR": "unused",
        "VUORO_INSTALLED_COMPOSITION_PATH": "unused",
        "VUORO_WORK_RESOURCE_OBSERVERS_FILE": str(observers),
        "VUORO_REPOSITORY_AUTHORITIES_FILE": str(authorities),
    }
    with pytest.raises(CompositionError, match="observation policy names a storage key"):
        create_composed_app(environ=environ)
    with pytest.raises(CompositionError, match="gateway assertion identity mode"):
        create_composed_app(environ={**environ, "VUORO_GATEWAY_PUBLIC_KEY_FILE": "/unused"})
