"""Source-only qualification of the optional budget owner composition.

The synthetic lock below is deliberately local test data. It is never written
to a deployable manifest, wheelhouse or image and carries no release evidence.
"""

from __future__ import annotations

from importlib.metadata import version
import json
from pathlib import Path
from types import SimpleNamespace
import tomllib

import pytest

from vuoro_service.catalog import CatalogRegistry
from vuoro_service.composition import (
    CompositionError,
    CompositionManifest,
    _budget_dispatch_scope_verifier,
    _compose_budget,
)

ROOT = Path(__file__).parents[1]
DESCRIPTOR = {
    "domain": "budget",
    "lock_id": "budget-adapter-source-fixture",
    "dependency_lock_ids": ["vuoro-schema-runtime"],
    "adapter_module": "vuoro_budget.vuoro_adapter",
    "register": "register_budget_catalog",
    "api_version": "vuoro-budget/v1",
    "schema_version": "commitment-budget-schema/v1",
}


def test_checked_in_budget_variant_extends_the_exact_default_composition():
    default_path = ROOT / "composition/adapter-pins.json"
    variant_path = ROOT / "composition/budget-adapter-pins.json"
    default = json.loads(default_path.read_text())
    variant = json.loads(variant_path.read_text())
    assert variant["schema_version"] == default["schema_version"]
    assert variant["release_locks"][:-1] == default["release_locks"]
    assert variant["runtime_descriptors"][:-1] == default["runtime_descriptors"]
    assert {row["domain"] for row in default["runtime_descriptors"]} == {"work", "audit", "knowledge"}
    assert {row["domain"] for row in variant["runtime_descriptors"]} == {"work", "audit", "knowledge", "budget"}
    assert variant["release_locks"][-1] == {
        "lock_id": "budget-adapter", "lock_kind": "adapter",
        "source_repository": "https://github.com/bayleafwalker/vuoro",
        "source_revision": "39f48a132f528ca4c5d848b982661da5dd252d56",
        "artifact_url": (
            "https://github.com/bayleafwalker/vuoro/releases/download/"
            "vuoro-budget-v0.1.2/vuoro_budget-0.1.2-py3-none-any.whl"
        ),
        "artifact_sha256": "0a3ad84aec3a1c39ea73646e074ea6159ff835abd9053ff4a85da3b14bcc72ef",
        "distribution": "vuoro-budget", "distribution_version": "0.1.2",
    }
    assert variant["runtime_descriptors"][-1] == dict(DESCRIPTOR, lock_id="budget-adapter")
    composition = CompositionManifest.load(variant_path)
    pin = composition.pin("budget")
    assert pin.distribution_version == "0.1.2"
    assert tuple(dep.distribution for dep in pin.dependencies) == ("vuoro-schema-runtime",)
    import runpy
    scripts = ROOT.parents[1] / "scripts"
    fetched = runpy.run_path(str(scripts / "fetch_pinned_adapters.py"))["artifact_pins"](variant)
    installed = runpy.run_path(str(scripts / "attest_installed_composition.py"))["_pinned"](variant)
    assert {row["distribution"] for _, row in fetched} == {
        "sprintctl", "auditctl", "vuoro-workspace", "vuoro-adapter-kit", "vuoro-schema-runtime", "vuoro-budget",
    }
    assert {row["distribution"] for row in installed} == {row["distribution"] for _, row in fetched}


def _source_lock():
    # Source qualification uses the current workspace version. The released
    # composition lock remains independently asserted above until publication.
    source_version = tomllib.loads((ROOT.parent / "vuoro-budget/pyproject.toml").read_text())["project"]["version"]
    assert version("vuoro-budget") == source_version
    return {
        "lock_id": DESCRIPTOR["lock_id"], "lock_kind": "adapter",
        "source_repository": "https://github.com/bayleafwalker/vuoro",
        "source_revision": "a" * 40,
        "artifact_url": (
            "https://github.com/bayleafwalker/vuoro/releases/download/source-fixture/"
            f"vuoro_budget-{source_version}-py3-none-any.whl"
        ),
        "artifact_sha256": "b" * 64,
        "distribution": "vuoro-budget", "distribution_version": source_version,
    }


def _source_pin(tmp_path: Path, descriptor=DESCRIPTOR):
    raw = json.loads((ROOT / "composition/adapter-pins.json").read_text())
    raw["release_locks"].append(_source_lock())
    raw["runtime_descriptors"].append(descriptor)
    path = tmp_path / "source-only-no-deploy-manifest.json"
    path.write_text(json.dumps(raw))
    return CompositionManifest.load(path).pin("budget")


def _environment(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "VUORO_BUDGET_RUNTIME_DSN": f"host={tmp_path / 'nosock'} dbname=none connect_timeout=1",
        "VUORO_BUDGET_RUNTIME_ROLE": "vuoro_budget_runtime",
        "VUORO_BUDGET_SCHEMA": "commitment",
        **extra,
    }


@pytest.mark.parametrize("missing", [
    "VUORO_BUDGET_RUNTIME_DSN", "VUORO_BUDGET_RUNTIME_ROLE", "VUORO_BUDGET_SCHEMA",
])
def test_budget_composition_requires_explicit_runtime_configuration(tmp_path, missing):
    environment = _environment(tmp_path)
    del environment[missing]
    with pytest.raises(CompositionError, match=missing):
        _compose_budget(_source_pin(tmp_path), CatalogRegistry(), environment, object())


def test_budget_source_owner_registers_catalog_and_uses_read_only_compatibility(monkeypatch, tmp_path):
    from vuoro_budget.vuoro_adapter import BudgetApplication

    calls = []

    class Application:
        @classmethod
        def from_dsn(cls, dsn, *, runtime_role, schema, owner_resolver):
            calls.append((dsn, runtime_role, schema, owner_resolver))
            return SimpleNamespace(compatibility=lambda: {
                "compatible": True, "domain_api_version": "vuoro-budget/v1",
                "schema_version": "commitment-budget-schema/v1", "runtime_role": runtime_role,
            })

    monkeypatch.setattr(BudgetApplication, "from_dsn", Application.from_dsn)
    registry = CatalogRegistry()
    work = object()
    state = _compose_budget(_source_pin(tmp_path), registry, _environment(tmp_path), work)
    assert state.state == "compatible"
    assert state.api_version == "vuoro-budget/v1"
    assert state.schema_version == "commitment-budget-schema/v1"
    assert len(registry.catalog().operations) == 9
    assert all(operation.name.startswith("budget.") for operation in registry.catalog().operations)
    assert calls[0][1:3] == ("vuoro_budget_runtime", "commitment")
    assert type(calls[0][3]).__name__ == "SprintctlOwnerResolver"
    assert calls[0][3]._work is work


def test_budget_dispatch_scope_verifier_comes_from_exact_installed_owner(tmp_path, monkeypatch):
    from vuoro_budget import vuoro_adapter
    from vuoro_budget.dispatch_scope import assert_identity_scope, scope_document

    pin = _source_pin(tmp_path)
    verifier = _budget_dispatch_scope_verifier(pin)
    assert verifier.scope_document is scope_document
    assert verifier.assert_identity_scope is assert_identity_scope
    assert verifier.work_proof_enabled is False
    assert _budget_dispatch_scope_verifier(pin, work_proof_enabled=True).work_proof_enabled is True
    monkeypatch.delattr(vuoro_adapter, "scope_document")
    with pytest.raises(CompositionError, match="owner scope verifier is unavailable"):
        _budget_dispatch_scope_verifier(pin)


def test_the_work_proof_route_exists_only_with_its_authorizer():
    from vuoro_service.app import ServiceSettings, create_app
    from vuoro_service.budget_dispatch_identity import WORK_PROOF_PATH
    from vuoro_service.identity import StaticBearerIdentityResolver

    def paths(**extra):
        app = create_app(settings=ServiceSettings(environment_name="test", compatibility_state="compatible"),
                         registry=CatalogRegistry(), identity_resolver=StaticBearerIdentityResolver({}), **extra)
        return {route.path for route in app.routes}

    assert paths(budget_work_proof_authorizer=lambda context: {}) - paths() == {WORK_PROOF_PATH}


def test_release_validators_accept_budget_only_from_an_explicit_manifest_descriptor(tmp_path):
    import importlib.util

    scripts = ROOT.parents[1] / "scripts"
    def load(name):
        spec = importlib.util.spec_from_file_location(name, scripts / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    raw = json.loads((ROOT / "composition/adapter-pins.json").read_text())
    assert {descriptor["domain"] for descriptor in raw["runtime_descriptors"]} == {
        "work", "audit", "knowledge"
    }
    raw["release_locks"].append(_source_lock())
    raw["runtime_descriptors"].append(DESCRIPTOR)
    # This fixture is parser input only, never a release lock or deployable pin.
    assert "vuoro-budget" in {pin["distribution"] for _, pin in load("fetch_pinned_adapters").artifact_pins(raw)}
    assert "vuoro-budget" in {pin["distribution"] for pin in load("attest_installed_composition")._pinned(raw)}


@pytest.mark.parametrize("field,value", [
    ("adapter_module", "foreign.adapter"),
    ("register", "migrate"),
    ("schema_version", "future-schema"),
])
def test_budget_composition_refuses_foreign_owner_registration(tmp_path, field, value):
    descriptor = dict(DESCRIPTOR, **{field: value})
    with pytest.raises(CompositionError, match="supported owner adapter contract"):
        _compose_budget(_source_pin(tmp_path, descriptor), CatalogRegistry(), {}, object())
