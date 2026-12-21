"""Payload restore must preserve current authority and prove exact live bytes."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from .recovery import RecoveryStore
from .store import CapsuleError, CapsuleStore, new_token, verify_export
from .test_store import A, B


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = 1800000000
        self.clock = lambda: self.now
        self.authority = self.root / "authority.sqlite"
        self.payload = self.root / "payload.sqlite"
        self.store = RecoveryStore.create(self.authority, self.payload, clock=self.clock)

    def rejected(self, code, fn, *args, **kwargs):
        with self.assertRaises(CapsuleError) as error:
            fn(*args, **kwargs)
        self.assertEqual(error.exception.code, code)

    def allocate(self):
        return self.store.allocate("alice", "allocate-0001")

    def grant(self, cid, *, subject="harness-a", key="grant-key-a"):
        return self.store.grant("alice", cid, subject, ("read", "write", "export"),
                                key, 60, token=new_token())

    def test_actual_stale_snapshot_against_current_revocation_and_deletion(self):
        active = self.allocate()
        doomed = self.store.allocate("alice", "allocate-0002")
        expiring = self.store.allocate("alice", "allocate-0003", ttl_seconds=1)
        active_id = active["capsule_id"]
        old = self.grant(active_id)
        deleted = self.grant(doomed["capsule_id"])
        expired = self.grant(expiring["capsule_id"])
        for c, g in ((active, old), (doomed, deleted), (expiring, expired)):
            self.store.put(c["capsule_id"], g["token"], A, c["etag"], "checkpoint-one")

        backup = self.store.backup(self.root / "older.sqlite")
        with closing(sqlite3.connect(backup)) as conn:
            tables = conn.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall()
            self.assertCountEqual(tables, [("binding",), ("bodies",)])
            self.assertEqual(conn.execute("SELECT count(*) FROM bodies").fetchone()[0], 3)
        self.store.revoke("alice", active_id, old["grant_id"])
        successor = self.grant(active_id, subject="harness-b", key="grant-key-b")
        self.store.delete("alice", doomed["capsule_id"])
        self.now += 1
        self.payload.unlink()

        restored_path = self.root / "restored.sqlite"
        restored = RecoveryStore.recover(self.authority, backup, restored_path, clock=self.clock)
        token = successor["token"]
        meta, exact = restored.checkpoint_snapshot(active_id, token, subject="harness-b")
        self.assertEqual(exact, A)
        self.assertEqual(meta["head"], 1)
        self.assertEqual(verify_export(restored.export(active_id, token))[1], [A])
        self.assertEqual(restored.allocate("alice", "allocate-0001"), active)
        self.rejected("not-found", restored.checkpoint, active_id, old["token"])
        self.rejected("not-found", restored.put, active_id, old["token"], B, meta["etag"], "checkpoint-two")
        self.rejected("not-found", restored.checkpoint, active_id, token, subject="harness-a")
        self.rejected("not-found", restored.export, doomed["capsule_id"], deleted["token"])
        self.now -= 1
        self.rejected("not-found", restored.checkpoint, expiring["capsule_id"], expired["token"])
        with closing(sqlite3.connect(restored_path)) as conn:
            self.assertEqual(conn.execute("SELECT capsule_id FROM bodies").fetchall(), [(active_id,)])
        followup = restored.put(active_id, token, B, meta["etag"], "checkpoint-two")
        self.assertEqual(followup["head"], 2)

    def test_failed_restore_leaves_current_state_and_destination_absent(self):
        c = self.allocate()
        cid = c["capsule_id"]
        grant = self.grant(cid)
        token = grant["token"]
        backup = self.store.backup(self.root / "older.sqlite")
        self.store.put(cid, token, A, c["etag"], "checkpoint-one")
        destination = self.root / "restored.sqlite"
        self.rejected("unreconciled-payload", RecoveryStore.recover,
                      self.authority, backup, destination, clock=self.clock)
        self.assertFalse(destination.exists())
        self.assertEqual(self.store.checkpoint(cid, token), A)
        self.rejected("not-a-payload-snapshot", RecoveryStore.recover,
                      self.authority, self.authority, destination, clock=self.clock)
        with self.assertRaises(sqlite3.OperationalError):
            RecoveryStore.recover(self.root / "missing.sqlite", backup, destination, clock=self.clock)
        self.assertFalse(destination.exists())
        self.assertFalse((self.root / "missing.sqlite").exists())

    def test_reject_foreign_backup_and_changed_bytes(self):
        c = self.allocate()
        cid = c["capsule_id"]
        token = self.grant(cid)["token"]
        self.store.put(cid, token, A, c["etag"], "checkpoint-one")
        other = RecoveryStore.create(self.root / "foreign-authority", self.root / "foreign", clock=self.clock)
        foreign = other.backup(self.root / "foreign-backup")
        destination = self.root / "restored.sqlite"
        self.rejected("payload-binding-mismatch", RecoveryStore.recover, self.authority, foreign,
                      destination, clock=self.clock)
        backup = self.store.backup(self.root / "modified.sqlite")
        with closing(sqlite3.connect(backup)) as conn, conn:
            conn.execute("UPDATE bodies SET body=?", (B,))
        self.rejected("unreconciled-payload", RecoveryStore.recover,
                      self.authority, backup, destination, clock=self.clock)
        self.assertFalse(destination.exists())

    def test_refuse_combined_and_wal_modes(self):
        self.rejected("unsupported-store-version", CapsuleStore, self.authority, clock=self.clock)
        with closing(sqlite3.connect(self.payload)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        self.rejected("unsafe-journal-mode", RecoveryStore, self.authority, self.payload, clock=self.clock)

    def test_global_active_limit_is_serialized(self):
        for i in range(49):
            self.store.allocate(f"owner-{i}", f"allocate-{i:03d}", ttl_seconds=1)

        def allocate(i):
            try:
                self.store.allocate(f"late-owner-{i}", f"late-allocation-{i}")
            except CapsuleError as error:
                return error.code
            return "allocated"

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(allocate, (1, 2)), ["allocated", "allocation-limit"])
        self.now += 1
        self.assertEqual(allocate(3), "allocated")

    def test_failed_receipt_commit_rolls_back_both_files(self):
        c = self.allocate()
        cid = c["capsule_id"]
        token = self.grant(cid)["token"]
        with closing(sqlite3.connect(self.authority)) as conn, conn:
            conn.execute("""
                CREATE TRIGGER reject_receipt BEFORE INSERT ON idem WHEN new.op='put'
                BEGIN SELECT raise(ABORT, 'synthetic disk failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.put(cid, token, A, c["etag"], "checkpoint-one")
        self.assertEqual(self.store.get(cid, token)["head"], 0)
        with closing(sqlite3.connect(self.payload)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM bodies").fetchone()[0], 0)
        with closing(sqlite3.connect(self.authority)) as conn, conn:
            conn.execute("DROP TRIGGER reject_receipt")
        self.assertEqual(self.store.put(cid, token, A, c["etag"], "checkpoint-one")["head"], 1)
