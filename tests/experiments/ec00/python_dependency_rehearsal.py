"""Run a disposable, predeclared Python generator dependency candidate; never land candidate pins."""

import argparse
import json
import re
import tomllib
import zipfile
from pathlib import Path

from local_chain_rehearsal import (
    PLAN,
    VERIFY,
    Rehearsal,
    git,
    require,
    sha,
    tree_inventory,
)

HERE = Path(__file__).parent
CANDIDATE_PLAN = HERE / "python_dependency_rehearsal_plan.json"
LOCK = HERE / "python_dependency_rehearsal_lock.json"


def dump(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")


def versions(lock):
    return {p["name"]: p["version"] for p in tomllib.loads(lock.read_text())["package"]}


def candidate_manifest(tools, wheels, identities):
    """Construct expected installed artifact map from original owner map and hash-pinned wheels, not installed files."""
    path = tools / "toolchain/tool-artifacts.json"
    spec = json.loads(path.read_bytes())
    files = spec["sets"]["python"]["files"]
    old = [
        p
        for p in files
        if p.startswith(
            ("openapi_python_client/", "openapi_python_client-0.29.1.dist-info/")
        )
    ]
    require(bool(old), "old generator inventory missing")
    installer_metadata = {
        leaf: files["openapi_python_client-0.29.1.dist-info/" + leaf]
        for leaf in ("INSTALLER", "REQUESTED")
    }
    for p in old:
        del files[p]
    for name, digest in identities["wheels"].items():
        wheel = wheels / name
        require(sha(wheel.read_bytes()) == digest, "candidate wheel hash mismatch")
        if name in identities["linuxExcluded"]:
            continue
        dist_infos = set()
        with zipfile.ZipFile(wheel) as archive:
            for member in archive.infolist():
                p = member.filename
                require(
                    not p.startswith("/")
                    and ".." not in Path(p).parts
                    and ".data/" not in p,
                    "unhandled wheel layout",
                )
                if member.is_dir() or Path(p).name == "RECORD":
                    continue
                require(p not in files, "wheel overlaps existing artifact")
                files[p] = sha(archive.read(member))
                if p.endswith(".dist-info/METADATA"):
                    dist_infos.add(p.rsplit("/", 1)[0])
        require(len(dist_infos) == 1, "wheel metadata identity ambiguous")
        for dist in dist_infos:
            for leaf, digest in installer_metadata.items():
                require(f"{dist}/{leaf}" not in files, "installer metadata collides")
                files[f"{dist}/{leaf}"] = digest
    dump(path, spec)
    return sha(path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("a1", "b", "a2", "node", "uv", "python", "scratch", "wheels"):
        parser.add_argument("--" + flag, required=True, type=Path)
    args = parser.parse_args()
    roots = {
        stage: getattr(args, stage.lower()).resolve() for stage in ("A1", "B", "A2")
    }
    require(len(set(roots.values())) == 3, "independent source roots required")
    plan = json.loads(CANDIDATE_PLAN.read_bytes())
    lock = json.loads(LOCK.read_bytes())
    config = json.loads(PLAN.read_bytes())
    original = roots["A1"] / "tools/contracts"
    candidate = roots["B"] / "tools/contracts"
    require(
        sha((candidate / "pyproject.toml").read_bytes())
        == lock["candidate_pyproject_sha256"],
        "candidate manifest differs",
    )
    require(
        sha((candidate / "uv.lock").read_bytes()) == lock["candidate_uv_lock_sha256"],
        "candidate lock differs",
    )
    before, after = versions(original / "uv.lock"), versions(candidate / "uv.lock")
    require(
        {
            k: [before.get(k), after.get(k)]
            for k in before.keys() | after.keys()
            if before.get(k) != after.get(k)
        }
        == lock["sourceLockDiff"],
        "unrelated version change",
    )
    base = plan["base_commit"]
    for stage, root in roots.items():
        require(git(root, "rev-parse", "HEAD") == base, "incorrect canonical base")
        require(
            not (root / "tools/contracts/.venv").exists()
            and not (root / "tools/contracts/node_modules").exists(),
            "require fresh install roots",
        )
        require(
            tree_inventory(root / config["common_probe"]["source_path"])
            == config["common_probe"]["files_sha256"],
            "probe differs",
        )
        diff = git(root, "diff", "--name-only").splitlines()
        require(
            set(diff)
            == (
                {"tools/contracts/uv.lock", "tools/contracts/pyproject.toml"}
                if stage == "B"
                else set()
            ),
            "unexpected source changes",
        )
    runner = Rehearsal(
        config,
        roots,
        args.node.absolute(),
        args.uv.resolve(),
        args.python.resolve(),
        args.scratch.resolve(),
    )
    require(
        sha(args.node.read_bytes()) == config["runtimes"]["node_sha256"]
        and sha(args.python.read_bytes()) == config["runtimes"]["python_sha256"],
        "incorrect runtime",
    )
    artifact_sha = sha((original / "toolchain/tool-artifacts.json").read_bytes())
    stages = {}
    for stage in ("A1",):
        stages[stage] = runner.stage(
            {"id": stage, "commit": base, "tool_artifacts_sha256": artifact_sha}
        )
        dump(runner.scratch / (stage + "-stage.json"), stages[stage])
    # Candidate lock acquisition is separate from the offline frozen reinstall.
    env = runner.env_for("B")
    Path(env["HOME"]).mkdir()
    npm = [
        runner.npm,
        "ci",
        "--prefix",
        candidate,
        "--ignore-scripts",
        "--no-audit",
        "--no-fund",
        "--cache",
        runner.npm_cache,
        "--offline",
    ]
    uv = [
        runner.uv,
        "sync",
        "--no-config",
        "--project",
        candidate,
        "--python",
        runner.python,
        "--locked",
        "--no-build",
        "--no-install-project",
        "--default-index",
        "https://pypi.org/simple",
        "--cache-dir",
        runner.uv_cache,
    ]
    stages["B"] = {}
    b = stages["B"]
    runner.run("B-npm-restore", npm, roots["B"], env)
    runner.run("B-uv-acquire", uv, roots["B"], env)
    import shutil

    shutil.rmtree(candidate / ".venv")
    runner.run("B-uv-frozen-offline-restore", [*uv, "--offline"], roots["B"], env)
    source = roots["B"] / config["common_probe"]["source_path"]
    cid = config["common_probe"]["contract_id"]
    refusal_out = runner.outputs / "unpinned-refusal"
    runner.generate(
        "B", source, refusal_out, cid, "B-unmodified-guard-refusal", expect_failure=True
    )
    require(not refusal_out.exists(), "unmodified guard produced output")
    b["unmodified_guard_refused_no_output"] = True
    b["candidate_artifact_sha256"] = candidate_manifest(candidate, args.wheels, lock)
    generator = roots["B"] / "scripts/contracts/generate.py"
    s = generator.read_text()
    for relative in (
        "tools/contracts/pyproject.toml",
        "tools/contracts/uv.lock",
        "tools/contracts/toolchain/tool-artifacts.json",
    ):
        pattern = rf'("{re.escape(relative)}": ")[0-9a-f]{{64}}(")'
        s, count = re.subn(
            pattern,
            lambda m, relative=relative: (
                m[1] + sha((roots["B"] / relative).read_bytes()) + m[2]
            ),
            s,
        )
        require(count == 1, "unexpected guard pin structure")
    generator.write_text(s)
    _, raw, _ = runner.run(
        "B-actual-candidate-guard",
        [
            env["VUORO_CONTRACT_PYTHON"],
            "-B",
            "-c",
            VERIFY,
            roots["B"],
            runner.node,
            env["VUORO_CONTRACT_PYTHON"],
        ],
        roots["B"],
        env,
    )
    b["artifact_identity"] = json.loads(raw)
    try:
        runner.generate("B", source, runner.outputs / "B", cid, "B-generate")
        runner.generate("B", source, runner.outputs / "B", cid, "B-check", check=True)
        b["output_inventory"] = tree_inventory(runner.outputs / "B")
        b["generated"] = True
    except (RuntimeError, AssertionError) as err:
        b["generated"] = False
        b["failure"] = str(err)
    dump(runner.scratch / "B-stage.json", b)
    stages["A2"] = runner.stage(
        {"id": "A2", "commit": base, "tool_artifacts_sha256": artifact_sha}
    )
    require(
        tree_inventory(runner.outputs / "A1") == tree_inventory(runner.outputs / "A2"),
        "rollback differs",
    )
    dump(runner.scratch / "A2-stage.json", stages["A2"])
    receipt = {
        "stages": stages,
        "old_inventory_byte_identical": True,
        "candidate_plan_sha256": sha(CANDIDATE_PLAN.read_bytes()),
        "lock_plan_sha256": sha(LOCK.read_bytes()),
    }
    if b["generated"]:
        try:
            receipt["common"] = runner.compare_common()
            receipt["wire"] = runner.load_and_wire()
        except (RuntimeError, AssertionError) as err:
            receipt["compatibility_failure"] = str(err)
    else:
        # The exact restored baseline independently reruns its real wire oracle.
        from local_chain_rehearsal import ORACLE

        stage = "A2"
        env = runner.env_for(stage)
        wire_scratch = runner.scratch / "rollback-wire"
        wire_scratch.mkdir()
        _, raw, _ = runner.run(
            "A2-wire",
            [
                env["VUORO_CONTRACT_PYTHON"],
                "-B",
                ORACLE,
                "client",
                "--runtime",
                roots[stage],
                "--bundle",
                runner.outputs / stage,
                "--owner-python",
                env["VUORO_CONTRACT_PYTHON"],
                "--owner-runtime",
                roots[stage],
                "--owner-bundle",
                runner.outputs / stage,
                "--scratch",
                wire_scratch,
            ],
            roots[stage],
            env,
        )
        receipt["rollback_wire"] = json.loads(raw)
    dump(runner.scratch / "receipt.json", receipt)
    print(sha((runner.scratch / "receipt.json").read_bytes()))


if __name__ == "__main__":
    main()
