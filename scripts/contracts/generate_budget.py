#!/usr/bin/env python3
"""Generate or check the budget SDK with its source-bound deterministic policies.

The shared, qualified compiler is unchanged. The meta-none Python generator
runs its pinned Ruff executable in the generated directory, so an explicit
nearest configuration is required for path-independent results. The native
binding mapping is ordered by operation identity after qualified generation,
independently of filesystem enumeration order.
"""
from __future__ import annotations

import argparse
import ast
import difflib
import json
import sys
from hashlib import sha256
import os
from pathlib import Path
import tempfile

import generate
from vuoro_contracts import ContractBundle, ContractError

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "packages/vuoro-budget/contracts"
OUTPUT = ROOT / "packages/vuoro-budget/generated"
RUFF_CONFIG = b'target-version = "py312"\nline-length = 88\n'
ORDER_BINDING = b"// Budget SDK native bindings: operation-ID lexicographic order v1"


def order_native_bindings(candidate: Path) -> None:
    """Canonicalize the generated mapping's order, preserving every binding value."""
    manifest = json.loads((candidate / "operation-manifest.json").read_bytes())
    package = generate.python_package_name(manifest["contractId"])
    relative = f"clients/python/{package}/validated_client.py"
    attachment = candidate / relative
    original = attachment.read_bytes()
    prefix = "    native_bindings = "
    lines = original.decode("utf-8").splitlines(keepends=True)
    matches = [index for index, line in enumerate(lines) if line.startswith(prefix)]
    if len(matches) != 1:
        raise ContractError("integrity")
    expression = ast.parse(lines[matches[0]][len(prefix):].strip(), mode="eval").body
    if not isinstance(expression, ast.Dict) or not all(isinstance(key, ast.Constant)
            and type(key.value) is str for key in expression.keys):
        raise ContractError("integrity")
    keys = [key.value for key in expression.keys]
    if len(set(keys)) != len(keys) or set(keys) != set(manifest["operations"]):
        raise ContractError("integrity")
    mapping = ast.literal_eval(expression)
    lines[matches[0]] = prefix + repr({key: mapping[key] for key in sorted(mapping)}) + "\n"
    ordered = "".join(lines).encode("utf-8")
    integrity_path = candidate / "integrity.json"
    integrity = json.loads(integrity_path.read_bytes())
    if integrity["files"].get(relative) != sha256(original).hexdigest():
        raise ContractError("integrity")
    attachment.write_bytes(ordered)
    integrity["files"][relative] = sha256(ordered).hexdigest()
    integrity_path.write_bytes(generate._json_bytes(integrity))
    ContractBundle.load(candidate, integrity_sha256=sha256(integrity_path.read_bytes()).hexdigest())


def report_drift(expected: Path, candidate: Path, old: dict | None, new: dict) -> None:
    """Report bounded generated-file provenance and hashes, while failing closed."""
    old = old or {}
    changed = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
    print(f"budget artifact drift: expected {len(old)} files, generated {len(new)}; {len(changed)} changed", file=sys.stderr)
    for label, root in (("expected", expected), ("generated", candidate)):
        manifest = root / "operation-manifest.json"
        if manifest.is_file():
            value = json.loads(manifest.read_bytes())
            print(f"{label} provenance: {json.dumps(value['provenance'], sort_keys=True)}", file=sys.stderr)
    for name in changed[:80]:
        print(f"{name}: expected={old.get(name, 'missing')} generated={new.get(name, 'missing')}", file=sys.stderr)
    python_changes = [name for name in changed if name.startswith("clients/python/") and name.endswith(".py")
                      and name in old and name in new]
    for name in python_changes[:2]:
        before = (expected / name).read_text().splitlines()
        after = (candidate / name).read_text().splitlines()
        print("\n".join(list(difflib.unified_diff(before, after, fromfile=name, tofile="generated/" + name))[:40]),
              file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    output = args.output.absolute()
    if (any(part.is_symlink() for part in (output, *output.parents))
            or output == SOURCE or output in SOURCE.parents or SOURCE in output.parents):
        raise ContractError("integrity")
    binding = b"// Budget SDK Ruff configuration sha256: " + sha256(RUFF_CONFIG).hexdigest().encode("ascii")
    source_lines = (SOURCE / "main.tsp").read_bytes().splitlines()
    if source_lines.count(binding) != 1 or source_lines.count(ORDER_BINDING) != 1:
        raise ContractError("manifest")
    marker = sha256(b"vuoro-contract-output/v1\n").hexdigest()
    existing = generate.inventory_tree(output) if output.exists() else None
    if existing is not None and existing.get(".vuoro-generated-marker") != marker:
        raise ContractError("integrity")
    if existing is None and not args.write:
        raise ContractError("integrity")

    # The existing generator places its own scratch tree under this parent.
    # Its nearest Ruff config is therefore always this exact, source-bound file.
    with tempfile.TemporaryDirectory(prefix="vuoro-budget-contract-", dir=output.parent) as scratch:
        stage = Path(scratch)
        (stage / "ruff.toml").write_bytes(RUFF_CONFIG)
        candidate = stage / "generated"
        generate.main(["--source", str(SOURCE), "--output", str(candidate),
                       "--contract-id", "vuoro-budget/commitment/v1", "--write"])
        order_native_bindings(candidate)
        actual = generate.inventory_tree(candidate)
        if actual == existing:
            return 0
        if not args.write:
            report_drift(output, candidate, existing, actual)
            raise ContractError("integrity")
        if existing is not None:
            backup = stage / "previous"
            os.replace(output, backup)
            try:
                os.replace(candidate, output)
            except BaseException:
                os.replace(backup, output)
                raise
        else:
            os.replace(candidate, output)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ContractError as refusal:
        raise SystemExit(f"budget contract generation refused ({refusal.code})") from None
