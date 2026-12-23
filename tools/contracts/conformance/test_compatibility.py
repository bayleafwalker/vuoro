"""ER-007: the declared matrix, run with real SDKs in both directions."""
from __future__ import annotations

import json
import shutil
from types import SimpleNamespace

import compatibility
from conftest import EDGE, PythonClient, TypeScriptClient, digest, load, produce, variant
import pytest
from vuoro_contracts import ContractError

NOTE = "note?: string | null;"
RECEIPT = "effectiveLimit: int32;"


def add_operation(metadata):
    metadata["exposures"]["ping"] = "internal"
    metadata["byteBounds"]["ping"] = {"requestMaxBytes": None, "responseMaxBytes": {"200": 1024}}


def rename_tool(metadata):
    metadata["mcpTools"]["put"]["name"] = "edge_store"


def lower_bound(metadata):
    metadata["byteBounds"]["put"]["requestMaxBytes"] = 2048


# The receipt repeats EdgeInput, so a request-only field needs its own model.
REQUEST_TAG = (("  model Refusal {", "  model EdgeRequest { ...EdgeInput; tag?: string; }\n  model Refusal {"),
               ("@body input: EdgeInput", "@body input: EdgeRequest"))
RESPONSE_TAG = ((RECEIPT, RECEIPT + " tag?: string;"),)
PING = (('  @route("/edge")', '  @route("/ping") @get\n  op ping(): JsonResponse<200, Refusal>;\n  @route("/edge")'),)
COMPATIBLE = REQUEST_TAG + RESPONSE_TAG + PING
REFUSES = "request refuses values the older release accepts"
MAY_SEND = "200 may send values an older client refuses"
REJECTS = "200 refuses values an older server sends"


@pytest.fixture(scope="module")
def releases(edge, tmp_path_factory):
    """1.0.0 (N-1) and 1.1.0 (N) of one contract ID."""
    work = tmp_path_factory.mktemp("releases")
    source = variant(EDGE, work / "source", "1.1.0", *COMPATIBLE, operations=add_operation)
    return edge, produce(source, work / "next")


def matrix(path, *bundles, status="supported", retired=()):
    path.mkdir(exist_ok=True)
    entries = [{"contractId": load(root).manifest["contractId"], "status": status,
                "contractVersion": load(root).manifest["contractVersion"],
                "integritySha256": digest(root), "bundle": str(root)} for root in bundles]
    target = path / "support.json"
    target.write_text(json.dumps({"schemaVersion": "vuoro-contract-support/v1", "releases": entries,
                                  "retired": {"edge/v1": list(retired)}}))
    return target


def problems(path, old, new, **options):
    return compatibility.check(matrix(path, old, **options), new)["problems"]


OPEN = {"type": "object", "properties": {"kind": {"const": "open"}}, "required": ["kind"],
        "unevaluatedProperties": {}}
OPEN_NAMED = {**OPEN, "properties": {**OPEN["properties"], "team": {"type": "integer"}}}
MAP = {"type": "object", "unevaluatedProperties": {}}
MAP_NAMED = {**MAP, "properties": {"team": {"type": "integer"}}}
PLACES = {
    "root": (lambda node: node, lambda value: value),
    "property": (lambda node: {"type": "object", "properties": {"a": node}, "additionalProperties": False},
                 lambda value: {"a": value}),
    "array": (lambda node: {"type": "array", "items": node}, lambda value: [value]),
    "map-value": (lambda node: {"type": "object", "unevaluatedProperties": node}, lambda value: {"x": value}),
    "union": (lambda node: {"anyOf": [node, {"type": "null"}]}, lambda value: value),
    "reference": (lambda node: {"$ref": "Inner.json"}, lambda value: value),
    "deep": (lambda node: {"type": "array", "items": {"anyOf": [
        {"type": "object", "unevaluatedProperties": {"type": "array", "items": node}}, {"type": "null"}]}},
        lambda value: [{"x": [value]}]),
}


@pytest.mark.parametrize("place", PLACES)
def test_open_object_allowance_is_for_responses_only(place):
    """A caller may already use a name that the owner starts to declare."""
    put, wrap = PLACES[place]

    def schemas(node):
        dialect = "https://json-schema.org/draft/2020-12/schema"
        documents = {name: {"$schema": dialect, "$id": name, **body}
                     for name, body in (("Inner.json", node), ("Root.json", put(node)))}
        return compatibility.Schemas(SimpleNamespace(schemas=documents))

    def fits(old, new, value, **options):
        left, right, ref = schemas(old), schemas(new), {"$ref": "Root.json"}
        # The witness is why the change breaks a caller.
        assert left.accepts(ref, wrap(value)) and not right.accepts(ref, wrap(value))
        return compatibility.included(ref, left, ref, right, **options)

    named = {"kind": "open", "team": "blue"}
    assert not fits(OPEN, OPEN_NAMED, named)
    assert fits(OPEN, OPEN_NAMED, named, response=True)
    # The names in a pure map are data, whoever sends them.
    assert not fits(MAP, MAP_NAMED, {"team": "blue"})
    assert not fits(MAP, MAP_NAMED, {"team": "blue"}, response=True)


def test_naming_a_field_of_an_open_request_object_is_refused(tmp_path):
    labels = ("  model Labels is Record<string>;", "  model Labels { ...Record<unknown>; }")
    named = ("  model Labels is Record<string>;", "  model Labels { ...Record<unknown>; team?: int32; }")
    old = produce(variant(EDGE, tmp_path / "a", "1.0.0", labels), tmp_path / "old")
    new = produce(variant(EDGE, tmp_path / "b", "1.1.0", named), tmp_path / "new")
    assert any(REFUSES in problem for problem in problems(tmp_path / "matrix", old, new))


def test_new_optional_field_in_an_open_response_is_an_addition(tmp_path, edge):
    found = {}
    for version in ("1.0.1", "1.1.0"):
        source = variant(EDGE, tmp_path / version, version, *RESPONSE_TAG)
        new = produce(source, tmp_path / (version + "-out"))
        found[version] = compatibility.check(matrix(tmp_path / "matrix", edge), new)
        assert found[version]["matrix"][0]["additions"] == ["put: 200 response extended"]
    assert ["higher minor version" in problem for problem in found["1.0.1"]["problems"]] == [True]
    assert found["1.1.0"]["problems"] == []


def test_first_release_is_an_explicit_choice(tmp_path, edge):
    """A mistyped contract ID must not pass by comparing with nothing."""
    typo = produce(EDGE, tmp_path / "typo", "egde/v1")
    support = matrix(tmp_path, edge)
    run = lambda root, *flags: compatibility.main(  # noqa: E731
        ["--support", str(support), "--candidate", str(root), *flags])
    assert run(typo) == 2
    assert run(typo, "--first-release") == 0
    assert run(edge) == 0
    assert run(edge, "--first-release") == 2
    support.write_text(support.read_text().replace('"retired": {"edge/v1"', '"retired": {"egde/v1"'))
    assert run(edge) == 2


def test_compatible_release_passes_and_lists_its_additions(tmp_path, releases, capsys):
    old, new = releases
    support = matrix(tmp_path, old)
    assert compatibility.main(["--support", str(support), "--candidate", str(new)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["problems"] == []
    assert report["matrix"] == [{"release": "1.0.0", "status": "supported", "oldClientNewServer": True,
                                 "newClientOldServer": True,
                                 "additions": ["ping: operation added", "put: request extended",
                                               "put: 200 response extended"]}]
    assert compatibility.check(support, old)["problems"] == []


@pytest.mark.parametrize("client_is_new", [False, True])
def test_declared_matrix_holds_for_generated_sdks(tmp_path, releases, vectors, client_is_new):
    old, new = releases
    client_root, server = (new, load(old)) if client_is_new else (old, load(new))
    raw = vectors.cases("request", "valid")
    receipt = {"state": "queued", "effectiveLimit": 1}
    if not client_is_new:
        receipt["tag"] = "only the newer server sends this"
    replies = {name: json.dumps({**receipt, "recorded": json.loads(text)}) for name, text in raw.items()}
    rows = TypeScriptClient(client_root, tmp_path).run(
        [{"name": name, "operation": "put", "request": text, "status": 200, "response": replies[name]}
         for name, text in raw.items()])
    python = PythonClient(client_root)
    for name, text in raw.items():
        server.validate_response("put", 200, json.loads(replies[name]))
        result = python.put(json.loads(text), (200, replies[name].encode()))
        assert result.body == rows[name]["body"] == json.loads(replies[name])
        for wire in (python.sent[0], rows[name]["sent"][0]):
            server.validate_request("put", json.loads(wire))


def test_addition_sent_to_the_older_server_is_refused_not_dropped(releases, vectors):
    old, new = releases
    value = {**json.loads(vectors.cases("request", "valid")["base"]), "tag": "new"}
    load(new).validate_request("put", value)
    with pytest.raises(ContractError):
        load(old).validate_request("put", value)


BREAKING = {
    "required-field": (REFUSES, (NOTE, NOTE + " tag: string;")),
    "field-removed": (REFUSES, (NOTE, "")),
    "type-changed": (REFUSES, (NOTE, "note?: int32 | null;")),
    "null-refused": (REFUSES, (NOTE, "note?: string;")),
    "constraint-tightened": (REFUSES, (NOTE, "@maxLength(4) note?: string | null;")),
    "enum-value-removed-from-request": (REFUSES, ("low, high", "low")),
    "union-member-removed": (REFUSES, ("text: TextTarget, count: CountTarget", "text: TextTarget")),
    "shared-model-widened": (MAY_SEND, (NOTE, NOTE + " tag?: string;")),
    "enum-value-added-to-response": (MAY_SEND, ('"recorded" | "queued"', '"recorded" | "queued" | "lost"')),
    "response-field-removed": (MAY_SEND, (RECEIPT, "")),
    "response-field-became-optional": (MAY_SEND, (RECEIPT, "effectiveLimit?: int32;")),
    "response-field-now-required": (REJECTS, (RECEIPT, RECEIPT + " tag: string;")),
    "route-changed": ("route changed", ('@route("/edge")', '@route("/edges")')),
}


@pytest.mark.parametrize("change", BREAKING)
def test_incompatible_change_needs_a_new_contract_id(tmp_path, edge, change):
    expected, edit = BREAKING[change]
    broken = produce(variant(EDGE, tmp_path / "source", "2.0.0", edit), tmp_path / "same-id")
    found = problems(tmp_path / "matrix", edge, broken)
    assert any(f"put: {expected}; use a new contract ID" in problem for problem in found), found


def test_new_contract_id_is_a_separate_line_that_keeps_the_old_release(tmp_path, edge):
    source = variant(EDGE, tmp_path / "source", "2.0.0", BREAKING["field-removed"][1])
    fresh = produce(source, tmp_path / "v2", "edge/v2")
    support = matrix(tmp_path / "matrix", edge)
    report = compatibility.check(support, fresh, first_release=True)
    assert report["problems"] == [] and report["matrix"] == []
    # The rollout still depends on the retained v1 bytes.
    damaged = tmp_path / "damaged"
    shutil.copytree(edge, damaged)
    (damaged / "mcp-tools.json").write_text("{}")
    text = support.read_text().replace(json.dumps(str(edge)), json.dumps(str(damaged)))
    support.write_text(text)
    with pytest.raises(ContractError):
        compatibility.check(support, fresh, first_release=True)


@pytest.mark.parametrize("change", [rename_tool, lower_bound])
def test_metadata_changes_are_compared_too(tmp_path, edge, change):
    source = variant(EDGE, tmp_path / "source", "1.1.0", operations=change)
    assert problems(tmp_path / "matrix", edge, produce(source, tmp_path / "output"))


def test_version_must_rise_with_the_contents(tmp_path, edge):
    for version, expected in (("1.0.0", "higher version"), ("0.9.0", "higher version"),
                              ("1.0.1", "higher minor version")):
        source = variant(EDGE, tmp_path / version, version, *REQUEST_TAG)
        found = problems(tmp_path / "matrix", edge, produce(source, tmp_path / (version + "-out")))
        assert len(found) == 1 and expected in found[0]


def test_removed_name_is_recorded_and_never_reused(tmp_path, releases):
    """1.1.0 sent an optional response field that 1.2.0 stops sending."""
    _, with_tag = releases
    removed = {"put:200.tag"}
    # Requests cannot drop a field, so only the response field goes.
    source = variant(EDGE, tmp_path / "source", "1.2.0", *REQUEST_TAG, *PING, operations=add_operation)
    without = produce(source, tmp_path / "without")
    unrecorded = problems(tmp_path / "matrix", with_tag, without)
    assert len(unrecorded) == 1 and "put:200.tag is not recorded as retired" in unrecorded[0]
    assert problems(tmp_path / "matrix", with_tag, without, retired=removed) == []
    # Against 1.2.0 alone the reuse looks like a harmless addition; the ledger refuses it.
    source = variant(EDGE, tmp_path / "again", "1.3.0", *REQUEST_TAG, *PING,
                     (RECEIPT, RECEIPT + " tag?: int32;"), operations=add_operation)
    again = produce(source, tmp_path / "reused")
    assert problems(tmp_path / "matrix", without, again) == []
    reused = problems(tmp_path / "matrix", without, again, retired=removed)
    assert reused == ["edge/v1: retired name put:200.tag is used again"]


def test_support_document_must_match_the_retained_bytes(tmp_path, edge):
    support = matrix(tmp_path, edge)
    good = json.loads(support.read_text())
    for field, value in (("integritySha256", "0" * 64), ("contractVersion", "1.0.1"), ("status", "maybe")):
        bad = json.loads(json.dumps(good))
        bad["releases"][0][field] = value
        support.write_text(json.dumps(bad))
        with pytest.raises(ContractError):
            compatibility.check(support, edge)
        assert compatibility.main(["--support", str(support), "--candidate", str(edge)]) == 2
