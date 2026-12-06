"""Cross-revision actual generated Python client / independent owner validator.

The common probe is intentionally not a real business owner. The transport is
httpx.MockTransport plus subprocess pipes: sockets and production effects are
forbidden. Each process imports its own exact runtime source and bundle.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib
import json
import os
import socket
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from urllib.parse import unquote, urlsplit


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(raw):
    return base64.b64encode(raw).decode()


def decoded(raw):
    return base64.b64decode(raw, validate=True)


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def install_source(runtime_root):
    source = runtime_root / "packages/vuoro-contracts/src"
    sys.path.insert(0, str(source))
    import vuoro_contracts

    require(
        Path(vuoro_contracts.__file__).resolve().is_relative_to(source.resolve()),
        "wrong owner/runtime source imported",
    )
    return vuoro_contracts


def forbid_socket(*args, **kwargs):
    raise AssertionError("probe socket access forbidden")


def load_bundle(runtime, root):
    return runtime.ContractBundle.load(
        root, integrity_sha256=sha((root / "integrity.json").read_bytes())
    )


def owner_loop(runtime, root):
    bundle = load_bundle(runtime, root)
    operations = bundle.manifest["operations"]
    counts = {"wire": 0, "accepted_submits": 0, "rejected": 0}
    fixed_revision = "9007199254740995"
    for line in sys.stdin:
        record = json.loads(line)
        if record.get("summary"):
            print(json.dumps({"counts": counts}), flush=True)
            return
        counts["wire"] += 1
        try:
            parsed = urlsplit(record["url"])
            require(
                parsed.netloc == "contracts.invalid"
                and not parsed.query
                and not parsed.fragment,
                "unexpected synthetic URL",
            )
            parts = parsed.path.split("/")
            require(
                parts[:2] == ["", "probe"] and len(parts) in (3, 4),
                "unexpected probe route",
            )
            key = unquote(parts[2])
            operation = (
                ("submit" if record["method"] == "POST" else "inspect")
                if len(parts) == 3
                else (
                    "empty"
                    if parts[3] == "empty"
                    else "nullBody"
                    if parts[3] == "null"
                    else None
                )
            )
            require(
                operation in operations
                and operations[operation]["method"] == record["method"],
                "route/method mismatch",
            )
            bundle.validate_parameter(operation, "path", "key", key)
            raw = decoded(record["body"])
            cap = operations[operation]["requestMaxBytes"]
            value = (
                runtime.ABSENT
                if not raw
                else runtime.parse_wire_json(raw, max_bytes=cap)
            )
            bundle.validate_request(operation, value)
            effect = False
            if operation == "empty":
                status, result = 204, runtime.ABSENT
            elif operation == "nullBody":
                status, result = 200, None
            elif operation == "inspect":
                status, result = 200, {"state": "ready", "revision": fixed_revision}
            elif key == "bad":
                status, result = 400, {"code": "invalid"}
            elif key == "later":
                status, result = 503, {"code": "unavailable"}
            else:
                note = (
                    "absent"
                    if "note" not in value
                    else "null"
                    if value["note"] is None
                    else "empty"
                )
                status, result = (
                    200,
                    {
                        "state": "ready",
                        "revision": value["revision"],
                        "metadata": {
                            "notePresence": note,
                            "label": value["nested"]["label"],
                            "enabled": value["enabled"],
                        },
                    },
                )
                effect = True
            bundle.validate_response(operation, status, result)
            raw_result = b"" if result is runtime.ABSENT else json_bytes(result)
            response_cap = operations[operation]["responseMaxBytes"][str(status)]
            require(
                response_cap is None
                and not raw_result
                or response_cap is not None
                and len(raw_result) <= response_cap,
                "owner result exceeds declared byte boundary",
            )
            if effect:
                counts["accepted_submits"] += 1
            reply = {
                "status": status,
                "body": encoded(raw_result),
                "operation": operation,
                "requestSha256": sha(raw),
                "responseSha256": sha(raw_result),
            }
        except runtime.ContractError as exc:
            counts["rejected"] += 1
            reply = {"ownerRefused": getattr(exc, "code", type(exc).__name__)}
        print(json.dumps(reply, separators=(",", ":")), flush=True)


def client_matrix(runtime, root, owner_python, owner_runtime, owner_bundle, scratch):
    import httpx

    package_name = (
        "vuoro_contract_"
        + sha(
            json.loads((root / "operation-manifest.json").read_text())[
                "contractId"
            ].encode()
        )
        + "_client"
    )
    sys.path.insert(0, str(root / "clients/python"))
    native_client = importlib.import_module(package_name + ".client")
    attachment = importlib.import_module(package_name + ".validated_client")
    package_data = root / "clients/python" / package_name / "data"
    package_digest = sha((package_data / "integrity.json").read_bytes())
    require(
        Path(attachment.__file__).resolve().is_relative_to(root.resolve()),
        "wrong generated SDK imported",
    )
    env = {
        "HOME": str(scratch),
        "PATH": os.defpath,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(scratch / "owner-pycache"),
        "LANG": "C.UTF-8",
    }
    proc = subprocess.Popen(
        [
            str(owner_python),
            "-B",
            str(Path(__file__).resolve()),
            "owner",
            "--runtime",
            str(owner_runtime),
            "--bundle",
            str(owner_bundle),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    wire = []
    fault = None

    def exchange(record):
        require(proc.poll() is None, "owner validator process stopped")
        proc.stdin.write(json.dumps(record) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        require(
            bool(line),
            "owner validator returned no record: "
            + (proc.stderr.read()[-2000:] if proc.poll() is not None else ""),
        )
        return json.loads(line)

    def transport(request):
        nonlocal fault
        body = request.read()
        reply = exchange(
            {"method": request.method, "url": str(request.url), "body": encoded(body)}
        )
        require(
            "ownerRefused" not in reply, "validated SDK produced owner-rejected wire"
        )
        require(
            reply["requestSha256"] == sha(body), "owner request byte binding differed"
        )
        raw = decoded(reply["body"])
        require(
            reply["responseSha256"] == sha(raw), "owner response byte binding differed"
        )
        status = reply["status"]
        wire.append(
            {
                "operation": reply["operation"],
                "requestSha256": sha(body),
                "responseSha256": sha(raw),
                "status": status,
            }
        )
        if fault == "future-state":
            raw = b'{"state":"future","revision":"9007199254740995"}'
        if fault == "unknown-status":
            status = 201
        return httpx.Response(
            status,
            content=raw,
            headers={"Content-Type": "application/json"},
            request=request,
        )

    def refuse(call):
        before = len(wire)
        try:
            call()
        except runtime.ContractError:
            return len(wire) - before
        raise AssertionError("expected generated client refusal")

    try:
        with httpx.Client(
            base_url="https://contracts.invalid",
            transport=httpx.MockTransport(transport),
            trust_env=False,
            follow_redirects=False,
        ) as http:
            native = native_client.Client(
                base_url="https://contracts.invalid", raise_on_unexpected_status=True
            ).set_httpx_client(http)
            guarded = attachment.create_validated_client(
                client=native, integrity_sha256=package_digest
            )
            common = {
                "revision": "9007199254740995",
                "enabled": False,
                "nested": {"label": "é"},
            }
            for note_presence, note in (
                ("absent", None),
                ("null", None),
                ("empty", ""),
            ):
                value = deepcopy(common)
                if note_presence != "absent":
                    value["note"] = note
                before = deepcopy(value)
                result = guarded.submit(key="k", body=value)
                require(
                    result.status == 200
                    and result.body
                    == {
                        "state": "ready",
                        "revision": common["revision"],
                        "metadata": {
                            "notePresence": note_presence,
                            "label": "é",
                            "enabled": False,
                        },
                    },
                    "submit semantics changed",
                )
                require(value == before, "generated SDK mutated caller input")
            result = guarded.inspect(key="k")
            require(
                result.status == 200
                and result.body == {"state": "ready", "revision": common["revision"]},
                "inspect differed",
            )
            result = guarded.empty(key="k")
            require(
                result.status == 204
                and result.body is runtime.ABSENT
                and result.content == b"",
                "absent response became null",
            )
            result = guarded.null_body(key="k")
            require(
                result.status == 200
                and result.body is None
                and result.content == b"null",
                "null response became absent",
            )
            for key, status, body in (
                ("bad", 400, {"code": "invalid"}),
                ("later", 503, {"code": "unavailable"}),
            ):
                result = guarded.submit(key=key, body=common)
                require(
                    result.status == status and result.body == body,
                    "typed error meaning changed",
                )
            # Malformed raw inputs must not reach the owner.
            invalid = [
                {**common, "unexpected": "no"},
                {**common, "nested": {"label": "é", "extra": 1}},
                {**common, "revision": 9007199254740995},
                {**common, "revision": "9223372036854775808"},
            ]
            for value in invalid:
                require(
                    refuse(lambda value=value: guarded.submit(key="k", body=value))
                    == 0,
                    "invalid client input reached owner",
                )
            require(
                refuse(lambda: guarded.inspect(key="")) == 0,
                "invalid key reached owner",
            )
            for mutation in ("future-state", "unknown-status"):
                fault = mutation
                require(
                    refuse(lambda: guarded.inspect(key="k")) == 1,
                    "response guard did not exercise actual wire",
                )
            fault = None
            # The independent owner validator also refuses invalid wire directly.
            for bad in (
                json_bytes(invalid[0]),
                json_bytes(invalid[2]),
                b'{"revision":"0","revision":"1","enabled":false,"nested":{"label":"x"}}',
            ):
                result = exchange(
                    {
                        "method": "POST",
                        "url": "https://contracts.invalid/probe/k",
                        "body": encoded(bad),
                    }
                )
                require(
                    "ownerRefused" in result, "owner accepted malformed direct wire"
                )
        summary = exchange({"summary": True})["counts"]
        require(
            summary == {"wire": 13, "accepted_submits": 3, "rejected": 3},
            "owner semantic/effect counts differ",
        )
        proc.stdin.close()
        require(proc.wait(timeout=10) == 0, "owner validator process failed")
        return {
            "positive_calls": 8,
            "client_predispatch_refusals": 5,
            "client_response_refusals": 2,
            "direct_owner_refusals": 3,
            "owner_counts": summary,
            "wire_observations": wire,
        }
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("load", "owner", "client"))
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--owner-python", type=Path)
    parser.add_argument("--owner-runtime", type=Path)
    parser.add_argument("--owner-bundle", type=Path)
    parser.add_argument("--scratch", type=Path)
    args = parser.parse_args()
    runtime = install_source(args.runtime)
    # No external sockets, even if a generated client accidentally selects
    # a non-mock transport. Import httpx before replacing socket in client.
    if args.mode == "client":
        import httpx  # noqa: F401
    socket.socket = forbid_socket
    socket.create_connection = forbid_socket
    if args.mode == "load":
        try:
            bundle = load_bundle(runtime, args.bundle)
            result = {
                "status": "accepted",
                "operations": sorted(bundle.manifest["operations"]),
            }
        except runtime.ContractError as exc:
            result = {
                "status": "refused",
                "code": getattr(exc, "code", type(exc).__name__),
            }
        print(json.dumps(result, sort_keys=True))
    elif args.mode == "owner":
        owner_loop(runtime, args.bundle)
    else:
        result = client_matrix(
            runtime,
            args.bundle,
            args.owner_python,
            args.owner_runtime,
            args.owner_bundle,
            args.scratch,
        )
        print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
