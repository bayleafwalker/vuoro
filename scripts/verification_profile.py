# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Resolve and run a named verification profile for the checked-out candidate.

    git show refs/remotes/origin/main:scripts/verification_profile.py > "$tmp/profile.py"
    uv run --script "$tmp/profile.py" run candidate-review --receipt r.json

Run the copy from main, as above: a candidate's own copy is candidate code.

The commands are the steps of the ordinary CI job. `.github/verification-profiles.json`
only labels each step with the cheapest profile that includes it, so a profile
is a superset of the one before it by construction, and an unlabelled step
runs in repository-full only.

Policy, workflow and risk surfaces are read from `--policy-ref` (default
`refs/remotes/origin/main`), never from the candidate. The changed paths are everything
since the candidate's merge base with that ref. A required_on_change surface,
a protected path or an escalate path raises any request to repository-full; a
path no focused step covers raises worker-focused to integration-broad.

Exit status: 0 passed; 1 a verification step failed; 2 refused before running;
3 every step here passed but hosted-only jobs of repository-full remain;
4 environment preparation failed, which says nothing about the candidate.
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any

import yaml

POLICY_PATH = ".github/verification-profiles.json"
MANIFEST_PATH = "vuoro.dispatch.json"
# Fully qualified: Git resolves a bare `origin/main` to a tag or local branch of
# that name first, and anyone who can push a tag could then supply the policy.
POLICY_REF = "refs/remotes/origin/main"
FULL = "repository-full"
BROAD = "integration-broad"
FOCUSED = "worker-focused"

# A verification step executes candidate code. It never needs to write to a
# repository, so a write-capable credential here is a boundary violation.
WRITE_CREDENTIALS = (
    "FJ_TOKEN", "FORGEJO_TOKEN", "GH_ENTERPRISE_TOKEN", "GH_TOKEN",
    "GITEA_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GITHUB_TOKEN", "GIT_ASKPASS",
)
_AMBIENT = frozenset({"DBUS_SESSION_BUS_ADDRESS", "SSH_AGENT_PID", "SSH_ASKPASS",
                      "SSH_AUTH_SOCK", "VIRTUAL_ENV"})


class Refused(Exception):
    """The request cannot be honoured; nothing ran."""


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          encoding="utf-8", errors="surrogateescape")
    if done.returncode:
        raise Refused(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def load_policy(root: Path, ref: str) -> dict[str, Any]:
    policy = json.loads(git(root, "show", f"{ref}:{POLICY_PATH}"))
    workflow = yaml.safe_load(git(root, "show", f"{ref}:{policy['workflow']}"))
    manifest = json.loads(git(root, "show", f"{ref}:{MANIFEST_PATH}"))
    hosted = set(workflow["jobs"]) - {policy["job"]}
    for path in policy["hosted_only_workflows"]:
        hosted |= set(yaml.safe_load(git(root, "show", f"{ref}:{path}"))["jobs"])
    return {"policy": policy, "workflow": workflow, "manifest": manifest, "hosted": sorted(hosted)}


def escalations(changed: list[str], policy: dict[str, Any], manifest: dict[str, Any]) -> list[str]:
    rules = [
        (f"risk surface {surface['id']}", pattern)
        for surface in manifest["risk_surfaces"] if surface["required_on_change"]
        for pattern in surface["paths"]
    ]
    rules += [("protected path", pattern) for pattern in manifest["hybrid"]["protected_paths"]]
    rules += [("escalate path", pattern) for pattern in policy["escalate_paths"]]
    return sorted({
        f"{path}: {reason} {pattern}"
        for path in changed for reason, pattern in rules if fnmatchcase(path, pattern)
    })


def select_profile(
    requested: str, changed: list[str], policy: dict[str, Any], manifest: dict[str, Any]
) -> tuple[str, list[str]]:
    """The profile that runs, and why it differs from the request."""
    if requested not in policy["profiles"]:
        raise Refused(f"unknown profile {requested!r}")
    if not changed:
        return FULL, ["no change against the policy ref: nothing justifies a narrower profile"]
    reasons = escalations(changed, policy, manifest)
    if reasons:
        return FULL, reasons
    if requested == FOCUSED:
        covered = [p for step in policy["steps"].values() for p in step.get("paths", ())]
        loose = [path for path in changed if not any(fnmatchcase(path, p) for p in covered)]
        if loose:
            return BROAD, [f"{path}: no focused step covers this path" for path in loose]
    return requested, []


def select_steps(
    profile: str, changed: list[str], policy: dict[str, Any], workflow: dict[str, Any]
) -> list[dict[str, Any]]:
    """The CI job's run steps that belong to `profile`, in CI order."""
    order = policy["profiles"]
    chosen = []
    for step in workflow["jobs"][policy["job"]]["steps"]:
        if "run" not in step:
            continue  # checkout and tool installation, provided by the caller
        name = step.get("name", step["run"])
        if name in policy["setup"]:
            chosen.append({**step, "name": name, "setup": True, **policy["setup"][name]})
            continue
        label = policy["steps"].get(name, {"profile": FULL})
        if order.index(label["profile"]) > order.index(profile):
            continue
        if profile == FOCUSED and not any(
            fnmatchcase(path, pattern) for path in changed for pattern in label["paths"]
        ):
            continue
        chosen.append({**step, "name": name, "setup": False})
    return chosen


def resolve(root: Path, requested: str, policy_ref: str) -> tuple[dict[str, Any], dict[str, Any]]:
    trusted = load_policy(root, policy_ref)
    policy, workflow = trusted["policy"], trusted["workflow"]
    policy_commit = git(root, "rev-parse", f"{policy_ref}^{{commit}}").strip()
    base = git(root, "merge-base", policy_ref, "HEAD").strip()
    changed = git(root, "diff", "--name-only", "--no-renames", "--ignore-submodules=none", "-z", base, "HEAD").split("\0")[:-1]
    profile, reasons = select_profile(requested, changed, policy, trusted["manifest"])
    plan = {
        "schema_version": "vuoro-verification-receipt/v1",
        "requested": requested,
        "profile": profile,
        "raised_because": reasons,
        "candidate_commit": git(root, "rev-parse", "HEAD").strip(),
        "candidate_tree": git(root, "rev-parse", "HEAD^{tree}").strip(),
        "base_commit": base,
        "policy_commit": policy_commit,
        "stale_base": base != policy_commit,
        "changed_paths": changed,
        "steps": [step["name"] for step in select_steps(profile, changed, policy, workflow)],
        "hosted_jobs_not_run_here": trusted["hosted"] if profile == FULL else [],
    }
    return plan, trusted


def step_environment(ambient: Mapping[str, str], job_env: Mapping[str, str], scratch: str) -> dict[str, str]:
    """Refuse write credentials by name; cut the ambient routes to the others.

    This is not a sandbox: a step runs as the calling user. It removes the
    credentials git and gh would pick up by themselves.
    """
    held = [name for name in WRITE_CREDENTIALS if ambient.get(name)]
    if held:
        raise Refused(f"repository write credential presented to a verification path: {', '.join(held)}")
    env = {k: v for k, v in ambient.items() if not k.startswith("GIT_") and k not in _AMBIENT}
    for name, value in job_env.items():
        env.setdefault(name, value)  # a workstation may point at its own PostgreSQL
    # `uv run --script` puts this script's private interpreter first on PATH.
    own = str(Path(sys.executable).parent)
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep) if p != own)
    env.update({
        "GH_CONFIG_DIR": os.path.join(scratch, "no-gh-config"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "RUNNER_TEMP": scratch,
    })
    return env


def _dirty(root: Path) -> str:
    return git(root, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none").strip()


def _unsupported(workflow: Mapping[str, Any], job: Mapping[str, Any], steps: list[dict[str, Any]]) -> list[str]:
    """Settings GitHub would honour and this runner does not implement."""
    found = [f"workflow {key}" for key in ("defaults", "env") if key in workflow]
    found += ["job defaults"] if "defaults" in job else []
    found += ["job env expression"] if "${{" in json.dumps(job.get("env", {})) else []
    for step in steps:
        extra = set(step) - {"name", "run", "shell", "env", "id", "setup", "hosted_only"}
        if extra or step.get("shell", "bash") != "bash" or "${{" in step["run"] + json.dumps(step.get("env", {})):
            found.append(step["name"])
    return found


def run(root: Path, requested: str, policy_ref: str, receipt_path: Path | None) -> int:
    hosted = os.environ.get("GITHUB_ACTIONS") == "true"
    if git(root, "status", "--porcelain", "--ignore-submodules=none").strip():
        raise Refused("the candidate checkout is not clean; a result must name an exact tree")
    plan, trusted = resolve(root, requested, policy_ref)
    policy, workflow = trusted["policy"], trusted["workflow"]
    job = workflow["jobs"][policy["job"]]
    steps = select_steps(plan["profile"], plan["changed_paths"], policy, workflow)
    if unsupported := _unsupported(workflow, job, steps):
        raise Refused(f"steps need the hosted workflow engine: {unsupported}")
    results: list[dict[str, Any]] = []
    status, code = "passed", 0
    with tempfile.TemporaryDirectory(prefix="vuoro-verification-") as scratch:
        env = step_environment(os.environ, job.get("env", {}), scratch)
        for step in steps:
            if step.get("hosted_only") and not hosted:
                results.append({"name": step["name"], "outcome": "skipped-not-hosted"})
                continue
            # The two shells GitHub uses for an unset and an explicit `bash`.
            flags = ["--noprofile", "--norc", "-eo", "pipefail"] if step.get("shell") == "bash" else ["-e"]
            print(f"::group::{step['name']}" if hosted else f"==> {step['name']}", flush=True)
            started = time.monotonic()
            done = subprocess.run(
                ["bash", *flags, "-c", step["run"]], cwd=root, env={**env, **step.get("env", {})}
            )
            if hosted:
                print("::endgroup::", flush=True)
            results.append({
                "name": step["name"],
                "outcome": "passed" if done.returncode == 0 else "failed",
                "exit_code": done.returncode,
                "seconds": round(time.monotonic() - started, 1),
            })
            if done.returncode:
                status, code = ("infrastructure-failure", 4) if step["setup"] else ("candidate-failure", 1)
                break
    if code == 0 and _dirty(root):
        status, code = "candidate-failure", 1
        results.append({"name": "candidate tree unchanged by verification", "outcome": "failed"})
    if code == 0 and plan["hosted_jobs_not_run_here"]:
        status, code = "incomplete-hosted-jobs-remain", 3
    receipt = {**plan, "status": status, "steps": results}
    if receipt_path:
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: receipt[k] for k in ("requested", "profile", "raised_because", "candidate_tree",
                                              "status", "hosted_jobs_not_run_here")}, indent=2))
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("resolve", "run"):
        command = commands.add_parser(name)
        command.add_argument("profile", help="requested profile; policy may raise it")
        command.add_argument("--root", type=Path, default=Path.cwd(), help="candidate checkout")
        command.add_argument("--policy-ref", default=POLICY_REF, help="trusted revision holding the policy")
        if name == "run":
            command.add_argument("--receipt", type=Path, help="write the JSON receipt here")
    args = parser.parse_args(argv)
    try:
        if args.command == "resolve":
            print(json.dumps(resolve(args.root, args.profile, args.policy_ref)[0], indent=2))
            return 0
        return run(args.root, args.profile, args.policy_ref, args.receipt)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
