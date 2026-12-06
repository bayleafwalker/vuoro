# ER-047 bounded local source-chain revision rollback — 6 December 2026

**Scope:** an actual A1 → B → A2 generation and restoration rehearsal of
released local generation-chain source, using a credential-free synthetic
probe. This is not a third-party dependency-version upgrade, production
migration, estate adoption, complete support/licence assessment, or full
ER-047 qualification.

The plan `tests/experiments/ec00/local_chain_rehearsal_plan.json` was committed
before acquisition or measurement at
`3c01e0b64ab73c63ecc2db5aad38a6c4f7a1e18f` (SHA-256
`1420ac56995f4b26f9e34f4d6a9fd886f1efda4a8a2b2c5f7796c1ebe25936f4`).
A1 and A2 were independent pristine checkouts of released
`vuoro-contracts-v0.2.0` at
`b105f64ce5c12399e04c5d19e72d6cd69bc029f3`; B was a pristine checkout of
`3b8529dbd51f8db789a7907c70412a86c2a86afe`. Historical contract CI
run 40197620213/job 121181773466 and publish run 40198000475 succeeded;
B contract CI run 47657383802/job 146106839335 succeeded. These CI
observations are distinct from the local rehearsal.

## Exact artifact restoration and execution

The npm and uv dependency locks and toolchain Nix lock were unchanged across
these revisions. Node 24.21.0, npm 11.19.0, CPython 3.13.16 and uv 0.13.1
were exact pinned executables (no substitutions). Node SHA-256:
`f89c69d163e2686ed04cae19f5680668d4c1c64a072a70c1a6e50842a7a9e433`;
CPython SHA-256:
`f8188f8dec8f4ae9865dc6789323327c50bb275a5a301373d675464fdbbf933f`.
Each revision's owner artifact guard verified its actual installed file
sets, including Python packages (1,273 files), stdlib (690 files) and
Node (8,945 old/8,946 new files, 22 symlinks). Old tool artifact manifest
SHA-256 `991b908c5add16168dcc80b2126965c5e41acdf64076eae84d3e2ac2b224b237`;
B `54f96bcb60cfd67f1068ff0ab61c4d9a7795f5e3ba5a6b173d8d82b42b28a608`.

A1 performed exact locked installs with public acquisition available;
fresh B and A2 independently restored from the populated cache with
offline package-manager flags. All three executed the actual pinned
owner generator and its independent default check successfully; no
generated files or source pins were edited to force agreement.

| Stage | npm restore (s) | uv restore (s) | artifact check (s) | generation (s) | default check (s) | output files |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A1 | 1.997 | 0.707 | 1.271 | 3.793 | 3.181 | 48 |
| B | 1.186 | 0.044 | 1.000 | 3.137 | 3.102 | 49 |
| A2 | 1.187 | 0.038 | 1.029 | 3.221 | 3.043 | 48 |

These are single-run wall times with different cache conditions, not a
performance or speedup claim.

A1/A2 complete output path-and-byte-digest inventories were byte-identical,
SHA-256 `15949dcd698548b5f5ad29a302f6ff513a8263211b92df979a73bdefdd86ad69`.
Old integrity SHA-256:
`5f5bfd8e66cf38d63710c17c89d79bf2a44b970e7fc46f4b992b0a4821d23000`.
B inventory SHA-256:
`aa52e2b18cf42f672edbdec48d059987b9722454a6ddbe108ff8edae4d7bf562`;
B integrity SHA-256:
`8b61761032c7b8f086c5125fdfa13486fec99002cad9ce2c38846f8d1ee54ec1`.
B adds `mcp-tools.json`, changes seven generated files, and removes none.
This is not a claim the old and new generated bundles are identical.

## Semantic and refusal boundaries

Identical probe source defines four common operations: `empty`, `inspect`,
`nullBody`, `submit`. Their operation/path projection and reachable
nine-definition schema closure were exact across old and new. B adds the
otherwise-unused `SignedInt64Decimal` definition; no existing definitions
changed or disappeared. Both exact owner runtime revisions accepted each
complete generated bundle (four combinations).

Five real generated Python SDK/independent owner validator combinations
(A1/A1, A1/B, B/A1, B/B, A2/A2) passed. Each executed eight positive calls
(including absent/null/empty presence distinctions, UTF-8 and revision
typing, absent 204 versus JSON null 200, declared 400/503), five client
pre-dispatch refusals, two client response refusals, three direct owner
wire refusals, and exactly thirteen owner wire observations. The fixture
uses in-process mock transport and independent subprocess validators,
with sockets forbidden; this does not establish production owner
behavior or cross-version TypeScript wire compatibility.

A new-only synthetic source using `SignedInt64Decimal` refused under the
exact released generator (exit 1, no output directory). That public
generator deliberately sanitizes its diagnostic to `ContractError:
manifest`; a separate invocation of its exact compiler against its
owner snapshot also failed (exit 1) naming the unknown primitive.
The current chain generated that source successfully (integrity SHA-256
`e58ea5a21ebd610dba0d8258cea0dd6ab60068c1b6f57d374206f524fdf3067e`).
Rollback compatibility is therefore restricted to the common tested
contract, not new-only source.

## Receipt and limits

Run the harness with `python tests/experiments/ec00/local_chain_rehearsal.py --help`
for explicit clean checkout, exact executable and scratch directory inputs.
The final third attempt succeeded, with raw synthetic execution receipts,
logs and inventories retained locally; aggregate receipt SHA-256
`485c84e3949a2712aad42838c4e3dc4736734f8bf2b14cfe0e3a431cdf11e2e7`.
The first attempt stopped before install due to resolving Node's package
symlink and losing its npm sibling. The second completed the core chain,
but initially required a detailed diagnostic that the historical public
generator deliberately sanitizes. The independent compiler witness
addressed attribution without weakening the old rejection requirement;
the final attempt repeated all stages in fresh checkouts.

This closes the specified local source-chain revision rehearsal only.
The unchanged third-party locks mean no third-party version upgrade
and rollback has been demonstrated. Cross-version TypeScript wire
compatibility, actual support/licence assessment, owner adoption and live
cutover remain unestablished. ER-047 and EC-00 remain open.
