"""Check candidate SDK package metadata and imports without modifying runtime dependency pins."""

import argparse
import json
import subprocess
import zipfile
from pathlib import Path

from local_chain_rehearsal import require, sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("a1", "b", "a2", "root-python", "run", "scratch"):
        parser.add_argument("--" + flag, required=True, type=Path)
    args = parser.parse_args()
    args.scratch.mkdir(exist_ok=False)
    results = {}
    for stage, repo in (("A1", args.a1), ("B", args.b)):
        out = args.scratch / stage
        out.mkdir()
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(args.scratch),
            "LANG": "C.UTF-8",
            "PYTHONPATH": str(repo / "packages/vuoro-contracts/src"),
        }
        subprocess.run(
            [
                args.root_python,
                "-B",
                repo / "scripts/contracts/build_python_sdk.py",
                "--bundle",
                args.run / "outputs" / stage,
                "--output-dir",
                out,
                "--repository-root",
                repo,
            ],
            env=env,
            check=True,
        )
        (wheel,) = out.glob("*.whl")
        with zipfile.ZipFile(wheel) as z:
            (metadata,) = (x for x in z.namelist() if x.endswith(".dist-info/METADATA"))
            lines = z.read(metadata).decode().splitlines()
            requirements = [
                x.split(": ", 1)[1] for x in lines if x.startswith("Requires-Dist: ")
            ]
            (package,) = (x.split(": ", 1)[1] for x in lines if x.startswith("Name: "))
            imports = [
                x
                for x in z.read(package + "/client.py").decode().splitlines()
                if x.startswith("import httpx")
            ]
        code = 'import importlib,sys;sys.path.insert(0,sys.argv[1]);importlib.import_module(sys.argv[2]+".client");print("client-import-ok")'
        proc = subprocess.run(
            [
                args.a2 / "tools/contracts/.venv/bin/python",
                "-I",
                "-B",
                "-c",
                code,
                wheel,
                package,
            ],
            env={"PATH": "/usr/bin:/bin", "HOME": str(args.scratch), "LANG": "C.UTF-8"},
            capture_output=True,
            text=True,
            check=False,
        )
        results[stage] = {
            "wheel_sha256": sha(wheel.read_bytes()),
            "requires_dist": requirements,
            "native_imports": imports,
            "exitCode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
    receipt = args.scratch / "sdk-packaging-boundary.json"
    receipt.write_text(json.dumps(results, sort_keys=True, indent=2) + "\n")
    require(results["A1"]["exitCode"] == 0, "baseline import failed")
    require(
        results["B"]["exitCode"] != 0
        and "No module named 'httpx2'" in results["B"]["stderr"],
        "candidate missing dependency boundary changed",
    )
    require(
        results["A1"]["requires_dist"] == results["B"]["requires_dist"]
        and "httpx==0.28.1" in results["B"]["requires_dist"]
        and not any(x.startswith("httpx2") for x in results["B"]["requires_dist"]),
        "candidate metadata mismatch not witnessed",
    )
    print(sha(receipt.read_bytes()))


if __name__ == "__main__":
    main()
