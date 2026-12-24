#!/usr/bin/env python3
"""Generate or check the strict transport contract of vuoro-service.

The Python generator formats its output with the nearest Ruff configuration, so
this wrapper places a fixed one beside the scratch tree, as generate_budget.py
does. It also keeps the client's copy of the SDK contract data: vuoro-client
validates against that copy, because it cannot depend on the service wheel.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import shutil
import sys
import tempfile

import generate
from vuoro_contracts import ContractError

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "packages/vuoro-service/contracts"
OUTPUT = ROOT / "packages/vuoro-service/generated"
CLIENT_DATA = ROOT / "packages/vuoro-client/src/vuoro_client/strict_contract"
CONTRACT_ID = "vuoro-service/strict-transport/v1"
RUFF_CONFIG = b'target-version = "py312"\nline-length = 88\n'


def replace_tree(source: Path, target: Path, scratch: Path) -> None:
    """Swap in the new tree, and put the old one back if that fails."""
    previous = scratch / f"previous-{target.name}"
    if target.exists():
        target.rename(previous)
    try:
        shutil.move(source, target)
    except BaseException:
        if previous.exists():
            previous.rename(target)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--client-data", type=Path, default=CLIENT_DATA)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    binding = b"// Strict transport SDK Ruff configuration sha256: " + sha256(RUFF_CONFIG).hexdigest().encode("ascii")
    if (SOURCE / "main.tsp").read_bytes().splitlines().count(binding) != 1:
        raise ContractError("manifest")
    targets = [args.output.absolute(), args.client_data.absolute()]
    for target in targets:
        if (any(part.is_symlink() for part in (target, *target.parents))
                or target == SOURCE or target in SOURCE.parents or SOURCE in target.parents):
            raise ContractError("integrity")

    with tempfile.TemporaryDirectory(prefix="vuoro-service-contract-", dir=targets[0].parent) as scratch:
        stage = Path(scratch)
        (stage / "ruff.toml").write_bytes(RUFF_CONFIG)
        candidate = stage / "generated"
        generate.main(["--source", str(SOURCE), "--output", str(candidate),
                       "--contract-id", CONTRACT_ID, "--write"])
        data = stage / "client-data"
        shutil.copytree(candidate / "clients/python" / generate.python_package_name(CONTRACT_ID) / "data", data)
        drift = False
        for source, target in zip((candidate, data), targets, strict=True):
            new = generate.inventory_tree(source)
            old = generate.inventory_tree(target) if target.exists() else {}
            if new == old:
                continue
            drift = True
            changed = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
            print(f"{target.name}: {len(changed)} files differ", file=sys.stderr)
            for name in [] if args.write else changed[:40]:
                print(f"  {name}: committed={old.get(name, 'missing')} generated={new.get(name, 'missing')}",
                      file=sys.stderr)
            if args.write:
                replace_tree(source, target, stage)
        if drift and not args.write:
            raise ContractError("integrity")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ContractError as refusal:
        raise SystemExit(f"strict transport contract generation refused ({refusal.code})") from None
