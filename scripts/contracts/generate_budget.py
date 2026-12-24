#!/usr/bin/env python3
"""Generate or check the new budget SDK with its source-bound Ruff policy.

The shared, qualified compiler is unchanged. The meta-none Python generator
runs its pinned Ruff executable in the generated directory, so an explicit
nearest configuration is required for path-independent results.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import os
from pathlib import Path
import tempfile

import generate
from vuoro_contracts import ContractError

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "packages/vuoro-budget/contracts"
OUTPUT = ROOT / "packages/vuoro-budget/generated"
RUFF_CONFIG = b'target-version = "py312"\nline-length = 88\n'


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
    if (SOURCE / "main.tsp").read_bytes().splitlines().count(binding) != 1:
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
        actual = generate.inventory_tree(candidate)
        if actual == existing:
            return 0
        if not args.write:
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
