"""Each hosted-identity case has one named HTTP result, before any owner call.

The table in docs/architecture/grant-and-identity-enforcement.md. Mechanism
detail stays in test_gateway_identity.py and test_replay_protection.py.
"""
from datetime import UTC, datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest

from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry, SCHEMA_DIALECT
from vuoro_service.contracts import DomainCompatibility, OperationDefinition

from test_gateway_identity import ENVIRONMENT, REQUEST_ID, _key_file, _resolver, _token


@pytest.fixture
def shell(tmp_path):
    path, private = _key_file(tmp_path)
    schema = {"$schema": SCHEMA_DIALECT, "type": "object"}
    reached = []
    registry = CatalogRegistry()
    registry.register(OperationDefinition(name="work.public.list-v1", owning_domain="work", input_schema=schema,
        result_schema=schema, required_authority="work:read", execution_semantics="read",
        idempotency="not-allowed", repo_scoped=True),
        lambda arguments, context: reached.append(context.identity) or {})
    app = create_app(settings=ServiceSettings(environment_name=ENVIRONMENT, environment_class="development",
        compatibility_state="compatible", domains={"work": DomainCompatibility(api_version="work/v1",
            schema_version="work-schema/1", state="compatible")}),
        registry=registry, identity_resolver=_resolver(path))
    with TestClient(app) as client:
        def present(token, repo_id="repo-a"):
            response = client.post("/api/invoke/v1", headers={"X-Vuoro-Identity": token,
                "X-Request-Id": REQUEST_ID, "X-Vuoro-Client-Protocol": "1"}, json={
                "schema_version": "invocation/v1", "request_id": REQUEST_ID, "repo_id": repo_id,
                "operation": "work.public.list-v1", "arguments": {}})
            return response.status_code, (response.json()["error"] or {}).get("code")
        yield present, private, reached


NOW = datetime.now(UTC).timestamp


@pytest.mark.parametrize("claims", [
    {"iss": "another-issuer"},
    {"aud": "another-service"},
    {"workspace_id": "01K99999999999999999999999"},
    {"sub": "github:999"},
    {"principal_epoch": None},
    {"request_id": "another-request"},
], ids=lambda claims: next(iter(claims)))
def test_spoofed_claims_are_identity_required(shell, claims):
    present, private, reached = shell
    assert present(_token(private, **claims)) == (401, "identity-required")
    assert reached == []


def test_forged_signature_and_expiry_are_identity_required(shell):
    present, private, reached = shell
    assert present(_token(Ed25519PrivateKey.generate())) == (401, "identity-required")
    now = NOW()
    assert present(_token(private, iat=now - 40, nbf=now - 41, exp=now - 10)) == (401, "identity-required")
    assert reached == []


def test_scope_and_authority_spoofing_have_their_own_results(shell):
    present, private, reached = shell
    assert present(_token(private), repo_id="repo-b") == (403, "repo-unauthorized")
    assert present(_token(private, jti="no-read", authorities=["work:write"])) == (403, "authority-required")
    assert reached == []


def test_a_copied_assertion_is_spent_by_whoever_presents_it_first(shell):
    """The residual: the verifier cannot tell the thief from the holder."""
    present, private, reached = shell
    token = _token(private)
    assert present(token) == (200, None)
    assert present(token) == (401, "identity-replayed")
    assert len(reached) == 1


def test_reported_runtime_claims_do_not_reach_the_identity(shell):
    """Extra signed claims about a model or runtime are neither refused nor
    passed on: nothing downstream can mistake them for attestation."""
    present, private, reached = shell
    assert present(_token(private, jti="plain")) == (200, None)
    assert present(_token(private, jti="labelled", model="some-model", runtime_attested=True,
                          attestation="trust-me")) == (200, None)
    plain, labelled = ({**vars(identity), "expires_at": None} for identity in reached)
    assert plain == labelled
    assert not [name for name in labelled if any(word in name for word in ("model", "runtime", "attest"))]
