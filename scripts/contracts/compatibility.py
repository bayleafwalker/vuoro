#!/usr/bin/env python3
"""Refuse a contract bundle that breaks its declared N/N-1 support matrix.

The matrix is an owner-held `vuoro-contract-support/v1` document that names each
retained bundle by integrity digest. Within one contract ID a candidate must keep
working for every supported release in both directions. A breaking change needs a
new contract ID, which also gives the SDKs a new package name so both can be
installed during the rollout.

The comparison proves inclusion structurally. What it cannot prove, it refuses.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from vuoro_contracts import ContractBundle, ContractError, parse_json

ROOT = Path(__file__).resolve().parents[2]
SUPPORT_SCHEMA = ROOT / "tools/contracts/metadata/support.schema.json"
_IGNORED = {"$id", "$schema", "$comment", "title", "description", "examples", "deprecated"}
_LOWER = {"minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties"}
_UPPER = {"maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties"}
_KIND_OF = {"minLength": "string", "maxLength": "string", "pattern": "string",
            "contentEncoding": "string", "minItems": "array", "maxItems": "array",
            "uniqueItems": "array", "items": "array", "properties": "object",
            "required": "object", "minProperties": "object", "maxProperties": "object",
            "minimum": "number", "maximum": "number", "exclusiveMinimum": "number",
            "exclusiveMaximum": "number", "multipleOf": "number"}
_VERSION = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")


class Schemas:
    """One release's named schemas, with references resolved on demand."""

    def __init__(self, bundle: ContractBundle) -> None:
        self.by_id: Mapping[str, Any] = bundle.schemas
        self.registry = Registry().with_resources(
            (name, Resource.from_contents(schema)) for name, schema in self.by_id.items())

    def open(self, node: Any) -> Any:
        """Drop annotations and follow plain references. Bundles have no cycles."""
        while isinstance(node, Mapping):
            node = {key: value for key, value in node.items() if key not in _IGNORED}
            if set(node) != {"$ref"}:
                break
            node = self.by_id[node["$ref"]]
        return node

    def flat(self, node: Any) -> Any:
        """Replace every reference so equal shapes compare equal across releases."""
        node = self.open(node)
        if not isinstance(node, Mapping):
            return node
        result: dict[str, Any] = {}
        for key, value in node.items():
            if key == "$ref":
                result[key] = self.flat(self.by_id[value])
            elif key == "properties":
                result[key] = {name: self.flat(child) for name, child in value.items()}
            elif key in ("anyOf", "oneOf", "allOf", "prefixItems"):
                result[key] = [self.flat(child) for child in value]
            elif key in ("not", "items", "additionalProperties", "unevaluatedProperties"):
                result[key] = self.flat(value)
            elif key == "required":
                result[key] = sorted(value)
            else:
                result[key] = value
        return result

    def accepts(self, node: Any, value: Any) -> bool:
        return Draft202012Validator(node, registry=self.registry).is_valid(value)


def _is_any(node: Any) -> bool:
    return node is True or node == {}


def _is_never(node: Any) -> bool:
    return node is False or node == {"not": {}}


def _extra(node: Mapping[str, Any]) -> Any:
    return node.get("unevaluatedProperties", node.get("additionalProperties", True))


def included(left: Any, left_schemas: Schemas, right: Any, right_schemas: Schemas, *,
             response: bool = False) -> bool:
    """True only when every value `left` admits is proven to be admitted by `right`.

    `response` allows one unproven step: an owner may start or stop declaring a name in
    an open object that declares others, because it alone decides what it sends there.
    A caller may already use any undeclared name, so requests get no such allowance.
    Neither does a pure map such as `Record<unknown>`, whose names are data.
    """
    a, b = left_schemas.open(left), right_schemas.open(right)
    if _is_any(b) or _is_never(a) or left_schemas.flat(a) == right_schemas.flat(b):
        return True
    if _is_any(a) or _is_never(b):
        return False

    def within(x: Any, y: Any) -> bool:
        return included(x, left_schemas, y, right_schemas, response=response)

    if "const" in a or "enum" in a:
        values = [a["const"]] if "const" in a else a["enum"]
        return all(not left_schemas.accepts(a, value) or right_schemas.accepts(b, value)
                   for value in values)
    for key in ("anyOf", "oneOf"):
        if key in a and set(a) == {key}:
            return all(within(member, b) for member in a[key])
    if "anyOf" in b and set(b) == {"anyOf"}:
        return any(within(a, member) for member in b["anyOf"])

    simple = set(_KIND_OF) | {"type", "additionalProperties", "unevaluatedProperties"}
    if set(a) - simple or set(b) - simple or "type" not in a:
        return False
    a_kinds = {a["type"]} if isinstance(a["type"], str) else set(a["type"])
    if "type" in b:
        b_kinds = {b["type"]} if isinstance(b["type"], str) else set(b["type"])
        if "number" in b_kinds:
            b_kinds.add("integer")
        if not a_kinds <= b_kinds:
            return False
    if "integer" in a_kinds:
        a_kinds.add("number")
    for key, limit in b.items():
        if key in ("type", "properties", "required", "items",
                   "additionalProperties", "unevaluatedProperties") or _KIND_OF[key] not in a_kinds:
            continue
        if key in _LOWER | _UPPER:
            if key not in a or (a[key] < limit if key in _LOWER else a[key] > limit):
                return False
        elif a.get(key) != limit:
            return False
    if "array" in a_kinds and not within(a.get("items", True), b.get("items", True)):
        return False
    if "object" in a_kinds:
        a_props, b_props = a.get("properties", {}), b.get("properties", {})
        if not set(b.get("required", [])) <= set(a.get("required", [])):
            return False
        for name, child in a_props.items():
            if not within(child, b_props[name] if name in b_props else _extra(b)):
                return False
        extra = _extra(a)
        if not within(extra, _extra(b)):
            return False
        owner_names = response and a_props and _is_any(left_schemas.open(extra))
        if not owner_names and not all(
                within(extra, child) for name, child in b_props.items() if name not in a_props):
            return False
    return True


def identities(bundle: ContractBundle) -> set[str]:
    """Every name a consumer can depend on, qualified by where it is used."""
    schemas = Schemas(bundle)
    found: set[str] = set()

    def walk(node: Any, where: str) -> None:
        node = schemas.open(node)
        if not isinstance(node, Mapping):
            return
        if "$ref" in node:
            walk(schemas.by_id[node["$ref"]], where)
        for name, child in node.get("properties", {}).items():
            found.add(f"{where}.{name}")
            walk(child, f"{where}.{name}")
        for value in ([node["const"]] if "const" in node else []) + list(node.get("enum", [])):
            found.add(f"{where}={json.dumps(value, sort_keys=True)}")
        for key in ("anyOf", "oneOf", "allOf"):
            for child in node.get(key, []):
                walk(child, where)
        for key, label in (("items", "[]"), ("additionalProperties", "{}"),
                           ("unevaluatedProperties", "{}")):
            if key in node:
                walk(node[key], where + label)

    for name, item in bundle.manifest["operations"].items():
        found.add(name)
        for parameter in item["parameters"]:
            where = f"{name}:{parameter['in']}.{parameter['name']}"
            found.add(where)
            walk(schemas.by_id[parameter["schema"]], where)
        if item["request"] is not None:
            walk(schemas.by_id[item["request"]], f"{name}:request")
        for status, schema in item["responses"].items():
            if schema is not None:
                walk(schemas.by_id[schema], f"{name}:{status}")
    return found


def compare(old: ContractBundle, new: ContractBundle) -> tuple[list[str], list[str]]:
    """Return (breaks, additions) for one contract ID.

    Responses must satisfy both releases, because either side may be the older one.
    Requests may widen: the wider part is an addition that a client must not send
    until the server reports the newer version. Every change of shape that is not a
    break is listed as an addition.
    """
    before, after = Schemas(old), Schemas(new)
    breaks: list[str] = []
    additions: list[str] = []
    olds, news = old.manifest["operations"], new.manifest["operations"]
    breaks += [f"{name}: operation removed" for name in sorted(olds.keys() - news.keys())]
    additions += [f"{name}: operation added" for name in sorted(news.keys() - olds.keys())]
    for name in sorted(olds.keys() & news.keys()):
        a, b = olds[name], news[name]
        if (a["method"], a["path"]) != (b["method"], b["path"]):
            breaks.append(f"{name}: route changed")
        if a["exposure"] == "public" and b["exposure"] != "public":
            breaks.append(f"{name}: no longer public")
        elif a["exposure"] != b["exposure"]:
            additions.append(f"{name}: now public")

        def request(label: str, x: Any, y: Any) -> None:
            if not included(x, before, y, after):
                breaks.append(f"{name}: {label} refuses values the older release accepts")
            elif before.flat(x) != after.flat(y):
                additions.append(f"{name}: {label} extended")

        if (a["request"] is None) != (b["request"] is None):
            breaks.append(f"{name}: request body appeared or disappeared")
        elif a["request"] is not None:
            request("request", {"$ref": a["request"]}, {"$ref": b["request"]})
            if b["requestMaxBytes"] < a["requestMaxBytes"]:
                breaks.append(f"{name}: request byte bound lowered")
            elif b["requestMaxBytes"] > a["requestMaxBytes"]:
                additions.append(f"{name}: request byte bound raised")
        x = {(p["in"], p["name"]): p for p in a["parameters"]}
        y = {(p["in"], p["name"]): p for p in b["parameters"]}
        for key in sorted(x.keys() | y.keys()):
            label = f"{key[0]} parameter {key[1]}"
            if key not in y:
                breaks.append(f"{name}: {label} removed")
            elif key not in x:
                (breaks if y[key]["required"] else additions).append(f"{name}: {label} added")
            else:
                if y[key]["required"] and not x[key]["required"]:
                    breaks.append(f"{name}: {label} became required")
                elif x[key]["required"] and not y[key]["required"]:
                    additions.append(f"{name}: {label} became optional")
                request(label, {"$ref": x[key]["schema"]}, {"$ref": y[key]["schema"]})
        if a["responses"].keys() != b["responses"].keys():
            breaks.append(f"{name}: response statuses changed")
        for status in sorted(a["responses"].keys() & b["responses"].keys()):
            p, q = a["responses"][status], b["responses"][status]
            if (p is None) != (q is None):
                breaks.append(f"{name}: {status} body appeared or disappeared")
                continue
            if a["responseMaxBytes"][status] != b["responseMaxBytes"][status]:
                breaks.append(f"{name}: {status} byte bound changed")
            if p is None:
                continue
            forward = included({"$ref": q}, after, {"$ref": p}, before, response=True)
            backward = included({"$ref": p}, before, {"$ref": q}, after, response=True)
            if not forward:
                breaks.append(f"{name}: {status} may send values an older client refuses")
            if not backward:
                breaks.append(f"{name}: {status} refuses values an older server sends")
            if forward and backward and before.flat({"$ref": p}) != after.flat({"$ref": q}):
                additions.append(f"{name}: {status} response extended")
    return breaks, additions


def _load(root: Path, digest: str | None = None) -> ContractBundle:
    if digest is None:
        digest = sha256((root / "integrity.json").read_bytes()).hexdigest()
    return ContractBundle.load(root, integrity_sha256=digest)


def _tools(root: Path) -> dict[str, tuple[str, str]]:
    path = root / "mcp-tools.json"
    if not path.is_file():
        return {}
    tools = parse_json(path.read_bytes(), max_bytes=16 * 1024 * 1024)["tools"]
    return {tool["binding"]["operationId"]: (tool["name"], tool["intent"]) for tool in tools}


def _version(text: str) -> tuple[int, int, int]:
    match = _VERSION.fullmatch(text)
    if match is None:
        raise ContractError("manifest", ("contractVersion",))
    return int(match[1]), int(match[2]), int(match[3])


def check(support_path: Path, candidate_root: Path, *, first_release: bool = False) -> dict[str, Any]:
    """Compare one candidate with every supported release of its contract ID.

    An ID without releases is refused unless the caller says that it is new. Otherwise
    a mistyped ID would compare with nothing and pass.
    """
    support = parse_json(support_path.read_bytes(), max_bytes=1024 * 1024)
    schema = json.loads(SUPPORT_SCHEMA.read_text(encoding="utf-8"))
    if not Draft202012Validator(schema).is_valid(support):
        raise ContractError("manifest", ("support",))
    candidate = _load(candidate_root)
    contract_id = candidate.manifest["contractId"]
    known = {entry["contractId"] for entry in support["releases"]}
    if (contract_id in known) == first_release or support["retired"].keys() - known:
        raise ContractError("manifest", ("contractId",))
    version_text = candidate.manifest["contractVersion"]
    version = _version(version_text)
    present = identities(candidate)
    problems: list[str] = []
    matrix: list[dict[str, Any]] = []
    versions: set[tuple[int, int, int]] = set()
    retired = set(support["retired"].get(contract_id, []))
    for entry in support["releases"]:
        # Another contract ID is a separate line with its own package and names.
        # Its retained bytes are still verified: the rollout depends on them.
        root = (support_path.parent / entry["bundle"]).resolve()
        retained = _load(root, entry["integritySha256"])
        recorded = (retained.manifest["contractId"], retained.manifest["contractVersion"])
        if recorded != (entry["contractId"], entry["contractVersion"]):
            raise ContractError("manifest", ("support",))
        if entry["contractId"] != contract_id:
            continue
        old_version = _version(entry["contractVersion"])
        if old_version in versions:
            raise ContractError("manifest", ("support",))
        versions.add(old_version)
        label = f"{contract_id} {entry['contractVersion']} -> {version_text}"
        breaks, additions = compare(retained, candidate)
        old_tools, new_tools = _tools(root), _tools(candidate_root)
        breaks += [f"{name}: MCP tool name or intent changed" for name in sorted(old_tools)
                   if name in new_tools and new_tools[name] != old_tools[name]]
        same_bytes = (root / "integrity.json").read_bytes() == (candidate_root / "integrity.json").read_bytes()
        if version < old_version or (version == old_version and not same_bytes):
            problems.append(f"{label}: changed contents need a higher version")
        elif additions and version[:2] == old_version[:2]:
            problems.append(f"{label}: an addition needs a higher minor version")
        unrecorded = identities(retained) - present - retired
        problems += [f"{label}: removed name {name} is not recorded as retired"
                     for name in sorted(unrecorded)]
        if entry["status"] == "supported":
            problems += [f"{label}: {item}; use a new contract ID" for item in breaks]
        matrix.append({"release": entry["contractVersion"], "status": entry["status"],
                       "oldClientNewServer": not breaks, "newClientOldServer": not breaks,
                       "additions": additions})
    problems += [f"{contract_id}: retired name {name} is used again" for name in sorted(retired & present)]
    return {"contractId": contract_id, "contractVersion": version_text,
            "matrix": matrix, "problems": problems}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--support", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--first-release", action="store_true",
                        help="the candidate starts a contract ID that has no release yet")
    args = parser.parse_args(argv)
    try:
        report = check(args.support, args.candidate, first_release=args.first_release)
    except (ContractError, OSError, KeyError) as error:
        path = "/".join(map(str, getattr(error, "path", ())))
        print(f"refused: {getattr(error, 'code', 'support')} {path}".rstrip(), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
