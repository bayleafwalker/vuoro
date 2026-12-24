#!/usr/bin/env python3
"""ER-005 for Go and Rust: exact edge values through generated native models.

Needs the production tool variables (see USAGE.md) and the pinned native tools:
  nix develop ./tests/experiments/ec00/candidates/toolchain --command \
    .venv/bin/python tools/contracts/conformance/native/check_native_consumers.py

These generators emit types without the validation attachment, so only decoding is
checked here. OpenAPI Generator 7.26.0 cannot emit a working Rust union of models,
tagged or not. Rust is therefore checked on the same contract without its union,
and the limitation itself is checked so that an upgrade reports when it ends.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
EDGE = HERE.parents[1] / "fixtures/edge"
VECTORS = HERE.parents[1] / "fixtures/edge-vectors.json"
UNION_CASES = {"union-other-member", "union-tag-unknown", "union-tag-missing", "union-tag-mismatch"}
# Pattern and closed-object rules live in the JSON Schema bundle, not in these types.
MUST_REFUSE = {"counter-as-number", "small-past-int32", "small-fraction", "small-boolean", "amount-as-number",
               "enum-unknown", "enum-case", "union-tag-unknown", "union-tag-missing", "required-absent"}


def run(command: list[str], cwd: Path, stdin: str | None = None) -> str:
    result = subprocess.run(command, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=600)
    if result.returncode:
        raise SystemExit(f"{command[0]} failed\n{result.stdout[-3000:]}{result.stderr[-3000:]}")
    return result.stdout


def cases(verdict: str) -> dict[str, str]:
    data = json.loads(VECTORS.read_text(encoding="utf-8"))["request"]
    return {case["name"]: case.get("raw") or json.dumps(
        {key: value for key, value in {**data["base"], **case.get("set", {})}.items()
         if key not in case.get("drop", [])}, ensure_ascii=False) for case in data[verdict]}


def generate(openapi: Path, language: str, output: Path) -> Path:
    options = "packageName=edge,hideGenerationTimestamp=true," + (
        "disallowAdditionalPropertiesIfNotPresent=false" if language == "go" else "library=reqwest")
    run(["openapi-generator-cli", "generate", "-i", str(openapi), "-g", language, "-o", str(output),
         "--global-property", "apiTests=false,modelTests=false,apiDocs=false,modelDocs=false",
         "--additional-properties=" + options], output.parent)
    return output


def bundle(work: Path, name: str, *, union: bool) -> Path:
    """Generate the edge contract and return its OpenAPI document."""
    source = work / (name + "-source")
    shutil.copytree(EDGE, source)
    if not union:
        text = (source / "main.tsp").read_text()
        assert text.count("target: Target;") == 1
        (source / "main.tsp").write_text(text.replace("target: Target;", "target: TextTarget;"))
    run([sys.executable, str(ROOT / "scripts/contracts/generate.py"), "--source", str(source),
         "--output", str(work / name), "--contract-id", "edge/v1", "--write"], ROOT)
    return work / name / "openapi/contract.openapi.json"


def go_report(work: Path, openapi: Path, stdin: str) -> dict:
    target = work / "go"
    shutil.copytree(HERE / "go", target)
    module = generate(openapi, "go", target / "edge") / "go.mod"
    module.write_text(module.read_text().replace("github.com/GIT_USER_ID/GIT_REPO_ID", "vuoro.invalid/edge"))
    return json.loads(run([os.environ["EC00_GO"], "run", "-mod=readonly", "."], target, stdin))


def rust_report(work: Path, name: str, openapi: Path, stdin: str) -> dict:
    target = work / name
    shutil.copytree(HERE / "rust", target, ignore=shutil.ignore_patterns("target"))
    shutil.copytree(generate(openapi, "rust", work / (name + "-client")) / "src/models", target / "src/models")
    return json.loads(run([os.environ["EC00_CARGO"], "run", "--quiet", "--locked", "--target-dir",
                           str(work / "rust-target")], target, stdin))


def compare(language: str, report: dict, valid: dict, refused: set[str]) -> list[str]:
    changed = [name for name, raw in valid.items()
               if report[name] is None or json.loads(report[name]) != json.loads(raw)]
    return ([f"{language}: {name} changed or was refused" for name in changed]
            + [f"{language}: {name} was accepted" for name in sorted(refused) if report[name] is not None])


def main() -> int:
    if run(["openapi-generator-cli", "version"], HERE).strip() != "7.26.0":
        raise SystemExit("OpenAPI Generator 7.26.0 required")
    valid = cases("valid")
    stdin = json.dumps({**valid, **cases("invalid")}, ensure_ascii=False)
    plain = {name: raw for name, raw in valid.items() if name not in UNION_CASES}
    with tempfile.TemporaryDirectory(prefix="native-consumers-") as scratch:
        work = Path(scratch)
        with_union, without = bundle(work, "union", union=True), bundle(work, "plain", union=False)
        problems = compare("go", go_report(work, with_union, stdin), valid, MUST_REFUSE)
        problems += compare("rust", rust_report(work, "rust", without, stdin), plain, MUST_REFUSE - UNION_CASES)
        broken = rust_report(work, "rust-union", with_union, stdin)
        if broken["base"] is not None:
            problems.append("rust: unions decode now; update USAGE.md and drop the exception")
    print(json.dumps({"go": len(valid), "rust": len(plain), "refused": len(MUST_REFUSE),
                      "problems": problems}, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
