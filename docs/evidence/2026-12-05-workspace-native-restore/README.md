# Native deletion recovery rehearsal, 2026-12-05

Owner source: Vuoro `e079928`, Workspace 0.1.1. PostgreSQL 16.15.
Synthetic disposable database and filesystem only; no field credentials,
objects, data, or deployment were used. Existing owner's S8 and S10 tests
passed (2 passed, 13 deselected).

Rehearsal: create a published item, approved artifact, unrelated published
control, then capture a native custom-format schema dump and object-tree
copy before and after tombstoning item and artifact. Independently restore
each dump into a new database in the disposable cluster. Neither restore
uses the source database connection for owner reads.

| Generation | Observed |
| --- | --- |
| Post-delete | Control is readable; both deleted records return not-found, search excludes them, feed carries both tombstones, retained object bytes match. |
| Pre-delete, without later deletion records | Control is readable, but both previously deleted witnesses are readable too. This is a recovery gap, not a passing anti-resurrection acceptance. |

Rehearsal passed its diagnostic assertions (1 passed). The old-generation
case is deliberately a witness of the current limitation, not a desired
behavior that a future remediation must preserve. It must be replaced by
an acceptance check requiring the restore to remain sealed until the
deletion obligation is reconciled.

Reproduce from repository root with PostgreSQL 16 binaries:
```bash
env -u VUORO_WORKSPACE_TEST_DSN \
  PYTHONPATH="$PWD/packages/vuoro-workspace/tests" \
  VUORO_WORKSPACE_REQUIRE_PG=1 \
  VUORO_WORKSPACE_TEST_PG_BIN=/usr/lib/postgresql/16/bin \
  uv run --package vuoro-workspace --extra test pytest -q -s \
    docs/evidence/2026-12-05-workspace-native-restore/rehearsal.py
```

Appservice's accepted Work35 field recovery (appservice#2929; PRs #2243,
#2244) is not reopened. Its retained pairs contained no active-ready Workspace
artifact versions; retention/tombstone qualification was explicitly false.
See the [design's recovery obligation](../../plans/2026-10-14-knowledge-workspace-design.md#lifecycle-and-operations).

## Follow-up: conservative offline deletion-proof comparison

`vuoro_workspace.recovery` captures deletion metadata and workspace sequence
watermarks in one read-only repeatable-read snapshot. The verifier compares an
isolated candidate against the exact canonical bytes whose digest and generation
are supplied independently by the recovery controller. It refuses missing,
truncated, wrong-generation and stale-candidate evidence. The synthetic test
`packages/vuoro-workspace/tests/test_native_deletion_proof.py` independently
restores both native pairs, refuses the earlier pair before opening owner reads,
and checks the accepted later pair's unrelated control, tombstones, search,
feed and retained bytes. It does not change deletion semantics or grant authority.

This is a conservative comparison primitive, not a service startup gate,
independent production proof store or restore-time replay mechanism. A matching
digest is meaningful only if captured from an authoritative quiescent snapshot
and retained independently with its trusted generation. An old proof plus its
own digest must never authorize itself. Object and database lineage binding,
proof retention and independent watermark selection, later deletion replay,
audit/feed consistency and field admission remain open; same-watermark matching
alone must not be treated as production recovery qualification.

## Native deletion-only reconciliation

A new owner-side offline primitive captures one repeatable-read snapshot of
the supported schema-1 inventory: table row-count/digest fingerprints,
watermarks, and original deletion event, outbox, audit and idempotency
records. It refuses inconsistent tombstones or incomplete event history.
The caller independently selects the required checkpoint/lineage and digest.
An isolated earlier native restore may apply only a contiguous deletion-only
suffix, with original events/IDs; the entire transaction rolls back if any
of the 18 schema table fingerprints differ afterward. This deliberately
refuses unrelated intervening state (including ordinary owner changes).
Restore a newer authoritative complete pair instead of inventing history.

The bound candidate helper checks the exact native dump and filesystem tree
hashes, expiry and proof-retention deadlines and live artifact checksums
before commit. It repeats the binding checks at transaction close. No owner
service becomes available automatically; only the isolated recovery
controller can establish actual restore target identity, trustworthy latest
watermark, physical object retention, and overall admission.

Native tests independently restore both generations, replay the earlier
generation, prove refusal and atomic rollback for drift, missing/truncated/
wrong-generation/wrong-lineage proof, expired candidate, insufficient proof
retention, changed pair and object bytes, and inconsistent origin. They
verify original feed and idempotency, direct/exact reads and downloads,
all search scopes/counts, and preserved nondeleted item/artifact. The
local retention-time test is not a measurement of an external lock.

This does not supply a continuous deletion journal, physical purge scheduler,
or replace independently durable authority. Without proof of all obligations
through the required recovery point, the recovery controller must refuse even
if a backup and its own digest match. The native replay intentionally cannot
make arbitrary older backups usable after unrelated changes.
