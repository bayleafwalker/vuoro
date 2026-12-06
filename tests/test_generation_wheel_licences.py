"""Q3 selected wheel metadata checks; no registry, installer or tool execution."""

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts/contracts"
sys.path.insert(0, str(SCRIPTS))
try:
    import wheel_licence_inventory as wheels
finally:
    sys.path.remove(str(SCRIPTS))


def make_wheel(name="probe", version="1.0", metadata=None, *, duplicate=False):
    if metadata is None:
        metadata = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n"
        metadata += "License-Expression: MIT\nLicense-File: LICENSE\nRequires-Python: >=3.11\n\n"
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("probe-1.0.dist-info/METADATA", metadata)
        if duplicate:
            archive.writestr("extra-1.0.dist-info/METADATA", metadata)
    return stream.getvalue()


class WheelLicenceTests(unittest.TestCase):
    def source(
        self,
        raw,
        *,
        name="probe",
        version="1.0",
        filenames=("probe-1.0-py3-none-any.whl",),
    ):
        return {
            "scope": "locked-source-metadata-only",
            "python": [
                {
                    "name": name,
                    "version": version,
                    "artifacts": [
                        {
                            "url": "https://files.pythonhosted.org/" + filename,
                            "hash": "sha256:" + hashlib.sha256(raw).hexdigest(),
                        }
                        for filename in filenames
                    ],
                }
            ],
        }

    def run_with(self, raw, metadata_source=None):
        source = metadata_source or self.source(raw)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "probe-1.0-py3-none-any.whl").write_bytes(raw)
            return wheels.inventory(source, root)

    def test_actual_locked_declarations_and_source_binding_are_deterministic(self):
        raw = make_wheel()
        source = self.source(raw)
        result = self.run_with(raw, source)
        self.assertEqual(result, self.run_with(raw, source))
        self.assertEqual(result["scope"], "selected-locked-wheel-declarations-only")
        self.assertEqual(
            result["sourceInventorySha256"],
            hashlib.sha256(
                (json.dumps(source, sort_keys=True, indent=2) + "\n").encode()
            ).hexdigest(),
        )
        package = result["packages"][0]
        self.assertEqual(
            package["licence"],
            {
                "expression": "MIT",
                "legacyText": None,
                "classifiers": [],
                "declaredFiles": ["LICENSE"],
                "assessment": "unknown",
            },
        )
        self.assertEqual(package["requiresPython"], ">=3.11")
        self.assertEqual(package["support"], "unknown")
        self.assertIn("generation-chain-upgrade-and-rollback", result["unestablished"])

    def test_absent_declaration_remains_unknown_and_legacy_fields_are_preserved(self):
        base = "Metadata-Version: 2.1\nName: probe\nVersion: 1.0\n"
        absent = self.run_with(make_wheel(metadata=base + "\n"))["packages"][0][
            "licence"
        ]
        self.assertIsNone(absent["expression"])
        self.assertIsNone(absent["legacyText"])
        self.assertEqual(absent["assessment"], "unknown")
        result = self.run_with(
            make_wheel(
                metadata=base
                + "License: BSD\nClassifier: License :: OSI Approved :: BSD License\n\n"
            )
        )
        self.assertEqual(result["packages"][0]["licence"]["legacyText"], "BSD")
        self.assertEqual(
            result["packages"][0]["licence"]["classifiers"],
            ["License :: OSI Approved :: BSD License"],
        )

    def test_hash_mismatch_and_metadata_identity_mismatch_refuse(self):
        with self.assertRaisesRegex(wheels.supply.SupplyError, "wheel-hash"):
            self.run_with(make_wheel(name="other"), self.source(make_wheel()))
        for raw in (make_wheel(name="other"), make_wheel(version="2.0")):
            with (
                self.subTest(),
                self.assertRaisesRegex(wheels.supply.SupplyError, "wheel-identity"),
            ):
                self.run_with(raw)

    def test_duplicate_metadata_and_singleton_headers_refuse(self):
        with self.assertRaisesRegex(wheels.supply.SupplyError, "wheel-metadata-member"):
            self.run_with(make_wheel(duplicate=True))
        raw = make_wheel(
            metadata="Metadata-Version: 2.4\nName: probe\nName: other\nVersion: 1.0\n\n"
        )
        with self.assertRaisesRegex(
            wheels.supply.SupplyError, "wheel-header-cardinality"
        ):
            self.run_with(raw)

    def test_exact_wheelhouse_coverage_and_no_symlinks(self):
        raw = make_wheel()
        source = self.source(
            raw,
            filenames=(
                "probe-1.0-py3-none-any.whl",
                "probe-1.0-py3-none-linux_x86_64.whl",
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(
                wheels.supply.SupplyError, "wheel-package-coverage"
            ):
                wheels.inventory(source, root)
            first = root / "probe-1.0-py3-none-any.whl"
            second = root / "probe-1.0-py3-none-linux_x86_64.whl"
            first.write_bytes(raw)
            second.symlink_to(first)
            with self.assertRaisesRegex(
                wheels.supply.SupplyError, "wheel-duplicate-package"
            ):
                wheels.inventory(source, root)
            second.unlink()
            other = root / "unlocked.whl"
            other.write_bytes(raw)
            with self.assertRaisesRegex(wheels.supply.SupplyError, "wheel-not-locked"):
                wheels.inventory(source, root)
            other.unlink()
            first.unlink()
            first.symlink_to(Path(directory) / "missing")
            with self.assertRaises(OSError):
                wheels.inventory(source, root)

    def test_invalid_archive_and_oversized_metadata_refuse(self):
        from zipfile import BadZipFile

        with self.assertRaises(BadZipFile):
            self.run_with(b"not a zip")
        raw = make_wheel(
            metadata="Metadata-Version: 2.4\nName: probe\nVersion: 1.0\n\n"
            + "x" * wheels._MAX_METADATA_BYTES
        )
        with self.assertRaisesRegex(wheels.supply.SupplyError, "wheel-metadata-size"):
            self.run_with(raw)

    def test_cli_refusal_has_no_partial_inventory_or_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "wheel_licence_inventory.py"),
                    "--wheelhouse",
                    directory,
                ],
                capture_output=True,
                timeout=10,
                check=False,
            )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"generation wheel licence inventory refused\n")


if __name__ == "__main__":
    unittest.main()
