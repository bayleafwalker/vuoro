"""Probe httpx2 packaging and native transport in a clean generated SDK consumer."""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import subprocess
import textwrap
import zipfile
from pathlib import Path

FIXTURE = Path(__file__).with_name("python_dependency_consumer_openapi.json")


def run(
    command: list[str | Path], timeout: int = 180
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(map(str, command)),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wheel_variant(source: Path, destination: Path, requirement: str | None) -> Path:
    with zipfile.ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    metadata = next(name for name in entries if name.endswith(".dist-info/METADATA"))
    record = next(name for name in entries if name.endswith(".dist-info/RECORD"))
    lines = entries[metadata].decode().splitlines()
    require(
        any(line.startswith("Requires-Dist: httpx2 ") for line in lines),
        "source wheel does not declare httpx2",
    )
    lines = [line for line in lines if not line.startswith("Requires-Dist: httpx2 ")]
    if requirement:
        lines.insert(lines.index(""), f"Requires-Dist: {requirement}")
    entries[metadata] = ("\n".join(lines) + "\n").encode()
    rec = io.StringIO(newline="")
    writer = csv.writer(rec, lineterminator="\n")
    for name, data in sorted(entries.items()):
        if name == record:
            continue
        encoded = (
            base64.urlsafe_b64encode(hashlib.sha256(data).digest())
            .rstrip(b"=")
            .decode()
        )
        writer.writerow((name, "sha256=" + encoded, str(len(data))))
    writer.writerow((record, "", ""))
    entries[record] = rec.getvalue().encode()
    with zipfile.ZipFile(
        destination, "w", zipfile.ZIP_DEFLATED, compresslevel=9
    ) as archive:
        for name, data in sorted(entries.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generator", required=True, type=Path)
    parser.add_argument("--uv", required=True, type=Path)
    parser.add_argument("--python", required=True, type=Path)
    parser.add_argument("--httpx2-wheel", required=True, type=Path)
    parser.add_argument("--httpx2-wheel-sha256", required=True)
    parser.add_argument("--httpx2-version", default="2.18.0")
    parser.add_argument("--index-url", default="https://pypi.org/simple")
    parser.add_argument("--scratch", required=True, type=Path)
    args = parser.parse_args()
    require(
        digest(args.httpx2_wheel) == args.httpx2_wheel_sha256,
        "httpx2 wheel digest differs from the frozen candidate",
    )
    args.scratch.mkdir(parents=True, exist_ok=False)
    generated, build, wheels = (
        args.scratch / name for name in ("generated", "build", "wheels")
    )
    generated.mkdir()
    build.mkdir()
    wheels.mkdir()

    version = run([args.generator, "--version"])
    require(
        version.returncode == 0 and version.stdout.strip().endswith("0.30.0"),
        "unexpected generator version: " + version.stdout + version.stderr,
    )
    result = run(
        [
            args.generator,
            "generate",
            "--path",
            FIXTURE,
            "--output-path",
            generated / "client",
            "--overwrite",
        ]
    )
    require(
        result.returncode == 0,
        "client generation failed: " + result.stdout + result.stderr,
    )
    result = run(
        [
            args.uv,
            "build",
            "--project",
            generated / "client",
            "--wheel",
            "--out-dir",
            build,
        ]
    )
    require(
        result.returncode == 0, "wheel build failed: " + result.stdout + result.stderr
    )
    (source,) = build.glob("*.whl")
    wheel_base = source.name.removesuffix("-py3-none-any.whl")
    no_fix = wheel_variant(source, wheels / (wheel_base + "-1-py3-none-any.whl"), None)
    fixed = wheel_variant(
        source,
        wheels / (wheel_base + "-2-py3-none-any.whl"),
        "httpx2==" + args.httpx2_version,
    )

    environments = {}
    for name, wheel in (("no-fix", no_fix), ("fixed", fixed)):
        env = args.scratch / name
        result = run([args.uv, "venv", "--python", args.python, env])
        require(result.returncode == 0, "venv creation failed: " + result.stderr)
        packages: list[str | Path] = [wheel]
        if name == "fixed":
            packages.append(args.httpx2_wheel)
        result = run(
            [
                args.uv,
                "pip",
                "install",
                "--python",
                env / "bin/python",
                "--index-url",
                args.index_url,
                "--cache-dir",
                args.scratch / ("cache-" + name),
                *packages,
            ]
        )
        require(
            result.returncode == 0,
            "clean install failed: " + result.stdout + result.stderr,
        )
        environments[name] = env

    package = next(
        path.name for path in (generated / "client").iterdir() if path.is_dir()
    )
    no_fix_result = run(
        [
            environments["no-fix"] / "bin/python",
            "-I",
            "-B",
            "-c",
            f"import importlib; importlib.import_module({package + '.client'!r})",
        ]
    )
    require(
        no_fix_result.returncode != 0
        and "No module named 'httpx2'" in no_fix_result.stderr,
        "missing dependency did not fail during clean import",
    )
    smoke = r"""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from threading import Thread
import importlib
import json
Client=importlib.import_module(PACKAGE+'.client').Client
sync_detailed=importlib.import_module(PACKAGE+'.api.default.ping').sync_detailed
class H(BaseHTTPRequestHandler):
 seen=[]
 def do_GET(self):
  self.seen.append((self.command,self.path)); body=b'{"ok":true}'
  self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
 def log_message(self,*args): pass
s=ThreadingHTTPServer(('127.0.0.1',0),H); Thread(target=s.serve_forever,daemon=True).start()
c=Client(base_url=f'http://127.0.0.1:{s.server_port}'); native=c.get_httpx_client()
assert type(native).__module__.startswith('httpx2') and 'MockTransport' not in type(native._transport).__name__
r=sync_detailed(client=c); assert r.status_code==200 and r.parsed.ok is True and H.seen==[('GET','/ping')]
print(json.dumps({'httpx2':__import__('httpx2').__version__,'client':type(native).__module__+'.'+type(native).__name__,'transport':type(native._transport).__module__+'.'+type(native._transport).__name__,'response':r.parsed.to_dict(),'server':H.seen},sort_keys=True))
c.get_httpx_client().close(); s.shutdown(); s.server_close()
"""
    smoke = textwrap.dedent(smoke).replace("PACKAGE", repr(package))
    native = run([environments["fixed"] / "bin/python", "-I", "-B", "-c", smoke])
    require(
        native.returncode == 0,
        "native default transport failed: " + native.stdout + native.stderr,
    )
    receipt = {
        "scope": "isolated generated-client wheel probe; not canonical Vuoro SDK packaging or full EC-00 qualification",
        "generator": version.stdout.strip(),
        "python": run([args.python, "--version"]).stdout.strip(),
        "httpx2": args.httpx2_version,
        "httpx2WheelSha256": digest(args.httpx2_wheel),
        "sourceWheelSha256": digest(source),
        "noFixWheelSha256": digest(no_fix),
        "fixedWheelSha256": digest(fixed),
        "noFixImportExitCode": no_fix_result.returncode,
        "noFixImportError": no_fix_result.stderr.strip().splitlines()[-1],
        "fixedNativeDefaultTransport": json.loads(native.stdout),
    }
    path = args.scratch / "consumer-probe.json"
    path.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
    print(path)


if __name__ == "__main__":
    main()
