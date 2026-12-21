"""Payload-only recovery against the current, independently retained authorizer."""

from contextlib import closing
from pathlib import Path
import sqlite3
import time

from .store import CapsuleStore, digest, fail, new_id

MAX_ACTIVE_CAPSULES = 50


class RecoveryStore(CapsuleStore):
    """Same v1 semantics with current authority and recoverable bodies split.

    The authority database is never a restore input. SQLite commits both files
    together using rollback journals and synchronous local storage.
    """

    @classmethod
    def create(cls, authority, payload, *, clock=time.time):
        payload = cls._create_file(payload)
        authority_created = False
        try:
            current = CapsuleStore.create(authority, clock=clock)
            authority_created = True
            with current._tx() as (conn, _):
                conn.execute("ATTACH DATABASE ? AS payload", (payload.as_uri() + "?mode=rw",))
                binding = new_id()
                for schema in ("main", "payload"):
                    conn.execute(f"CREATE TABLE {schema}.binding (id TEXT PRIMARY KEY)")
                    conn.execute(f"INSERT INTO {schema}.binding VALUES (?)", (binding,))
                conn.execute("""
                    CREATE TABLE payload.bodies (
                        owner TEXT NOT NULL, capsule_id TEXT NOT NULL,
                        revision INTEGER NOT NULL, body BLOB NOT NULL,
                        PRIMARY KEY (owner, capsule_id, revision)
                    )
                """)
                conn.execute("PRAGMA main.user_version=2")
                conn.execute("PRAGMA payload.user_version=1")
            return cls(authority, payload, clock=clock)
        except Exception:
            payload.unlink()
            if authority_created:
                Path(authority).unlink()
            raise

    def __init__(self, authority, payload, *, clock=time.time, _restore=False):
        self.payload = Path(payload).resolve()
        super().__init__(authority, clock=clock)
        with self._tx() as (conn, now):
            for schema in ("main", "payload"):
                if conn.execute(f"PRAGMA {schema}.integrity_check").fetchone()[0] != "ok":
                    fail("store-integrity")
            if _restore:
                expired = conn.execute(
                    "SELECT owner,id FROM capsules WHERE deleted IS NULL AND expires<=?", (now,)
                ).fetchall()
                for row in expired:
                    self._delete(conn, now, row["owner"], row["id"])
                conn.execute("""
                    DELETE FROM payload.bodies AS b WHERE NOT EXISTS (
                        SELECT 1 FROM revisions AS r WHERE r.owner=b.owner
                        AND r.capsule_id=b.capsule_id AND r.revision=b.revision
                    )
                """)
            for row in conn.execute("SELECT * FROM revisions"):
                self._revision_body(conn, row)
            if conn.execute("SELECT count(*) FROM payload.bodies").fetchone()[0] != conn.execute(
                "SELECT count(*) FROM revisions"
            ).fetchone()[0]:
                fail("unreconciled-payload")

    def _connect(self):
        conn = super()._connect()
        try:
            conn.execute("ATTACH DATABASE ? AS payload", (self.payload.as_uri() + "?mode=rw",))
            for schema in ("main", "payload"):
                if conn.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] != "delete":
                    fail("unsafe-journal-mode")
                conn.execute(f"PRAGMA {schema}.synchronous=EXTRA")
                conn.execute(f"PRAGMA {schema}.secure_delete=ON")
        except BaseException:
            conn.close()
            raise
        return conn

    @staticmethod
    def _check_version(conn):
        if (conn.execute("PRAGMA main.user_version").fetchone()[0] != 2
            or conn.execute("PRAGMA payload.user_version").fetchone()[0] != 1):
            fail("unsupported-recovery-store-version")
        bindings = [conn.execute(f"SELECT id FROM {schema}.binding").fetchall()
                    for schema in ("main", "payload")]
        if len(bindings[0]) != 1 or bindings[0] != bindings[1]:
            fail("payload-binding-mismatch")

    @staticmethod
    def _can_allocate(conn, now, owner):
        CapsuleStore._can_allocate(conn, now, owner)
        if conn.execute(
            "SELECT COUNT(*) FROM capsules WHERE deleted IS NULL AND expires>?", (now,)
        ).fetchone()[0] >= MAX_ACTIVE_CAPSULES:
            fail("allocation-limit")

    @staticmethod
    def _revision_body(conn, row):
        result = conn.execute(
            "SELECT body FROM payload.bodies WHERE owner=? AND capsule_id=? AND revision=?",
            (row["owner"], row["capsule_id"], row["revision"]),
        ).fetchone()
        if result is None or digest(result["body"]) != row["sha"]:
            fail("unreconciled-payload")
        return result["body"]

    @staticmethod
    def _insert_revision(conn, owner, capsule_id, revision, prior, sha, body, accepted_at, receipt):
        CapsuleStore._insert_revision(
            conn, owner, capsule_id, revision, prior, sha, b"", accepted_at, receipt
        )
        conn.execute("INSERT INTO payload.bodies VALUES (?,?,?,?)", (owner, capsule_id, revision, body))

    def _delete(self, conn, now, owner, capsule_id):
        super()._delete(conn, now, owner, capsule_id)
        conn.execute("DELETE FROM payload.bodies WHERE owner=? AND capsule_id=?", (owner, capsule_id))

    @classmethod
    def _copy_payload(cls, source, destination):
        destination = cls._create_file(destination)
        try:
            deadline = time.monotonic() + 5

            def check_deadline(status, remaining, total):
                if time.monotonic() > deadline:
                    fail("snapshot-timeout")

            with closing(sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)) as src:
                # Reject authority and legacy combined snapshots before copying any bytes.
                if src.execute("PRAGMA user_version").fetchone()[0] != 1 or not src.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='bodies' AND type='table'"
                ).fetchone():
                    fail("not-a-payload-snapshot")
                with closing(sqlite3.connect(destination)) as dst:
                    src.backup(dst, pages=64, progress=check_deadline)
        except BaseException:
            destination.unlink()
            raise
        return destination

    def backup(self, destination):
        """Snapshot only payload bodies with SQLite's backup API."""
        return self._copy_payload(self.payload, destination)

    @classmethod
    def recover(cls, authority, snapshot, destination, *, clock=time.time):
        """Stage a separate payload file, fenced against the current authority.

        Stop every service process before invoking recovery. The existing
        payload file is never replaced by this method. If any still-current
        body is missing or corrupt, recovery fails and no destination remains.
        """
        destination = cls._copy_payload(snapshot, destination)
        try:
            return cls(authority, destination, clock=clock, _restore=True)
        except BaseException:
            destination.unlink()
            raise
