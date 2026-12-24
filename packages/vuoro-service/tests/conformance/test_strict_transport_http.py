"""The strict routes on the pinned released owner and PostgreSQL: refusals leave no record."""
import os
import uuid

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry
from vuoro_service.identity import Identity, StaticBearerIdentityResolver

from .sprintctl_binding import SprintctlProvider
from .test_bound_proposal_http import assert_installed_composition


@pytest.mark.skipif(os.environ.get("VUORO_BOUND_COMPOSITION_PROOF") != "1",
                    reason="requires isolated installed release composition")
def test_a_refused_revision_leaves_the_owner_ledger_empty(request):
    url = request.config.getoption("--lease-pg-url")
    if url is None:
        pytest.skip("requires an explicit disposable PostgreSQL owner")
    assert_installed_composition()
    from sprintctl.vuoro_adapter import register_work_catalog

    provider = SprintctlProvider(url)
    try:
        registry = CatalogRegistry()
        register_work_catalog(registry, provider.app)
        repo = provider.store.repo_id
        app = create_app(
            settings=ServiceSettings(environment_name="test", strict_transport=True), registry=registry,
            identity_resolver=StaticBearerIdentityResolver({"token": Identity(
                actor="alpha", environment="test", principal_id="operator:alpha:0", workspace_id="w",
                authorities=frozenset(op.required_authority for op in registry.catalog().operations
                                      if op.required_authority), repo_ids=frozenset({repo}))}))
        with TestClient(app) as client:
            headers = {"Authorization": "Bearer token", "X-Vuoro-Client-Protocol": "2"}
            catalog = client.get("/api/strict/v1/catalog", headers=headers).json()
            assert len(catalog["operations"]) == len(registry.catalog().operations) > 100
            key = uuid.uuid4().hex
            body = {
                "schema_version": "strict-invocation/v1", "request_id": uuid.uuid4().hex,
                "operation": "work.run.register-v1", "repo_id": repo, "arguments": {
                    "harness_id": "fixture", "harness_build": "test", "model_id": "scripted",
                    "recipe_id": "strict-transport/v1", "idempotency_key": key,
                    "observed_profile": {"instruction_digest": "sha256:" + "a" * 64, "skill_digests": []}}}

            def runs():
                with psycopg.connect(url) as conn:
                    return conn.execute("SELECT run_id FROM run WHERE repo_id = %s", (repo,)).fetchall()

            def rows():
                """The size of every table the owner has, its idempotency records included."""
                with psycopg.connect(url) as conn:
                    tables = conn.execute(
                        "SELECT schemaname, tablename FROM pg_tables"
                        " WHERE schemaname NOT IN ('pg_catalog', 'information_schema')").fetchall()
                    return {table: conn.execute(sql.SQL("SELECT count(*) FROM {}").format(
                        sql.Identifier(*table))).fetchone()[0] for table in tables}

            before = rows()
            assert len(before) > 10

            for revision, status, code in ((None, 400, "catalog-revision-required"),
                                           ("A" * 64, 400, "catalog-revision-invalid"),
                                           (registry.revision, 409, "stale-catalog")):
                refused = client.post("/api/strict/v1/invoke", headers=headers,
                                      json={**body, "catalog_revision": revision})
                assert (refused.status_code, refused.json()["error"]["code"]) == (status, code)
                assert runs() == [] and rows() == before
            # The key is unused: the same request is accepted once, and its repetition is the same run.
            seen = [client.post("/api/strict/v1/invoke", headers=headers,
                                json={**body, "catalog_revision": catalog["revision"]}) for _ in range(2)]
            assert [response.status_code for response in seen] == [200, 200], seen[0].text
            run_ids = {response.json()["result"]["run"]["run_id"] for response in seen}
            assert [(run_id,) for run_id in run_ids] == runs() and rows() != before
    finally:
        provider.close()
