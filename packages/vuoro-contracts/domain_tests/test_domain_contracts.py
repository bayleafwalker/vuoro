"""TypeSpec source, TypeScript and pinned-owner checks for the shared contracts.

Needs Node, `npm ci --prefix tools/contracts --ignore-scripts` and the adapter
wheels in VUORO_ADAPTER_WHEELS (scripts/fetch_pinned_adapters.py). Nothing is
skipped: a missing tool is a failure. Run by the contract-foundation CI job.
"""
from __future__ import annotations

import ast
import base64
from collections import Counter
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

from jsonschema import Draft202012Validator
import pytest
from referencing import Registry, Resource

from vuoro_contracts import (
    ContractError, bind_semantics, check_domain_value, error_code_table, semantic_sha256, validate_bundle,
)

PACKAGE = Path(__file__).resolve().parents[1]
ROOT = PACKAGE.parents[1]
MODULES = ROOT / "tools/contracts/node_modules"
NODE = os.environ.get("VUORO_CONTRACT_NODE") or shutil.which("node")
ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
_spec = importlib.util.spec_from_file_location("emit_domain_schema", PACKAGE / "emit_domain_schema.py")
emitter = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(emitter)


def vectors(name):
    return json.loads((PACKAGE / f"vectors/{name}.json").read_text())


def validators(bundle):
    schemas = {item["$id"].removesuffix(".json"): item for item in bundle["$defs"].values()}
    registry = Registry().with_resources((f"{name}.json", Resource.from_contents(schema))
                                         for name, schema in schemas.items())
    return {name: Draft202012Validator(schema, registry=registry) for name, schema in schemas.items()}


@pytest.fixture(scope="module")
def owner(tmp_path_factory):
    """The pinned Sprintctl release, importable, with its source directory."""
    folder = tmp_path_factory.mktemp("owner")
    for pattern in ("sprintctl-*.whl", "vuoro_adapter_kit-*.whl"):
        wheel, = Path(os.environ["VUORO_ADAPTER_WHEELS"]).glob(pattern)
        zipfile.ZipFile(wheel).extractall(folder)
    sys.path.insert(0, str(folder))
    yield folder / "sprintctl"
    sys.path.remove(str(folder))


@pytest.fixture(scope="module")
def corpus():
    return emitter.emit((PACKAGE / "domain_tests/typing.tsp").read_text())


BINDING = bind_semantics("example.item/v1", b'{ "item": 7 }')
BINDINGS = [
    BINDING,
    {**BINDING, "original": base64.b64encode(b'{"item":7}').decode()},
    {**BINDING, "original": base64.b64encode(b'{ "item": 8 }').decode()},
    {**BINDING, "semantic_sha256": "0" * 64},
    bind_semantics("example.item/v2", b'{ "item": 7 }'),
]


@pytest.fixture(scope="module")
def typescript(corpus, tmp_path_factory):
    schema = tmp_path_factory.mktemp("corpus") / "corpus.json"
    schema.write_text(json.dumps(corpus))
    result = subprocess.run([NODE, str(PACKAGE / "domain_tests/oracle.ts"), str(MODULES), str(schema)],
                            input=json.dumps(BINDINGS), capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_committed_schema_is_the_compiled_source():
    assert subprocess.run([sys.executable, str(PACKAGE / "emit_domain_schema.py")], check=False).returncode == 0


def test_typescript_sources_typecheck():
    result = subprocess.run(
        [NODE, str(MODULES / "typescript/bin/tsc"), "--noEmit", "--strict", "--noUncheckedIndexedAccess",
         "--target", "es2023", "--module", "nodenext", "--lib", "es2023,dom",
         *(str(path) for path in sorted((PACKAGE / "typescript").glob("*.ts")))],
        capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout


def test_typescript_agrees_on_domain_values(typescript):
    values = vectors("domain-values")
    assert typescript["values"] == [vector["valid"] for vector in values]


def test_typescript_agrees_on_errors(typescript):
    expected = [{"code": v.get("reported_code", v["code"]), "http_status": v["http_status"],
                 "category": v["category"], "effect": v["effect"], "retry": v["retry"]}
                for v in vectors("errors")]
    assert typescript["errors"] == expected


def test_typescript_agrees_on_semantics(typescript):
    semantics = vectors("semantics")
    assert typescript["canonical"] == [vector["canonical"] for vector in semantics["valid"]]
    assert typescript["digests"] == [vector["semantic_sha256"] for vector in semantics["valid"]]
    assert not any(typescript["invalid"]) and len(typescript["invalid"]) == len(semantics["invalid"])
    assert not any(typescript["invalidDomains"])
    assert typescript["bindings"] == [True, False, False, False, False]


def test_both_languages_agree_on_the_typing_corpus(corpus, typescript):
    typing = vectors("typing")
    record = validators(corpus)["Record1"]
    expected = [case["valid"] for case in typing["cases"]]
    actual = []
    for case in typing["cases"]:
        value = {**typing["base"], **case.get("set", {})}
        for name in case.get("unset", ()):
            del value[name]
        actual.append(record.is_valid(value))
    assert actual == expected
    assert typescript["typing"] == expected
    encoded = [case for case in typing["cases"] if "bytes_hex" in case]
    assert [base64.b64decode(case["set"]["body"]).hex() for case in encoded] == typescript["bytes"]
    assert typescript["bytes"] == [case["bytes_hex"] for case in encoded]


def test_an_authored_default_is_refused_rather_than_filled_in(corpus, typescript):
    assert corpus["$defs"]["WithDefault"]["properties"]["limit"]["default"] == 50
    with pytest.raises(ContractError, match="schema_profile"):
        validate_bundle(corpus)
    assert typescript["defaultFilledIn"] is False


# Owner conformance: formats, digests, codes and operations of the pinned release.

def test_identifier_formats_are_the_ones_owners_accept(owner):
    from sprintctl import operator_request, pg, run_invocation
    from vuoro_service import gateway_identity

    pairs = [
        ("OperatorRequestId", operator_request.REQUEST_ID_RE, "req_" + ULID),
        ("RunId", pg._RUN_ID_RE, "run_" + ULID),
        ("InvocationId", run_invocation.INVOCATION_ID_RE, "inv_" + ULID),
        ("InvocationAttemptId", run_invocation.ATTEMPT_ID_RE, "att_" + ULID),
        ("InvocationId", gateway_identity._INVOCATION_ID, "inv_" + ULID),
        ("InvocationAttemptId", gateway_identity._ATTEMPT_ID, "att_" + ULID),
        ("WorkspaceId", gateway_identity._ULID, ULID),
    ]
    samples = [prefix + body for prefix in ("", "req_", "run_", "inv_", "att_", "RUN_")
               for body in (ULID, ULID.lower(), ULID[:-1], ULID + "0", ULID[:-1] + "I", ULID[:-1] + "U")]
    for name, pattern, issued in pairs:
        assert issued in samples
        for sample in samples:
            try:
                check_domain_value(name, sample)
                accepted = True
            except ContractError:
                accepted = False
            assert accepted == bool(pattern.fullmatch(sample)), (name, sample)


def test_run_owner_record_digest_is_unchanged(owner):
    from sprintctl.run_invocation import OWNER_RECORD_DOMAIN, owner_record_digest

    record = {"run_id": "run_" + ULID, "repo_id": "example", "é": [1, None, True], "\U0001f600": "\ufb33"}
    domain = OWNER_RECORD_DOMAIN.decode().removesuffix("\x00")
    assert semantic_sha256(domain, record) == owner_record_digest(record)
    golden = next(v for v in vectors("semantics")["valid"] if v["name"] == "sprintctl-run-owner-record")
    assert golden["domain"] == domain
    assert golden["semantic_sha256"] == owner_record_digest(json.loads(golden["original"]))


CODE = re.compile(r"[a-z][a-z0-9]*(?:[-_][a-z0-9]+)+")
RAISERS = re.compile(r"(?:Rejection|Rejected|RejectedCommand|RejectedError|Refused|Refusal|EvaluationError"
                     r"|AssessmentError|WorkspaceError|^_refuse|^_reject)$")


# Codes that stay in a local journal, a stub or an experiment and are never served.
LOCAL = re.compile(r"_intake\.py$|/ops/|_experiment\.py$|/lifecycle\.py$")


def emitted_codes(source: Path) -> Counter:
    """Every literal error code the source can put in a served rejection."""
    found: Counter = Counter()

    def add(node):
        if isinstance(node, ast.IfExp):
            add(node.body)
            add(node.orelse)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and CODE.fullmatch(node.value):
            found[node.value] += 1

    for path in [source] if source.is_file() else sorted(source.rglob("*.py")):
        if LOCAL.search(path.as_posix()):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if RAISERS.search(name) and node.args:
                    add(node.args[0])
                elif name == "_require" and len(node.args) == 2:
                    add(node.args[1])
                for keyword in node.keywords:
                    if keyword.arg == "error_code" or (keyword.arg in ("code", "reason_code") and RAISERS.search(name)):
                        add(keyword.value)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(getattr(target, "id", "") in ("code", "reason_code", "error_code") for target in targets):
                    add(node.value)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if isinstance(key, ast.Constant) and key.value == "code":
                        add(value)
                    if isinstance(value, ast.Constant) and type(value.value) is int and 400 <= value.value < 600:
                        add(key)
    return found


def test_every_emitted_error_code_is_classified_once(owner):
    table = error_code_table()
    check_domain_value("ErrorCodeTable", table)
    listed = Counter(code for codes in table["categories"].values() for code in codes)
    assert not [code for code, count in listed.items() if count > 1]
    emitted = Counter()
    for source in (owner, ROOT / "packages/vuoro-service/src", ROOT / "packages/vuoro-client/src",
                   ROOT / "packages/vuoro-workspace/src/vuoro_workspace/vuoro_adapter.py"):
        emitted += emitted_codes(source)
    from vuoro_workspace import errors as workspace
    # The adapter serves every store error under this prefix.
    emitted += Counter("knowledge-" + value for name, value in vars(workspace).items()
                       if name.isupper() and isinstance(value, str))
    known = set(listed) | set(table["no_owner_code"])
    assert len(emitted) > 150
    assert set(emitted) - known == set(), "classify these in formats/error-codes.json"
    assert known - set(emitted) == set(), "no longer emitted"
    assert {*table["effect_none"], *table["effect_unknown"], *table["retry_later"]} <= set(listed)


def test_no_served_operation_or_shared_model_is_a_generic_executor(owner):
    from sprintctl.vuoro_adapter import catalog_operation_specs

    specs = catalog_operation_specs(resource_schema_available=True, remote_schema_version=999)
    assert len(specs) > 50
    selectors = {"operation", "operation_name", "method", "command"}
    payloads = {"arguments", "payload", "params"}
    for spec in specs:
        schema = spec["input_schema"]
        assert schema.get("additionalProperties") is False, spec["name"]
        names = set(schema.get("properties", {}))
        assert not (names & selectors and names & payloads), spec["name"]
    emitted = emitter.emit('import "@vuoro/contracts/domain";\nimport "@vuoro/contracts/operator-requests";\n')
    for name, schema in emitted["$defs"].items():
        names = set(schema.get("properties", {}))
        assert not (names & (selectors | {"type"}) and names & payloads), name


def test_owner_refuses_well_typed_requests_that_break_its_rules(owner):
    """The generated types accept these; the owner is the one that says no."""
    from sprintctl import operator_request as rules

    schemas = validators(emitter.emit('import "@vuoro/contracts/operator-requests";\n'))
    request_id = "req_" + ULID
    good = {"request_id": request_id, "expected_revision": 1, "reason": "no longer needed",
            "idempotency_key": "key-12345"}
    assert schemas["DeclineRequest"].is_valid(good)
    assert rules.decline_arguments(good)
    for change in ({"expected_revision": 0}, {"reason": ""}, {"idempotency_key": "short"}):
        value = {**good, **change}
        assert schemas["DeclineRequest"].is_valid(value), change
        with pytest.raises(rules.RequestRefused) as caught:
            rules.decline_arguments(value)
        assert caught.value.code == "invalid-arguments"
    # What the generated type refuses, the owner refuses too.
    for change in ({"request_id": "run_" + ULID}, {"expected_revision": "1"}, {"extra": 1}):
        value = {**good, **change}
        assert not schemas["DeclineRequest"].is_valid(value), change
        with pytest.raises(rules.RequestRefused):
            rules.decline_arguments(value)


CONSUMER = """
import "@typespec/http";
import "@typespec/json-schema";
import "@vuoro/contracts";
import "@vuoro/contracts/domain";
using TypeSpec.Http;
using TypeSpec.JsonSchema;
using Vuoro.Contracts;
using Vuoro.Contracts.Http;

@service(#{ title: "Another repository" })
@jsonSchema
namespace Another {
  model Note { about: Identity.AnyRef; revision: NonnegativeInt64Decimal; }
  model Saved { work: Identity.WorkItemRef; }
  // A request or response body needs a name of its own; its fields may be shared types.
  model Refusal { ...Errors.ErrorClassification; }
  @error model Refused is JsonResponse<409, Refusal>;
  @route("/notes") @post op save(@body note: Note): JsonResponse<200, Saved> | Refused;
}
"""


def test_another_repository_can_install_and_use_both_packages(tmp_path):
    """The commands in README.md, run away from this checkout."""
    def run(*command, cwd=tmp_path):
        result = subprocess.run([str(part) for part in command], cwd=cwd, capture_output=True, text=True,
                                timeout=300, check=False, env={**os.environ, "PATH": path, "PYTHONPATH": ""})
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    path = f"{Path(NODE).parent}:{os.environ['PATH']}"
    (tmp_path / "package.json").write_text('{"private": true}')
    (tmp_path / "main.tsp").write_text(CONSUMER)
    run("npm", "install", "--save-exact", "--install-links", "--ignore-scripts", "--no-audit", "--no-fund",
        ROOT / "contracts", "@typespec/compiler@1.17.0", "@typespec/http@1.17.0", "@typespec/json-schema@1.17.0")
    assert not (tmp_path / "node_modules/@vuoro/contracts").is_symlink()
    run(NODE, "node_modules/@typespec/compiler/cmd/tsp.js", "compile", "main.tsp", "--warn-as-error",
        "--emit=@typespec/json-schema", "--option=@typespec/json-schema.bundleId=another.json",
        "--option=@typespec/json-schema.file-type=json",
        "--option=@typespec/json-schema.seal-object-schemas=true", f"--output-dir={tmp_path}/out")
    output, = (tmp_path / "out").rglob("another.json")
    bundle = json.loads(output.read_text())
    validate_bundle(bundle)
    committed = json.loads((PACKAGE / "src/vuoro_contracts/formats/domain.schema.json").read_text())["$defs"]
    for name in ("AnyRef", "WorkItemRef", "Scope", "ErrorClassification"):
        assert bundle["$defs"][name] == committed[name]

    run("uv", "build", "--package", "vuoro-contracts", "--wheel", "--out-dir", tmp_path / "wheel", cwd=ROOT)
    run("uv", "venv", "--python", sys.executable, tmp_path / "venv")
    wheel, = (tmp_path / "wheel").glob("*.whl")
    run("uv", "pip", "install", "--no-config", "--python", tmp_path / "venv/bin/python", wheel)
    assert run(tmp_path / "venv/bin/python", "-I", "-c",
               "import vuoro_contracts as c; assert '/venv/' in c.__file__; "
               "c.semantic_sha256('example.item/v1', {}); "
               "print(c.classify_error('stale-basis', 409, read_only=False).retry)").strip() == "refresh-first"
