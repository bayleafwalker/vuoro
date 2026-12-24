#!/usr/bin/env python3
"""Build one generated TypeScript SDK package from an inventory-checked bundle.

The result is a deterministic npm tarball with no dependencies: the locked esbuild
bundles the validated client and Ajv into one ES module, and the package carries
the licence text of every bundled module. `npm install --offline FILE` is enough.
esbuild records module paths and reads settings files above its input, so it runs in a
private directory with the same layout everywhere.
"""
from __future__ import annotations

import argparse
import gzip
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

from vuoro_contracts import ContractBundle, ContractError

_BUILD = """import {pathToFileURL} from 'node:url';
const [api, outfile, metafile] = process.argv.slice(1);
const {build} = await import(pathToFileURL(api).href);
const {writeFileSync} = await import('node:fs');
const result = await build({entryPoints: ['source/validated-sdk.ts'], outfile, bundle: true,
  platform: 'neutral', mainFields: ['module', 'main'], format: 'esm', target: 'es2022',
  preserveSymlinks: true, tsconfigRaw: '{}', absWorkingDir: process.cwd(), metafile: true,
  legalComments: 'none', logLevel: 'error'});
writeFileSync(metafile, JSON.stringify(result.metafile));"""

_TYPES = """// Method names are the contract's operation IDs; bodies follow ./types.
export declare const ABSENT: unique symbol;
export declare function strictDecode(raw: Uint8Array, maxBytes: number): unknown;
export interface Envelope { status: number; body: unknown; content: Uint8Array }
export interface CallOptions {
  path?: Record<string, unknown>;
  query?: Record<string, unknown>;
  headers?: Record<string, unknown>;
  body?: unknown;
}
export declare function createValidatedClient(options: { baseUrl: string; fetch: typeof fetch }):
  Record<OPERATIONS, (options: CallOptions) => Promise<Envelope>>;
"""


def package_name(contract_id: str) -> str:
    return "vuoro-contract-" + sha256(contract_id.encode("utf-8")).hexdigest()


def build(bundle_root: Path, output_dir: Path, tools: Path, node: Path) -> Path:
    # The same loader and tool gate as generation: exact bundle, exact esbuild.
    from generate import _verify_tools

    integrity = (bundle_root / "integrity.json").read_bytes()
    bundle = ContractBundle.load(bundle_root, integrity_sha256=sha256(integrity).hexdigest())
    _verify_tools(tools, node, Path(os.environ["VUORO_CONTRACT_PYTHON"]))
    manifest, source = bundle.manifest, bundle_root.resolve() / "clients/typescript"
    name, version = package_name(manifest["contractId"]), manifest["contractVersion"]
    modules = (tools / "node_modules").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vuoro-ts-sdk-") as scratch:
        outfile, metafile = Path(scratch) / "index.js", Path(scratch) / "meta.json"
        workspace = Path(scratch) / "build"
        shutil.copytree(source, workspace / "source")
        (workspace / "node_modules").symlink_to(modules)
        (workspace / "package.json").write_text("{}")  # the nearest one, so no parent's counts
        result = subprocess.run(
            [str(node), "--input-type=module", "-e", _BUILD, str(modules / "esbuild/lib/main.js"),
             str(outfile), str(metafile)],
            cwd=workspace, env={"PATH": str(node.parent), "HOME": scratch, "NODE_OPTIONS": ""},
            capture_output=True, timeout=120)
        if result.returncode:
            raise ContractError("manifest", ("typescript",))
        javascript = outfile.read_bytes()
        inputs = json.loads(metafile.read_bytes())["inputs"]
    bundled = {}
    for item in inputs:
        place, *parts = Path(item).parts
        if ".." in parts or place not in ("node_modules", "source"):
            raise ContractError("integrity")
        if place == "node_modules":
            nested = max((i + 1 for i, part in enumerate(parts) if part == "node_modules"), default=0)
            size = 2 if parts[nested].startswith("@") else 1
            bundled["/".join(parts[:nested + size])] = "/".join(parts[nested:nested + size])
    notices = []
    for path, owner in sorted(bundled.items()):
        root = modules / path
        licence = sorted(path for path in root.iterdir() if path.name.lower().startswith("licen"))
        if not licence:
            raise ContractError("manifest", ("licence", owner))
        metadata = json.loads((root / "package.json").read_bytes())
        notices.append(f"{owner} {metadata['version']} ({metadata['license']})\n\n"
                       + licence[0].read_text(encoding="utf-8").strip() + "\n")
    operations = " | ".join(json.dumps(operation) for operation in sorted(manifest["operations"]))
    metadata = {
        "name": name, "version": version, "type": "module", "private": True,
        "description": f"Generated validated client for contract {manifest['contractId']}",
        "main": "./index.js", "types": "./index.d.ts",
        "exports": {".": {"types": "./index.d.ts", "default": "./index.js"},
                    "./types": {"types": "./types.d.ts"}},
        "engines": {"node": ">=22"},
        "vuoroContract": {"contractId": manifest["contractId"], "contractVersion": version,
                          "integritySha256": sha256(integrity).hexdigest()},
    }
    files = {
        "index.js": javascript,
        "index.d.ts": _TYPES.replace("OPERATIONS", operations).encode(),
        "types.d.ts": (source / "types.gen.ts").read_bytes(),
        "package.json": (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode(),
        "THIRD-PARTY-LICENCES.txt": "\n---\n\n".join(notices).encode(),
    }
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path, data in sorted(files.items()):
            info = tarfile.TarInfo("package/" + path)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    target = output_dir / f"{name}-{version}.tgz"
    packed = gzip.compress(archive.getvalue(), compresslevel=9, mtime=0)
    with target.open("xb") as stream:  # never replace a retained artifact
        # Byte 9 names the operating system, and Python versions fill it differently.
        stream.write(packed[:9] + b"\xff" + packed[10:])
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    tools = Path(__file__).resolve().parents[2] / "tools/contracts"
    print(build(args.bundle, args.output_dir, tools, Path(os.environ["VUORO_CONTRACT_NODE"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
