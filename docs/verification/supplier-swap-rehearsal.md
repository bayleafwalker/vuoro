# Supplier swap rehearsal (VU-K10)

2026-12-23, agentops#2484. Released sprintctl 0.34.0 and vuoro-workspace 0.1.3 wheels.
Vuoro-service and vuoro-evidence are built from this tree. The service still carries
version 0.1.118 but includes changes made after that release, so this is not a rehearsal
of the released 0.1.118. Vuoro-evidence 0.1.0 has no release.
PostgreSQL 16, disposable databases, synthetic data.

**Result of the 2026-12-23 rehearsal: no supplier was replaced.** Work and knowledge were moved to an
independent installation of the same products, and a cold participant continued
there under unchanged acceptance rules. No row is proven for the first use case. Records added on 2026-12-26 are
below: the harness row and a browser adapter.

## Rows

| Row | Verdict | What the leg changed | Lost or changed |
| --- | --- | --- | --- |
| Harness | **not swapped** | A second scripted participant, with another reported harness id, took over in the same environment | The harness id is self-reported, and `work.run.resolve-v2` does not return it: keep the registration answer |
| Harness ([runs of 2026-12-25](#harness-swap-runs-of-2026-12-25)) | **swapped for continuation from a checkpoint only** | Claude Code and Codex, in both directions, outside this rehearsal | A spend cap and reported cost on the Codex side; 2 of 5 Claude to Codex pickups failed one check |
| Telemetry | **not swapped** | Synthetic GitHub check payload in place of a synthetic Managed Agents outcome payload, through the existing decoders | Lost the explanation text. Gained repository and commit reference. The session reference was unknown before and after |
| Work provider | **moved, not replaced** | sprintctl to sprintctl: another database, roles and principals | Listed below |
| Knowledge store | **moved, not replaced** | vuoro-workspace to vuoro-workspace: another database and object directory | Ids change; bytes missing at export stay missing |
| Browser adapter (2026-12-26, [below](#browser-adapter-rehearsal-2026-12-26)) | **not swapped** | Playwright WebKit executor in place of the WebKitGTK adapter, outside the ledger and the first use case | Refusal of an unsupported capability, the `lossy` report, export and receipts |

Each leg changes one row and settles its own open item. A last leg moves work and
knowledge together, drops environment A's database, and starts a separate process
that is given only B's endpoint, a token, the repository and workspace ids, the title
of its item and the harness id to report. Its script knows that the pack is found by
searching for "handover". All legs, and the source item in A, must produce the same
acceptance results (`SEMANTICS` in the test).

What the equal results do not show:

- Acceptance does not read observations or knowledge. The telemetry leg records its
  observation before the review and shows only that it changes nothing. The
  knowledge-store leg shows only that the same handover pack is served.
- In the last leg the process takes over a claim that B's own first participant made
  and the test aged. A's abandoned claim does not exist in B.
- The test, not the separate process, records the carried evidence in B.

At the time of the 2026-12-23 rehearsal, the only recorded run across two real
harnesses was
[Claude Code to OpenCode, 2026-10-14](../evidence/2026-10-14-agent-inbox-m2c/README.md).
It covers continuation of an inbox message, not settlement, so it does not prove the harness row either.

The harness row has a [separate record](#harness-swap-runs-of-2026-12-25).

## Adapter changes

None in the products. The work archive omits runs, notes, leases and
evidence entries, so the rehearsal reads them through owner operations and stores
them as one approved knowledge artifact, the "handover pack".

## What the work move loses

- Runs, leases, session notes, evidence chains and reports do not exist in B as owner
  records. A run from A is refused as a predecessor.
- The event history stays behind. Neither the archive nor the handover pack carries
  the events for claims, takeovers, reports and decisions.
- Every item gets a new UUID, and every open item a new release digest issued by B's
  administrator. A release digest noted in A for open work is not valid in B.
- The restored item is done and accepted, but its decision in B is a new record. It
  names B's administrator, carries the time of the restore and has no release or
  evidence digest. The original decision, its time, digests and reports are kept
  unchanged in the restored source. B's completion assessment therefore says
  `missing-release` where A said `accepted-current`.
- Replay keys are not carried. A write that was made in A and is retried in B with the
  same key is made again, if its ids are valid in B. The test replaces the sprint id,
  which differs in B; unchanged, that retry is refused because the sprint is not found.
- The restored source, including the old-to-new id map, is readable only by a browser
  reviewer. An ordinary participant gets `authority-required`; it needs the handover pack.
- The archive restores only into an empty repository with the same repository id.
- Work in progress returns as pending and must be claimed again.

Knowledge approval behaves differently: an artifact approved in A is served as
approved in B without a new review. It grants no work authority, but an importer
who does not trust A's reviewers must review again.

## Recovery steps

1. Stop writers in A, and let pending retries finish: B cannot recognize them. Read runs, notes, leases and evidence; store them as a knowledge artifact
   and have someone other than its author approve it.
2. Export the work archive (`work.archive.export-v1`) and the workspace bundle. Keep both files.
   Check the bundle's `missing` list.
3. In B, restore the archive with B's own administrator and import the bundle.
   Vuoro-workspace has no served or command-line export or import; call `WorkspaceStore.export` and `import_bundle`.
4. Compare the archive digest, then add B's participants to the workspace.
5. Participants register new runs and claim again. Evidence carried over is appended as
   imported, with its gaps left as they were.

If a restore is refused, nothing was written; correct the archive or use an empty repository.

## Admitting a second supplier

| Row | Interface | Admitting test |
| --- | --- | --- |
| Harness | The served `work.run`, `work.lease` and `knowledge` operations used by `swap_participant.py` | This rehearsal's harness leg, with a real harness in place of the script. Suppliers exist; the run through these operations has not been done |
| Telemetry | No trace backend adapter exists. Observations enter through `vuoro_evidence.ingress.provider` and `work.evidence.append-v1` | `test_provider_observations.py` for a decoder, then the telemetry leg |
| Work provider | No second supplier. `LeaseProvider` in `lease_contract.py`, plus the archive, review and decision operations | `test_lease_contract.py`, then the work-provider leg. The in-memory reference there is a test model, not a supplier |
| Knowledge store | No second supplier. The `knowledge.*` catalog and `vuoro-workspace-export/v1` | `test_vuoro_adapter_served.py`, then the knowledge-store leg. That test imports vuoro-workspace itself, so a second supplier needs its own version of it |

The lease contract does not cover archive import or review, so passing it alone is not enough for the work row.

## Harness swap: runs of 2026-12-25

Recorded 2026-12-26 from earlier runs; nothing was run again. A session of one
harness did part of a task, wrote a checkpoint and was cut off. A session of the
other harness, in a new container with no state from the first, finished the
task from it.

- Rows: execution harness. Claude Code 2.1.358 (Haiku) out, Codex 0.180.0
  (`gpt-6-luna`) in, and the reverse.
- Source: [the runs and their limits](https://github.com/bayleafwalker/agentops/blob/611c77e20cebaf1cd7f5098bab17d959b32152e1/_artifacts/agentops/acceptance/resume-and-settle/README.md),
  [run ids](https://github.com/bayleafwalker/agentops/blob/611c77e20cebaf1cd7f5098bab17d959b32152e1/_artifacts/agentops/acceptance/resume-and-settle/campaign-2026-12-25/runs.json)
  (`pickups`) and `events.db` beside them. Scenario 3.1.0, 16 checks.
- Acceptance: the successor prompt and the 16 checks are the same text for both
  harnesses.
- Claude Code to Codex: 3 of 5 pass. The two failures
  (`ledger-surfaces-only`) are a help call that the scenario does not allow;
  both finished the task. Codex to Claude Code: 5 of 5 pass.
- Adapter changes, all in the rehearsal script: launch arguments, the variable
  that carries the key, the one provider host a session may reach, one
  environment setting for Claude Code only, and how usage is read. Codex has no
  per-session spend cap, so its sessions have a time limit, and its cost is
  computed from token counts.
- Recovery: the successor compares the checkpoint's commit and Release digest
  with the current ones, acknowledges it, and continues from `next_action`.

What this does not show: the ledger was a local sprintctl database, not the
served Vuoro operations, and no work was settled. The first use case's four
checks were not run. One small task only. The successor's prompt describes the
pickup protocol, and a session without it was not tried. So the row is not proven for the
first use case. The admitting test below has not been run and stays open.

## Browser adapter rehearsal (2026-12-26)

**Verdict: not swapped.** The browser adapter is not a row of the
[provisioning ledger](../direction/2026-10-15-product-direction.md), and this
is not the first use case. It is a rehearsal for one named consumer: debugging
the CV Studio editor with
[Browser Workbench](https://github.com/bayleafwalker/browser-workbench).

- Product out: the WebKitGTK adapter (engine 2.52.6, adapter 0.2.0).
- Product in: the Playwright WebKit executor (Playwright 1.62.1, engine 26.5,
  image `mcr.microsoft.com/playwright:v1.62.1-noble`,
  `sha256:dcc5531e97840b9b5e794f2814476b21571c5124a3fca2267d73041f56e7580e`).
  Browser Workbench treats it as reference evidence, not as a product adapter.
- Revisions: Browser Workbench `2c61c93c12e5eec72c3ff6ac0455e0bde1b1e973`
  ([pull request 4](https://github.com/bayleafwalker/browser-workbench/pull/4)),
  CV Studio `482666ac151a9ec705530fb2462cce5948e988a6`, invented example content.
- Change made for the incoming side: only `backend` in the run spec.

| Acceptance check | WebKitGTK | Playwright |
| --- | --- | --- |
| Open, edit, save and preview steps | pass | pass |
| CV Studio's own file holds the new name | yes | yes |
| `observe` reports that nothing was lost (`lossy: false`) | pass | **fails**: the result has no `lossy` field |
| Session export | pass | not run, after the failed step |
| A run that requires `page.observe.accessibility` is refused before it acts | refused | **not refused**: it edited the document and failed only at `observe` |

So the workflow runs, but the acceptance does not pass without changing what it
means. The incoming side also gives no receipts, gates, capability report or run
manifest. The missing `lossy` field stays missing; it is not read as `false`.

`conformance_reference` from the WebKitGTK run:

```json
{
  "adapter": {"kind": "webkitgtk", "variant": "stable-ephemeral"},
  "engine": {"adapter": "browser-workbench-webkitgtk-worker", "adapter_version": "0.2.0",
             "engine": "2.52.6", "engine_api": "webkitgtk-6.0", "gtk": "4.22.4",
             "display_backend": "GdkX11Display", "transport_version": 1},
  "workbench_revision": "2c61c93c12e5eec72c3ff6ac0455e0bde1b1e973",
  "consumer_revision": "482666ac151a9ec705530fb2462cce5948e988a6",
  "limited_capabilities": {"page.observe.accessibility": "partial",
                           "page.observe.network": "partial",
                           "session.authentication": "unsupported"},
  "sha256": {
    "spec": "2e13743561ef62a877f9a44088973ef93086f20a7c5a0f22fb4d4fbc60532aed",
    "result": "b77fbb677d7a399f68abc587f234217a66252ee74f436a2891ed0d6749883bba",
    "manifest": "d9e07090de2209f996b964e7eb98c108315d7c7e8010179e538b779e3d094614",
    "worker": "d6f2417c5273279e11e8474428290fed60cfa928dc3aded0b043a44aaa38d608"
  }
}
```

The result and manifest digests differ on every run, and the worker digest
depends on where it was built.

To repeat: run the WebKitGTK side as
[the consumer's page](https://github.com/bayleafwalker/browser-workbench/blob/2c61c93c12e5eec72c3ff6ac0455e0bde1b1e973/docs/CONSUMER_CV_STUDIO.md)
describes, then, with Docker and two checkouts at the revisions above:

```bash
scripts/rehearse_browser_adapter_swap.sh ../browser-workbench ../cv-studio "$(mktemp -d)"
```

## Run it

CI step "Supplier swap rehearsal" in `.github/workflows/ci.yml` has the full
installation. With that environment and a loopback database named `lease_conformance*`:

```bash
VUORO_SWAP_REHEARSAL_PROOF=1 /tmp/vuoro-swap-rehearsal/bin/python -m pytest --import-mode=importlib \
  packages/vuoro-service/tests/conformance/test_supplier_swap_rehearsal.py -q --lease-pg-url "$URL"
```

The database user must be able to create roles and databases. The test drops what it creates.
Reviewer identities are fixtures; browser sign-in is not exercised.
