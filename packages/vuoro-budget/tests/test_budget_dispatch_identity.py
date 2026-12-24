"""Real budget and Sprintctl owner with the dedicated signed dispatch credential."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
import uuid

import jwt
import psycopg
from psycopg.rows import dict_row
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from vuoro_budget.dispatch_scope import (ASSERTION_SCHEMA, AUTHORITY, CHECK_PATH, CHECK_SCHEMA,
    DispatchEnrollmentFile, ENROLLMENT_SCHEMA, SCHEMA, assert_identity_scope, scope_document, scope_digest)
from vuoro_budget.vuoro_adapter import BudgetApplication, SprintctlOwnerResolver, register_budget_catalog
from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.budget_dispatch_identity import (BudgetDispatchScopeVerifier, WORK_PROOF_PATH, WORK_PROOF_OPERATION,
                                                    WORK_PROOF_REQUEST_SCHEMA)
from vuoro_service.catalog import CatalogRegistry, OperationRejectedError
from vuoro_service.contracts import OperationDefinition
from vuoro_service.edge_proof import EdgeProofVerifier
from vuoro_service.gateway_identity import GatewayAssertionIdentityResolver
from vuoro_service.identity import Identity, InvocationContext
from budget_fixtures import attempt, bench, pg_conn, pg_dsn, schema  # noqa: F401

ISSUER = "fixture-gateway"
SUBJECT = "fixture-subject"
PRINCIPAL = f"{ISSUER}:{SUBJECT}:0"
WORKSPACE = "01K11111111111111111111111"
INVOCATION = "inv_00000000000000000000000001"
CLIENT, GRANT = "fixture-client", "fixture-grant"
REPO = "repo-1"
PREFIX = "budget.reservation."


def test_signed_dispatch_real_budget_and_lease_owner(bench, pg_dsn, tmp_path):
    from sprintctl import pg, pg_migrations
    from sprintctl.application import WorkApplication
    owner_schema = "budget_dispatch_owner_" + uuid.uuid4().hex[:12]
    with psycopg.connect(pg_dsn, row_factory=dict_row) as connection:
        connection.execute(f'CREATE SCHEMA "{owner_schema}"')
        connection.execute(f'SET search_path TO "{owner_schema}"')
        connection.commit()
        try:
            store = pg.PgStore(conn=connection, repo_id=REPO)
            pg_migrations.migrate_schema(store)
            sprint = pg.create_sprint(store, "Dispatch fixture", "Goal", "2026-01-01", "2026-12-31", "active")
            track = pg.get_or_create_track(store, sprint, "dispatch-test")
            item = pg.create_work_item(store, sprint, track, "Fixture item")
            work = WorkApplication.postgres(store)
            legacy = Identity(actor="fixture", environment="test", repo_ids=frozenset({REPO}),
                workspace_id=WORKSPACE, principal_id=PRINCIPAL, principal_epoch=0, invocation_id=INVOCATION,
                attempt_id=attempt(1), client_id=CLIENT, grant_id=GRANT,
                authorities=frozenset({"work:read", "work:evidence", "work:claim", "budget:limit-set", "budget:reserve", "budget:read"}))
            def context(key=None):
                return InvocationContext(identity=legacy, request_id="fixture", basis_revision=None, catalog_revision="fixture",
                    idempotency_requirement="required" if key else "not-allowed", idempotency_key=key, repo_id=REPO)
            registration = work.invoke("work.run.register-correlated-v1", {"harness_id": "test-harness", "harness_build": "build-1",
                "model_id": "model-1", "recipe_id": "recipe-1", "observed_profile": {"instruction_digest": "sha256:" + "a" * 64,
                "skill_digests": []}, "idempotency_key": "work-run-dispatch-fixture"}, context("work-run-dispatch-fixture"))
            run_id = registration["run"]["run_id"]
            work.invoke("work.lease.acquire-v1", {"item_id": item, "run_id": run_id, "idempotency_key": "work-lease-dispatch-fixture"}, context("work-lease-dispatch-fixture"))
            live = work.invoke("work.lease.read-v1", {"item_id": item}, context())["current_lease"]
            args = {"repo_id": REPO, "work_item_id": str(item), "attempt_id": attempt(1), "run_id": run_id}
            legacy_app = BudgetApplication(lambda: bench.new_store(clock=bench.clock), SprintctlOwnerResolver(work))
            budget = legacy_app._invoke("create", {"repo_id": REPO, "work_item_id": str(item), "currency": "USD", "limit": "100"}, context("budget-dispatch-create"))["budget_id"]
            other_budget = legacy_app._invoke("create", {"repo_id": REPO, "work_item_id": str(item), "currency": "EUR", "limit": "100"}, context("budget-other-create"))["budget_id"]
            foreign_hold = legacy_app._invoke("reserve", {**args, "budget_id": other_budget, "provider": "anthropic", "route": "messages-api", "amount": "10"}, context("budget-other-reserve"))["reservation_id"]
            scope = {"schema_version": SCHEMA, "enrollment_id": "fixture-enrollment", "principal_id": PRINCIPAL,
                "workspace_id": WORKSPACE, "repo_id": REPO, "work_item_id": str(item), "run_id": run_id, "attempt_id": attempt(1),
                "invocation_id": INVOCATION, "client_id": CLIENT, "grant_id": GRANT, "lease_id": live["lease_id"],
                "lease_generation": live["generation"], "budget_id": budget}
            enrollment_file = tmp_path / "enrollment.json"
            def enroll(active=True, expires=None, scoped=scope):
                enrollment_file.write_text(json.dumps({"schema_version": ENROLLMENT_SCHEMA, "enrollments": [
                    {"scope": scoped, "active": active, "expires_at": expires if expires is not None else int(time.time()) + 600}]}))
            enroll()
            owner = BudgetApplication(lambda: bench.new_store(clock=bench.clock), SprintctlOwnerResolver(work), DispatchEnrollmentFile(enrollment_file))
            registry = CatalogRegistry()
            register_budget_catalog(registry, owner, operation_definition_factory=OperationDefinition, operation_rejected_factory=OperationRejectedError)
            key = Ed25519PrivateKey.generate()
            def resolver(enabled, configured=True, proof_enabled=False):
                return GatewayAssertionIdentityResolver(key.public_key(), issuer=ISSUER, audience="vuoro-service", environment="test",
                    expected_workspace_id=WORKSPACE, allowed_repo_ids=frozenset({REPO}), key_id="fixture",
                    edge_proofs=EdgeProofVerifier(b"x" * 32), allow_budget_dispatch=enabled,
                    budget_dispatch_verifier=BudgetDispatchScopeVerifier(scope_document, assert_identity_scope, proof_enabled) if enabled and configured else None)
            api = create_app(settings=ServiceSettings(environment_name="test"), registry=registry, identity_resolver=resolver(True, proof_enabled=True),
                             budget_dispatch_authorizer=owner.authorize_dispatch, budget_work_proof_authorizer=owner.authorize_work_proof)
            default_api = create_app(settings=ServiceSettings(environment_name="test"), registry=registry, identity_resolver=resolver(False))
            unconfigured_api = create_app(settings=ServiceSettings(environment_name="test"), registry=registry,
                identity_resolver=resolver(True, configured=False), budget_dispatch_authorizer=owner.authorize_dispatch)
            def envelope(operation, body, key=None):
                return {"schema_version": "invocation/v1", "request_id": str(uuid.uuid4()), "operation": operation,
                        "repo_id": REPO, "arguments": body, "idempotency_key": key}
            def signed(envelope, phase="dispatch", scoped=scope, claim_changes=None, identity_changes=None, sent=None):
                raw = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode()
                now = time.time()
                claim = {"schema_version": ASSERTION_SCHEMA, "scope": scoped, "phase": phase,
                         "operation": envelope.get("operation", WORK_PROOF_OPERATION), "body_sha256": hashlib.sha256(raw).hexdigest(), "nonce": "a" * 64, **(claim_changes or {})}
                claims = {"iss": ISSUER, "aud": "vuoro-service", "sub": "fixture", "actor": "fixture", "subject": SUBJECT,
                    "principal_epoch": 0, "workspace_id": WORKSPACE, "repo_ids": [REPO], "authorities": [AUTHORITY],
                    "request_id": envelope["request_id"], "jti": str(uuid.uuid4()), "iat": now, "nbf": now-1, "exp": now+29,
                    "client_id": CLIENT, "grant_id": GRANT, "oauth_resource": "https://fixture.invalid/mcp",
                    "oauth_scopes": ["vuoro:work.claim"], "invocation_id": INVOCATION, "attempt_id": attempt(1),
                    "budget_dispatch": claim, **(identity_changes or {})}
                token = jwt.encode(claims, key, algorithm="EdDSA", headers={"typ": "JWT", "kid": "fixture"})
                return {"content": raw if sent is None else sent, "headers": {"Content-Type": "application/json",
                    "X-Request-ID": envelope["request_id"], "X-Vuoro-Identity": token, "X-Vuoro-Client-Protocol": "1"}}
            reserve_env = envelope(PREFIX+"reserve-v1", {**args, "budget_id": budget, "provider": "anthropic", "route": "messages-api", "amount": "12"}, "scope-reserve-key")
            proof_request = {"schema_version": WORK_PROOF_REQUEST_SCHEMA, "scope": scope,
                "request_id": str(uuid.uuid4()), "catalog_revision": registry.revision, "nonce": "a" * 64}
            with TestClient(default_api) as default:
                assert default.post(WORK_PROOF_PATH, **signed(proof_request, "proof")).status_code == 404
                assert default.post(CHECK_PATH, **signed(reserve_env, "check")).status_code == 404
                assert default.post("/api/invoke/v1", **signed(reserve_env)).status_code == 401
            with TestClient(unconfigured_api) as unconfigured:
                assert unconfigured.post(CHECK_PATH, **signed(reserve_env, "check")).status_code == 403
                assert unconfigured.post("/api/invoke/v1", **signed(reserve_env)).status_code == 401
            with TestClient(api) as client:
                proof = client.post(WORK_PROOF_PATH, **signed(proof_request, "proof"))
                assert proof.status_code == 200, proof.text
                facts = proof.json()
                assert set(facts) == {"schema_version", "scope_digest", "request_id", "body_sha256", "nonce",
                                     "checked_at", "expires_at", "run", "receipt", "lease"}
                assert facts["schema_version"] == "budget-dispatch-work-proof/v1"
                assert facts["scope_digest"] == scope_digest(scope) and facts["nonce"] == proof_request["nonce"]
                assert facts["request_id"] == proof_request["request_id"]
                assert facts["receipt"] == registration["receipt"]
                assert facts["run"]["run_id"] == run_id and facts["run"]["state"] == "active"
                assert facts["lease"]["current_lease"]["lease_id"] == live["lease_id"]
                assert set(facts["lease"]) == {"repo_id", "item_id", "current_lease", "evaluated_at"}
                assert "outcome_reports" not in facts["lease"] and "heartbeat_at" not in facts["lease"]["current_lease"]
                assert facts["checked_at"] <= facts["expires_at"] <= facts["checked_at"] + 5
                for changes in ({"grant_id": "wrong-grant"}, {"principal_epoch": 1}, {"oauth_scopes": ["vuoro:work.read"]}):
                    assert client.post(WORK_PROOF_PATH, **signed(proof_request, "proof", identity_changes=changes)).status_code == 403
                assert client.post(WORK_PROOF_PATH, **signed(proof_request, "proof", claim_changes={"nonce": "b" * 64})).status_code == 403
                assert client.post(WORK_PROOF_PATH, **signed(proof_request, "proof", scoped={**scope, "lease_generation": 2})).status_code == 403
                assert client.post(WORK_PROOF_PATH, **signed(reserve_env, "check")).status_code == 403
                assert client.post(CHECK_PATH, **signed(proof_request, "proof")).status_code == 403
                proof_as_invocation = envelope(WORK_PROOF_OPERATION, args)
                assert client.post("/api/invoke/v1", **signed(proof_as_invocation, "proof")).status_code in {401, 403, 404}
                replay_proof = signed(proof_request, "proof")
                assert client.post(WORK_PROOF_PATH, **replay_proof).status_code == 200
                assert client.post(WORK_PROOF_PATH, **replay_proof).status_code == 403
                check = client.post(CHECK_PATH, **signed(reserve_env, "check"))
                assert check.status_code == 200, check.text
                assert check.json()["schema_version"] == CHECK_SCHEMA and check.json()["scope_digest"] == scope_digest(scope)
                assert check.json()["nonce"] == "a" * 64
                # A preflight assertion cannot be repurposed as an effect.
                assert client.post("/api/invoke/v1", **signed(reserve_env, "check")).status_code == 401
                assert client.post(CHECK_PATH, **signed(reserve_env)).status_code == 403
                response = client.post("/api/invoke/v1", **signed(reserve_env))
                assert response.status_code == 200 and response.json()["status"] == "accepted", response.text
                reservation = response.json()["result"]["reservation_id"]
                mark = envelope(PREFIX+"mark-dispatched-v1", {**args, "reservation_id": reservation}, "scope-mark-key")
                foreign = envelope(PREFIX+"mark-dispatched-v1", {**args, "reservation_id": foreign_hold}, "scope-foreign-key")
                assert client.post(CHECK_PATH, **signed(foreign, "check")).status_code == 403
                assert client.post("/api/invoke/v1", **signed(foreign)).status_code == 403
                assert client.post(CHECK_PATH, **signed(mark, "check")).status_code == 200
                assert client.post("/api/invoke/v1", **signed(mark)).json()["status"] == "accepted"
                receipt = envelope(PREFIX+"operation-receipt-v1", {**args, "budget_id": budget, "operation": "mark-dispatched",
                    "operation_key": "scope-mark-key", "reservation_id": reservation})
                assert client.post(CHECK_PATH, **signed(receipt, "check")).status_code == 200
                assert client.post("/api/invoke/v1", **signed(receipt)).json()["result"]["state"] == "confirmed"
                for name, body in [("budget.commitment.status-v1", {"repo_id": REPO, "work_item_id": str(item), "budget_id": budget}),
                                   (PREFIX+"cancel-v1", {**args, "reservation_id": reservation}),
                                   (PREFIX+"mark-finished-v1", {**args, "reservation_id": reservation, "provider_end": "completed"})]:
                    denied = envelope(name, body, "scope-deny-key" if name != "budget.commitment.status-v1" else None)
                    assert client.post("/api/invoke/v1", **signed(denied)).status_code in {401, 403}
                assert client.post("/api/invoke/v1", **signed(reserve_env, identity_changes={"authorities": [AUTHORITY, "budget:reserve"]})).status_code == 401
                assert client.post("/api/invoke/v1", **signed(reserve_env, identity_changes={"grant_id": "wrong-grant"})).status_code == 401
                assert client.post("/api/invoke/v1", **signed(reserve_env, identity_changes={"attempt_id": attempt(2)})).status_code == 401
                changed = json.dumps({**reserve_env, "arguments": {**reserve_env["arguments"], "amount": "13"}}, separators=(",", ":"), sort_keys=True).encode()
                assert client.post("/api/invoke/v1", **signed(reserve_env, sent=changed)).status_code == 401
                assert client.post("/api/invoke/v1", **signed(reserve_env, identity_changes={"exp": time.time()-1})).status_code == 401
                replay = signed(receipt)
                assert client.post("/api/invoke/v1", **replay).status_code == 200
                assert client.post("/api/invoke/v1", **replay).status_code == 401
                stale = {**scope, "lease_generation": live["generation"] + 1}
                enroll(scoped=stale)
                assert client.post(CHECK_PATH, **signed(reserve_env, "check", scoped=stale)).status_code == 403
                enroll(expires=int(time.time())-1)
                assert client.post("/api/invoke/v1", **signed(reserve_env)).status_code == 403
                enroll()
                enrollment_file.chmod(0o666)
                assert client.post(CHECK_PATH, **signed(receipt, "check")).status_code == 403
                enrollment_file.chmod(0o644)
                assert client.post(CHECK_PATH, **signed(receipt, "check")).status_code == 200
                enroll(active=False)
                assert client.post("/api/invoke/v1", **signed(receipt)).status_code == 403
                assert client.post(WORK_PROOF_PATH, **signed(proof_request, "proof")).status_code == 403
                enroll()
                # Supersession is independent of the current lease and must still refuse both proofs and budget effects.
                successor = work.invoke("work.run.register-v1", {"harness_id": "test-harness", "harness_build": "build-1",
                    "model_id": "model-1", "recipe_id": "recipe-1", "observed_profile": {"instruction_digest": "sha256:" + "a" * 64,
                    "skill_digests": []}, "predecessor_run_id": run_id, "idempotency_key": "work-run-successor-fixture"}, context("work-run-successor-fixture"))
                assert successor["run"]["run_id"] != run_id
                assert work.invoke("work.lease.read-v1", {"item_id": item}, context())["current_lease"]["lease_id"] == live["lease_id"]
                assert client.post(WORK_PROOF_PATH, **signed(proof_request, "proof")).status_code == 403
                assert client.post(CHECK_PATH, **signed(receipt, "check")).status_code == 403
                work.invoke("work.lease.complete-v1", {"lease_id": live["lease_id"], "run_id": run_id, "outcome": "succeeded", "summary": "fixture complete",
                    "payload": {}, "checks": [{"name": "fixture", "status": "passed"}], "idempotency_key": "work-lease-dispatch-completed"}, context("work-lease-dispatch-completed"))
                assert client.post(CHECK_PATH, **signed(receipt, "check")).status_code == 403
                assert client.post("/api/invoke/v1", **signed(receipt)).status_code == 403
                assert client.post(WORK_PROOF_PATH, **signed(proof_request, "proof")).status_code == 403
        finally:
            connection.rollback()
            connection.execute("SET search_path TO public")
            connection.execute(f'DROP SCHEMA IF EXISTS "{owner_schema}" CASCADE')
            connection.commit()
