"""One-use credentials and the two routes: nothing made for one works on the other.

The verifier and its nonce store are the real ones, and the tests read the store:
a refusal by the catalog guard must leave a credential unused.
"""
from __future__ import annotations

import json

import pytest

from strict_shell import INVOKE, Shell, definition
from test_replay_protection import (ENVIRONMENT, KEY, REQUEST_ID, _key_file, _resolver, _token)
from vuoro_service.edge_proof import PROOF_HEADER, EdgeProofVerifier, mint_edge_proof
from vuoro_service.replay import ReplayCache

V1 = "/api/invoke/v1"
NAME = "work.item.list-v1"


class Ingress:
    def __init__(self, tmp_path, monkeypatch) -> None:
        path, self.private = _key_file(tmp_path)
        self.nonces, self.assertions = ReplayCache(name="nonces"), ReplayCache(name="assertions")
        resolver = _resolver(path, edge_proofs=EdgeProofVerifier(KEY, cache=self.nonces),
                             replay_cache=self.assertions)
        self.shell = Shell(monkeypatch, resolver=resolver, settings={"environment_name": ENVIRONMENT},
                           definitions=[definition(NAME, "read", "not-allowed", required_authority="work:read")])
        self.revision = self.shell.revision

    def body(self, path: str, **changes) -> bytes:
        strict = path == INVOKE
        return json.dumps({
            "schema_version": "strict-invocation/v1" if strict else "invocation/v1",
            "request_id": REQUEST_ID, "operation": NAME, "arguments": {"value": 1}, "repo_id": "repo-a",
            "catalog_revision": self.revision if strict else None, **changes}).encode()

    def send(self, path: str, body: bytes, *, proof_path: str | None = None, token: str | None = None,
             proof: str | None = None, protocol: str | None = None):
        token = token or _token(self.private)
        if proof_path is not None:
            proof = mint_edge_proof(KEY, method="POST", path=proof_path, assertion=token, body=body)
        return self.shell.http.post(path, content=body, headers={
            "Content-Type": "application/json", "X-Vuoro-Identity": token, "X-Request-Id": REQUEST_ID,
            "X-Vuoro-Client-Protocol": protocol or ("2" if path == INVOKE else "1"),
            **({PROOF_HEADER: proof} if proof else {})})


@pytest.fixture
def ingress(tmp_path, monkeypatch):
    return Ingress(tmp_path, monkeypatch)


def code(response):
    return response.json()["error"]["code"]


@pytest.mark.parametrize("path", [INVOKE, V1])
def test_a_proof_works_on_its_own_route_once(ingress, path):
    body, token = ingress.body(path), _token(ingress.private)
    proof = mint_edge_proof(KEY, method="POST", path=path, assertion=token, body=body)
    assert ingress.send(path, body, token=token, proof=proof).status_code == 200
    assert code(ingress.send(path, body, token=token, proof=proof)) == "identity-replayed"
    assert ingress.shell.calls["handler"] == 1 and len(ingress.nonces) == 1


@pytest.mark.parametrize("path,other", [(INVOKE, V1), (V1, INVOKE)])
def test_a_proof_for_the_other_route_is_refused_and_not_spent(ingress, path, other):
    response = ingress.send(path, ingress.body(path), proof_path=other)
    assert response.status_code == 401 and code(response) == "identity-required"
    assert len(ingress.nonces) == len(ingress.assertions) == 0
    assert not ingress.shell.calls["handler"]


@pytest.mark.parametrize("path,other,status,refusal", [
    (INVOKE, V1, 400, "client-protocol-incompatible"), (V1, INVOKE, 422, "invalid-invocation-envelope")])
@pytest.mark.parametrize("protocol", ["1", "2"])
def test_an_envelope_for_the_other_route_is_refused(ingress, path, other, status, refusal, protocol):
    # The proof is good for exactly this request, so only the envelope is wrong.
    response = ingress.send(path, ingress.body(other), proof_path=path, protocol=protocol)
    assert (response.status_code, code(response)) == (status, refusal)
    assert not ingress.shell.calls and len(ingress.nonces) == len(ingress.assertions) == 0


@pytest.mark.parametrize("change,refusal", [
    ({"catalog_revision": None}, "catalog-revision-required"),
    ({"catalog_revision": "A" * 64}, "catalog-revision-invalid"),
    ({"catalog_revision": "0" * 64}, "stale-catalog"),
    ({"operation": "work.item.gone-v1"}, "unknown-operation"),
])
@pytest.mark.parametrize("proofed", [True, False])
def test_the_guard_spends_no_credential(ingress, change, refusal, proofed):
    token = _token(ingress.private)
    response = ingress.send(INVOKE, ingress.body(INVOKE, **change), token=token,
                            proof_path=INVOKE if proofed else None)
    assert code(response) == refusal
    assert not ingress.shell.calls and len(ingress.nonces) == len(ingress.assertions) == 0
    # The same assertion is still good for one admitted call.
    assert ingress.send(INVOKE, ingress.body(INVOKE), token=token).status_code == 200


def test_a_proof_refused_as_stale_is_accepted_once_by_a_matching_composition(tmp_path, monkeypatch):
    """Two compositions share a verifier, as a test only: production pods never share keys."""
    old = Ingress(tmp_path, monkeypatch)
    new = Ingress(tmp_path, monkeypatch)
    new.shell = Shell(monkeypatch, settings={"environment_name": ENVIRONMENT}, definitions=[
        definition(NAME, "read", "not-allowed", required_authority="work:read"),
        definition("work.item.more-v1", "read", "not-allowed")],
        resolver=_resolver(tmp_path / "gateway-public.pem",
                           edge_proofs=EdgeProofVerifier(KEY, cache=old.nonces), replay_cache=old.assertions))
    old.revision = new.shell.revision
    body, token = old.body(INVOKE), _token(new.private)
    proof = mint_edge_proof(KEY, method="POST", path=INVOKE, assertion=token, body=body)
    assert code(old.send(INVOKE, body, token=token, proof=proof)) == "stale-catalog"
    assert len(old.nonces) == 0
    assert new.send(INVOKE, body, token=token, proof=proof).status_code == 200
    assert code(new.send(INVOKE, body, token=token, proof=proof)) == "identity-replayed"


def test_a_proof_from_before_a_restart_is_refused(tmp_path, monkeypatch):
    import time
    ingress = Ingress(tmp_path, monkeypatch)
    body, token = ingress.body(INVOKE), _token(ingress.private)
    proof = mint_edge_proof(KEY, method="POST", path=INVOKE, assertion=token, body=body, now=time.time() - 2)
    restarted = Shell(monkeypatch, settings={"environment_name": ENVIRONMENT}, definitions=[
        definition(NAME, "read", "not-allowed", required_authority="work:read")],
        resolver=_resolver(tmp_path / "gateway-public.pem", replay_not_before=0.0,
                           edge_proofs=EdgeProofVerifier(KEY, not_before=time.time() - 1)))
    assert restarted.revision == ingress.revision
    ingress.shell = restarted
    assert code(ingress.send(INVOKE, body, token=token, proof=proof)) == "identity-replayed"
    assert not restarted.calls["handler"]


def test_a_budget_dispatch_claim_is_bound_to_v1():
    """Its signed claim names no route, so the verifier accepts only the v1 path."""
    from types import SimpleNamespace

    from vuoro_service import budget_dispatch_identity as budget
    from vuoro_service.identity import IdentityResolutionError
    from hashlib import sha256
    body = b"{}"
    claim = {"schema_version": budget.ASSERTION_SCHEMA, "scope": {"repo_id": "r"}, "phase": "dispatch",
             "operation": next(iter(budget.OPERATIONS)), "body_sha256": sha256(body).hexdigest(), "nonce": "a" * 64}
    fields = {"actor": "a", "environment": "test", "authorities": frozenset({budget.AUTHORITY}),
              "principal_id": "iss:sub:0", "principal_epoch": 0, "gateway_issuer": "iss", "gateway_subject": "sub",
              "client_id": "c", "grant_id": "g", "oauth_resource": "https://r", "oauth_scopes": frozenset({"s"})}

    def verify(path):
        request = SimpleNamespace(method="POST", url=SimpleNamespace(path=path, query=""),
                                  state=SimpleNamespace(vuoro_invocation_body=body))
        return budget.verify_claim(claim, fields, request, proof=None, verifier=budget.BudgetDispatchScopeVerifier(
            scope_document=dict, assert_identity_scope=lambda identity, scope: None))

    assert verify(V1).budget_dispatch_phase == "dispatch"
    with pytest.raises(IdentityResolutionError):
        verify(INVOKE)
