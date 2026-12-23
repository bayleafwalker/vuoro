#!/usr/bin/env python3
"""Check, read and replay contract exchanges without a server.

`validate` gives the verdict of the generated schemas for one JSON body.
`show`     prints recorded exchanges with every free value redacted.
`replay`   drives the generated Python SDK against the recorded response. It has
           no endpoint option. An audit hook also stops accidental effects, but it
           is not a sandbox: see `_guard`.
"""
from __future__ import annotations

import argparse
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from typing import Any

from jsonschema import Draft202012Validator
from vuoro_contracts import ABSENT, ContractBundle, ContractError, parse_json
from vuoro_contracts.validation import parse_wire_json

RECORD_SCHEMA = Path(__file__).resolve().parents[2] / "tools/contracts/metadata/exchange.schema.json"
_MAX_RECORD_BYTES = 16 * 1024 * 1024


def record_exchange(bundle: ContractBundle, *, integrity_sha256: str, trace_id: str, operation: str,
                    parameters: dict[str, Any], request: bytes | None,
                    response: tuple[int, bytes | None] | None,
                    evidence: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """Build one record from original wire bytes. It is private to the owner."""
    def text(raw: bytes | None) -> str | None:
        return None if raw is None else base64.b64encode(raw).decode("ascii")

    record = {
        "schemaVersion": "vuoro-contract-exchange/v1", "traceId": trace_id,
        "contractId": bundle.manifest["contractId"],
        "contractVersion": bundle.manifest["contractVersion"],
        "integritySha256": integrity_sha256, "operation": operation, "parameters": parameters,
        "requestBase64": text(request),
        "response": None if response is None else {"status": response[0], "bodyBase64": text(response[1])},
        "evidence": evidence or [],
    }
    _check_record(record)
    return record


def _check_record(record: Any) -> dict[str, Any]:
    schema = json.loads(RECORD_SCHEMA.read_text(encoding="utf-8"))
    if not Draft202012Validator(schema).is_valid(record):
        raise ContractError("manifest", ("exchange",))
    return record


def _load_record(path: Path, bundle: ContractBundle, digest: str) -> dict[str, Any]:
    record = _check_record(parse_json(path.read_bytes(), max_bytes=_MAX_RECORD_BYTES))
    if (record["contractId"], record["contractVersion"], record["integritySha256"]) != (
            bundle.manifest["contractId"], bundle.manifest["contractVersion"], digest):
        raise ContractError("integrity", ("exchange",))
    if record["operation"] not in bundle.manifest["operations"]:
        raise ContractError("operation")
    return record


def _raw(text: str | None) -> bytes | None:
    try:
        return None if text is None else base64.b64decode(text, validate=True)
    except ValueError:
        raise ContractError("manifest", ("exchange",)) from None


def _decode(raw: bytes | None, schema: str | None, cap: int | None) -> Any:
    if schema is None:
        if raw:
            raise ContractError("schema_value")
        return ABSENT
    if raw is None:
        raise ContractError("schema_value")
    return parse_wire_json(raw, max_bytes=cap)


def _request(bundle: ContractBundle, operation: str, raw: bytes | None) -> Any:
    item = bundle.manifest["operations"][operation]
    value = _decode(raw, item["request"], item["requestMaxBytes"])
    return bundle.validate_request(operation, value)


def _response(bundle: ContractBundle, operation: str, status: int, raw: bytes | None) -> Any:
    item = bundle.manifest["operations"][operation]
    if str(status) not in item["responses"]:
        raise ContractError("status")
    value = _decode(raw, item["responses"][str(status)], item["responseMaxBytes"][str(status)])
    return bundle.validate_response(operation, status, value)


class _View:
    """Render a value through its schema, printing contract-authored text only."""

    def __init__(self, bundle: ContractBundle) -> None:
        self.bundle = bundle

    def _branches(self, schema: Any, value: Any) -> list[dict[str, Any]]:
        """Flatten references and the union members that accept this value."""
        if not isinstance(schema, dict):
            return []
        found = [schema]
        if "$ref" in schema:
            found += self._branches(self.bundle.schemas[schema["$ref"]], value)
        for child in schema.get("allOf", []):
            found += self._branches(child, value)
        for key in ("anyOf", "oneOf"):
            for child in schema.get(key, []):
                validator = next(iter(self.bundle.validators.values())).evolve(schema=child)
                if validator.is_valid(value):
                    found += self._branches(child, value)
        return found

    def lines(self, schema: Any, value: Any, label: str, depth: int) -> list[str]:
        pad = "  " * depth
        branches = self._branches(schema, value)
        if isinstance(value, dict):
            declared: dict[str, Any] = {}
            for branch in branches:
                declared.update(branch.get("properties", {}))
            result = [f"{pad}{label}:"]
            for name in sorted(declared):
                if name in value:
                    result += self.lines(declared[name], value[name], name, depth + 1)
                else:
                    result.append(f"{pad}  {name}: (absent)")
            unknown = len(value.keys() - declared.keys())
            if unknown:
                # Undeclared names can be private data, so only their count shows.
                result.append(f"{pad}  ({unknown} undeclared or free-form fields)")
            return result
        if isinstance(value, list):
            items = next((branch["items"] for branch in branches if "items" in branch), {})
            result = [f"{pad}{label}: {len(value)} items"]
            for index, child in enumerate(value):
                result += self.lines(items, child, f"[{index}]", depth + 1)
            return result
        fixed = any("const" in branch or "enum" in branch for branch in branches)
        if value is None or isinstance(value, bool) or fixed:
            return [f"{pad}{label}: {json.dumps(value)}"]
        kind = "string" if isinstance(value, str) else "number"
        return [f"{pad}{label}: <redacted {kind}>"]


def _attempt(action: Any) -> tuple[str, Any]:
    try:
        return "valid", action()
    except ContractError as error:
        return f"refused {error.code}", ABSENT


def show(bundle: ContractBundle, record: dict[str, Any]) -> str:
    """Render one record. No request, response or parameter value is printed."""
    operation = record["operation"]
    item = bundle.manifest["operations"][operation]
    view = _View(bundle)
    lines = [f"trace {record['traceId']}",
             f"  contract {json.dumps(record['contractId'])} {record['contractVersion']}",
             f"  operation {operation}: {item['method']} {item['path']}"]
    declared = {parameter["name"]: parameter for parameter in item["parameters"]}
    for name in sorted(declared):
        parameter = declared[name]
        if name not in record["parameters"]:
            state = "(absent)"
        else:
            verdict, _ = _attempt(lambda: bundle.validate_parameter(
                operation, parameter["in"], name, record["parameters"][name]))
            state = f"<redacted>, {verdict}"
        lines.append(f"  {parameter['in']} parameter {name}: {state}")
    if record["parameters"].keys() - declared.keys():
        lines.append("  undeclared parameters: refused parameter")
    verdict, value = _attempt(lambda: _request(bundle, operation, _raw(record["requestBase64"])))
    lines.append(f"  request: {verdict}")
    if value is not ABSENT:
        lines += view.lines({"$ref": item["request"]}, value, "body", 2)
    response = record["response"]
    if response is None:
        lines.append("  response: none received; the effect is unknown")
    else:
        verdict, value = _attempt(lambda: _response(
            bundle, operation, response["status"], _raw(response["bodyBase64"])))
        lines.append(f"  response {response['status']}: {verdict}")
        if value is not ABSENT:
            lines += view.lines({"$ref": item["responses"][str(response["status"])]}, value, "body", 2)
    lines += [f"  evidence {entry['kind']}: sha256 {entry['sha256']}" for entry in record["evidence"]]
    return "\n".join(lines)


def _guard() -> None:
    """Stop accidental effects of trusted, inventory-checked SDK code.

    This is not a sandbox. It refuses the audit events below: sockets, new processes,
    files opened for writing and common file changes. Calls without an audit event,
    such as os.kill and os.mkfifo, and native code still work.
    """
    refused = ("socket.", "subprocess.", "os.exec", "os.posix_spawn", "os.spawn", "os.fork",
               "os.system", "pty.", "ctypes.", "os.remove", "os.rename", "os.mkdir", "os.rmdir",
               "os.link", "os.symlink", "os.truncate", "os.chmod", "os.chown", "os.utime", "sqlite3.", "shutil.", "ftplib.", "smtplib.", "urllib.")
    writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def hook(event: str, arguments: tuple[Any, ...]) -> None:
        if event.startswith(refused) or (event == "open" and isinstance(arguments[2], int)
                                         and arguments[2] & writing):
            raise RuntimeError(f"replay guard: {event} refused")

    sys.addaudithook(hook)


def replay(root: Path, bundle: ContractBundle, record: dict[str, Any]) -> dict[str, Any]:
    """Send the recorded request through the generated SDK to the recorded response."""
    from importlib import import_module
    import httpx  # noqa: F401 - third-party code loads before the guard
    import httpx._transports.default  # noqa: F401
    import attrs  # noqa: F401
    import http.cookiejar  # noqa: F401

    operation = record["operation"]
    item = bundle.manifest["operations"][operation]
    raw_request, response = _raw(record["requestBase64"]), record["response"]
    package = "vuoro_contract_" + sha256(record["contractId"].encode("utf-8")).hexdigest() + "_client"
    data_digest = sha256((root / "clients/python" / package / "data/integrity.json").read_bytes()).hexdigest()
    sent: list[bytes] = []

    def recorded(request: httpx.Request) -> httpx.Response:
        sent.append(bytes(request.content))
        if response is None:
            raise httpx.ReadError("no response was recorded", request=request)
        return httpx.Response(response["status"], content=_raw(response["bodyBase64"]) or b"",
                              headers={"content-type": "application/json"}, request=request)

    transport = httpx.Client(base_url="https://replay.invalid", trust_env=False,
                             transport=httpx.MockTransport(recorded))
    sys.dont_write_bytecode = True
    _guard()
    sys.path.insert(0, str(root / "clients/python"))
    native = import_module(package + ".client").Client(base_url="https://replay.invalid")
    guarded = import_module(package + ".validated_client").create_validated_client(
        client=native.set_httpx_client(transport), integrity_sha256=data_digest)
    arguments = dict(record["parameters"])
    outcome: dict[str, Any] = {"traceId": record["traceId"], "operation": operation, "status": None}
    try:
        if item["request"] is not None:
            arguments["body"] = _decode(raw_request, item["request"], item["requestMaxBytes"])
        elif raw_request:
            raise ContractError("schema_value")
        # The SDK generator snake-cases operation IDs into module names.
        modules = [path.stem for path in (root / "clients/python" / package / "api").rglob("*.py")
                   if path.stem.replace("_", "") == operation.replace("_", "").lower()]
        if len(modules) != 1:
            raise ContractError("operation")
        outcome["status"] = getattr(guarded, modules[0])(**arguments).status
        outcome["outcome"] = "reproduced"
    except ContractError as error:
        outcome["outcome"] = f"refused {error.code}"
    except httpx.ReadError:
        outcome["outcome"] = "no response recorded; the effect is unknown"
    outcome["requestReachedRecording"] = bool(sent)
    outcome["requestMatches"] = bool(sent) and (
        (sent[0] or None) == (raw_request or None) or
        (item["request"] is not None and
         parse_wire_json(sent[0], max_bytes=item["requestMaxBytes"]) == arguments["body"]))
    return outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "show", "replay"):
        command = commands.add_parser(name)
        command.add_argument("--bundle", type=Path, required=True)
        command.add_argument("--integrity-sha256", required=True)
        if name == "validate":
            command.add_argument("--operation", required=True)
            command.add_argument("--status", type=int, help="check a response; omit for a request")
            command.add_argument("body", type=Path)
        elif name == "show":
            command.add_argument("--trace-id")
            command.add_argument("records", type=Path, nargs="+")
        else:
            command.add_argument("record", type=Path)
    args = parser.parse_args(argv)
    try:
        bundle = ContractBundle.load(args.bundle, integrity_sha256=args.integrity_sha256)
        if args.command == "validate":
            if args.operation not in bundle.manifest["operations"]:
                raise ContractError("operation")
            raw = args.body.read_bytes()
            if args.status is None:
                _request(bundle, args.operation, raw)
            else:
                _response(bundle, args.operation, args.status, raw)
            print("valid")
        elif args.command == "show":
            records = [_load_record(path, bundle, args.integrity_sha256) for path in args.records]
            chosen = [r for r in records if args.trace_id in (None, r["traceId"])]
            if not chosen:
                print("no exchange has that trace ID", file=sys.stderr)
                return 1
            print("\n\n".join(show(bundle, record) for record in chosen))
        else:
            record = _load_record(args.record, bundle, args.integrity_sha256)
            print(json.dumps(replay(args.bundle.resolve(), bundle, record), sort_keys=True))
        return 0
    except ContractError as error:
        print(f"refused {error.code}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
