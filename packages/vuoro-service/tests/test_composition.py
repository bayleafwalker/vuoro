from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from vuoro_service.composition import (
    CompositionError,
    CompositionManifest,
    PrivateDeliveryCapacityError,
    _bind_work_resource_visibility,
    _bounded_store_lease_factory,
    _WorkTransientConnectionBudget,
    _load_project_binding_for_composition,
    _load_project_bindings_file,
    _load_work_resource_observation_authorizer,
    _member_work_application_factory,
    _runtime_env,
    _runtime_path,
    _validate_identity_mode,
    create_composed_app,
    load_identities,
    verify_adapter_artifacts,
    verify_installed_composition,
)
from vuoro_service.identity import Identity, InvocationContext
from vuoro_service.project_binding import (
    ProjectBinding,
    ProjectMember,
    compose_authorized_project_application,
    load_project_bindings,
)

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize("member_count", [1, 6])
def test_project_members_share_one_connection_and_keep_fixed_repo_scope(member_count: int) -> None:
    opened = []

    class Store:
        def __init__(self):
            self.conn = object()
            self.repo_id = None
            self.remote_schema_version = 1

    class WorkApplication:
        def __init__(self, store):
            self.store = store

        @staticmethod
        def postgres(store):
            return WorkApplication(store)

        def invoke(self):
            return self.store.repo_id

    class WorkPg:
        @staticmethod
        def get_connection(_dsn):
            store = Store()
            opened.append(store)
            return store

    class ProjectApplication:
        def invoke(self, *_args):
            return {}

    owner_store = WorkPg.get_connection("postgresql://work")
    owner_store.repo_id = "owner"
    binding = ProjectBinding(
        project_id="a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11",
        home_repo="repo-0",
        members=tuple(ProjectMember(f"repo-{index}") for index in range(member_count)),
        source_repository="https://example.test/project",
        source_revision="a" * 40,
        source_path="project.toml",
        source_sha256="b" * 64,
    )
    captured = {}

    def make_project_application(_project_id, members):
        captured["members"] = members
        return ProjectApplication()

    guarded = compose_authorized_project_application(
        binding,
        make_member_application=_member_work_application_factory(owner_store, WorkApplication),
        make_project_application=make_project_application,
    )

    assert guarded.binding is binding
    assert len(opened) == 1
    members = dict(captured["members"])
    assert {app.store.conn for app in members.values()} == {owner_store.conn}

    barrier = threading.Barrier(member_count)
    observed = {}

    def invoke(repo_id, application):
        barrier.wait()
        observed[repo_id] = application.invoke()

    threads = [
        threading.Thread(target=invoke, args=(repo_id, application))
        for repo_id, application in members.items()
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)
        assert not thread.is_alive()
    assert observed == {repo_id: repo_id for repo_id in members}


def test_private_delivery_store_leases_have_a_fixed_connection_bound() -> None:
    opened = []
    admitted = threading.Event()
    release = threading.Event()

    class Store:
        def __init__(self):
            self.repo_id = None
            self.conn = SimpleNamespace(close=lambda: None)
            self.snapshot_admission = None

    class WorkPg:
        @staticmethod
        def get_connection(_dsn):
            store = Store()
            opened.append(store)
            if len(opened) == 2:
                admitted.set()
            return store

    lease = _bounded_store_lease_factory(
        work_pg=WorkPg,
        work_dsn="postgresql://work",
        repository_ids=frozenset({"repo-a", "repo-b", "repo-c"}),
        max_connections=2,
    )

    def hold(repo_id):
        with lease(repo_id):
            release.wait(timeout=2)

    threads = [
        threading.Thread(target=hold, args=(repo_id,))
        for repo_id in ("repo-a", "repo-b", "repo-c")
    ]
    for thread in threads:
        thread.start()
    assert admitted.wait(timeout=2)
    assert len(opened) == 2
    release.set()
    for thread in threads:
        thread.join(timeout=2)
        assert not thread.is_alive()
    assert len(opened) == 3


def test_private_delivery_store_lease_capacity_timeout_does_not_open_connection() -> None:
    opened = []

    class Store:
        def __init__(self):
            self.repo_id = None
            self.conn = SimpleNamespace(close=lambda: None)
            self.snapshot_admission = None

    class WorkPg:
        @staticmethod
        def get_connection(_dsn):
            opened.append(Store())
            return opened[-1]

    lease = _bounded_store_lease_factory(
        work_pg=WorkPg,
        work_dsn="postgresql://work",
        repository_ids=frozenset({"repo-a", "repo-b"}),
        max_connections=1,
        acquire_timeout=0.05,
    )

    with lease("repo-a"):
        with pytest.raises(PrivateDeliveryCapacityError), lease("repo-b"):
            pytest.fail("capacity timeout should prevent opening a connection")
        assert len(opened) == 1

    with lease("repo-b"):
        assert len(opened) == 2


def _require_snapshot_owner():
    """The owner-free package suite does not install immutable adapter wheels."""
    if os.getenv("REQUIRE_PINNED_OWNER") == "1":
        from sprintctl import pg
        return pg
    return pytest.importorskip("sprintctl.pg", reason="requires the pinned work owner wheel")


def test_shared_transient_budget_accounts_for_member_and_nested_private_snapshots():
    pg = _require_snapshot_owner()
    from sprintctl.application import ApplicationRejection

    active = set()
    opened = []

    class Connection:
        def __init__(self):
            active.add(self)
            opened.append(self)
            assert len(active) <= 2

        @contextmanager
        def transaction(self):
            yield

        @contextmanager
        def cursor(self):
            yield self

        def execute(self, sql):
            assert sql == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"

        def close(self):
            active.remove(self)

    class WorkPg:
        @staticmethod
        def get_connection(_dsn):
            return pg.PgStore(Connection(), "template", connection_factory=Connection)

    owner = pg.PgStore(object(), "owner", connection_factory=Connection)
    budget = _WorkTransientConnectionBudget(max_connections=2, acquire_timeout=0.01)
    budget.bind(owner)
    member = _member_work_application_factory(owner, SimpleNamespace(postgres=lambda store: store))("repo-a")
    lease = _bounded_store_lease_factory(
        work_pg=WorkPg, work_dsn="postgresql://work", repository_ids=frozenset({"repo-b"}), budget=budget,
    )
    # One private store + its sibling exhaust the same budget as ordinary
    # member snapshots. A refusal opens nothing and never retargets a store.
    with lease("repo-b") as private:
        with pg.repeatable_read_snapshot(private) as nested:
            assert nested.repo_id == private.repo_id == "repo-b"
            assert len(active) == 2
            with pytest.raises(ApplicationRejection) as err:
                with pg.repeatable_read_snapshot(member):
                    pytest.fail("ordinary member snapshot exceeded shared budget")
            assert err.value.code == "postgres-runtime-unavailable"
            assert len(opened) == 2
        with pg.repeatable_read_snapshot(member) as snapshot:
            assert snapshot.repo_id == "repo-a" and len(active) == 2
            with pytest.raises(PrivateDeliveryCapacityError), lease("repo-b"):
                pytest.fail("private delivery exceeded shared budget")
        assert len(active) == 1
    assert not active and owner.repo_id == "owner"
    with pg.repeatable_read_snapshot(member):
        assert len(active) == 1
    assert not active


def test_shared_transient_budget_rejects_concurrent_third_connection_until_release():
    pg = _require_snapshot_owner()
    from sprintctl.application import ApplicationRejection

    admitted = threading.Event()
    release = threading.Event()
    opened = []
    errors = []

    class Connection:
        def __init__(self):
            opened.append(self)
            self.closed = False

        @contextmanager
        def transaction(self):
            yield

        @contextmanager
        def cursor(self):
            yield self

        def execute(self, _sql):
            pass

        def close(self):
            self.closed = True

    class WorkPg:
        @staticmethod
        def get_connection(_dsn):
            return pg.PgStore(Connection(), "template", connection_factory=Connection)

    budget = _WorkTransientConnectionBudget(max_connections=2, acquire_timeout=0.01)
    store = pg.PgStore(object(), "ordinary", connection_factory=Connection)
    budget.bind(store)
    lease = _bounded_store_lease_factory(
        work_pg=WorkPg, work_dsn="postgresql://work", repository_ids=frozenset({"private"}), budget=budget,
    )

    def snapshot_hold():
        try:
            with pg.repeatable_read_snapshot(store):
                admitted.set()
                assert release.wait(timeout=2)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=snapshot_hold)
    thread.start()
    try:
        assert admitted.wait(timeout=2)
        with lease("private"):
            assert len(opened) == 2
            with pytest.raises(ApplicationRejection), pg.repeatable_read_snapshot(store):
                pytest.fail("a third connection was admitted")
            assert len(opened) == 2
    finally:
        release.set()
        thread.join(timeout=2)
    assert not thread.is_alive() and not errors
    assert all(conn.closed for conn in opened)
    with lease("private"):
        assert len(opened) == 3
    assert all(conn.closed for conn in opened)


def test_two_private_holders_with_nested_snapshots_have_bounded_refusals():
    """Future nested paths cannot wait indefinitely while both slots are held."""
    pg = _require_snapshot_owner()
    from sprintctl.application import ApplicationRejection

    occupied = threading.Barrier(2, timeout=2)
    attempts_finished = threading.Barrier(2, timeout=2)
    opened = []
    errors = []
    refusals = []

    def never_connect():
        pytest.fail("nested connection exceeded shared capacity")

    class WorkPg:
        @staticmethod
        def get_connection(_dsn):
            conn = SimpleNamespace(closed=False)
            def close():
                conn.closed = True
            conn.close = close
            opened.append(conn)
            return pg.PgStore(conn, "template", connection_factory=never_connect)

    budget = _WorkTransientConnectionBudget(max_connections=2, acquire_timeout=0.01)
    lease = _bounded_store_lease_factory(
        work_pg=WorkPg, work_dsn="postgresql://work", repository_ids=frozenset({"a", "b"}), budget=budget,
    )

    def holder(repo_id):
        try:
            with lease(repo_id) as store:
                occupied.wait()
                with pytest.raises(ApplicationRejection) as refusal, pg.repeatable_read_snapshot(store):
                    pytest.fail("admitted extra snapshot")
                refusals.append(refusal.value.code)
                # Both parents remain occupied until both attempts return.
                attempts_finished.wait()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=holder, args=(repo_id,)) for repo_id in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
        assert not thread.is_alive()
    assert not errors and refusals == ["postgres-runtime-unavailable"] * 2
    assert len(opened) == 2 and all(conn.closed for conn in opened)
    with lease("a"), lease("b"):
        assert len(opened) == 4
    assert all(conn.closed for conn in opened)


def test_shared_transient_budget_releases_after_open_and_body_errors():
    pg = _require_snapshot_owner()

    budget = _WorkTransientConnectionBudget(max_connections=1, acquire_timeout=0)
    owner = pg.PgStore(object(), "owner")
    budget.bind(owner)

    def fail_open():
        raise RuntimeError("connect failure")

    owner.connection_factory = fail_open
    with pytest.raises(RuntimeError, match="connect failure"), pg.repeatable_read_snapshot(owner):
        pytest.fail("failed connection should never yield")

    closed = []

    class WorkPg:
        @staticmethod
        def get_connection(_dsn):
            return pg.PgStore(SimpleNamespace(close=lambda: closed.append(True)), "template")

    lease = _bounded_store_lease_factory(
        work_pg=WorkPg, work_dsn="postgresql://work", repository_ids=frozenset({"repo-b"}), budget=budget,
    )
    with pytest.raises(RuntimeError, match="body failure"), lease("repo-b"):
        raise RuntimeError("body failure")
    assert closed == [True]
    with budget.snapshot_admission():
        pass


def test_hosted_budget_refuses_owner_without_snapshot_admission_contract():
    with pytest.raises(CompositionError, match="lacks snapshot admission"):
        _WorkTransientConnectionBudget().bind(SimpleNamespace())


def test_checked_in_manifest_pins_work_audit_and_knowledge() -> None:
    manifest = CompositionManifest.load(ROOT / "composition" / "adapter-pins.json")
    # S2 item 4 unbound the execution (ActionQ) and kctl knowledge domains;
    # knowledge is now the released vuoro-workspace owner.
    assert {pin.domain for pin in manifest.adapters} == {"work", "audit", "knowledge"}
    assert not {"actionq", "actionq-contracts", "kctl"} & {
        lock.distribution for lock in manifest.release_locks
    }
    assert all(len(pin.source_revision) == 40 for pin in manifest.adapters)
    assert all(len(pin.artifact_sha256) == 64 for pin in manifest.adapters)
    assert all(pin.lock_kind == "adapter" for pin in manifest.adapters)
    assert all("migration_entrypoint" not in descriptor.__dict__ for descriptor in manifest.runtime_descriptors)


def _shared_dependency_manifest() -> dict:
    return json.loads(
        (ROOT / "composition" / "adapter-pins.json").read_text(encoding="utf-8")
    )


def test_shared_dependency_is_reusable_and_fetched_and_attested_once(tmp_path: Path) -> None:
    raw = _shared_dependency_manifest()
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    manifest = CompositionManifest.load(path)
    assert [lock.lock_id for lock in manifest.release_locks].count("vuoro-schema-runtime") == 1
    # Shared by the audit and knowledge descriptors, locked, fetched and attested once.
    assert sum(
        "vuoro-schema-runtime" in descriptor.dependency_lock_ids
        for descriptor in manifest.runtime_descriptors
    ) == 2

    fetch_spec = importlib.util.spec_from_file_location(
        "fetch_pins", ROOT.parents[1] / "scripts" / "fetch_pinned_adapters.py"
    )
    assert fetch_spec and fetch_spec.loader
    fetcher = importlib.util.module_from_spec(fetch_spec)
    fetch_spec.loader.exec_module(fetcher)
    fetched = fetcher.artifact_pins(raw)
    assert [lock_id for lock_id, _ in fetched].count("vuoro-schema-runtime") == 1

    attest_spec = importlib.util.spec_from_file_location(
        "attest_composition", ROOT.parents[1] / "scripts" / "attest_installed_composition.py"
    )
    assert attest_spec and attest_spec.loader
    attester = importlib.util.module_from_spec(attest_spec)
    attest_spec.loader.exec_module(attester)
    assert [entry["lock_id"] for entry in attester._pinned(raw)].count("vuoro-schema-runtime") == 1


def test_runtime_and_fetcher_share_v3_dependency_policy(tmp_path: Path) -> None:
    raw = _shared_dependency_manifest()
    shared_runtime = next(
        lock for lock in raw["release_locks"] if lock["lock_id"] == "vuoro-schema-runtime"
    )
    shared_runtime["source_repository"] = "https://github.com/example/vuoro"
    shared_runtime["artifact_url"] = "https://github.com/example/vuoro/releases/download/vuoro-schema-runtime-v0.1.0/vuoro_schema_runtime-0.1.0-py3-none-any.whl"
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(CompositionError, match="canonical Vuoro"):
        CompositionManifest.load(path)
    fetch_spec = importlib.util.spec_from_file_location(
        "fetch_pins", ROOT.parents[1] / "scripts" / "fetch_pinned_adapters.py"
    )
    assert fetch_spec and fetch_spec.loader
    fetcher = importlib.util.module_from_spec(fetch_spec)
    fetch_spec.loader.exec_module(fetcher)
    with pytest.raises(SystemExit, match="canonical Vuoro"):
        fetcher.artifact_pins(raw)


def _with_foreign_owner_dependency(raw: dict) -> None:
    # The checked-in manifest no longer carries an owner-dependency lock (the
    # ActionQ contracts companion left with the execution domain), so graft a
    # synthetic one from a different repository onto the audit descriptor.
    raw["release_locks"].append({
        "lock_id": "audit-contracts",
        "lock_kind": "owner-dependency",
        "source_repository": "https://github.com/example/auditctl",
        "source_revision": "0" * 40,
        "artifact_url": "https://github.com/example/auditctl/releases/download/v0.1.0/auditctl_contracts-0.1.0-py3-none-any.whl",
        "artifact_sha256": "1" * 64,
        "distribution": "auditctl-contracts",
        "distribution_version": "0.1.0",
    })
    audit = next(item for item in raw["runtime_descriptors"] if item["domain"] == "audit")
    audit["dependency_lock_ids"].insert(0, "audit-contracts")


def _lock(raw: dict, lock_id: str) -> dict:
    return next(lock for lock in raw["release_locks"] if lock["lock_id"] == lock_id)


@pytest.mark.parametrize("mutation, message", [
    (lambda raw: _lock(raw, "work-adapter").update(lock_kind="shared-dependency"), "primary"),
    (lambda raw: _lock(raw, "vuoro-schema-runtime").update(lock_kind="adapter"), "adapter"),
    (_with_foreign_owner_dependency, "same owner"),
    (lambda raw: _lock(raw, "work-adapter").update(artifact_sha256="x" * 64), "artifact"),
])
def test_attester_rejects_the_same_v3_policy_mutations_as_runtime(
    mutation, message: str,
) -> None:
    raw = json.loads(
        (ROOT / "composition" / "adapter-pins.json").read_text(encoding="utf-8")
    )
    mutation(raw)
    spec = importlib.util.spec_from_file_location(
        "attest_composition", ROOT.parents[1] / "scripts" / "attest_installed_composition.py"
    )
    assert spec and spec.loader
    attester = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(attester)
    with pytest.raises(SystemExit, match=message):
        attester._pinned(raw)


def test_v3_composition_fails_closed_on_duplicate_and_orphan_release_locks(
    tmp_path: Path,
) -> None:
    source = ROOT / "composition" / "adapter-pins.json"
    raw = json.loads(source.read_text(encoding="utf-8"))
    path = tmp_path / "manifest.json"

    duplicate = raw["release_locks"][0].copy()
    duplicate["lock_id"] = "duplicate-work"
    raw["release_locks"].append(duplicate)
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(CompositionError, match="duplicate distributions"):
        CompositionManifest.load(path)

    raw = json.loads(source.read_text(encoding="utf-8"))
    for item in raw["runtime_descriptors"]:
        if item["domain"] in {"audit", "knowledge"}:
            # Leaves the shared schema-runtime lock referenced by no descriptor.
            item["dependency_lock_ids"] = [
                lock_id for lock_id in item["dependency_lock_ids"] if lock_id != "vuoro-schema-runtime"
            ]
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(CompositionError, match="must be referenced|orphan"):
        CompositionManifest.load(path)


def test_checked_in_adapter_artifact_urls_are_immutable_github_release_wheels() -> None:
    manifest = CompositionManifest.load(ROOT / "composition" / "adapter-pins.json")
    for pin in manifest.adapters:
        assert pin.artifact_url.startswith("https://github.com/")
        assert "/releases/download/" in pin.artifact_url
        assert pin.artifact_url.endswith(".whl")


def test_checked_in_adapter_artifact_urls_are_source_named_or_exact_semver_releases() -> None:
    manifest = CompositionManifest.load(ROOT / "composition" / "adapter-pins.json")
    for pin in manifest.adapters:
        tag = pin.artifact_url.split("/releases/download/", 1)[1].split("/", 1)[0]
        exact_owner_semver = (
            pin.artifact_url.startswith(pin.source_repository.rstrip("/") + "/releases/download/")
            and tag in {
                f"v{pin.distribution_version}",
                f"{pin.distribution}-v{pin.distribution_version}",
            }
        )
        assert pin.source_revision[:7] in tag or exact_owner_semver


@pytest.mark.parametrize("manifest_name", ["adapter-pins.json", "lane-adapter-pins.json", "budget-adapter-pins.json"])
def test_checked_in_work_pin_is_the_schema38_release(manifest_name: str) -> None:
    # Work stays at schema 38. Sprintctl 0.36.0 ends attempt authorizations and refuses self-acceptance.
    pin = CompositionManifest.load(ROOT / "composition" / manifest_name).pin("work")
    assert (
        pin.source_revision,
        pin.distribution_version,
        pin.api_version,
        pin.schema_version,
    ) == (
        "e45cdbbd4cb54cefe1767a54130fa9ce264eecf2",
        "0.36.0",
        "work-api/v1",
        "work-schema/v1",
    )
    assert pin.artifact_url.endswith(
        "/v0.36.0/sprintctl-0.36.0-py3-none-any.whl"
    )
    assert pin.artifact_sha256 == (
        "f3c31eeb3d7f98f07e4817c592ff0bac8261064bc497377c95281374c3f928d8"
    )
    assert [
        (item.lock_id, item.lock_kind, item.distribution, item.distribution_version)
        for item in pin.dependencies
    ] == [("vuoro-adapter-kit", "shared-dependency", "vuoro-adapter-kit", "0.2.2")]
    assert (pin.adapter_module, pin.register) == (
        "sprintctl.vuoro_adapter",
        "register_work_catalog",
    )


def test_checked_in_knowledge_pin_is_vuoro_workspace_013_release() -> None:
    manifest = CompositionManifest.load(ROOT / "composition" / "adapter-pins.json")
    pin = manifest.pin("knowledge")
    assert (
        pin.source_repository,
        pin.source_revision,
        pin.distribution,
        pin.distribution_version,
        pin.artifact_url,
        pin.artifact_sha256,
    ) == (
        "https://github.com/bayleafwalker/vuoro",
        "0856ccce63561c2c1438a510cb4ffc66d8ae5c3a",
        "vuoro-workspace",
        "0.1.4",
        "https://github.com/bayleafwalker/vuoro/releases/download/vuoro-workspace-v0.1.4/vuoro_workspace-0.1.4-py3-none-any.whl",
        "c805491fc9795ee27c1c535f15dba603d9fda2ae3e71d517cdd8706ac5c9c1c3",
    )
    assert (pin.adapter_module, pin.register, pin.api_version, pin.schema_version) == (
        "vuoro_workspace.vuoro_adapter",
        "register_knowledge_catalog",
        "vuoro-workspace/v1",
        "knowledge-schema/v1",
    )
    assert {dependency.lock_id for dependency in pin.dependencies} == {"vuoro-adapter-kit", "vuoro-schema-runtime"}


def test_checked_in_audit_pin_is_auditctl_040_with_released_shared_dependencies() -> None:
    manifest = CompositionManifest.load(ROOT / "composition" / "adapter-pins.json")
    pin = manifest.pin("audit")
    assert (
        pin.source_repository,
        pin.source_revision,
        pin.distribution,
        pin.distribution_version,
        pin.artifact_url,
        pin.artifact_sha256,
    ) == (
        "https://github.com/bayleafwalker/auditctl",
        "ebe2bc9d8c33ea90e743ce6cab35baa94a1f62b1",
        "auditctl",
        "0.4.0",
        "https://github.com/bayleafwalker/auditctl/releases/download/auditctl-v0.4.0/auditctl-0.4.0-py3-none-any.whl",
        "8c0fd0b1a7cc74ce5b4a3251a3a8fd87691076807f405ee01a29bfa17d7cc1e1",
    )
    assert (pin.adapter_module, pin.register, pin.api_version, pin.schema_version) == (
        "auditctl.vuoro_adapter",
        "VuoroAuditAdapter.register",
        "audit/v1",
        "audit-schema/v1",
    )
    assert [(dependency.lock_id, dependency.lock_kind, dependency.distribution,
             dependency.source_revision, dependency.artifact_url,
             dependency.artifact_sha256, dependency.distribution_version)
            for dependency in pin.dependencies] == [
        (
            "vuoro-adapter-kit",
            "shared-dependency",
            "vuoro-adapter-kit",
            "380f11a851422f108feca1c82272f236b43aa1b3",
            "https://github.com/bayleafwalker/vuoro/releases/download/vuoro-adapter-kit-v0.2.2/vuoro_adapter_kit-0.2.2-py3-none-any.whl",
            "6d78c2f05a8e3a72c480b0e333232bc90ccee1a36b71fba09f5bc8fc8e5377fa",
            "0.2.2",
        ),
        (
            "vuoro-schema-runtime",
            "shared-dependency",
            "vuoro-schema-runtime",
            "a002e503dc1fa2f04858b04b581f5fcdfa0e7f3c",
            "https://github.com/bayleafwalker/vuoro/releases/download/vuoro-schema-runtime-v0.1.0/vuoro_schema_runtime-0.1.0-py3-none-any.whl",
            "b66c9357c99aa9e1a7353991ce54105a8621958ecfac47f8c121d80b90b77912",
            "0.1.0",
        ),
    ]


def test_work_resource_visibility_requires_a_separate_injected_policy() -> None:
    captured = {}

    class Registry:
        def has_resource_kind(self, resource_kind):
            return resource_kind == "work.maintenance-capability"

        def register_resource_visibility(self, resource_kind, guard, **options):
            captured.update(kind=resource_kind, guard=guard, options=options)

    class ScopedApplication:
        def maintenance_resource_visible(self, resource_ref, *, authorized):
            captured["owner_decision"] = (resource_ref, authorized)
            return authorized

    class WorkApplication:
        def _scoped_for(self, repo_id):
            captured["repo_id"] = repo_id
            return ScopedApplication()

    with pytest.raises(CompositionError, match="observation policy is required"):
        _bind_work_resource_visibility(Registry(), WorkApplication(), None)

    policy_calls = []
    _bind_work_resource_visibility(
        Registry(), WorkApplication(),
        lambda context, resource_ref: policy_calls.append(
            (context.identity.actor, context.repo_id, resource_ref)
        ) or context.identity.actor == "allowed",
    )
    identity = Identity(
        actor="denied", environment="vuoro-dev",
        authorities=frozenset({"work:maintenance"}),
        repo_ids=frozenset({"sprintctl"}),
    )
    context = InvocationContext(
        identity=identity, request_id="request", basis_revision=None,
        catalog_revision="revision", idempotency_requirement="not-allowed",
        idempotency_key=None, repo_id="sprintctl",
    )
    reference = "smr1_" + "A" * 43
    assert captured["guard"](reference, context) is False
    assert captured["owner_decision"] == (reference, False)
    assert policy_calls == [("denied", "sprintctl", reference)]


def test_production_observation_policy_is_strict_actor_repo_only(tmp_path) -> None:
    path = tmp_path / "observers.json"
    path.write_text(json.dumps({
        "schema_version": "vuoro-work-resource-observers/v1",
        "grants": [{"actor": "allowed", "repo_ids": ["sprintctl"]}],
    }), encoding="utf-8")
    policy = _load_work_resource_observation_authorizer(path)
    context = lambda actor, repo_id="sprintctl": InvocationContext(
        identity=Identity(
            actor=actor, environment="vuoro-dev",
            authorities=frozenset({"work:maintenance"}),
            repo_ids=frozenset({"sprintctl"}),
        ),
        request_id="request", basis_revision=None, catalog_revision="revision",
        idempotency_requirement="not-allowed", idempotency_key=None,
        repo_id=repo_id,
    )
    assert policy(context("allowed"), "smr1_" + "A" * 43)
    assert not policy(context("denied"), "smr1_" + "A" * 43)
    assert not policy(context("allowed", "foreign"), "smr1_" + "A" * 43)
    with pytest.raises(CompositionError, match="v1 shape"):
        path.write_text('{"schema_version":"vuoro-work-resource-observers/v1","grants":[],"extra":true}')
        _load_work_resource_observation_authorizer(path)


def test_checked_in_project_binding_is_immutable_and_canonical() -> None:
    raw = json.loads(
        (ROOT / "composition" / "project-bindings.json").read_text(encoding="utf-8")
    )
    bindings = load_project_bindings(raw)
    assert len(bindings) == 1
    binding = bindings[0]
    assert binding.project_id == "981b2073-d7af-4c28-bff3-3cf807495fba"
    assert binding.repo_ids == (
        "agentops", "vuoro", "sprintctl", "kctl", "actionq"
    )
    assert binding.source_revision == "8ea94af795862da34e718b1fcc08644d43756205"
    assert binding.source_sha256 == "7ff7c4022017d427ee1e6de648b72aaef2d71056e8abef8042cd22e517da1870"


def test_project_bindings_path_can_be_supplied_by_a_runtime_mount() -> None:
    mounted = "/etc/vuoro/bindings/bindings.json"
    assert _runtime_path(
        "VUORO_PROJECT_BINDINGS_FILE",
        {},
        default="/opt/vuoro/composition/project-bindings.json",
        mounted_path=mounted,
    ) == Path("/opt/vuoro/composition/project-bindings.json")
    assert _runtime_path(
        "VUORO_PROJECT_BINDINGS_FILE",
        {"VUORO_PROJECT_BINDINGS_FILE": mounted},
        default="/opt/vuoro/composition/project-bindings.json",
        mounted_path=mounted,
    ) == Path(mounted)
    with pytest.raises(CompositionError, match="approved Cloud binding mount"):
        _runtime_path(
            "VUORO_PROJECT_BINDINGS_FILE",
            {"VUORO_PROJECT_BINDINGS_FILE": ""},
            default="/opt/vuoro/composition/project-bindings.json",
            mounted_path=mounted,
        )
    with pytest.raises(CompositionError, match="approved Cloud binding mount"):
        _runtime_path(
            "VUORO_PROJECT_BINDINGS_FILE",
            {"VUORO_PROJECT_BINDINGS_FILE": "/tmp/arbitrary.json"},
            default="/opt/vuoro/composition/project-bindings.json",
            mounted_path=mounted,
        )
    gateway_key = "/etc/vuoro/identity/gateway-public.pem"
    assert _runtime_path(
        "VUORO_GATEWAY_PUBLIC_KEY_FILE",
        {"VUORO_GATEWAY_PUBLIC_KEY_FILE": gateway_key},
        default=gateway_key,
        mounted_path=gateway_key,
        mount_label="approved Cloud gateway key mount",
    ) == Path(gateway_key)
    with pytest.raises(CompositionError, match="approved Cloud gateway key mount"):
        _runtime_path(
            "VUORO_GATEWAY_PUBLIC_KEY_FILE",
            {"VUORO_GATEWAY_PUBLIC_KEY_FILE": "/tmp/gateway.pem"},
            default=gateway_key,
            mounted_path=gateway_key,
            mount_label="approved Cloud gateway key mount",
        )


def test_cloud_rendered_environment_and_dsn_aliases_are_compatible() -> None:
    assert _runtime_env(
        "VUORO_ENVIRONMENT_NAME",
        {"VUORO_ENVIRONMENT": "vuoro-cloud"},
        aliases=("VUORO_ENVIRONMENT",),
    ) == "vuoro-cloud"
    assert _runtime_env(
        "VUORO_WORK_RUNTIME_DSN",
        {"VUORO_WORK_DSN": "postgresql://work"},
        aliases=("VUORO_WORK_DSN",),
    ) == "postgresql://work"


def _hosted_binding(*, projects: list[dict] | None = None) -> dict:
    return {
        "schema_version": "vuoro-project-bindings/v1",
        "environment": "vuoro-cloud-ws-01k111111111",
        "projects": (
            projects
            if projects is not None
            else [
                {
                    "project_id": "01K22222222222222222222222",
                    "descriptor_digest": "sha256:" + "a" * 64,
                    "repositories": [
                        {
                            "repo_id": "repo-a",
                            "git_remote": "https://github.com/example/repo-a",
                            "commit_sha": "b" * 40,
                        }
                    ],
                }
            ]
        ),
    }


_HOSTED_ENVIRONMENT = "vuoro-cloud-ws-01k111111111"


def test_startup_loader_accepts_the_cloud_document_and_default_file(tmp_path: Path) -> None:
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps(_hosted_binding()), encoding="utf-8")
    loaded = _load_project_binding_for_composition(
        path, expected_environment=_HOSTED_ENVIRONMENT
    )
    assert loaded.project_id == "01K22222222222222222222222"
    assert loaded.repo_ids == ("repo-a",)
    assert loaded.members[0].commit_sha == "b" * 40
    assert loaded.environment == _HOSTED_ENVIRONMENT
    assert loaded.descriptor_digest == "sha256:" + "a" * 64


def test_startup_loader_rejects_a_hosted_environment_mismatch(tmp_path: Path) -> None:
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps(_hosted_binding()), encoding="utf-8")
    with pytest.raises(CompositionError, match="does not match"):
        _load_project_binding_for_composition(
            path, expected_environment="vuoro-cloud-ws-other"
        )


def test_startup_loader_rejects_hosted_binding_without_expected_environment(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps(_hosted_binding()), encoding="utf-8")
    with pytest.raises(CompositionError, match="required for hosted"):
        _load_project_binding_for_composition(path)


@pytest.mark.parametrize("expected", ["", " leading", "trailing ", "bad\x00name"])
def test_startup_loader_rejects_invalid_expected_environment(
    tmp_path: Path, expected: str
) -> None:
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps(_hosted_binding()), encoding="utf-8")
    with pytest.raises(CompositionError, match="non-empty environment"):
        _load_project_binding_for_composition(
            path, expected_environment=expected
        )


def test_startup_loader_preserves_canonical_default_without_hosted_environment(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bindings.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "vuoro-project-bindings/v1",
                "bindings": [
                    {
                        "project_id": "981b2073-d7af-4c28-bff3-3cf807495fba",
                        "home_repo": "repo-a",
                        "members": [{"repo_id": "repo-a"}],
                        "source_repository": "https://github.com/example/repo-a",
                        "source_revision": "a" * 40,
                        "source_path": "project.toml",
                        "source_sha256": "b" * 64,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    loaded = _load_project_binding_for_composition(path)
    assert loaded.environment is None
    assert loaded.home_repo == "repo-a"


def test_hosted_binding_cannot_fall_back_to_static_identity_mode() -> None:
    hosted = SimpleNamespace(environment=_HOSTED_ENVIRONMENT)
    local = SimpleNamespace(environment=None)

    with pytest.raises(CompositionError, match="require gateway assertion"):
        _validate_identity_mode(hosted, gateway_key_configured=False)
    _validate_identity_mode(hosted, gateway_key_configured=True)
    _validate_identity_mode(local, gateway_key_configured=False)


@pytest.mark.parametrize("hosted,gateway", [(True, True), (True, False), (False, True)])
def test_kubernetes_mode_is_unavailable_for_hosted_gateway_compositions(hosted, gateway):
    binding = SimpleNamespace(environment=_HOSTED_ENVIRONMENT if hosted else None)
    with pytest.raises(CompositionError, match="cannot be combined with hosted"):
        _validate_identity_mode(binding, gateway_key_configured=gateway, kubernetes_configured=True)


def test_startup_loader_rejects_many_projects(tmp_path: Path) -> None:
    path = tmp_path / "bindings.json"
    documents = _hosted_binding()
    second = dict(documents["projects"][0])
    second["project_id"] = "01K33333333333333333333333"
    documents["projects"].append(second)
    path.write_text(json.dumps(documents), encoding="utf-8")
    with pytest.raises(CompositionError, match="exactly one"):
        _load_project_binding_for_composition(
            path, expected_environment=_HOSTED_ENVIRONMENT
        )


@pytest.mark.parametrize(
    "contents", ["", "{", b"{\xff"], ids=["empty", "bad-json", "bad-utf8"]
)
def test_startup_loader_normalizes_json_and_utf8_failures(tmp_path: Path, contents) -> None:
    path = tmp_path / "bindings.json"
    path.write_bytes(contents if isinstance(contents, bytes) else contents.encode())
    with pytest.raises(CompositionError, match="cannot load mounted"):
        _load_project_bindings_file(path)


def test_startup_loader_rejects_an_empty_cloud_project_list(tmp_path: Path) -> None:
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps(_hosted_binding(projects=[])), encoding="utf-8")
    with pytest.raises(CompositionError, match="exactly one"):
        _load_project_binding_for_composition(
            path, expected_environment=_HOSTED_ENVIRONMENT
        )


def test_startup_loader_rejects_directory_unreadable_and_broken_link(
    tmp_path: Path, monkeypatch
) -> None:
    directory = tmp_path / "bindings-dir"
    directory.mkdir()
    with pytest.raises(CompositionError, match="cannot load mounted"):
        _load_project_bindings_file(directory)

    broken = tmp_path / "broken.json"
    broken.symlink_to(tmp_path / "missing.json")
    with pytest.raises(CompositionError, match="cannot load mounted"):
        _load_project_bindings_file(broken)

    unreadable = tmp_path / "unreadable.json"
    unreadable.write_text(json.dumps(_hosted_binding()), encoding="utf-8")
    original_read_bytes = Path.read_bytes

    def deny_read(path: Path) -> bytes:
        if path == unreadable:
            raise PermissionError("permission denied")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", deny_read)
    with pytest.raises(CompositionError, match="cannot load mounted"):
        _load_project_bindings_file(unreadable)


def test_startup_loader_accepts_a_configmap_style_symlink_inside_trusted_root(
    tmp_path: Path,
) -> None:
    root = tmp_path / "etc" / "vuoro"
    binding_dir = root / "bindings"
    data_dir = root / "..data"
    binding_dir.mkdir(parents=True)
    data_dir.mkdir()
    target = data_dir / "bindings.json"
    target.write_text(json.dumps(_hosted_binding()), encoding="utf-8")
    mounted = binding_dir / "bindings.json"
    mounted.symlink_to(Path("..") / "..data" / "bindings.json")
    loaded = _load_project_binding_for_composition(
        mounted, trusted_root=root, expected_environment=_HOSTED_ENVIRONMENT
    )
    assert loaded.project_id == "01K22222222222222222222222"

    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_hosted_binding()), encoding="utf-8")
    mounted.unlink()
    mounted.symlink_to(outside)
    with pytest.raises(CompositionError, match="trusted ConfigMap root"):
        _load_project_bindings_file(mounted, trusted_root=root)


def test_artifact_verification_fails_closed_on_mismatch(tmp_path: Path) -> None:
    source = ROOT / "composition" / "adapter-pins.json"
    raw = json.loads(source.read_text(encoding="utf-8"))
    artifact = tmp_path / "sprintctl-0.2.0-py3-none-any.whl"
    artifact.write_bytes(b"immutable-work-adapter")
    raw["runtime_descriptors"] = [raw["runtime_descriptors"][0]]
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(CompositionError, match="must pin work, audit and knowledge"):
        CompositionManifest.load(path)
    raw = json.loads(source.read_text(encoding="utf-8"))
    raw["release_locks"][0]["artifact_sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    path.write_text(json.dumps(raw), encoding="utf-8")
    manifest = CompositionManifest.load(path)
    with pytest.raises(CompositionError, match="unavailable"):
        verify_adapter_artifacts(manifest, tmp_path)


def test_load_and_verify_accept_a_shared_filename_with_an_identical_digest(tmp_path: Path) -> None:
    """Amendment 2 / D-6: two release locks may stage the same wheel filename
    as long as their digests agree -- covering both CompositionManifest.load's
    filename-collision block and verify_adapter_artifacts, per the design
    freeze's prescribed test (a)."""
    from vuoro_service.composition import ReleaseLock

    source = ROOT / "composition" / "adapter-pins.json"
    raw = json.loads(source.read_text(encoding="utf-8"))
    work_lock = next(lock for lock in raw["release_locks"] if lock["lock_id"] == "work-adapter")
    artifact = tmp_path / work_lock["artifact_url"].rsplit("/", 1)[-1]
    artifact.write_bytes(b"same-filename-same-digest")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    work_lock["artifact_sha256"] = digest
    duplicate = dict(work_lock, lock_id="work-adapter-dup", lock_kind="owner-dependency",
                      distribution="sprintctl-dup")
    raw["release_locks"].append(duplicate)
    for descriptor in raw["runtime_descriptors"]:
        if descriptor["domain"] == "work":
            descriptor["dependency_lock_ids"].append("work-adapter-dup")
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    manifest = CompositionManifest.load(path)
    filenames = {lock.artifact_url.rsplit("/", 1)[-1] for lock in manifest.release_locks
                 if lock.lock_id in ("work-adapter", "work-adapter-dup")}
    assert filenames == {artifact.name}

    # verify_adapter_artifacts checks every lock in the manifest, so isolate
    # the two colliding locks (rather than staging real wheels for the whole
    # composition) to prove they are individually accepted on a matching
    # digest.
    colliding = tuple(ReleaseLock.from_dict(lock) for lock in raw["release_locks"]
                       if lock["lock_id"] in ("work-adapter", "work-adapter-dup"))
    verify_adapter_artifacts(SimpleNamespace(release_locks=colliding), tmp_path)


def test_load_and_verify_reject_a_shared_filename_with_a_differing_digest(tmp_path: Path) -> None:
    """The negative half of the same falsifier (design freeze test (b)): a
    shared filename with a DIFFERING digest must still be rejected, by both
    CompositionManifest.load and verify_adapter_artifacts."""
    from vuoro_service.composition import ReleaseLock

    source = ROOT / "composition" / "adapter-pins.json"
    raw = json.loads(source.read_text(encoding="utf-8"))
    work_lock = next(lock for lock in raw["release_locks"] if lock["lock_id"] == "work-adapter")
    artifact = tmp_path / work_lock["artifact_url"].rsplit("/", 1)[-1]
    artifact.write_bytes(b"same-filename-differing-digest")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    work_lock["artifact_sha256"] = digest
    duplicate = dict(work_lock, lock_id="work-adapter-dup", lock_kind="owner-dependency",
                      distribution="sprintctl-dup", artifact_sha256="f" * 64)
    raw["release_locks"].append(duplicate)
    for descriptor in raw["runtime_descriptors"]:
        if descriptor["domain"] == "work":
            descriptor["dependency_lock_ids"].append("work-adapter-dup")
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(CompositionError, match="differing digests"):
        CompositionManifest.load(path)

    # verify_adapter_artifacts enforces the same guard independently of
    # load(): isolate just the two colliding locks (load() would have
    # already rejected the full manifest) and confirm the digest mismatch is
    # still caught -- the first lock's real wheel/digest verifies cleanly,
    # then the second lock's differing digest is rejected on the filename it
    # shares with the first, before any second file read is attempted.
    colliding = tuple(ReleaseLock.from_dict(lock) for lock in raw["release_locks"]
                       if lock["lock_id"] in ("work-adapter", "work-adapter-dup"))
    with pytest.raises(CompositionError, match="differing digests"):
        verify_adapter_artifacts(SimpleNamespace(release_locks=colliding), tmp_path)


def test_attester_accepts_a_shared_filename_with_an_identical_digest_and_rejects_a_differing_one() -> None:
    """The deploy-time attestation script (scripts/attest_installed_composition.py)
    is an independent rule-8 enforcer -- shipped into the image -- so the
    Amendment 2 / D-6 filename->digest refinement must hold there too, not
    only in CompositionManifest.load, verify_adapter_artifacts, and
    fetch_pinned_adapters.artifact_pins."""
    spec = importlib.util.spec_from_file_location(
        "attest_composition", ROOT.parents[1] / "scripts" / "attest_installed_composition.py"
    )
    assert spec and spec.loader
    attester = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(attester)

    raw = json.loads((ROOT / "composition" / "adapter-pins.json").read_text(encoding="utf-8"))
    work_lock = next(lock for lock in raw["release_locks"] if lock["lock_id"] == "work-adapter")
    same_digest = dict(work_lock, lock_id="work-adapter-dup", lock_kind="owner-dependency",
                        distribution="sprintctl-dup")
    raw["release_locks"].append(same_digest)
    for descriptor in raw["runtime_descriptors"]:
        if descriptor["domain"] == "work":
            descriptor["dependency_lock_ids"].append("work-adapter-dup")
    pinned = attester._pinned(raw)
    assert [entry["lock_id"] for entry in pinned].count("work-adapter-dup") == 1

    raw["release_locks"][-1]["artifact_sha256"] = "f" * 64
    with pytest.raises(SystemExit, match="staged with differing digests"):
        attester._pinned(raw)


def test_installed_attestation_binds_each_runtime_import_to_the_release_lock(tmp_path: Path, monkeypatch) -> None:
    manifest_path = ROOT / "composition" / "adapter-pins.json"
    manifest = CompositionManifest.load(manifest_path)
    attestation_path = tmp_path / "installed.json"
    attestation_path.write_text(json.dumps({
        "schema_version": "vuoro-installed-composition/v1",
        "verified": True,
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "distributions": [
            {
                "lock_id": lock.lock_id,
                "lock_kind": lock.lock_kind,
                "distribution": lock.distribution,
                "expected_version": lock.distribution_version,
                "artifact_sha256": lock.artifact_sha256,
                "installed_files_sha256": f"files:{lock.distribution}",
                "installed_files_count": 3,
            }
            for lock in manifest.release_locks
        ],
    }), encoding="utf-8")
    monkeypatch.setattr(
        "vuoro_service.composition._installed_files_digest",
        lambda name: (f"files:{name}", 3),
    )
    verify_installed_composition(manifest, manifest_path, attestation_path)

    raw = json.loads(attestation_path.read_text(encoding="utf-8"))
    raw["distributions"][0]["installed_files_sha256"] = "tampered"
    attestation_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(CompositionError, match="installed files"):
        verify_installed_composition(manifest, manifest_path, attestation_path)


def test_identity_registry_is_environment_bound_and_never_accepts_short_tokens(tmp_path: Path) -> None:
    path = tmp_path / "identities.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "vuoro-identities/v1",
                "identities": {
                    "x" * 32: {
                        "actor": "test:developer",
                        "principal_id": "vuoro-static:developer:0",
                        "environment": "vuoro-dev",
                        "authorities": ["work.read"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert load_identities(path, environment="vuoro-dev")
    with pytest.raises(CompositionError, match="not bound"):
        load_identities(path, environment="production")


def test_identity_registry_supports_a_production_environment_binding(tmp_path: Path) -> None:
    path = tmp_path / "identities.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "vuoro-identities/v1",
                "identities": {
                    "y" * 32: {
                        "actor": "test:operator",
                        "principal_id": "vuoro-static:operator:0",
                        "environment": "vuoro-shared",
                        "authorities": ["work.read"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert load_identities(path, environment="vuoro-shared")


def test_identity_registry_requires_repo_ids_for_work_authorities(tmp_path: Path) -> None:
    path = tmp_path / "identities.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "vuoro-identities/v1",
                "identities": {
                    "z" * 32: {
                        "actor": "test:worker",
                        "principal_id": "vuoro-static:worker:0",
                        "environment": "vuoro-dev",
                        "authorities": ["work:read"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CompositionError, match="repo_ids"):
        load_identities(path, environment="vuoro-dev")


def test_identity_registry_authorizes_explicit_repos_and_the_wildcard(
    tmp_path: Path,
) -> None:
    path = tmp_path / "identities.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "vuoro-identities/v1",
                "identities": {
                    "z" * 32: {
                        "actor": "test:worker",
                        "principal_id": "vuoro-static:worker:0",
                        "environment": "vuoro-dev",
                        "authorities": ["work:read"],
                        "repo_ids": ["sprintctl", "agentops"],
                    },
                    "y" * 32: {
                        "actor": "test:host",
                        "principal_id": "vuoro-static:host:0",
                        "environment": "vuoro-dev",
                        "authorities": ["work:read"],
                        "repo_ids": ["*"],
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    resolver = load_identities(path, environment="vuoro-dev")
    scoped = resolver._identities["z" * 32]
    assert scoped.repo_ids == frozenset({"sprintctl", "agentops"})
    assert scoped.authorizes_repo("sprintctl") is True
    assert scoped.authorizes_repo("box") is False

    wildcard = resolver._identities["y" * 32]
    assert wildcard.authorizes_repo("sprintctl") is True
    assert wildcard.authorizes_repo("literally-anything") is True


def test_composition_allows_production_but_rejects_non_deployable_classes() -> None:
    production = {
        "VUORO_ENVIRONMENT_NAME": "vuoro-shared",
        "VUORO_ENVIRONMENT_CLASS": "production",
    }
    with pytest.raises(CompositionError, match="VUORO_COMPOSITION_MANIFEST"):
        create_composed_app(environ=production)
    with pytest.raises(CompositionError, match="deployable environment class"):
        create_composed_app(
            environ={
                "VUORO_ENVIRONMENT_NAME": "vuoro-recovery",
                "VUORO_ENVIRONMENT_CLASS": "recovery",
            }
        )


def test_composition_rejects_environment_record_class_mismatch(tmp_path: Path) -> None:
    record_path = tmp_path / "record.json"
    record_path.write_text(
        json.dumps(
            {
                "schema_version": "environment-record/v1",
                "id": "vuoro-shared",
                "environment_class": "development",
                "revision": 1,
                "roles": [],
                "constraints": [],
                "capabilities": [],
                "runbook_refs": [],
                "identity_bindings": [],
            }
        )
    )
    with pytest.raises(CompositionError, match="does not match"):
        create_composed_app(
            environ={
                "VUORO_ENVIRONMENT_NAME": "vuoro-shared",
                "VUORO_ENVIRONMENT_CLASS": "production",
                "VUORO_ENVIRONMENT_RECORD_PATH": str(record_path),
            }
        )


def test_identity_registry_requires_a_minted_principal_id(tmp_path: Path) -> None:
    """No fallback to actor, because the fallback is the failure.

    Federation ownership binds principal_id forever and has no transfer
    operation, so an actor rename with actor-as-principal would hand every
    resource the first holder owned to whoever holds the name next. A registry
    entry without a minted id is refused rather than defaulted.
    """
    path = tmp_path / "identities.json"

    def registry(**identity) -> dict:
        return {
            "schema_version": "vuoro-identities/v1",
            "identities": {
                "0" * 40: {
                    "actor": "test:developer",
                    "environment": "vuoro-dev",
                    "authorities": ["execution:read"],
                    **identity,
                }
            },
        }

    path.write_text(json.dumps(registry()), encoding="utf-8")
    with pytest.raises(CompositionError, match="unsupported identity fields"):
        load_identities(path, environment="vuoro-dev")

    path.write_text(json.dumps(registry(principal_id="developer")), encoding="utf-8")
    with pytest.raises(CompositionError, match="principal_id"):
        load_identities(path, environment="vuoro-dev")

    path.write_text(
        json.dumps(registry(principal_id="vuoro-static:developer:0")), encoding="utf-8"
    )
    resolver = load_identities(path, environment="vuoro-dev")
    assert resolver._identities["0" * 40].principal_id == "vuoro-static:developer:0"


def test_a_reserved_system_principal_is_exempt_from_minting(tmp_path: Path) -> None:
    """ActionQ's pinned federation-backfill/v1 is a literal on purpose.

    It is half of what makes machine-written changes distinguishable from a
    person's in a change ledger with no provenance column, so the minting rule
    must not be read as requiring every principal id to be issued per subject.
    """
    path = tmp_path / "identities.json"
    path.write_text(json.dumps({
        "schema_version": "vuoro-identities/v1",
        "identities": {
            "1" * 40: {
                "actor": "backfill",
                "environment": "vuoro-dev",
                "authorities": ["federation.backfill"],
                "principal_id": "federation-backfill/v1",
            }
        },
    }), encoding="utf-8")
    resolver = load_identities(path, environment="vuoro-dev")
    assert resolver._identities["1" * 40].principal_id == "federation-backfill/v1"


def _native_identity_registry(**extra):
    return {"schema_version": "vuoro-identities/v1", "identities": {"n" * 40: {
        "actor": "native-reader", "environment": "vuoro-dev",
        "principal_id": "test-issuer:native-reader:0", "authorities": ["work:read", "work:evidence"],
        "repo_ids": ["agentops"], **extra}}}


def test_native_registry_workspace_binding_is_explicit_and_does_not_add_authority(tmp_path):
    path = tmp_path / "identities.json"
    path.write_text(json.dumps(_native_identity_registry(workspace_id="issuer:native-workspace")))
    identity = load_identities(path, environment="vuoro-dev")._identities["n" * 40]
    assert identity.workspace_id == "issuer:native-workspace"
    assert identity.principal_id == "test-issuer:native-reader:0"
    assert identity.authorities == frozenset({"work:read", "work:evidence"})
    assert identity.repo_ids == frozenset({"agentops"})
    assert identity.client_id is None and identity.grant_id is None


def test_native_registry_does_not_infer_workspace_from_actor_environment_or_repository(tmp_path):
    path = tmp_path / "identities.json"
    path.write_text(json.dumps(_native_identity_registry()))
    identity = load_identities(path, environment="vuoro-dev")._identities["n" * 40]
    assert identity.workspace_id is None


@pytest.mark.parametrize("workspace", [None, "", " ", "native workspace", " native", "native\n", 42, True, [], {}])
def test_native_registry_refuses_invalid_explicit_workspace_binding(tmp_path, workspace):
    path = tmp_path / "identities.json"
    path.write_text(json.dumps(_native_identity_registry(workspace_id=workspace)))
    with pytest.raises(CompositionError, match="workspace_id"):
        load_identities(path, environment="vuoro-dev")


@pytest.mark.parametrize("workspace", [None, "issuer:native-workspace"])
def test_native_bearer_caller_cannot_assert_a_workspace_header(tmp_path, workspace):
    from starlette.requests import Request
    path = tmp_path / "identities.json"
    registry = _native_identity_registry(**({"workspace_id": workspace} if workspace else {}))
    path.write_text(json.dumps(registry))
    resolver = load_identities(path, environment="vuoro-dev")
    request = Request({"type": "http", "headers": [
        (b"authorization", ("Bearer " + "n" * 40).encode()),
        (b"x-vuoro-workspace-id", b"caller-selected-workspace"),
        (b"x-vuoro-principal-id", b"caller:selected:0"),
    ]})
    identity = resolver(request)
    assert identity.workspace_id == workspace
    assert identity.principal_id == "test-issuer:native-reader:0"


def test_the_strict_transport_is_enabled_only_by_an_exact_value() -> None:
    from vuoro_service.composition import _strict_transport_enabled

    assert not _strict_transport_enabled({})
    assert not _strict_transport_enabled({"VUORO_STRICT_TRANSPORT_ENABLED": "false"})
    assert _strict_transport_enabled({"VUORO_STRICT_TRANSPORT_ENABLED": "true"})
    for value in ("", "1", "True", "yes"):
        with pytest.raises(CompositionError, match="must be true or false"):
            _strict_transport_enabled({"VUORO_STRICT_TRANSPORT_ENABLED": value})
