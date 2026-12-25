"""Two independent repositories on the pinned released owner and PostgreSQL."""
import os
import uuid

from fastapi.testclient import TestClient
import psycopg
import pytest

from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry
from vuoro_service.identity import Identity, StaticBearerIdentityResolver
from vuoro_service.repository_authority import RepositoryAuthorities

from .sprintctl_binding import SprintctlProvider
from .test_bound_proposal_http import assert_installed_composition


@pytest.mark.skipif(os.environ.get("VUORO_BOUND_COMPOSITION_PROOF") != "1",
                    reason="requires isolated installed release composition")
def test_principals_stay_inside_their_issued_repository_on_the_released_owner(request):
    url = request.config.getoption("--lease-pg-url")
    if url is None:
        pytest.skip("requires an explicit disposable PostgreSQL owner")
    assert_installed_composition()
    from sprintctl.vuoro_adapter import register_work_catalog

    alpha, beta = SprintctlProvider(url), SprintctlProvider(url)
    try:
        items = {"alpha": int(alpha.new_subject()), "beta": int(beta.new_subject())}
        uuids = {"alpha": str(uuid.uuid4()), "beta": str(uuid.uuid4())}
        owners = {"alpha": alpha.store.repo_id, "beta": beta.store.repo_id}
        # Storage keys differ from the names, as they do after a rename.
        authorities = RepositoryAuthorities.from_dict({
            "schema_version": "vuoro-repository-authorities/v1", "environment": "test",
            "repositories": [{"authority_repo_uuid": uuids[name], "owner_repo_id": owners[name],
                              "names": [name]} for name in owners],
        }, environment="test")
        registry = CatalogRegistry()
        # One application serves both; its construction-time scope is alpha's.
        register_work_catalog(registry, alpha.app)
        # Every authority, so that only the repository check can refuse.
        every = frozenset(op.required_authority for op in registry.catalog().operations
                          if op.required_authority)
        app = create_app(
            settings=ServiceSettings(environment_name="test"), registry=registry,
            identity_resolver=StaticBearerIdentityResolver({name: Identity(
                actor=name, environment="test", authorities=every,
                principal_id=f"operator:{name}:0", workspace_id="w",
                repo_ids=authorities.owner_repo_ids([uuids[name]]),
            ) for name in owners}),
            repository_authorities=authorities,
        )
        with TestClient(app) as client:
            def invoke(token, reference, operation, arguments, key=None):
                return client.post("/api/invoke/v1", headers={
                    "Authorization": f"Bearer {token}", "X-Vuoro-Client-Protocol": "1"}, json={
                    "request_id": uuid.uuid4().hex, "operation": operation,
                    "arguments": arguments, "repo_id": reference,
                    **({"idempotency_key": key} if key else {})})

            for own, foreign in (("alpha", "beta"), ("beta", "alpha")):
                for reference in (own, uuids[own]):
                    seen = invoke(own, reference, "work.read.items", {})
                    assert seen.status_code == 200, seen.text
                    assert [row["id"] for row in seen.json()["result"]["items"]] == [items[own]]
                # Item numbers are visible to everyone; naming another
                # repository's number inside one's own scope finds nothing.
                missing = invoke(own, own, "work.read.item", {"item_id": items[foreign]})
                assert missing.status_code == 404, missing.text

                # The inventory names the caller's own storage key and nobody else's.
                inventory = invoke(own, own, "work.read.repositories", {})
                assert inventory.status_code == 200, inventory.text
                assert inventory.json()["result"] == {
                    "repo_id": owners[own], "repositories": [{"repo_id": owners[own]}]}

            # A write named by UUID lands under that repository's storage key only.
            created = invoke("alpha", uuids["alpha"], "work.run.register-v1", {
                "harness_id": "fixture", "harness_build": "test", "model_id": "scripted",
                "recipe_id": "repository-authority/v1", "idempotency_key": uuid.uuid4().hex,
                "observed_profile": {"instruction_digest": "sha256:" + "a" * 64, "skill_digests": []},
            })
            assert created.status_code == 200, created.text
            run_id = created.json()["result"]["run"]["run_id"]
            with psycopg.connect(url) as conn:
                assert conn.execute("SELECT repo_id FROM run WHERE run_id = %s",
                                    (run_id,)).fetchall() == [(owners["alpha"],)]

            scoped = [op for op in registry.catalog().operations if op.repo_scoped]
            assert len(scoped) > 100
            for operation in scoped:
                for reference in ("beta", uuids["beta"], owners["beta"], owners["alpha"], "absent"):
                    refused = invoke("alpha", reference, operation.name, {},
                                     "key-" + uuid.uuid4().hex if operation.idempotency == "required" else None)
                    assert refused.status_code == 403, (operation.name, refused.text)
                    assert refused.json()["error"]["code"] == "repo-unauthorized", operation.name
            # Every operation outside a repository scope must be a project read,
            # which checks each member itself.
            unscoped = {op.name for op in registry.catalog().operations if not op.repo_scoped}
            assert all(name.startswith("work.project.") for name in unscoped), unscoped
    finally:
        alpha.close()
        beta.close()
