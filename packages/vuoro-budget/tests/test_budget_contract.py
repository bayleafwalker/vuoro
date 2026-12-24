import json
from pathlib import Path

from jsonschema import Draft202012Validator

from vuoro_budget.vuoro_adapter import _generated_contract_schemas, catalog_operation_specs


def test_generated_operation_contract_is_the_catalog_boundary():
    requests, results = _generated_contract_schemas()
    operations = catalog_operation_specs()
    assert len(operations) == 9
    assert set(requests) == {"create", "setLimit", "reserve", "markDispatched", "markFinished", "cancel", "recordCost", "status", "operationReceipt"}
    names = {operation["name"] for operation in operations}
    assert names == {
        "budget.commitment.create-v1", "budget.commitment.set-limit-v1", "budget.reservation.reserve-v1",
        "budget.reservation.mark-dispatched-v1", "budget.reservation.mark-finished-v1",
        "budget.reservation.cancel-v1", "budget.cost.record-cost-v1", "budget.commitment.status-v1",
        "budget.reservation.operation-receipt-v1",
    }
    for operation in operations:
        suffix = operation["name"].rsplit(".", 1)[-1].removesuffix("-v1")
        key = {"set-limit": "setLimit", "mark-dispatched": "markDispatched", "mark-finished": "markFinished",
               "record-cost": "recordCost", "operation-receipt": "operationReceipt"}.get(suffix, suffix)
        assert operation["input_schema"] == requests[key]
        assert operation["result_schema"] == results[key]


def test_receipt_wire_contract_is_closed_and_direct_key_is_exact():
    requests, results = _generated_contract_schemas()
    request = Draft202012Validator(requests["operationReceipt"])
    valid = {"operation": "reserve", "operation_key": "dispatch_fixture_reserve", "budget_id": "bud-1",
             "repo_id": "repo-1", "work_item_id": "9223372036854775807",
             "run_id": "run_00000000000000000000000001", "attempt_id": "att_00000000000000000000000001"}
    request.validate(valid)
    request.validate({**valid, "operation": "mark-dispatched", "reservation_id": "rsv-1"})
    for bad in ({**valid, "operation": "cancel"}, {**valid, "operation_key": "vk1:" + "a" * 64},
                {**valid, "operation_key": "key with spaces"}, {**valid, "work_item_id": 7},
                {**valid, "run_id": "claimed-run"}, {**valid, "unexpected": True}):
        assert list(request.iter_errors(bad)), bad
    response = Draft202012Validator(results["operationReceipt"])
    confirmed = {"state": "confirmed", "operation": "reserve", "reservation_id": "rsv-1",
                 "current_phase": "held", "cancel_requested": False}
    response.validate(confirmed)
    assert list(response.iter_errors({**confirmed, "state": "refused"}))
    assert list(response.iter_errors({**confirmed, "current_phase": "unknown"}))
    assert list(response.iter_errors({**confirmed, "request_digest": "private"}))


def test_generated_vectors_cover_exact_decimals_closed_fields_and_results():
    requests, results = _generated_contract_schemas()
    create = Draft202012Validator(requests["create"])
    valid = {"repo_id": "repo-1", "work_item_id": "7", "currency": "USD", "limit": "0.10"}
    create.validate(valid)
    for bad in (
        {**valid, "limit": 0.1},
        {**valid, "limit": "1e2"},
        {**valid, "limit": "01"},
        {**valid, "unexpected": True},
    ):
        assert list(create.iter_errors(bad)), bad

    set_limit = Draft202012Validator(requests["setLimit"])
    exact_revision = {"budget_id": "bud-1", "repo_id": "repo-1", "work_item_id": "7",
                      "limit": "0.10", "expected_revision": "9223372036854775807"}
    set_limit.validate(exact_revision)
    assert list(set_limit.iter_errors({**exact_revision, "expected_revision": 2}))
    for bad_id in ("0", "01", "9223372036854775808", 7):
        assert list(Draft202012Validator(requests["create"]).iter_errors(
            {**valid, "work_item_id": bad_id})), bad_id
    Draft202012Validator(requests["create"]).validate(
        {**valid, "work_item_id": "9223372036854775807"})

    status_result = Draft202012Validator(results["status"])
    assert "reservations" in results["status"]["properties"]
    assert "residual_exposure" in results["status"]["properties"]
    assert list(status_result.iter_errors({"budget_id": "bud-1"}))
    Draft202012Validator(results["create"]).validate({"budget_id": "bud-1", "revision": "9223372036854775807", "replayed": False})
    error_schema = json.loads((Path(__file__).parents[1] / "generated/schema/contract.schema.json").read_bytes())["$defs"]["ErrorResult"]
    assert set(error_schema["properties"]) == {"code", "message"}
    assert set(error_schema["required"]) == {"code", "message"}
    manifest = json.loads((Path(__file__).parents[1] / "generated/operation-manifest.json").read_bytes())
    for emitted in manifest["operations"].values():
        assert set(emitted["responses"]) == {"200", "400", "403", "404", "409", "422"}


def test_real_catalog_registry_uses_generated_schema_and_owner_idempotency():
    from vuoro_service.catalog import CatalogRegistry, InvocationInputValidationError, OperationRejectedError
    from vuoro_service.contracts import OperationDefinition
    from vuoro_service.identity import Identity, InvocationContext
    from vuoro_budget.vuoro_adapter import BudgetApplication, OwnerScope, register_budget_catalog

    class Store:
        runtime_role = "budget_runtime"

        def create_budget(self, caller, **kwargs):
            assert str(kwargs["limit"]) == "0.10"
            return {"budget_id": "bud-1", "revision": 1, "replayed": False}

    def owner(**claims):
        return OwnerScope(**{key: claims[key] for key in ("workspace_id", "principal_id", "repo_id", "work_item_id", "attempt_id")})

    registry = CatalogRegistry()
    register_budget_catalog(registry, BudgetApplication(Store, owner),
                            operation_definition_factory=OperationDefinition,
                            operation_rejected_factory=OperationRejectedError)
    spec = registry.get("budget.commitment.create-v1")
    identity = Identity(actor="agent-1", environment="test", authorities=frozenset({"budget:limit-set"}),
                        repo_ids=frozenset({"repo-1"}), workspace_id="ws-1", principal_id="test:agent:1")
    context = InvocationContext(identity=identity, request_id="contract-create", basis_revision=None,
                                catalog_revision=registry.revision, idempotency_requirement="required",
                                idempotency_key="budget-contract-0001", repo_id="repo-1")
    result = __import__("asyncio").run(registry.invoke(spec,
        {"repo_id": "repo-1", "work_item_id": "7", "currency": "USD", "limit": "0.10"}, context))
    assert result["budget_id"] == "bud-1"
    with __import__("pytest").raises(InvocationInputValidationError):
        __import__("asyncio").run(registry.invoke(spec,
            {"repo_id": "repo-1", "work_item_id": "7", "currency": "USD", "limit": 0.1}, context))


def test_generated_contract_sources_and_bundle_are_present():
    source = Path(__file__).parents[1] / "contracts"
    output = Path(__file__).parents[1] / "generated"
    assert {path.name for path in source.iterdir()} == {"main.tsp", "contract.json", "tspconfig.yaml"}
    assert (output / "integrity.json").is_file()
    manifest = json.loads((output / "operation-manifest.json").read_bytes())
    assert manifest["contractId"] == "vuoro-budget/commitment/v1"
    assert len(manifest["operations"]) == 9
    assert manifest["contractVersion"] == "1.1.0"


def test_generated_operation_manifest_and_schema_require_reviewed_digests(monkeypatch):
    import vuoro_budget.vuoro_adapter as adapter
    import pytest

    monkeypatch.setattr(adapter, "_BUDGET_MANIFEST_SHA256", "0" * 64)
    with pytest.raises(RuntimeError, match="manifest digest"):
        adapter._generated_contract_schemas()
    monkeypatch.setattr(adapter, "_BUDGET_MANIFEST_SHA256",
                        "177fa554d680ee35dd8961f8ee6d52d4207d3560f74b3f88bfcefaf6ecfa5162")
    monkeypatch.setattr(adapter, "_BUDGET_SCHEMA_SHA256", "0" * 64)
    with pytest.raises(RuntimeError, match="schema digest"):
        adapter._generated_contract_schemas()


def test_budget_generated_binding_order_is_independent_of_directory_enumeration(tmp_path, monkeypatch):
    import ast
    from hashlib import sha256
    import shutil
    from vuoro_contracts import ContractBundle

    repository = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(repository / "scripts/contracts"))
    import generate_budget

    committed = Path(__file__).parents[1] / "generated"
    candidate = tmp_path / "generated"
    shutil.copytree(committed, candidate)
    manifest = json.loads((candidate / "operation-manifest.json").read_bytes())
    package = generate_budget.generate.python_package_name(manifest["contractId"])
    relative = f"clients/python/{package}/validated_client.py"
    client = candidate / relative
    prefix = "    native_bindings = "
    lines = client.read_text().splitlines(keepends=True)
    index = next(i for i, line in enumerate(lines) if line.startswith(prefix))
    mapping = ast.literal_eval(lines[index][len(prefix):].strip())
    assert list(mapping) == sorted(manifest["operations"])
    # Model the different directory iteration order observed on GitHub Actions.
    lines[index] = prefix + repr(dict(reversed(mapping.items()))) + "\n"
    client.write_text("".join(lines))
    integrity_path = candidate / "integrity.json"
    integrity = json.loads(integrity_path.read_bytes())
    integrity["files"][relative] = sha256(client.read_bytes()).hexdigest()
    integrity_path.write_bytes(generate_budget.generate._json_bytes(integrity))
    ContractBundle.load(candidate, integrity_sha256=sha256(integrity_path.read_bytes()).hexdigest())
    assert client.read_bytes() != (committed / relative).read_bytes()
    generate_budget.order_native_bindings(candidate)
    assert generate_budget.generate.inventory_tree(candidate) == generate_budget.generate.inventory_tree(committed)
