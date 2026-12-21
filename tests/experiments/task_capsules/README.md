# Task capsules: isolated local v1 reference

This is runnable companion code for [the proposed contract](../../../docs/plans/2026-12-21-independent-task-storage.md) (not a hosted service). It proves selected storage semantics using Python's standard library and SQLite against synthetic checkpoint producers. The experiment is under `tests/` deliberately: no application import, migration, route, HTTP auth, public capability discovery, deployment, runtime dependency, billing or production task scope is added. Do not mount an existing Vuoro database here.

## Run

From the repository root, no service, credentials or third-party packages are needed:

```sh
python -m unittest discover -s tests/experiments -v
python -m pytest tests/experiments/task_capsules -q  # if pytest is installed
cd tests/experiments
python -m task_capsules.make_fixture /tmp/new-capsule-export-v1.json
```

The fixture generator uses a fresh temporary database, producer A, revocation, reopen, then producer B. It writes a new output file only. The checked-in `fixture-export-v1.json` is one actual synthetic run (IDs are randomized; bytes of the two checkpoints are fixed). Its SHA-256 is `b497a08de66fc3278d1cd475483c63057526238f2d15fc581e5ef57f23619738`. It contains no grants or live credentials. Independent readers can validate/import it without Python or this storage implementation. This is not yet a two-agent-provider qualification.

## Local API and authority boundary

`store.py` provides the following Python harness API. Example from `tests/experiments`:

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from task_capsules.store import CapsuleStore, new_token, verify_export

with TemporaryDirectory() as work:
    src = CapsuleStore.create(Path(work) / "source.sqlite")
    c = src.allocate("owner-a", "allocate-0001")
    cid = c["capsule_id"]
    token = new_token()
    g = src.grant("owner-a", cid, "producer-a", ("read", "write", "export"),
                  "grant-0001", 300, token=token)
    body = b'{"schema":"vuoro-task-capsule/v1","checkpoint":{"step":1}}\n'
    p = src.put(cid, token, body, c["etag"], "checkpoint-0001")
    assert src.put(cid, token, body, c["etag"], "checkpoint-0001") == p
    manifest, bodies = verify_export(src.export(cid, token))
    assert bodies == [body]
    portable = src.export(cid, token)
    src.revoke("owner-a", cid, g["grant_id"])

    dst = CapsuleStore.create(Path(work) / "independent.sqlite")
    imported = dst.import_capsule("owner-b", portable, "import-0001")
    next_token = new_token()
    dst.grant("owner-b", cid, "producer-b", ("read", "write"),
              "grant-0002", 300, token=next_token)
    assert dst.checkpoint(cid, next_token) == body
    assert imported["etag"] != p["etag"]
    src.delete("owner-a", cid)
```

- Owner identifiers supplied to administrative methods are **already-trusted local principals**. Any process able to call this harness can supply them; any process able to read/write the database bypasses all library authority. Local file permissions (initially mode 0600) are not tenant isolation. Use private, operator-controlled storage and a trusted clock. This is not network authentication.
- `create(path)` is explicit and refuses to overwrite a file. `CapsuleStore(path)` reopens a current local database; it does not create one or validate its provenance. Capsule identity is a UUID; each storage incarnation has a distinct strong quoted ETag containing incarnation UUID and exact head number. Identity is not a bearer token. Ownership lookup is tenant-bound, including imported IDs.
- The owner generates a fresh 256-bit bearer token with `new_token()` and provides it out of band to `grant(owner, capsule_id, subject, scopes, key, ttl_seconds, token=...)`. Only its hash is stored; never put the token in checkpoints, logs or exports. `read` permits `get` metadata and `checkpoint` exact head bytes, `write` permits `put`, and `export` separately permits complete history. Grant expiry cannot exceed capsule expiry. Revocation and append share transaction ordering. Previously emitted bytes or exports cannot be recalled.
- `put(capsule_id, token, body, if_match, key)` requires the exact current strong ETag and retains the exact accepted bytes without normalization; head zero has no checkpoint. A successful replay of the same key, subject, operation, capsule and fingerprint returns the original receipt even after head changes, within current authority/lifetime. Changed inputs conflict, stale ETags fail, and a revoked/expired capability cannot recover prior successful responses. Allocations/imports/grants and append receipts commit with the corresponding state in one SQLite transaction. Scope, access and precondition errors are local `CapsuleError.code` values, not yet HTTP status contracts.
- `export` emits UTF-8 JSON with a complete revision history. `import_capsule(owner, export_bytes, key, ttl_seconds=...)` validates first, preserves identity, checkpoint bytes/digest/revision/receipt chain and creates a fresh destination incarnation, owner and retention policy (default max bounds), with **no** imported authority or replay state. Existing identity under that destination owner, including a tombstone, conflicts. The source remains independent; importing is not a move, global revocation or cross-store consistency protocol.
- `delete(owner, capsule_id)` revokes local grants, removes retained revision rows and retains tombstones, hashed credential and idempotency metadata. Expiry denies access immediately at an observed store time; explicit operator `purge_expired()` prunes expired records idempotently. No retention extension. A persisted maximum observed local timestamp prevents a backwards-clock observation from re-authorizing an already observed expired capsule or grant.

## Portable format and limits

The two Draft 2020-12 JSON Schemas describe structural shapes. Validation additionally requires strict UTF-8 JSON (duplicate keys and nonfinite numbers disallowed, integer literals in the JS safe range, no unpaired surrogates), bounded nesting (depth 12, root zero), collection membership (128 per collection) and checkpoint string length (8,192 Unicode code points). The root checkpoint object must declare `schema: "vuoro-task-capsule/v1"`; other fields are optional, payload is inert and client-reported. Optional known fields follow the checkpoint schema. Unknown fields are allowed within bounds. Never evaluate checkpoint-supplied actions/URLs, fetch a source, or expose them as instructions to an agent without an appropriate trust boundary.

Export `schema` is `vuoro-task-capsule-export/v1`. Its manifest contains `checkpoint_schema`, `capsule_id`, `source_incarnation_id`, integer `head`, `coverage` and `revisions`. Coverage is complete (empty = zero/zero, otherwise one/head). Each entry has revision, parent_revision, previous_digest (null first), length, sha256 (prefix plus lowercase hex), accepted_at (UTC Z), receipt_id and canonical padded standard-base64 checkpoint_b64. Verify full chain, contiguous coverage, unique receipts, decoded length, digest, body validation and aggregate limits before import. Re-export identifies the **current** storage incarnation, not the original authority behind historical receipts. IDs, hashes, timestamps and receipts are assertions/checks for integrity, not authentication or proof of task truth.

Pilot maxima: 32 KiB per checkpoint, 64 KiB retained checkpoint bytes per capsule, 16 revisions, 128 KiB export, 24-hour capsule/grant lifetime, 5 simultaneous live capsules per owner, 100 cumulative capsule records per local database, 16 cumulative grants per capsule, 4,096 idempotency rows database-wide. New activity fails closed at cumulative limits, rather than silently deleting replay or tombstone metadata. Credentials are excluded from export envelope and receipt fields, but arbitrary allowed checkpoint contents can still contain secrets; use synthetic/non-sensitive content only.

## Recovery limitations and next gate

The original `CapsuleStore` still uses a combined local database. Reopening its
current file is ordinary restart; it has no safe stale-snapshot restore.
Existing local instances continue to use that API and file format.

`RecoveryStore.create(authority, payload)` starts a new v1 experiment with one
current authority file and a separate payload file. The authority records
capsule IDs, committed heads, revision digests and receipts, idempotency,
expiry, grants and tombstones. Only the exact checkpoint bodies go in the
payload. The same SQLite transaction updates both files. This mode requires
rollback journals, synchronous writes and a local filesystem with SQLite's
locking and sync guarantees. It refuses WAL mode and a legacy combined store.
The pilot variant caps simultaneous capsules at 50 globally, including after
roster changes, and retains the combined store's other limits.

`store.backup(snapshot)` snapshots only the payload using SQLite's backup API.
For recovery, stop all service processes and identify the independently
retained **current** authority file. Call
`RecoveryStore.recover(authority, snapshot, new_payload)` with a fresh output
path. It checks the paired store binding, prunes expired or deleted payloads,
and reconciles every current committed revision against the authoritative
digest. Missing or changed current bodies stop recovery with no destination
installed. If recovery succeeds, start with the unchanged authority path and
the new payload path. Keep the existing payload and its sidecars untouched
while checking the staged result. A still-live capsule can be recovered
from a backup older than a revoke or delete if all its current revisions
are present.

Authority file loss or uncertainty about its currentness stops recovery of the
whole domain. No operation restores an authority snapshot. An operator must
protect the current authority against volume rollbacks and exclude it from the
payload backup/restore job. Simultaneous rollback of both files is outside this
protocol's trust boundary. This local drill does not qualify machine or volume
failure, filesystem guarantees, backup retention or forensic erasure. Previously
emitted backups and exports require their own deletion policy.

`checkpoint_snapshot` returns the metadata and exact body from one authorized
revision. The HTTP adapter can pass its verified `subject` to checkpoint
methods so that token scope, subject, and current grant are checked in the
same transaction.

Before hosting, verify the deployed isolation, authority provenance,
backup lifecycle, service stop, and real harness substitution against the
candidate endpoint. The recovery tests run with
`python -m unittest discover -s tests/experiments -v`.
