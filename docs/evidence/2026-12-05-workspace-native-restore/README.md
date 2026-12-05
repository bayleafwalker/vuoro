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
