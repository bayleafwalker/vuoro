#!/usr/bin/env python3
"""Generate formats/domain.schema.json from contracts/domain.

Default: fail if the committed file differs. --write replaces it.
Needs `npm ci --prefix tools/contracts --ignore-scripts` and the locked Node
(VUORO_CONTRACT_NODE, or node on PATH).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
MODULES = ROOT / "tools/contracts/node_modules"
OUTPUT = Path(__file__).resolve().parent / "src/vuoro_contracts/formats/domain.schema.json"

CONFIG = """\
emit: ["@typespec/json-schema"]
options:
  "@typespec/json-schema":
    emitter-output-dir: "{project-root}/out"
    bundleId: domain.schema.json
    file-type: json
    emitAllModels: true
    seal-object-schemas: true
"""


def emit(source: str) -> dict:
    """Compile TypeSpec the way another repository does: through the package import."""
    node = os.environ.get("VUORO_CONTRACT_NODE") or shutil.which("node")
    if not node or not (MODULES / "@typespec/compiler").is_dir():
        raise SystemExit("needs node and: npm ci --prefix tools/contracts --ignore-scripts")
    with tempfile.TemporaryDirectory(prefix="vuoro-domain-") as scratch:
        base = Path(scratch)
        package = base / "node_modules/@vuoro/contracts"
        shutil.copytree(ROOT / "contracts", package)
        (base / "node_modules/@typespec").symlink_to(MODULES / "@typespec")
        (base / "main.tsp").write_text(source)
        (base / "tspconfig.yaml").write_text(CONFIG)
        result = subprocess.run(
            [node, str(MODULES / "@typespec/compiler/cmd/tsp.js"), "compile", "main.tsp",
             "--warn-as-error"],
            cwd=base, capture_output=True, text=True, timeout=120, check=False)
        if result.returncode:
            raise SystemExit(result.stdout + result.stderr)
        return json.loads((base / "out/domain.schema.json").read_bytes())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    text = json.dumps(emit('import "@vuoro/contracts/primitives";\nimport "@vuoro/contracts/domain";\n'),
                      ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if args.write:
        OUTPUT.write_text(text, encoding="utf-8")
    elif not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != text:
        print("formats/domain.schema.json differs from contracts/domain; run with --write",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
