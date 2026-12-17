"""Exercise the pinned Sprintctl wheel through Vuoro's real invocation shell."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import json
from pathlib import Path
import sys
import tempfile

import httpx

from sprintctl import db
from sprintctl.application import (
    ProjectMemberApplication,
    ProjectWorkApplication,
    WorkApplication,
)
from sprintctl.vuoro_adapter import catalog_operation_specs, register_work_catalog
from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry
from vuoro_service.identity import Identity, StaticBearerIdentityResolver


_EXPECTED_ADAPTER_KIT = (
    "https://github.com/bayleafwalker/vuoro/releases/download/"
    "vuoro-adapter-kit-v0.2.2/vuoro_adapter_kit-0.2.2-py3-none-any.whl"
)
_EXPECTED_WORK_OPERATION_COUNT = 130
_EXPECTED_WORK_METADATA_SHA256 = (
    "eb53bedf63e08f80ff6eb7e4bea07d6e00c130dc7c0b97d8c61b0d3adc60e81e"
)


def _work_pin(manifest_path: Path) -> dict[str, str]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != "vuoro-composition/v3":
        raise SystemExit("unsupported composition schema_version")
    descriptor = next(item for item in manifest["runtime_descriptors"] if item["domain"] == "work")
    pin = next(lock for lock in manifest["release_locks"] if lock["lock_id"] == descriptor["lock_id"])
    if pin.get("lock_kind") != "adapter":
        raise SystemExit("work descriptor primary lock must be an adapter")
    if descriptor.get("dependency_lock_ids") != ["vuoro-adapter-kit"]:
        raise SystemExit("work descriptor must identify exactly the adapter-kit dependency")
    locks = {lock["lock_id"]: lock for lock in manifest["release_locks"]}
    dependency = locks.get("vuoro-adapter-kit")
    if dependency is None or dependency.get("lock_kind") != "shared-dependency":
        raise SystemExit("work dependency must be the shared adapter-kit lock")
    if dependency.get("artifact_url") != _EXPECTED_ADAPTER_KIT:
        raise SystemExit("work dependency is not the released adapter-kit wheel")
    if descriptor.get("adapter_module") != "sprintctl.vuoro_adapter":
        raise SystemExit("work descriptor must use the owner adapter module")
    if descriptor.get("register") != "register_work_catalog":
        raise SystemExit("work descriptor must use the owner registration entrypoint")
    if descriptor.get("api_version") != "work-api/v1":
        raise SystemExit("work descriptor changed its API compatibility contract")
    if descriptor.get("schema_version") != "work-schema/v1":
        raise SystemExit("work descriptor changed its schema compatibility contract")
    return pin


def _assert_owner_metadata() -> None:
    specs = catalog_operation_specs(resource_schema_available=False)
    assert len(specs) == _EXPECTED_WORK_OPERATION_COUNT
    operations = {spec["name"]: spec for spec in specs}
    assert operations["work.session-note.write-v1"]["input_schema"]["properties"]["note"]["maxLength"] == 16_384
    assert operations["work.run.predecessor-context-v1"]["input_schema"]["properties"]["limit"]["maximum"] == 200
    assert {
        "work.request.publish-v1", "work.request.get-v1", "work.request.list-v1",
        "work.request.revise-v1", "work.request.dependent-add-v1",
        "work.request.dependent-withdraw-v1", "work.request.events-v1",
        "work.request.progress-v1", "work.request.report-performed-v1",
        "work.request.attest-v1", "work.request.decline-v1", "work.request.supersede-v1",
    } <= operations.keys()
    assert {
        "work.archive.export-v1", "work.archive.restore-v1", "work.archive.restored-source-v1",
    } <= operations.keys()
    continuation = operations["work.request.continuation-v1"]
    assert continuation["required_authority"] == "work:read"
    assert continuation["execution_semantics"] == "read"
    assert continuation["idempotency"] == "not-allowed"
    receipt = operations["work.request.continuation-receipt-v1"]
    assert receipt["required_authority"] == "work:write"
    assert receipt["execution_semantics"] == "write"
    assert receipt["idempotency"] == "not-allowed"
    currentness = operations["work.lease.currentness-v1"]
    assert (currentness["required_authority"], currentness["execution_semantics"], currentness["idempotency"]) == ("work:read", "read", "not-allowed")
    assert currentness["result_schema"]["properties"]["currentness"]["properties"]["authorizes_effect"] == {"const": False}
    outcome = operations["work.lease.report-outcome-v2"]
    assert (outcome["required_authority"], outcome["execution_semantics"], outcome["idempotency"]) == ("work:claim", "write", "not-allowed")
    assert "checkpoint" in outcome["input_schema"]["required"]
    encoded = json.dumps(specs, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(encoded).hexdigest() == _EXPECTED_WORK_METADATA_SHA256


async def _assert_attention_boundary(client, protocol, request, registry) -> None:
    """Check admission at the real service boundary before any owner mutation."""
    lookup = {"request_id": "req_01JBC3D4E5F6G7H8J9K0MNPQRS"}
    edit = {**lookup, "expected_revision": 1, "idempotency_key": "attention-check"}
    trigger = {"kind": "change", "source": "build", "observed_revision": "a"}
    specs = {spec["name"]: spec for spec in catalog_operation_specs(resource_schema_available=False)}
    progress = {**edit, "work_item_id": 1, "session_id": "gate", "step_id": "review",
                "status": "in-progress", "note": "Check admission only"}
    for suffix, args in (
        ("attention", lookup),
        ("steps", lookup),
        ("progress", progress),
        ("defer", {**edit, "trigger": trigger}),
        ("defer-clear", edit),
    ):
        operation = "work.request.progress-v2" if suffix == "progress" else f"work.request.{suffix}-v1"
        assert registry.get(operation) is not None, operation
        spec = specs[operation]
        read = suffix in {"attention", "steps"}
        assert spec["repo_scoped"] is True
        assert spec["required_authority"] == ("work:read" if read else "work:evidence")
        assert spec["execution_semantics"] == ("read" if read else "write")
        assert spec["idempotency"] == "not-allowed"
        assert set(spec["input_schema"]["required"]) == set(args)
        authorized = "reader-token" if read else "evidence-token"
        unauthorized = "unprivileged-token" if read else "reader-token"
        invalid = {
            "attention": {**lookup, "workspace_id": "other"},
            "steps": {**lookup, "actor": "other"},
            "progress": {**progress, "status": "authorized"},
            "defer": {**edit, "trigger": {**trigger, "until": "2030-01-01T00:00:00Z"}},
            "defer-clear": {**edit, "expected_revision": True},
        }[suffix]
        for token, repo, payload, status, code in (
            (unauthorized, "sprintctl", args, 403, "authority-required"),
            (authorized, "other", args, 403, "repo-unauthorized"),
            (authorized, "sprintctl", invalid, 422, "schema-validation-failed"),
        ):
            response = await client.post(
                "/api/invoke/v1",
                headers={**protocol, "Authorization": f"Bearer {token}"},
                json={**request, "request_id": f"gate-{suffix}-{code}", "repo_id": repo,
                      "operation": operation, "arguments": payload},
            )
            assert response.status_code == status, response.text
            assert response.json()["error"]["code"] == code, response.text


async def _exercise(*, require_attention: bool) -> None:
    with tempfile.TemporaryDirectory(prefix="vuoro-released-work-") as directory:
        connection = db.get_connection(Path(directory) / "work.db")
        db.init_db(connection)
        sprint_id = db.create_sprint(connection, "Released wheel", status="active")
        work = WorkApplication(
            repo_id="sprintctl",
            store=connection,
            backend=db,
            ingest_records=lambda records: [],
            arbitrate_command=lambda record, credentials: None,
            list_records=lambda after, limit: [],
            list_decisions=lambda after, limit: [],
        )
        capability_id = "mcap:00000000-0000-4000-8000-000000000001"
        connection.execute(
            "INSERT INTO maintenance_capability(capability_id,envelope_id,envelope_digest,"
            "envelope_json,plan_ref,operator_identity,not_before,expires_at,state,revision,"
            "next_sequence,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                capability_id, "released-envelope", "0" * 64, "{}",
                "artifact:sha256:" + "0" * 64, "release-gate:reader",
                "2026-08-13T00:00:00Z", "2026-08-14T00:00:00Z", "prepared", 1,
                1, "2026-08-13T00:00:00Z", "2026-08-13T00:00:00Z",
            ),
        )
        connection.execute(
            "INSERT INTO maintenance_resource(resource_ref,capability_id,recovery_floor,current_position) "
            "VALUES(?,?,?,?)",
            (
                "smr1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                capability_id, 0, 1,
            ),
        )
        connection.commit()
        project = ProjectWorkApplication(
            project_id="released-project",
            members=(ProjectMemberApplication("sprintctl", work),),
            canonical_binding={
                "project_id": "released-project",
                "home_repo": "agentops",
                "backlog_repos": ["sprintctl"],
            },
        )
        # The production service seeds this from its read-only schema
        # handshake before registration. The disposable owner fixture is
        # explicitly at the composition's schema 35 current schema.
        class SchemaQualifiedStore:
            def __init__(self, store):
                self._store = store
                self.remote_schema_version = 35

            def __getattr__(self, name):
                return getattr(self._store, name)

        work.store = SchemaQualifiedStore(work.store)
        registry = CatalogRegistry()
        register_work_catalog(registry, work, project_application=project)
        # The initialized SQLite owner exposes the additive resource contract.
        assert registry.get("work.maintenance.resource.prepare") is not None
        resource_operation = registry.get("work.maintenance.resource.prepare")
        assert resource_operation is not None
        assert callable(resource_operation.result_decoder)
        assert resource_operation.result_decoder({"repo_id": "sprintctl", "capability_id": capability_id}) == {
            "schema_version": "resource-reference/v1",
            "owner": "work",
            "resource_kind": "work.maintenance-capability",
            "reference": "smr1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
            "revision": "sprintctl-maintenance-revision-1",
        }
        app = create_app(
            settings=ServiceSettings(
                environment_name="released-wheel-gate",
                environment_class="development",
                compatibility_state="compatible",
            ),
            registry=registry,
            identity_resolver=StaticBearerIdentityResolver(
                {
                    "reader-token": Identity(
                        actor="release-gate:reader",
                        environment="released-wheel-gate",
                        authorities=frozenset({"work:read"}),
                        repo_ids=frozenset({"sprintctl"}),
                    ),
                    "evidence-token": Identity(
                        actor="release-gate:evidence",
                        environment="released-wheel-gate",
                        authorities=frozenset({"work:evidence"}),
                        repo_ids=frozenset({"sprintctl"}),
                    ),
                    "project-reader-token": Identity(
                        actor="release-gate:project-reader",
                        environment="released-wheel-gate",
                        authorities=frozenset({"work:project-read"}),
                        repo_ids=frozenset({"sprintctl"}),
                    ),
                    "unprivileged-token": Identity(
                        actor="release-gate:unprivileged",
                        environment="released-wheel-gate",
                        repo_ids=frozenset({"sprintctl"}),
                    ),
                }
            ),
        )
        request = {
            "schema_version": "invocation/v1",
            "request_id": "released-wheel-accepted",
            "operation": "work.read.sprints",
            "arguments": {},
            "catalog_revision": registry.revision,
            "repo_id": "sprintctl",
        }
        protocol = {"X-Vuoro-Client-Protocol": "1"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            accepted = await client.post(
                "/api/invoke/v1",
                headers={**protocol, "Authorization": "Bearer reader-token"},
                json=request,
            )
            assert accepted.status_code == 200, accepted.text
            body = accepted.json()
            assert body["status"] == "accepted"
            assert body["result"]["repo_id"] == "sprintctl"
            assert [row["id"] for row in body["result"]["sprints"]] == [sprint_id]

            project_request = {
                **request,
                "request_id": "released-wheel-project",
                "operation": "work.project.sprints",
                "repo_id": None,
            }
            project = await client.post(
                "/api/invoke/v1",
                headers={**protocol, "Authorization": "Bearer project-reader-token"},
                json=project_request,
            )
            assert project.status_code == 200, project.text
            assert project.json()["result"]["project"]["project_id"] == "released-project"
            assert project.json()["result"]["repositories"][0]["origin_repo"] == "sprintctl"

            forbidden = await client.post(
                "/api/invoke/v1",
                headers={**protocol, "Authorization": "Bearer unprivileged-token"},
                json={**request, "request_id": "released-wheel-forbidden"},
            )
            assert forbidden.status_code == 403, forbidden.text
            assert forbidden.json()["error"]["code"] == "authority-required"

            malformed = await client.post(
                "/api/invoke/v1",
                headers={**protocol, "Authorization": "Bearer reader-token"},
                json={
                    **request,
                    "request_id": "released-wheel-malformed",
                    "arguments": {"unsupported": True},
                },
            )
            assert malformed.status_code == 422, malformed.text
            assert malformed.json()["error"]["code"] == "schema-validation-failed"
            if require_attention:
                await _assert_attention_boundary(client, protocol, request, registry)
        connection.close()


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv[1:]
    if len(argv) != 2:
        raise SystemExit(
            "usage: validate_released_work_adapter.py MANIFEST WHEEL_DIRECTORY"
        )
    manifest_path, wheel_directory = map(Path, argv)
    pin = _work_pin(manifest_path)
    wheel = wheel_directory / pin["artifact_url"].rsplit("/", 1)[-1]
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() == pin["artifact_sha256"]
    assert importlib.metadata.version(pin["distribution"]) == pin["distribution_version"]
    _assert_owner_metadata()
    # The existing 0.31.4 lock predates attention. Fail closed on every new pin.
    asyncio.run(_exercise(require_attention=pin["distribution_version"] != "0.31.4"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
