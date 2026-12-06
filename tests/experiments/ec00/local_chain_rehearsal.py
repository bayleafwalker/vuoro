"""Rehearse an exact historical local generation-chain revision and rollback.

Separate fresh Git worktrees and exact qualified public tool artifacts are
required. Never rewrites pins or accepts an existing installed tool tree.
All generation and semantic checks use an isolated scratch directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLAN = HERE / "local_chain_rehearsal_plan.json"
ORACLE = HERE / "local_chain_probe_oracle.py"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, reason):
    if not condition:
        raise AssertionError(reason)


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True, timeout=15
    ).strip()


def tree_inventory(root):
    require(root.is_dir() and not root.is_symlink(), "generated tree absent")
    result = {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), "unexpected generated symlink")
        if path.is_file():
            result[path.relative_to(root).as_posix()] = sha(path.read_bytes())
        else:
            require(path.is_dir(), "unexpected generated special file")
    return result


def file_diff(left, right):
    return {
        "added": sorted(right.keys() - left.keys()),
        "removed": sorted(left.keys() - right.keys()),
        "changed": sorted(k for k in left.keys() & right.keys() if left[k] != right[k]),
    }


VERIFY = """
import importlib.util,json,pathlib,sys
root=pathlib.Path(sys.argv[1]); tools=root/'tools/contracts'
spec=importlib.util.spec_from_file_location('exact_generator',root/'scripts/contracts/generate.py')
generator=importlib.util.module_from_spec(spec);spec.loader.exec_module(generator)
generator._verify_tools(tools,pathlib.Path(sys.argv[2]),pathlib.Path(sys.argv[3]))
expected=json.loads((tools/'toolchain/tool-artifacts.json').read_bytes())
print(json.dumps({'qualified_artifact_file_sets':{k:{t:len(v[t]) for t in ('files','symlinks')} for k,v in expected['sets'].items()},'executable_sha256':expected['executables']},sort_keys=True))
"""


# The historical public generator deliberately sanitizes a compiler exception to
# ContractError("manifest"). Keep that refusal and independently witness the same
# exact qualified compiler/snapshot boundary; do not alter owner error policy.
OLD_COMPILER_WITNESS = """
import importlib.util,pathlib,subprocess,sys,tempfile
root,source,node,python,parent=map(pathlib.Path,sys.argv[1:])
tools=root/'tools/contracts'
spec=importlib.util.spec_from_file_location('exact_generator',root/'scripts/contracts/generate.py')
generator=importlib.util.module_from_spec(spec);spec.loader.exec_module(generator)
generator._verify_tools(tools,node,python)
generator._validate_owner_project(source,tools,node)
generator._validate_shared_project(root/'contracts',tools,node)
with tempfile.TemporaryDirectory(prefix='old-compiler-witness-',dir=parent) as directory:
    stage=pathlib.Path(directory)/'stage';stage.mkdir()
    snapshot=generator._snapshot_project(source,root/'contracts',tools,stage,node)
    owner=snapshot/'owner'
    result=subprocess.run([str(node),str(tools/'node_modules/@typespec/compiler/cmd/tsp.js'),
        'compile',str(owner/'main.tsp'),'--config',str(owner.parent/'tspconfig.yaml'),
        '--output-dir',str(stage/'compiled')],cwd=owner,
        env={'PATH':str(node.parent),'HOME':str(stage),'LANG':'C.UTF-8','LC_ALL':'C.UTF-8','NODE_OPTIONS':''},
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=120,check=False)
    sys.stdout.buffer.write(result.stdout);sys.stderr.buffer.write(result.stderr)
    raise SystemExit(result.returncode)
"""


class Rehearsal:
    def __init__(self, config, roots, node, uv, python, scratch):
        self.config, self.roots = config, roots
        self.node, self.npm, self.uv, self.python = (
            node,
            node.parent / "npm",
            uv,
            python,
        )
        self.scratch = scratch
        scratch.mkdir(parents=True, exist_ok=False)
        self.logs = scratch / "logs"
        self.logs.mkdir()
        self.outputs = scratch / "outputs"
        self.outputs.mkdir()
        self.npm_cache = scratch / "npm-cache"
        self.uv_cache = scratch / "uv-cache"
        self.env = {
            "PATH": str(node.parent) + os.pathsep + os.environ.get("PATH", os.defpath),
            "HOME": str(scratch),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
        }

    def run(self, label, command, cwd, env=None, expect_failure=False, timeout=240):
        t = time.perf_counter()
        p = subprocess.run(
            list(map(str, command)),
            cwd=cwd,
            env=env or self.env,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        elapsed = time.perf_counter() - t
        (self.logs / (label + ".stdout")).write_bytes(p.stdout)
        (self.logs / (label + ".stderr")).write_bytes(p.stderr)
        receipt = {
            "wallSeconds": elapsed,
            "exitCode": p.returncode,
            "stdoutSha256": sha(p.stdout),
            "stderrSha256": sha(p.stderr),
        }
        require(
            (p.returncode != 0) if expect_failure else (p.returncode == 0),
            f"{label} {'unexpectedly succeeded' if expect_failure else 'failed'}; inspect preserved scratch logs",
        )
        return receipt, p.stdout, p.stderr

    def verify_prerequisites(self):
        pins = self.config["runtimes"]
        require(
            sha(self.node.read_bytes()) == pins["node_sha256"],
            "wrong pinned Node executable",
        )
        require(
            sha(self.python.read_bytes()) == pins["python_sha256"],
            "wrong pinned Python executable",
        )
        for label, command, expect in (
            ("node-version", [self.node, "--version"], "v" + pins["node_version"]),
            ("npm-version", [self.npm, "--version"], pins["npm_version"]),
            ("uv-version", [self.uv, "--version"], "uv " + pins["uv_version"] + " "),
            (
                "python-version",
                [self.python, "--version"],
                "Python " + pins["python_version"],
            ),
        ):
            _, out, _ = self.run(label, command, self.scratch)
            require(
                out.decode().strip() == expect
                or (label == "uv-version" and out.decode().startswith(expect)),
                f"wrong {label}",
            )
        for spec in self.config["stages"]:
            root = self.roots[spec["id"]]
            require(
                git(root, "rev-parse", "HEAD") == spec["commit"],
                "worktree source commit differs",
            )
            require(
                not git(root, "status", "--porcelain", "--untracked-files=no"),
                "tracked source changed",
            )
            require(
                not (root / "tools/contracts/node_modules").exists()
                and not (root / "tools/contracts/.venv").exists(),
                "stage requires fresh installed tool tree",
            )
            tools = root / "tools/contracts"
            require(
                sha((tools / "package-lock.json").read_bytes())
                == pins["package_lock_sha256"],
                "npm lock changed",
            )
            require(
                sha((tools / "uv.lock").read_bytes()) == pins["uv_lock_sha256"],
                "Python lock changed",
            )
            require(
                sha((tools / "toolchain/tool-artifacts.json").read_bytes())
                == spec["tool_artifacts_sha256"],
                "installed-artifact pin source changed",
            )
            require(
                tree_inventory(root / self.config["common_probe"]["source_path"])
                == self.config["common_probe"]["files_sha256"],
                "common probe changed",
            )

    def env_for(self, stage):
        root = self.roots[stage]
        tools_python = root / "tools/contracts/.venv/bin/python"
        return {
            **self.env,
            "HOME": str(self.scratch / ("home-" + stage)),
            "VUORO_CONTRACT_NODE": str(self.node),
            "VUORO_CONTRACT_PYTHON": str(tools_python),
            "PYTHONPATH": str(root / "packages/vuoro-contracts/src"),
            "PYTHONPYCACHEPREFIX": str(self.scratch / ("pycache-" + stage)),
        }

    def generate(
        self,
        stage,
        source,
        output,
        contract_id,
        label,
        *,
        expect_failure=False,
        check=False,
    ):
        root = self.roots[stage]
        env = self.env_for(stage)
        command = [
            env["VUORO_CONTRACT_PYTHON"],
            "-B",
            root / "scripts/contracts/generate.py",
            "--source",
            source,
            "--output",
            output,
            "--contract-id",
            contract_id,
        ]
        if not check:
            command.append("--write")
        return self.run(label, command, root, env, expect_failure=expect_failure)

    def stage(self, spec):
        stage = spec["id"]
        root = self.roots[stage]
        env = self.env_for(stage)
        Path(env["HOME"]).mkdir()
        offline = stage != "A1"
        npm = [
            self.npm,
            "ci",
            "--prefix",
            root / "tools/contracts",
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            "--cache",
            self.npm_cache,
        ]
        uv = [
            self.uv,
            "sync",
            "--no-config",
            "--project",
            root / "tools/contracts",
            "--python",
            self.python,
            "--locked",
            "--no-install-project",
            "--default-index",
            "https://pypi.org/simple",
            "--cache-dir",
            self.uv_cache,
        ]
        if offline:
            npm.append("--offline")
            uv.append("--offline")
        timings = {}
        # Only A1 may acquire public registry artifacts. B and A2 must
        # independently install from the same exact offline cache.
        timings["npm_restore"], _, _ = self.run(stage + "-npm-restore", npm, root, env)
        timings["uv_restore"], _, _ = self.run(stage + "-uv-restore", uv, root, env)
        tools_python = Path(env["VUORO_CONTRACT_PYTHON"])
        require(
            sha(tools_python.resolve().read_bytes())
            == self.config["runtimes"]["python_sha256"],
            "wrong installed Python",
        )
        timings["artifact_identity_check"], verified, _ = self.run(
            stage + "-artifact-identity",
            [tools_python, "-B", "-c", VERIFY, root, self.node, tools_python],
            root,
            env,
        )
        artifact_receipt = json.loads(verified)
        source = root / self.config["common_probe"]["source_path"]
        output = self.outputs / stage
        cid = self.config["common_probe"]["contract_id"]
        timings["generate"], _, _ = self.generate(
            stage, source, output, cid, stage + "-generate"
        )
        inv = tree_inventory(output)
        timings["default_check"], _, _ = self.generate(
            stage, source, output, cid, stage + "-check", check=True
        )
        require(tree_inventory(output) == inv, "default check changed generated bytes")
        require(
            tree_inventory(source) == self.config["common_probe"]["files_sha256"],
            "probe mutated during generation",
        )
        require(
            not git(root, "status", "--porcelain", "--untracked-files=no"),
            "tracked source mutated",
        )
        (self.scratch / (stage + "-inventory.json")).write_text(
            json.dumps(inv, sort_keys=True, indent=2) + "\n"
        )
        return {
            "source_commit": spec["commit"],
            "tool_artifacts_sha256": spec["tool_artifacts_sha256"],
            "offline_restore": offline,
            "artifact_identity": artifact_receipt,
            "timings": timings,
            "generated_file_count": len(inv),
            "integrity_sha256": inv["integrity.json"],
            "manifest_sha256": inv["operation-manifest.json"],
            "inventory_sha256": sha(
                (self.scratch / (stage + "-inventory.json")).read_bytes()
            ),
        }

    def compare_common(self):
        old, new = self.outputs / "A1", self.outputs / "B"
        manifests = [
            json.loads((p / "operation-manifest.json").read_bytes()) for p in (old, new)
        ]
        require(
            all(
                m["contractId"] == self.config["common_probe"]["contract_id"]
                for m in manifests
            ),
            "contract identity changed",
        )
        require(
            sorted(manifests[0]["operations"])
            == self.config["common_probe"]["operations"],
            "probe operation set changed",
        )
        require(
            manifests[0]["operations"] == manifests[1]["operations"],
            "common operation manifest semantics changed",
        )
        openapi = [
            json.loads((p / "openapi/contract.openapi.json").read_bytes())
            for p in (old, new)
        ]
        require(
            openapi[0]["paths"] == openapi[1]["paths"],
            "common OpenAPI operation paths changed",
        )
        closures = []
        all_defs = []
        for p, manifest in zip((old, new), manifests):
            schema = json.loads((p / manifest["schemaBundle"]["path"]).read_bytes())
            defs = schema["$defs"]
            ids = {v["$id"]: v for v in defs.values()}
            require(len(ids) == len(defs), "ambiguous schema IDs")
            pending = set()
            for op in manifest["operations"].values():
                pending.update(
                    x
                    for x in [
                        op["request"],
                        *op["responses"].values(),
                        *(q["schema"] for q in op["parameters"]),
                    ]
                    if x is not None
                )
            reachable = {}
            while pending:
                key = pending.pop()
                if key in reachable:
                    continue
                require(key in ids, f"unknown referenced schema: {key}")
                value = ids[key]
                reachable[key] = value

                def refs(obj):
                    if isinstance(obj, dict):
                        for k, v in obj.items():
                            if k == "$ref":
                                require(isinstance(v, str), "invalid schema reference")
                                yield v
                            else:
                                yield from refs(v)
                    elif isinstance(obj, list):
                        for v in obj:
                            yield from refs(v)

                pending.update(refs(value))
            closures.append(reachable)
            all_defs.append(ids)
        require(
            closures[0] == closures[1], "common reachable schema definitions changed"
        )
        added = sorted(all_defs[1].keys() - all_defs[0].keys())
        removed = sorted(all_defs[0].keys() - all_defs[1].keys())
        changed = sorted(
            k
            for k in all_defs[0].keys() & all_defs[1].keys()
            if all_defs[0][k] != all_defs[1][k]
        )
        require(
            not set(added + removed + changed).intersection(closures[0]),
            "common closure changed",
        )
        if (new / "mcp-tools.json").is_file():
            toolset = json.loads((new / "mcp-tools.json").read_bytes())
            require(
                toolset["tools"] == [],
                "new projection introduced unexpected public tool/oracle",
            )
        return {
            "common_operations": sorted(manifests[0]["operations"]),
            "common_paths_exact": True,
            "common_schema_closure_exact": True,
            "common_schema_ids": sorted(closures[0]),
            "schema_defs_added": added,
            "schema_defs_removed": removed,
            "schema_defs_changed": changed,
            "generated_file_diff": file_diff(tree_inventory(old), tree_inventory(new)),
        }

    def load_and_wire(self):
        loaded = []
        for runtime in ("A1", "B"):
            for bundle in ("A1", "B"):
                env = self.env_for(runtime)
                label = f"load-{runtime}-{bundle}"
                _, raw, _ = self.run(
                    label,
                    [
                        env["VUORO_CONTRACT_PYTHON"],
                        "-B",
                        ORACLE,
                        "load",
                        "--runtime",
                        self.roots[runtime],
                        "--bundle",
                        self.outputs / bundle,
                    ],
                    self.roots[runtime],
                    env,
                )
                result = json.loads(raw)
                if runtime == bundle:
                    require(
                        result["status"] == "accepted",
                        "own runtime cannot load own generated artifact",
                    )
                loaded.append({"runtime": runtime, "bundle": bundle, **result})
        wires = []
        for client, owner in (
            ("A1", "A1"),
            ("A1", "B"),
            ("B", "A1"),
            ("B", "B"),
            ("A2", "A2"),
        ):
            env = self.env_for(client)
            scratch = self.scratch / f"cross-{client}-{owner}"
            scratch.mkdir()
            _, raw, _ = self.run(
                f"wire-{client}-{owner}",
                [
                    env["VUORO_CONTRACT_PYTHON"],
                    "-B",
                    ORACLE,
                    "client",
                    "--runtime",
                    self.roots[client],
                    "--bundle",
                    self.outputs / client,
                    "--owner-python",
                    self.roots[owner] / "tools/contracts/.venv/bin/python",
                    "--owner-runtime",
                    self.roots[owner],
                    "--owner-bundle",
                    self.outputs / owner,
                    "--scratch",
                    scratch,
                ],
                self.roots[client],
                env,
            )
            wires.append({"client": client, "owner": owner, **json.loads(raw)})
        return {
            "full_bundle_load_matrix": loaded,
            "generated_python_sdk_owner_matrix": wires,
        }

    def new_only_boundary(self):
        source = self.scratch / "signed-probe"
        shutil.copytree(
            self.roots["B"] / self.config["common_probe"]["source_path"], source
        )
        main = source / "main.tsp"
        main.write_bytes(
            main.read_bytes().replace(b"NonnegativeInt64Decimal", b"SignedInt64Decimal")
        )
        spec = self.config["new_only_negative_probe"]
        require(
            sha(main.read_bytes()) == spec["main_tsp_sha256"],
            "new-only source differs from predeclared transform",
        )
        require(
            {k: v for k, v in tree_inventory(source).items() if k != "main.tsp"}
            == spec["other_files_sha256"],
            "new-only source extras",
        )
        old_output = self.outputs / "signed-old-refused"
        refusal, stdout, stderr = self.generate(
            "A2",
            source,
            old_output,
            spec["contract_id"],
            "signed-probe-old-refusal",
            expect_failure=True,
        )
        require(
            not old_output.exists() and b"ContractError: manifest" in stdout + stderr,
            "old public generator did not cleanly refuse the new-only source",
        )
        old_env = self.env_for("A2")
        compiler_refusal, compiler_stdout, compiler_stderr = self.run(
            "signed-probe-old-compiler-witness",
            [
                old_env["VUORO_CONTRACT_PYTHON"],
                "-B",
                "-c",
                OLD_COMPILER_WITNESS,
                self.roots["A2"],
                source,
                self.node,
                old_env["VUORO_CONTRACT_PYTHON"],
                self.scratch,
            ],
            self.roots["A2"],
            old_env,
            expect_failure=True,
        )
        require(
            b"SignedInt64Decimal" in compiler_stdout + compiler_stderr,
            "independent exact old compiler did not identify the new-only primitive",
        )
        new_output = self.outputs / "signed-new"
        positive, _, _ = self.generate(
            "B", source, new_output, spec["contract_id"], "signed-probe-new"
        )
        require(
            (new_output / "integrity.json").is_file(),
            "current new-only positive did not generate",
        )
        return {
            "old_chain_refusal": refusal,
            "old_exact_compiler_witness": compiler_refusal,
            "old_output_absent": True,
            "new_chain_generation": positive,
            "new_integrity_sha256": sha((new_output / "integrity.json").read_bytes()),
        }

    def run_all(self):
        self.verify_prerequisites()
        stages = {}
        for spec in self.config["stages"]:
            stage = spec["id"]
            stages[stage] = self.stage(spec)
            (self.scratch / f"{stage}-stage-receipt.json").write_text(
                json.dumps(stages[stage], sort_keys=True, indent=2) + "\n"
            )
        upgraded = tree_inventory(self.outputs / "B")
        old = tree_inventory(self.outputs / "A1")
        restored = tree_inventory(self.outputs / "A2")
        require(old == restored, "rollback output not byte-identical")
        common = self.compare_common()
        matrix = self.load_and_wire()
        boundary = self.new_only_boundary()
        require(
            tree_inventory(self.outputs / "A1") == old
            and tree_inventory(self.outputs / "A2") == restored
            and tree_inventory(self.outputs / "B") == upgraded,
            "semantic probe altered generated old artifacts",
        )
        for stage in stages:
            require(
                not git(
                    self.roots[stage], "status", "--porcelain", "--untracked-files=no"
                ),
                "source changed after rehearsal",
            )
        return {
            "qualification": "bounded-local-source-chain-upgrade-rollback",
            "plan_sha256": sha(PLAN.read_bytes()),
            "stages": stages,
            "old_full_inventory_byte_identical": True,
            "common_probe": common,
            "semantic_compatibility": matrix,
            "new_only_source_boundary": boundary,
            "third_party_dependency_version_upgrade": False,
            "unestablished": [
                "third-party generation chain version upgrade and rollback",
                "cross-version TS wire compatibility",
                "estate production owner adoption",
                "actual support/licence assessment",
                "live cutover",
            ],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("a1", "b", "a2", "node", "uv", "python", "scratch"):
        parser.add_argument("--" + flag, type=Path, required=True)
    args = parser.parse_args()
    roots = {"A1": args.a1.resolve(), "B": args.b.resolve(), "A2": args.a2.resolve()}
    scratch = args.scratch.resolve()
    require(
        len(set(roots.values())) == 3, "three independent source worktrees required"
    )
    require(
        all(
            not scratch.is_relative_to(r) and not r.is_relative_to(scratch)
            for r in roots.values()
        ),
        "scratch must be outside source worktrees",
    )
    config = json.loads(PLAN.read_bytes())
    runner = Rehearsal(
        config,
        roots,
        args.node.absolute(),
        args.uv.resolve(),
        args.python.resolve(),
        scratch,
    )
    result = runner.run_all()
    raw = (json.dumps(result, sort_keys=True, indent=2) + "\n").encode()
    (scratch / "rehearsal-receipt.json").write_bytes(raw)
    print(
        json.dumps(
            {
                "qualification": result["qualification"],
                "receipt_sha256": sha(raw),
                "stage_integrity_sha256": {
                    k: v["integrity_sha256"] for k, v in result["stages"].items()
                },
                "wire_matrix_count": len(
                    result["semantic_compatibility"][
                        "generated_python_sdk_owner_matrix"
                    ]
                ),
                "old_byte_identical": result["old_full_inventory_byte_identical"],
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
