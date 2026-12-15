#!/usr/bin/env python3
"""Measure fresh generation and consumer compilation for frozen EC-00 v1 clients."""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from collections import defaultdict
from hashlib import sha256
from math import ceil
from pathlib import Path
from resource import RUSAGE_CHILDREN, getrusage
from time import perf_counter

EXPERIMENT = Path(__file__).resolve().parent
CANDIDATES = EXPERIMENT / "candidates"
GENERATED = EXPERIMENT / "generated"
NPM_BIN = CANDIDATES / "node_modules/.bin"
PLAN = EXPERIMENT / "generation_build_plan.json"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def inventory(folder):
    return {
        path.relative_to(folder).as_posix(): digest(path)
        for path in folder.rglob("*")
        if path.is_file()
        and not {".ruff_cache", "__pycache__"}.intersection(path.parts)
    }


def verify_tree(staged, reference):
    expected = inventory(reference)
    actual = inventory(staged)
    different = sorted(
        {*expected, *actual} - {p for p in actual if actual[p] == expected.get(p)}
    )
    if not expected or different:
        raise SystemExit(f"generation mismatch for {reference.name}: {different}")


def run(command, environment):
    completed = subprocess.run(
        command,
        check=False,
        cwd=CANDIDATES,
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if completed.returncode:
        raise SystemExit(
            f"{command[0]} failed ({completed.returncode})\n{completed.stdout}{completed.stderr}"
        )


def normalize_python(directory):
    for path in directory.rglob("*.py"):
        path.write_text(
            "\n".join(line.rstrip() for line in path.read_text().splitlines()).rstrip()
            + "\n"
        )


def generate(arm, output, protoc, environment):
    python = Path(sys.executable)
    py_dir = output / "python"
    ts_dir = output / "typescript"
    py_dir.mkdir()
    ts_dir.mkdir()
    if arm == "openapi":
        api_dir = output / "openapi"
        api = api_dir / "ec00-oa-v1.openapi.json"
        run(
            [
                NPM_BIN / "tsp",
                "compile",
                "typespec/main.tsp",
                "--config",
                "tspconfig.yaml",
                "--option",
                f"@typespec/openapi3.emitter-output-dir={api_dir}",
                "--option",
                f"@typespec/openapi3.output-file={api.name}",
                "--option",
                "@typespec/openapi3.file-type=json",
            ],
            environment,
        )
        run(
            [
                NPM_BIN / "openapi-ts",
                "-i",
                api,
                "-o",
                ts_dir,
                "-c",
                "@hey-api/client-fetch",
                "-p",
                "@hey-api/sdk",
            ],
            environment,
        )
        run(
            [
                python,
                "-m",
                "openapi_python_client",
                "generate",
                "--meta",
                "none",
                "--path",
                api,
                "--output-path",
                py_dir / "ec00_oa_python_client",
                "--config",
                CANDIDATES / "openapi-python-client.yaml",
                "--overwrite",
            ],
            environment,
        )
        normalize_python(py_dir)
        return {
            py_dir: GENERATED / "typespec/clients/python",
            ts_dir: GENERATED / "typespec/clients/typescript",
            api_dir: GENERATED / "typespec/openapi",
        }

    proto = CANDIDATES / "protobuf/oa.v1.proto"
    include = [f"-I{proto.parent}", f"-I{protoc.parent.parent / 'include'}"]
    es_options = [
        f"--plugin=protoc-gen-es={NPM_BIN / 'protoc-gen-es'}",
        f"--es_out={ts_dir}",
        "--es_opt=target=ts",
    ]
    if arm == "protobuf-grpc":
        run(
            [
                python,
                "-m",
                "grpc_tools.protoc",
                include[0],
                f"--grpc_python_out={py_dir}",
                proto,
            ],
            environment,
        )
        run(
            [
                protoc,
                *include,
                f"--python_out={py_dir}",
                f"--pyi_out={py_dir}",
                *es_options,
                proto,
            ],
            environment,
        )
        py_reference = GENERATED / "protobuf/python"
    else:
        connect = python.with_name("protoc-gen-connectrpc")
        run(
            [
                protoc,
                *include,
                f"--plugin=protoc-gen-connectrpc={connect}",
                f"--python_out={py_dir}",
                f"--connectrpc_out=protobuf=google:{py_dir}",
                proto,
            ],
            environment,
        )
        connect_module = py_dir / "oa_v1_connect.py"
        connect_module.write_bytes(
            b"\n".join(
                line.rstrip(b" \t\r")
                for line in connect_module.read_bytes().splitlines()
            )
            + b"\n"
        )
        run([protoc, *include, *es_options, proto], environment)
        py_reference = GENERATED / "connect-python/ec00_connect"
    for path in ts_dir.rglob("*.ts"):
        path.write_text(path.read_text().rstrip() + "\n")
    return {py_dir: py_reference, ts_dir: GENERATED / "protobuf/typescript"}


def child_cpu():
    usage = getrusage(RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def build(output, node, environment):
    options = json.loads((CANDIDATES / "tsconfig.json").read_bytes())["compilerOptions"]
    options["baseUrl"] = str(CANDIDATES)
    config = output / "tsconfig.json"
    config.write_text(
        json.dumps({"compilerOptions": options, "include": ["typescript/**/*.ts"]})
    )
    run(
        [sys.executable, "-m", "compileall", "-q", "-f", output / "python"], environment
    )
    run([node, NPM_BIN / "tsc", "--project", config], environment)


def sample(arm, number, warmup, node, protoc, environment):
    with tempfile.TemporaryDirectory(prefix="ec00-generation-", dir=CANDIDATES) as path:
        output = Path(path)
        cpu = child_cpu()
        started = perf_counter()
        inventories = generate(arm, output, protoc, environment)
        generated = perf_counter() - started
        generated_cpu = child_cpu() - cpu
        for stage, reference in inventories.items():
            verify_tree(stage, reference)
        cpu = child_cpu()
        started = perf_counter()
        build(output, node, environment)
        return {
            "arm": arm,
            "cycle": number,
            "warmup": warmup,
            "generation_wall_s": generated,
            "generation_cpu_s": generated_cpu,
            "build_wall_s": perf_counter() - started,
            "build_cpu_s": child_cpu() - cpu,
        }


def summarize(values):
    ordered = sorted(values)
    return {
        "n": len(values),
        "p50": statistics.median(values),
        "p95": ordered[ceil(0.95 * len(values)) - 1],
        "sd": statistics.stdev(values) if len(values) > 1 else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", type=Path, required=True)
    parser.add_argument("--protoc", type=Path, required=True)
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="check each byte-matched output and build without reporting timing",
    )
    args = parser.parse_args()
    plan = json.loads(PLAN.read_bytes())
    for tool, path in {
        "node": args.node,
        "protoc": args.protoc,
        "python": Path(sys.executable),
    }.items():
        if digest(path) != plan[f"{tool}_sha256"]:
            parser.error(f"{tool} executable does not match the predeclared digest")
    environment = {
        "PATH": f"{args.node.parent}:{Path(sys.executable).parent}:{NPM_BIN}:{os.environ['PATH']}",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "npm_config_offline": "true",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if args.smoke:
        for arm in plan["arms"]:
            sample(arm, 0, True, args.node, args.protoc, environment)
        print("All three arms generated byte-identical frozen outputs and compiled")
        return
    orders = plan["orders"] * plan["repetitions_per_order"]
    samples = []
    measurements = defaultdict(lambda: defaultdict(list))
    for number, order in enumerate([plan["arms"]] * plan["warmup_cycles"] + orders):
        warmup = number < plan["warmup_cycles"]
        for arm in order:
            row = sample(arm, number, warmup, args.node, args.protoc, environment)
            samples.append(row)
            if not warmup:
                for metric in (
                    "generation_wall_s",
                    "generation_cpu_s",
                    "build_wall_s",
                    "build_cpu_s",
                ):
                    measurements[arm][metric].append(row[metric])
    print(
        json.dumps(
            {
                "source_commit": plan["source_commit"],
                "plan_sha256": digest(PLAN),
                "python_lock_sha256": digest(CANDIDATES / "uv.lock"),
                "npm_lock_sha256": digest(CANDIDATES / "package-lock.json"),
                "metrics": {
                    arm: {kind: summarize(values) for kind, values in fields.items()}
                    for arm, fields in measurements.items()
                },
                "samples": samples,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
