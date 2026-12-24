"""ER-005 and ER-009: one set of verdicts on every generated surface."""
from __future__ import annotations

import json

from conftest import EDGE, load, variant
import exchange
import generate
from jsonschema import Draft202012Validator
import pytest
from vuoro_contracts import ContractError, parse_wire_json


def _refused(action) -> bool:
    try:
        action()
    except ContractError:
        return True
    return False


def _receipt(request) -> bytes:
    return json.dumps({"state": "recorded", "recorded": request, "effectiveLimit": 25}).encode()


def verdicts(edge, python, typescript, vectors, tmp_path) -> dict[str, dict[str, bool]]:
    """Map each surface to the verdict it gives for every request case."""
    bundle = load(edge)
    tool = json.loads((edge / "mcp-tools.json").read_bytes())["tools"][0]
    mcp = Draft202012Validator(tool["inputSchema"])
    cases = {**vectors.cases("request", "valid"), **vectors.cases("request", "invalid")}
    result = {name: {} for name in ("json-schema", "python-sdk", "typescript-sdk", "cli", "mcp")}
    base = json.loads(cases["base"])
    for name, raw in cases.items():
        result["json-schema"][name] = not _refused(
            lambda: bundle.validate_request("put", parse_wire_json(raw, max_bytes=4096)))
        python.sent = []
        result["python-sdk"][name] = not _refused(
            lambda: python.put(parse_wire_json(raw, max_bytes=4096), (200, _receipt(base))))
        # An invalid value must be refused before anything is sent.
        assert len(python.sent) == result["python-sdk"][name]
        result["mcp"][name] = not _refused(lambda: parse_wire_json(raw, max_bytes=4096)) and mcp.is_valid(json.loads(raw))
        body = tmp_path / "body.json"
        body.write_text(raw, encoding="utf-8")
        result["cli"][name] = exchange.main(
            ["validate", "--bundle", str(edge), "--integrity-sha256", exchange.sha256(
                (edge / "integrity.json").read_bytes()).hexdigest(), "--operation", "put", str(body)]) == 0
    rows = typescript.run([{"name": name, "operation": "put", "request": raw, "status": 200,
                            "response": _receipt(base).decode()} for name, raw in cases.items()])
    for name, row in rows.items():
        result["typescript-sdk"][name] = row["valid"]
        assert len(row["sent"]) == row["valid"]
    return result


def test_every_surface_gives_the_declared_verdict(edge, edge_python, edge_typescript, vectors, tmp_path):
    expected = {**dict.fromkeys(vectors.cases("request", "valid"), True),
                **dict.fromkeys(vectors.cases("request", "invalid"), False)}
    observed = verdicts(edge, edge_python, edge_typescript, vectors, tmp_path)
    assert observed == dict.fromkeys(observed, expected)


def test_vectors_cover_every_required_distinction(vectors):
    covered = {case["covers"] for side in ("request", "response") for verdict in ("valid", "invalid")
               for case in vectors.data[side][verdict]}
    assert covered >= {"default", "presence", "unknown-enum", "unknown-field", "union",
                       "nullability", "integer", "decimal", "timestamp", "bytes"}


def test_valid_values_survive_both_sdks_unchanged(edge_python, edge_typescript, vectors):
    cases = vectors.cases("request", "valid")
    rows = edge_typescript.run([{"name": name, "operation": "put", "request": raw, "status": 200,
                                 "response": _receipt(json.loads(raw)).decode()} for name, raw in cases.items()])
    for name, raw in cases.items():
        value = json.loads(raw)
        result = edge_python.put(value, (200, _receipt(value)))
        # The wire and the result keep absent, null, zero, empty and exact text apart.
        assert json.loads(edge_python.sent[0]) == value, name
        assert result.body["recorded"] == value, name
        assert json.loads(rows[name]["sent"][0]) == value, name
        assert rows[name]["body"]["recorded"] == value, name


@pytest.mark.parametrize("verdict", ["valid", "invalid"])
def test_both_sdks_agree_on_responses(edge_python, edge_typescript, vectors, verdict):
    request = vectors.cases("request", "valid")["base"]
    cases = vectors.cases("response", verdict)
    rows = edge_typescript.run([{"name": name, "operation": "put", "request": request, "status": 200,
                                 "response": raw} for name, raw in cases.items()])
    for name, raw in cases.items():
        call = lambda: edge_python.put(json.loads(request), (200, raw.encode()))  # noqa: E731
        assert _refused(call) is (verdict == "invalid"), name
        assert rows[name]["valid"] is (verdict == "valid"), name
        if verdict == "valid":
            assert call().body == json.loads(raw) == rows[name]["body"], name


def test_absent_default_is_never_filled_in(edge, edge_python, vectors):
    """A default belongs to the owner, which reports the value that it used."""
    value = json.loads(vectors.cases("request", "valid")["base"])
    assert "limit" not in value
    edge_python.put(value, (200, _receipt(value)))
    assert "limit" not in json.loads(edge_python.sent[0])
    assert "limit" not in load(edge).validate_request("put", value)


UNSUPPORTED = {
    # The first three compile cleanly and used to generate contradictory projections.
    "int64": ("limit?: int32;", "limit?: int64;"),
    "decimal": ("amount: DecimalText;", "amount: decimal;"),
    "enveloped-union": ("  union Target {", "  @discriminated union Target {"),
    "exclusive-union": ("  union Target {", "  @oneOf union Target {"),
    "schema-default": ("limit?: int32;", "limit?: int32 = 25;"),
    "timestamp-format": ("at: UtcInstant;", "at: utcDateTime;"),
    "raw-bytes": ("payload: Base64Bytes;", "payload: bytes;"),
    "string-format": ("note?: string | null;", "note?: url;"),
    "recursive-model": ("note?: string | null;", "note?: string | null; parent?: EdgeInput;"),
    "anonymous-record": ("labels: Labels;", "labels: Record<string>;"),
    "read-only-field": ("limit?: int32;", "@visibility(Lifecycle.Read) limit?: int32;"),
    "float32": ("ratio?: float64;", "ratio?: float32;"),
}


@pytest.mark.parametrize("construct", UNSUPPORTED)
def test_unsupported_construct_fails_generation(tmp_path, construct):
    source = variant(EDGE, tmp_path / "source", "1.0.0", UNSUPPORTED[construct])
    output = tmp_path / "output"
    with pytest.raises(ContractError) as refusal:
        generate.main(["--source", str(source), "--output", str(output), "--contract-id", "edge/v1", "--write"])
    assert not output.exists()
    if construct in ("int64", "decimal", "enveloped-union", "exclusive-union", "read-only-field", "float32"):
        assert refusal.value.code == "schema_profile" and refusal.value.path[0] in ("EdgeInput", "Target")


def test_exclusive_integer_bound_is_supported(tmp_path, vectors):
    source = variant(EDGE, tmp_path / "source", "1.0.0",
                     ("limit?: int32;", "@minValueExclusive(0) @maxValueExclusive(10) limit?: int32;"))
    assert generate.main(["--source", str(source), "--output", str(tmp_path / "output"),
                          "--contract-id", "edge/v1", "--write"]) == 0
    bundle, base = load(tmp_path / "output"), json.loads(vectors.cases("request", "valid")["base"])
    assert [value for value in range(-1, 12)
            if not _refused(lambda: bundle.validate_request("put", {**base, "limit": value}))] == list(range(1, 10))


def test_raw_cases_have_only_their_named_defect(edge, vectors):
    """A lax parser and the schema alone accept them, so strict parsing is what refuses."""
    bundle = load(edge)
    raw = [case for case in vectors.data["request"]["invalid"] if "raw" in case]
    assert len(raw) == 4
    for case in raw:
        assert bundle.validators["EdgeInput.json"].is_valid(json.loads(case["raw"])), case["name"]


def test_parity_check_is_what_catches_the_silent_cases(tmp_path, monkeypatch):
    source = variant(EDGE, tmp_path / "source", "1.0.0", UNSUPPORTED["int64"])
    monkeypatch.setattr(generate, "refuse_lossy_projection", lambda openapi, bundle: None)
    assert generate.main(["--source", str(source), "--output", str(tmp_path / "output"),
                          "--contract-id", "edge/v1", "--write"]) == 0
