# Generation source supply inventory

`python3 scripts/contracts/supply_inventory.py` emits a deterministic inventory
of the current generation source locks. It requires Python 3.11 or newer and
uses only the standard library. It neither installs nor launches generation
tools, queries a registry, changes a lock, or updates the generator's existing
qualified-input hashes.

The inventory first checks every source input against
`generate.py::_QUALIFIED_INPUT_SHA256`, parsed as data without importing the
generator. It records that generator's digest, the qualified input digests,
the local `@vuoro/contracts` source file inventory, all npm lock locations and
their registry integrity fields, all Python registry packages and their locked
source/wheel hashes, and the existing runtime source pins. Direct dependency
versions must agree with the project manifests. Missing or altered qualified
inputs, missing dependency artifact hashes, duplicate Python package identities,
and source symlinks refuse. The existing installed-artifact manifest is bound
by its source digest; this command does not re-verify installed artifacts.

Capture an inventory and compare it without rewriting either file:

```bash
python3 scripts/contracts/supply_inventory.py > /tmp/generation-source-supply.json
python3 scripts/contracts/supply_inventory.py --check /tmp/generation-source-supply.json
python3 -m unittest discover -s tests -p test_generation_supply_inventory.py
```

The command constructs the complete result before writing stdout. A refusal
exits with status 2 and a fixed diagnostic, with no inventory on stdout. A
shell redirection may still create an empty destination before invocation;
check the exit status before using a capture. `--check` compares exact bytes
with an existing inventory. That comparison detects drift from a caller-held
snapshot; a snapshot is not a signature or an independent trust anchor.

The fixture changes a locked compiler version and observes refusal before
output, then restores the original source bytes and obtains the identical
inventory. Other controls remove source inputs and hashes, alter direct
versions, insert duplicate identities, and replace inputs with symlinks. This
qualifies locked-source refusal and exact restoration in the tested fixtures.
It does **not** run or qualify a generation-chain upgrade or rollback. A real
upgrade still requires new exact artifacts, independent review of revised
pins, real generation and compatibility checks, and restoration of the prior
chain and generated outputs.

Licence strings are copied only where the npm lock declares them; absent
declarations and Python lock licences remain unknown. These strings do not
establish licence compatibility, provenance authenticity, support lifecycle,
or legal permission. Support, cold bootstrap, actual installed artifact
verification, paid-service requirements, and generation-chain upgrade/rollback
remain explicitly unestablished. Q3 and the broader EC-00 acceptance stay open.

The inventory cases run in the ordinary repository test suite. They remain
separate from the original 279-case production generation qualification corpus.

## Selected Python wheel licence declarations

The separate `wheel_licence_inventory.py` companion reads exact pinned
distribution metadata, without changing the source-only inventory or
generation pins. First prepare a private scratch wheelhouse with exactly
one wheel from the current generation lock per registry package (include
conditional packages not installed on the selected host). Acquisition is a
separate step; the inventory does not install, execute, extract or fetch
anything. Use the wheel URLs and SHA-256 values in the source inventory.

```bash
python3 scripts/contracts/wheel_licence_inventory.py \
  --wheelhouse /tmp/contracts-supply-wheels > /tmp/generation-wheel-licences.json
python3 scripts/contracts/wheel_licence_inventory.py \
  --wheelhouse /tmp/contracts-supply-wheels --check /tmp/generation-wheel-licences.json
python3 -m unittest discover -s tests -p test_generation_wheel_licences.py
```

The report binds the complete source inventory digest and each selected
wheel's lock URL/hash, reads the bounded METADATA member from the same
verified byte snapshot, checks package name/version and records its digest,
licence expression, legacy text, license classifiers, declared licence
files and declared Requires-Python. Missing declarations remain null/empty
and assessment/support remain unknown. Extra/unlocked files, multiple
wheels per package, missing packages, symlinks, changed bytes, ambiguous
metadata and mismatched identities refuse without a partial report. Check
the exit status before using a redirected file.

A 2026-12-06 rehearsal against source revision
`3d683a58f87496416245693e6e7274b75ac61e12` independently verified one locked
wheel for each of the 29 Python registry packages, selecting universal
wheels or Linux x86-64 glibc equivalents. All 29 had a licence expression,
legacy text or licence classifier in that selected artifact; no missing
package or hash mismatch was observed. This qualifies **declared metadata
coverage only** for the selected artifacts, not legal compatibility, license
file content assessment, support lifecycle, all platform artifacts, installed
tool identity, real chain upgrade/rollback or the broader ER-047 gate.
