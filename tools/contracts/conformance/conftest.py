"""Shared generated bundles. Everything here uses the locked tools, offline."""
from __future__ import annotations

from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import httpx
import pytest
from vuoro_contracts import ContractBundle

ROOT = Path(__file__).resolve().parents[3]
TOOLS = ROOT / "tools/contracts"
EDGE = TOOLS / "fixtures/edge"
sys.path.insert(0, str(ROOT / "scripts/contracts"))
sys.dont_write_bytecode = True

import build_typescript_sdk  # noqa: E402
import generate  # noqa: E402


def digest(root: Path) -> str:
    return sha256((root / "integrity.json").read_bytes()).hexdigest()


def load(root: Path) -> ContractBundle:
    return ContractBundle.load(root, integrity_sha256=digest(root))


def variant(source: Path, target: Path, version: str, *edits: tuple[str, str], operations=None) -> Path:
    """Copy an owner source, apply exact edits and set its contract version."""
    shutil.copytree(source, target)
    text = (target / "main.tsp").read_text()
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    (target / "main.tsp").write_text(text)
    metadata = json.loads((target / "contract.json").read_text())
    metadata["contractVersion"] = version
    if operations:
        operations(metadata)
    (target / "contract.json").write_text(json.dumps(metadata))
    return target


def produce(source: Path, output: Path, contract_id: str = "edge/v1") -> Path:
    assert generate.main(["--source", str(source), "--output", str(output),
                          "--contract-id", contract_id, "--write"]) == 0
    return output


class PythonClient:
    """The generated, guarded Python SDK with an in-process transport."""

    def __init__(self, root: Path, contract_id: str = "edge/v1") -> None:
        package = generate.python_package_name(contract_id)
        for name in [name for name in sys.modules if name.startswith(package)]:
            del sys.modules[name]  # two releases of one contract share a package name
        sys.path.insert(0, str(root / "clients/python"))
        try:
            importlib.invalidate_caches()
            native = importlib.import_module(package + ".client")
            validated = importlib.import_module(package + ".validated_client")
            self.modules = {name: module for name, module in sys.modules.items() if name.startswith(package)}
            self.sent: list[bytes] = []
            self.reply: tuple[int, bytes] = (200, b"")
            transport = httpx.Client(base_url="https://conformance.invalid", trust_env=False,
                                     transport=httpx.MockTransport(self._respond))
            self.client = validated.create_validated_client(
                client=native.Client(base_url="https://conformance.invalid").set_httpx_client(transport),
                integrity_sha256=digest(root / "clients/python" / package / "data"))
            for path in (root / "clients/python" / package).rglob("*.py"):
                relative = path.relative_to(root / "clients/python").with_suffix("")
                importlib.import_module(".".join(relative.parts).removesuffix(".__init__"))
            self.modules = {name: module for name, module in sys.modules.items() if name.startswith(package)}
        finally:
            sys.path.pop(0)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(bytes(request.content))
        return httpx.Response(self.reply[0], content=self.reply[1], request=request,
                              headers={"content-type": "application/json"})

    def put(self, body, reply: tuple[int, bytes]):
        sys.modules.update(self.modules)
        self.sent, self.reply = [], reply
        return self.client.put(body=body)


class TypeScriptClient:
    """The generated TypeScript SDK, installed from its tarball without a registry."""

    def __init__(self, root: Path, work: Path) -> None:
        node = Path(os.environ["VUORO_CONTRACT_NODE"])
        self.node = str(node)
        self.tarball = build_typescript_sdk.build(root, work / "dist", TOOLS, node)
        self.consumer = work / "consumer"
        self.consumer.mkdir()
        (self.consumer / "package.json").write_text('{"name":"consumer","private":true,"type":"module"}')
        self.environment = {"PATH": str(node.parent), "HOME": str(work), "npm_config_cache": str(work / "empty-cache"),
                            "npm_config_registry": "http://127.0.0.1:9/"}
        result = subprocess.run(
            [str(node.with_name("npm")), "install", "--offline", "--ignore-scripts", "--no-audit",
             "--no-fund", str(self.tarball)], cwd=self.consumer, env=self.environment,
            capture_output=True, text=True, timeout=180)
        assert result.returncode == 0, result.stdout + result.stderr
        self.package = build_typescript_sdk.package_name(load(root).manifest["contractId"])
        shutil.copy(TOOLS / "conformance/typescript_vectors.mjs", self.consumer)

    def run(self, cases: list[dict]) -> dict[str, dict]:
        (self.consumer / "cases.json").write_text(json.dumps(cases))
        result = subprocess.run([self.node, "typescript_vectors.mjs", self.package, "cases.json"],
                                cwd=self.consumer, env=self.environment, capture_output=True,
                                text=True, timeout=180)
        assert result.returncode == 0, result.stdout + result.stderr
        return {row["name"]: row for row in json.loads(result.stdout)}


class Vectors:
    def __init__(self) -> None:
        self.data = json.loads((TOOLS / "fixtures/edge-vectors.json").read_text())

    def cases(self, side: str, verdict: str) -> dict[str, str]:
        """Return raw JSON text by case name."""
        base = dict(self.data[side]["base"])
        if side == "response":
            base["recorded"] = self.data["request"]["base"]
        result = {}
        for case in self.data[side][verdict]:
            value = {key: item for key, item in {**base, **case.get("set", {})}.items()
                     if key not in case.get("drop", [])}
            result[case["name"]] = case.get("raw") or json.dumps(value, ensure_ascii=False)
        return result


@pytest.fixture(scope="session")
def vectors() -> Vectors:
    return Vectors()


@pytest.fixture(scope="session")
def edge(tmp_path_factory) -> Path:
    return produce(EDGE, tmp_path_factory.mktemp("edge") / "bundle")


@pytest.fixture(scope="session")
def edge_python(edge) -> PythonClient:
    return PythonClient(edge)


@pytest.fixture(scope="session")
def edge_typescript(edge, tmp_path_factory) -> TypeScriptClient:
    return TypeScriptClient(edge, tmp_path_factory.mktemp("typescript"))
