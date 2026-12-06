# ER-047 Python generator dependency version rehearsal — 6 December 2026

**Outcome:** actual third-party upgrade and rollback exercised on the common
synthetic probe; **candidate not production-qualified**. The unchanged
production SDK wheel builder omits a newly required native transport package.
No production pins, release or deployment were changed.

## Predeclared candidate and supply

The canonical starting revision was
`437ddacbaed405c376746e06c6e49e8e294bdbe2`. The plan was committed before
resolution or execution at `3d5e3ec1d0735d96123b3c820d5bb6c50592824b`
(SHA-256 `82ce6c2b3c9ccc62f848487097069315c63bcc6e171a7f8ef1b51664f28ce10f`).
The direct candidate was `openapi-python-client` 0.29.1 → 0.30.0.
The latter was the latest non-yanked registry release observed on the
rehearsal date, published 7 November 2026. [PyPI's release record](https://pypi.org/project/openapi-python-client/0.30.0/)
lists a verified publishing attestation for the exact wheel, GitHub source
commit `46a4340cf4dbf945a476a70f7a0a2c9eeb4f0156` and MIT licence.
Its declared Python range includes the pinned 3.13.16 runtime; upstream
advertises beta status. No guaranteed maintenance period or service-level
support is established. This is a candidate version, not a support promise.

Exact uv resolution preserved every unaffected package version and added
only four required transitive packages, including one platform-excluded
package. The candidate lock/wheel identities were committed before candidate
execution at `b7ccc998eec8f2c5481e9bd80f242cba55dfad85`.
The candidate-only uv lock SHA-256 was
`f2833beb5fd3eda743b9676c9387ceb95bd835ea4904f6f2166c3ffe12ec4bf4`.
The five exact wheel bytes were independently matched to the registry
hashes in `python_dependency_rehearsal_lock.json`; the licences and Python
ranges below were read from their verified wheel METADATA, and included
licence file bytes were inspected by digest.

| Wheel | Licence expression | Requires-Python | Included licence file SHA-256 |
|---|---|---|---|
| openapi-python-client 0.30.0 | MIT | >=3.11,<4.0 | `e1da71418a98d030776936ae46ba9846ebba05536c3d225d61e513dec1faa506` |
| httpcore2 2.18.0 | BSD-3-Clause | >=3.11 | `c4df125c807b0613501e943a5c92496dd11d2c16604ce396097a8dde396304d9` |
| httpx2 2.18.0 | BSD-3-Clause | >=3.11 | `7e7d6dbaf7fe160d39fd6e84fd02c33cab96bcbea34d36998d545bceb4a19c30` |
| truststore 0.10.5 | MIT | >=3.10 | `33be7b7e8fa4fd19b1760e1a8ed8a668bdab852c91b692dd41424bcb725a9fca` |
| httpx2-jsfetch 1.0 (Emscripten only; not installed here) | BSD-3-Clause | >=3.12 | `7e7d6dbaf7fe160d39fd6e84fd02c33cab96bcbea34d36998d545bceb4a19c30` |

This is declared licence/artifact evidence, not legal compatibility or
independent verification of all transitive publishing attestations. The
direct wheel attestation above is registry-reported, not independently
cryptographically verified here. Transitive support lifecycles and other
platforms remain unqualified.

## Actual upgrade and rollback

A1, B and A2 are independent source checkouts of the same canonical commit.
All use the earlier local-chain rehearsal's exact Node 24.21.0, npm 11.19.0,
CPython 3.13.16 and uv 0.13.1. Only B changes its **private disposable**
pyproject, uv lock, expected artifact manifest and corresponding three
owner guard hash values. The unchanged production guard first refused B
without creating output. Candidate expected artifact inventory was built
from the prior owner-pinned file set plus exact independently hash-verified
wheel members and expected uv installer metadata, not from the installed
candidate files. No guard exemptions or logic changes were used.

After initial locked acquisition, candidate B removed its environment and
performed a separate offline locked no-build install. A1 and A2 independently
restored original locked artifacts; A2 was offline. The actual guard verified
all Node (8,946 files/22 links), Python stdlib (690), and Python package
files (1,273 old / 1,361 new). B candidate artifact manifest SHA-256:
`2171c7d499f951504f231c118fc31fbae19bc8e9262b400c31411e621e1c7656`.
Actual generator write and independent default check succeeded on all
three stages.

| Stage | Output files | Bundle integrity SHA-256 |
|---|---:|---|
| A1 | 49 | `8b61761032c7b8f086c5125fdfa13486fec99002cad9ce2c38846f8d1ee54ec1` |
| B | 49 | `24dcc4c1897ab8f6e84a3b4ae3a9eeddcc93d393b8e2f35d45ae23f91305482b` |
| A2 | 49 | `8b61761032c7b8f086c5125fdfa13486fec99002cad9ce2c38846f8d1ee54ec1` |

The complete old path/byte inventory restored exactly (SHA-256
`aa52e2b18cf42f672edbdec48d059987b9722454a6ddbe108ff8edae4d7bf562`).
B changed 12 files, added/removed none; the common four operation/path
projection, nine-definition schema closure, and every schema definition
were exact. All four bundle-loader combinations passed. All five generated
Python SDK/independent owner wire combinations passed the existing
synthetic common oracle: eight positive calls, five predispatch refusals,
two response refusals, three direct owner refusals and thirteen owner
observations per combination. **This oracle injects httpx MockTransport**
and does not exercise the candidate native default HTTP client creation.

Aggregate synthetic receipt SHA-256:
`21c70738cd2331031bb2e6696e4b6de3b8f8191303a6ebc33f401bf92928ed22`.

## Concrete candidate consumer blocker

The emitted candidate native Python SDK changes `import httpx` to
`import httpx2`. This observation led to a separate predeclared packaging
check (`c418308`, before running it). The actual unchanged canonical SDK
wheel builder produced original and candidate wheels from their respective
bundles. Both declare the identical requirements:

- attrs==26.1.0
- httpx==0.28.1
- typing-extensions==4.16.0
- vuoro-contracts==0.2.0

Only the original wheel's native client imported successfully in the
restored exact A2 environment. Candidate import failed with
`ModuleNotFoundError: No module named 'httpx2'`. The original and candidate
wheel SHA-256 values are respectively
`90c31af67acee65bf1ee0e332e68449152e767bff6b3ea1ea51948605a613c31`
and `36f78cf01f0fbf083042b4129cf5a5194d079a5f9576097e73206ed7ddd9d701`.
The reproducible packaging witness rerun receipt SHA-256:
`346c8ed823ffeb60d8a76d19a4359fa0d8604a7f9b28cad192a265710e5bd8d8`.
The builder was run in the previously qualified root-lock environment
(packaging 26.2), not the generation-tool venv, which lacks packaging.
The wheel import was exercised directly from the pure Python wheel in the
restored dependency environment; no external SDK install or traffic.

The candidate therefore **must not be adopted as-is**, despite successful
generation and injected-transport wire tests. A future owner-reviewed
upgrade must explicitly decide the native transport dependency and SDK
wheel/runtime compatibility, qualify actual native default transport and
clean consumer installation, and reassess support/licence before changing
production pins. Current production pins remain unchanged.

## Reproduction

Use three clean detached checkouts of the exact canonical base. In B
only replace the exact openapi-python-client version with 0.30.0 in the
tools pyproject, resolve using the exact uv/Python/index pins and verify
the candidate lock digest from the predeclared lock record. Do not adjust
the frozen expected lock to fit a new resolution. Prepare the five exact
wheel files using the locked registry artifact URLs and verify their
digests. Run `python_dependency_rehearsal.py --help` for worktree,
scratch, executable and wheelhouse inputs. This harness modifies B only,
and refuses unexpected source changes or hash differences. Pass the
resulting scratch path and a root-lock-qualified Python to
`python_dependency_sdk_boundary.py --help` for the packaging witness.

The actual dependency-version upgrade/rollback rehearsal is complete for
this one candidate and common probe, including a concrete adoption
refusal. Broader ER-047 toolchain support/licence, full consumer matrix,
native default transport and production qualification remain open.
