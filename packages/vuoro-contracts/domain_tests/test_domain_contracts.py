"""TypeSpec source, TypeScript and pinned-owner checks for the shared contracts.

Needs Node, `npm ci --prefix tools/contracts --ignore-scripts` and the adapter
wheels in VUORO_ADAPTER_WHEELS (scripts/fetch_pinned_adapters.py). Nothing is
skipped: a missing tool is a failure. Run by the contract-foundation CI job.
"""
from __future__ import annotations

import ast
import base64
from collections import Counter, defaultdict
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from uuid import uuid4
import zipfile

from jsonschema import Draft202012Validator
import pytest
from referencing import Registry, Resource

from vuoro_contracts import (
    classify_error,
    ContractError, bind_semantics, check_domain_value, error_code_table, semantic_sha256, validate_bundle, verify_binding,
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
    """The pinned Sprintctl and Auditctl releases, importable, with Sprintctl's source directory."""
    folder = tmp_path_factory.mktemp("owner")
    for pattern in ("sprintctl-*.whl", "auditctl-*.whl", "vuoro_adapter_kit-*.whl"):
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
    {**BINDING, "note": "x"},
    {name: value for name, value in BINDING.items() if name != "schema"},
    {**BINDING, "original": BINDING["original"].rstrip("=") if BINDING["original"].endswith("=")
     else BINDING["original"] + "="},
    {**bind_semantics("example.item/v1", b"7"), "original": "Nx=="},
    None,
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
    accepted = []
    for binding in BINDINGS:
        try:
            verify_binding(binding, domain="example.item/v1")
            accepted.append(True)
        except ContractError:
            accepted.append(False)
    assert typescript["bindings"] == accepted == [True] + [False] * (len(BINDINGS) - 1)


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

def identifiers(owner, folder):
    """Identifier type -> (ids made by its issuer, the check an owner applies)."""
    from auditctl import ids, validation
    from sprintctl import db, maintenance_capability, observations, operator_request, pg, run_invocation, vuoro_adapter
    from vuoro_mcp_edge import record_tools
    from vuoro_service import gateway_identity, repository_authority
    from vuoro_workspace.ids import new_ulid

    def served(name):
        """The positive integer schema of a served Sprintctl field."""
        found = []

        def walk(node):
            if isinstance(node, dict):
                found.extend(value for key, value in (node.get("properties") or {}).items()
                             if key == name and isinstance(value, dict) and value.get("type") == "integer"
                             and "minimum" in value)
                for value in node.values():
                    walk(value)
            elif isinstance(node, (list, tuple)):
                for value in node:
                    walk(value)

        walk(vuoro_adapter.catalog_operation_specs(resource_schema_available=True, remote_schema_version=999))
        assert found
        return lambda value: all(Draft202012Validator(schema).is_valid(value) for schema in found)

    def pattern(*expressions):
        return lambda value: isinstance(value, str) and all(item.fullmatch(value) for item in expressions)

    def repository(value):
        try:
            return repository_authority._canonical_uuid(value, "id") == value
        except repository_authority.RepositoryAuthorityError:
            return False

    def record(value):
        try:
            return isinstance(value, str) and observation(value) == value
        except ValueError:
            return False

    def observation(event_id=None):
        return observations.build_item_evidence_observation(
            event_type="work.completed", actor="a", repo_id="example", sprint_id=1, work_item_id=1, summary="done",
            evidence_refs=[{"kind": "git-commit", "source": "git", "revision": "a" * 40}],
            authored_at="2026-12-23T10:00:00Z", event_id=event_id).event_id

    connection = db.get_connection(folder / "sprint.db")
    db.init_db(connection)
    sprint = db.create_sprint(connection, "s", status="active")
    track = db.get_or_create_track(connection, sprint, "t")
    item = db.create_work_item(connection, sprint, track, "w")
    event = db.create_event(connection, sprint, "a", "note", work_item_id=item, payload={"summary": "x"})
    connection.close()
    artifact = "artifact:sha256:" + sha256(b"x").hexdigest()
    return {
        "WorkspaceId": (new_ulid(), pattern(gateway_identity._ULID)),
        "RepositoryAuthorityId": (str(uuid4()), repository),
        "WorkItemId": (item, served("work_item_id")),
        # Requesters choose the request id; Sprintctl accepts it. Its own minting has the same alphabet.
        "OperatorRequestId": (pg._mint_prefixed_id("req_"), pattern(operator_request.REQUEST_ID_RE)),
        "RunId": (pg._mint_run_id(), pattern(pg._RUN_ID_RE)),
        # Minted by the gateway, which is not pinned here. Both checks that read it are.
        "InvocationId": ("inv_" + new_ulid(), pattern(run_invocation.INVOCATION_ID_RE, gateway_identity._INVOCATION_ID,
                                                      record_tools._INVOCATION_ID)),
        "InvocationAttemptId": ("att_" + new_ulid(), pattern(run_invocation.ATTEMPT_ID_RE,
                                                             gateway_identity._ATTEMPT_ID, record_tools._ATTEMPT_ID)),
        "SprintctlEventId": (event, served("event_id")),
        "SprintctlRecordId": (observation(), record),
        "AuditctlEventId": (ids.new_event_id(), pattern(re.compile(validation.EVENT_ID_RE.pattern.rstrip("$")))),
        "ArtifactId": (artifact, pattern(maintenance_capability.ARTIFACT_REF, validation.IMMUTABLE_RESULT_REF_RE)),
    }


def is_domain(name, value):
    try:
        check_domain_value(name, value)
        return True
    except ContractError:
        return False


def test_every_identifier_type_is_what_its_owner_issues(owner, tmp_path):
    cases = identifiers(owner, tmp_path)
    source = (ROOT / "contracts/domain/identity.tsp").read_text()
    assert set(re.findall(r"^scalar (\w+)", source, re.M)) == set(cases), "add a case for the new identifier type"
    issued = [value for value, _ in cases.values()]
    samples = [*issued, 0, -1, True, 1.5, None, ""]
    for value in issued:
        if isinstance(value, str):
            samples += [value.lower(), value.upper(), value[:-1], value + "0", value + "\n", " " + value,
                        value[:-1] + "I", value.split("_")[-1].split(":")[-1]]
    for name, (value, accepts) in cases.items():
        assert is_domain(name, value), (name, value)
        for sample in samples:
            assert is_domain(name, sample) == bool(accepts(sample)), (name, sample)


def test_event_forms_of_different_owners_never_mix(owner, tmp_path):
    cases = identifiers(owner, tmp_path)
    events = {"SprintctlEventRef": "SprintctlEventId", "SprintctlRecordRef": "SprintctlRecordId",
              "AuditctlEventRef": "AuditctlEventId"}
    kinds = {"SprintctlEventRef": "sprintctl-event", "SprintctlRecordRef": "sprintctl-record",
             "AuditctlEventRef": "auditctl-event"}
    scope = {"workspace_id": cases["WorkspaceId"][0], "authority_repo_uuid": cases["RepositoryAuthorityId"][0]}
    for reference, kind in kinds.items():
        for other, identifier in events.items():
            value = {"kind": kind, "scope": scope, "event_id": cases[identifier][0]}
            assert is_domain(reference, value) == is_domain("AnyRef", value) == (reference == other), (reference, other)


def test_integer_ids_beyond_the_safe_range_are_refused_not_rounded(owner, tmp_path):
    cases = identifiers(owner, tmp_path)
    for name in ("WorkItemId", "SprintctlEventId"):
        assert is_domain(name, 2**53 - 1) and not is_domain(name, 2**53) and not is_domain(name, str(2**53))
    # Sprintctl's own schema would let such an event id through; it is a BIGINT.
    assert cases["SprintctlEventId"][1](2**53)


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
                     r"|AssessmentError|WorkspaceError|ProjectDependencyError|^_?refuse|^_?reject|^_error)$")
# Codes that stay in a local journal, a stub or an experiment and are never served.
LOCAL = re.compile(r"_intake\.py$|/ops/|_experiment\.py$|/lifecycle\.py$")


def literal_codes(node) -> list[str]:
    if isinstance(node, ast.IfExp):
        return literal_codes(node.body) + literal_codes(node.orelse)
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and CODE.fullmatch(node.value):
        return [node.value]
    return []


def is_sentence(node) -> bool:
    return isinstance(node, ast.JoinedStr) or (
        isinstance(node, ast.Constant) and isinstance(node.value, str) and " " in node.value)


def emitted_codes(text: str) -> dict[str, set[int | None]]:
    """Literal error codes the source can put in a served rejection, with their HTTP statuses.

    None stands for a status the literal does not show.
    """
    found: dict[str, set[int | None]] = defaultdict(set)

    def add(node, status=None):
        for code in literal_codes(node):
            found[code].add(status)

    def status_of(call):
        values = [*call.args, *(keyword.value for keyword in call.keywords)]
        return next((value.value for value in values if isinstance(value, ast.Constant)
                     and type(value.value) is int and 400 <= value.value < 600), None)

    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            status = status_of(node)
            if RAISERS.search(name):
                for argument in node.args[:2]:
                    add(argument, status)
            elif name == "_require" and len(node.args) == 2:
                add(node.args[1])
            for keyword in node.keywords:
                if keyword.arg == "error_code" or (keyword.arg in ("code", "reason_code") and RAISERS.search(name)):
                    add(keyword.value, status)
                elif keyword.arg == "content" and isinstance(keyword.value, ast.Dict):
                    for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
                        if isinstance(key, ast.Constant) and key.value == "error":
                            add(value, status)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(getattr(target, "id", "") in ("code", "reason_code", "error_code") for target in targets):
                add(node.value)
        elif isinstance(node, ast.arguments):
            for argument, default in zip((node.posonlyargs + node.args)[::-1], node.defaults[::-1], strict=False):
                if argument.arg == "code":
                    add(default)
        elif isinstance(node, ast.Tuple) and len(node.elts) > 1 and is_sentence(node.elts[1]):
            if not any("_" in code for code in literal_codes(node.elts[0])):  # a column name
                add(node.elts[0])
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == "code":
                    add(value)
                if isinstance(value, ast.Constant) and type(value.value) is int and 400 <= value.value < 600:
                    add(key, value.value)
    return found


@pytest.mark.parametrize("line", [
    "refuse('some-code', 'text')", "raise Refused('some-code', 'text', 409)", "_error(409, 'some-code')",
    "self._reject('some-code', str(e), 409)", "_require(ok, 'some-code')", "x = ('some-code', f'text {y}')",
    "JSONResponse(status_code=503, content={'error': 'some-code'})", "HTTP = {'some-code': 409}",
    "class E(Exception):\n    code = 'some-code'", "def _require(ok, code='some-code'): pass",
    "respond(error_code='some-code')", "raise Refused('some-code' if x else 'other-code', 'text')",
])
def test_the_code_scan_sees_every_form_the_owners_use(line):
    assert "some-code" in emitted_codes(line)


@pytest.fixture(scope="module")
def emitted(owner):
    found = defaultdict(set)
    for source in (owner, owner.parent / "auditctl/vuoro_adapter.py", ROOT / "packages/vuoro-service/src",
                   ROOT / "packages/vuoro-client/src",
                   ROOT / "packages/vuoro-workspace/src/vuoro_workspace/vuoro_adapter.py"):
        for path in [source] if source.is_file() else sorted(source.rglob("*.py")):
            if not LOCAL.search(path.as_posix()):
                for code, statuses in emitted_codes(path.read_text(encoding="utf-8")).items():
                    found[code] |= statuses
    from vuoro_workspace import errors as workspace
    # The adapter serves every store error under this prefix.
    for name, value in vars(workspace).items():
        if name.isupper() and isinstance(value, str):
            found["knowledge-" + value].add(None)
    return found


def test_every_emitted_error_code_is_classified_once(emitted):
    table = error_code_table()
    check_domain_value("ErrorCodeTable", table)
    listed = Counter(code for codes in table["categories"].values() for code in codes)
    assert not [code for code, count in listed.items() if count > 1]
    known = set(listed) | set(table["no_owner_code"])
    assert len(emitted) > 150
    assert set(emitted) - known == set(), "classify these in formats/error-codes.json"
    assert known - set(emitted) == set(), "no longer emitted"
    assert {*table["effect_none"], *table["effect_unknown"], *table["retry_later"]} <= set(listed)


def test_a_refusal_by_the_owner_is_never_an_outage(emitted):
    """An owner that answers 4xx has decided. Only a 5xx code may be "unavailable"."""
    refusals = []
    for code in error_code_table()["categories"]["unavailable"]:
        # A code without a visible status comes from an owner refusal type; those default to 409.
        if any(status is None or status < 500 for status in emitted[code]) and code not in STATUS_5XX:
            refusals.append(code)
    assert refusals == []


def test_a_lost_audit_answer_is_an_unknown_effect():
    """auditctl 0.4.0 sends this code also when the commit may have succeeded."""
    failure = classify_error("audit-database-unavailable", 503, read_only=False, idempotency_key=True)
    assert (failure.effect, failure.retry) == ("unknown", "resend-same-key")
    assert classify_error("audit-database-unavailable", 503, read_only=True).effect == "none"


# The status sits beside the code, not in the same expression.
STATUS_5XX = {
    "identity-replay-capacity", "identity-review-unavailable", "knowledge-internal-error", "knowledge-unavailable",
    "runtime-unavailable",
}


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
