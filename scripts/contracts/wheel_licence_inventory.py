#!/usr/bin/env python3
"""Read licence declarations from explicitly supplied generation-lock wheels.

No registry lookup, archive extraction, installation, package execution, or
licence/support assessment. The lock is checked by supply_inventory first.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import stat
import sys
import zipfile
from email import policy
from email.parser import BytesParser
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote, urlsplit

import supply_inventory as supply

_MAX_WHEEL_BYTES = 128 * 1024 * 1024
_MAX_METADATA_BYTES = 2 * 1024 * 1024


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise supply.SupplyError(reason)


def _regular_bytes(path: Path) -> bytes:
    # Reject special files and symlinks before reading; hash and inspect the
    # same byte snapshot, not a later open of a possibly changed archive.
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        status = os.fstat(stream.fileno())
        _require(
            stat.S_ISREG(status.st_mode) and status.st_size <= _MAX_WHEEL_BYTES,
            "wheel-file",
        )
        raw = stream.read(_MAX_WHEEL_BYTES + 1)
    _require(len(raw) <= _MAX_WHEEL_BYTES, "wheel-size")
    return raw


def _normal_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _fields(raw: bytes, name: str, version: str) -> dict:
    raw.decode("utf-8", "strict")
    metadata = BytesParser(policy=policy.default).parsebytes(raw, headersonly=True)
    _require(not metadata.defects, "wheel-metadata")

    def values(field: str) -> list[str]:
        headers = metadata.get_all(field, [])
        _require(
            not any(getattr(header, "defects", ()) for header in headers),
            "wheel-header",
        )
        return [str(header) for header in headers]

    def single(field: str, required: bool = False) -> str | None:
        items = values(field)
        _require(
            len(items) <= 1 and (not required or len(items) == 1),
            "wheel-header-cardinality",
        )
        return items[0] if items else None

    _require(
        _normal_name(single("Name", True)) == name
        and single("Version", True) == version,
        "wheel-identity",
    )
    return {
        "metadataVersion": single("Metadata-Version", True),
        "metadataSha256": sha256(raw).hexdigest(),
        "requiresPython": single("Requires-Python"),
        "licence": {
            "expression": single("License-Expression"),
            "legacyText": single("License"),
            "classifiers": [
                value
                for value in values("Classifier")
                if value.startswith("License ::")
            ],
            "declaredFiles": values("License-File"),
            "assessment": "unknown",
        },
        "support": "unknown",
    }


def _inspect(raw: bytes, package: dict, artifact: dict) -> dict:
    _require("sha256:" + sha256(raw).hexdigest() == artifact["hash"], "wheel-hash")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = [
            member
            for member in archive.infolist()
            if re.fullmatch(r"[^/]+\.dist-info/METADATA", member.filename)
        ]
        _require(len(members) == 1, "wheel-metadata-member")
        member = members[0]
        _require(
            not member.is_dir() and member.file_size <= _MAX_METADATA_BYTES,
            "wheel-metadata-size",
        )
        with archive.open(member) as stream:
            metadata = stream.read(_MAX_METADATA_BYTES + 1)
        _require(len(metadata) <= _MAX_METADATA_BYTES, "wheel-metadata-size")
    return _fields(metadata, package["name"], package["version"])


def inventory(source: dict, wheelhouse: Path) -> dict:
    _require(source.get("scope") == "locked-source-metadata-only", "wheel-source")
    _require(wheelhouse.is_dir() and not wheelhouse.is_symlink(), "wheel-directory")
    packages = source["python"]
    expected = {}
    for package in packages:
        for artifact in package["artifacts"]:
            filename = unquote(urlsplit(artifact["url"]).path.rsplit("/", 1)[-1])
            if not filename.endswith(".whl"):
                continue
            _require(filename not in expected, "wheel-artifact-name")
            expected[filename] = package, artifact
    observed = {}
    for path in sorted(wheelhouse.iterdir()):
        _require(path.name in expected, "wheel-not-locked")
        package, artifact = expected[path.name]
        name = package["name"]
        _require(name not in observed, "wheel-duplicate-package")
        observed[name] = {
            "name": name,
            "version": package["version"],
            "artifact": artifact,
            **_inspect(_regular_bytes(path), package, artifact),
        }
    _require(
        set(observed) == {package["name"] for package in packages},
        "wheel-package-coverage",
    )
    source_bytes = (json.dumps(source, sort_keys=True, indent=2) + "\n").encode()
    return {
        "schema": "vuoro-generation-wheel-licences/v1",
        "scope": "selected-locked-wheel-declarations-only",
        "sourceInventorySha256": sha256(source_bytes).hexdigest(),
        "packages": [observed[name] for name in sorted(observed)],
        "unestablished": [
            "licence-assessment",
            "support-status",
            "other-platform-artifact-declarations",
            "installed-artifact-verification",
            "generation-chain-upgrade-and-rollback",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    parser.add_argument(
        "--wheelhouse",
        type=Path,
        required=True,
        help="exactly one wheel from the current generation lock per registry package",
    )
    parser.add_argument(
        "--check", type=Path, help="compare exact bytes with a prior inventory"
    )
    args = parser.parse_args(argv)
    try:
        report = inventory(supply.inventory(args.root), args.wheelhouse)
        raw = (json.dumps(report, sort_keys=True, indent=2) + "\n").encode()
        if args.check is None:
            sys.stdout.buffer.write(raw)
        else:
            _require(args.check.read_bytes() == raw, "wheel-inventory-drift")
    except (
        supply.SupplyError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        SyntaxError,
        zipfile.BadZipFile,
        RuntimeError,
        NotImplementedError,
    ):
        print("generation wheel licence inventory refused", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
