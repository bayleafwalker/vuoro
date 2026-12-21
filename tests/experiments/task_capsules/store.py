"""Isolated task-capsule/v1 SQLite reference experiment, not a hosted API."""

from __future__ import annotations

import base64
import binascii
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
import uuid

CHECKPOINT_SCHEMA = "vuoro-task-capsule/v1"
EXPORT_SCHEMA = "vuoro-task-capsule-export/v1"
MAX_BODY = 32 * 1024
MAX_BYTES = 64 * 1024
MAX_EXPORT = 128 * 1024
MAX_REVISIONS = 16
MAX_TTL = 86400
MAX_TOTAL_CAPSULES = 100  # includes deleted/expired metadata, not concurrent live only
MAX_OWNER_ACTIVE = 5
MAX_GRANTS = 16  # includes revoked grants
MAX_IDEMPOTENCY = 4096  # database-wide; fails closed when exhausted
SAFE_INTEGER = 2**53 - 1
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
SCOPES = frozenset({"read", "write", "export"})


class CapsuleError(Exception):
    """Reason suitable for a local harness, not a public HTTP response contract."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def fail(code: str):
    raise CapsuleError(code)


def new_token() -> str:
    """Owner generates and supplies a fresh 256-bit bearer credential out of band."""
    return secrets.token_urlsafe(32)


def new_id() -> str:
    return str(uuid.uuid4())


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def strict_loads(data: bytes, *, max_bytes: int, max_string: int = 8192):
    if type(data) is not bytes or not 1 <= len(data) <= max_bytes:
        fail("body-size")
    def unique(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                fail("invalid-json")
            out[key] = value
        return out
    def parse_int(value):
        try:
            n = int(value)
        except ValueError:
            fail("invalid-json")
        if abs(n) > SAFE_INTEGER:
            fail("invalid-json")
        return n
    def parse_float(value):
        try:
            n = float(value)
        except ValueError:
            fail("invalid-json")
        if not math.isfinite(n):
            fail("invalid-json")
        return n
    try:
        value = json.loads(
            data.decode("utf-8"), object_pairs_hook=unique, parse_int=parse_int,
            parse_float=parse_float, parse_constant=lambda _: fail("invalid-json"),
        )
    except (UnicodeError, ValueError, RecursionError):
        fail("invalid-json")

    def walk(v, depth):
        if depth > 12:
            fail("invalid-json")
        if isinstance(v, str):
            if len(v) > max_string:
                fail("invalid-json")
            try:
                v.encode("utf-8")
            except UnicodeError:
                fail("invalid-json")
        elif isinstance(v, dict):
            if len(v) > 128:
                fail("invalid-json")
            for k, item in v.items():
                walk(k, depth + 1)
                walk(item, depth + 1)
        elif isinstance(v, list):
            if len(v) > 128:
                fail("invalid-json")
            for item in v:
                walk(item, depth + 1)
    walk(value, 0)
    return value


def ensure_checkpoint(body: bytes) -> dict:
    value = strict_loads(body, max_bytes=MAX_BODY)
    if type(value) is not dict or value.get("schema") != CHECKPOINT_SCHEMA:
        fail("invalid-checkpoint-schema")
    for field, t in (
        ("objective", str), ("completion_criteria", list), ("checkpoint", dict),
        ("sources", list), ("pending", list), ("findings", list), ("producer", dict),
    ):
        if field in value and type(value[field]) is not t:
            fail("invalid-checkpoint-schema")
    if any(type(x) is not str for x in value.get("completion_criteria", [])):
        fail("invalid-checkpoint-schema")
    if any(type(x) is not dict for x in value.get("sources", [])):
        fail("invalid-checkpoint-schema")
    if "assertion_scope" in value and value["assertion_scope"] != "client-reported":
        fail("invalid-checkpoint-schema")
    return value


def json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def is_id(value) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def is_timestamp(value) -> bool:
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value):
        return False
    try:
        datetime.fromisoformat(value[:-1] + "+00:00")
        return True
    except ValueError:
        return False


def utc_timestamp(now: int) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def verify_export(data: bytes) -> tuple[dict, list[bytes]]:
    """Check structure, full coverage, actual bytes/digests and retained limits.

    An internally consistent export is not proof of authenticity or truth.
    """
    v = strict_loads(data, max_bytes=MAX_EXPORT, max_string=4*((MAX_BODY+2)//3))
    if type(v) is not dict or set(v) != {
        "schema", "checkpoint_schema", "capsule_id", "source_incarnation_id", "head", "coverage", "revisions"
    }:
        fail("invalid-export")
    if v["schema"] != EXPORT_SCHEMA or v["checkpoint_schema"] != CHECKPOINT_SCHEMA:
        fail("invalid-export")
    if not is_id(v["capsule_id"]) or not is_id(v["source_incarnation_id"]):
        fail("invalid-export")
    head = v["head"]
    if type(head) is not int or not 0 <= head <= MAX_REVISIONS:
        fail("invalid-export")
    cover = v["coverage"]
    if (type(cover) is not dict or set(cover) != {"first_revision", "last_revision", "complete"}
        or type(cover["first_revision"]) is not int or type(cover["last_revision"]) is not int
        or cover["first_revision"] != (1 if head else 0) or cover["last_revision"] != head
        or cover["complete"] is not True):
        fail("invalid-export")
    revisions = v["revisions"]
    if type(revisions) is not list or len(revisions) != head:
        fail("invalid-export")
    prior = None
    bodies = []
    receipts = set()
    total = 0
    for i, record in enumerate(revisions, 1):
        if type(record) is not dict or set(record) != {
            "revision", "parent_revision", "previous_digest", "length", "sha256", "accepted_at", "receipt_id", "checkpoint_b64"
        }:
            fail("invalid-export")
        if (type(record["revision"]) is not int or record["revision"] != i
            or type(record["parent_revision"]) is not int or record["parent_revision"] != i-1
            or record["previous_digest"] != prior or type(record["length"]) is not int
            or not 1 <= record["length"] <= MAX_BODY
            or not is_timestamp(record["accepted_at"]) or not is_id(record["receipt_id"])
            or record["receipt_id"] in receipts or type(record["checkpoint_b64"]) is not str):
            fail("invalid-export")
        try:
            body = base64.b64decode(record["checkpoint_b64"], validate=True)
        except (ValueError, binascii.Error):
            fail("invalid-export")
        if (base64.b64encode(body).decode("ascii") != record["checkpoint_b64"]
            or len(body) != record["length"] or digest(body) != record["sha256"]):
            fail("invalid-export")
        ensure_checkpoint(body)
        receipts.add(record["receipt_id"])
        total += len(body)
        if total > MAX_BYTES:
            fail("invalid-export")
        prior = record["sha256"]
        bodies.append(body)
    return v, bodies


SCHEMA_SQL = """
CREATE TABLE metadata (id INTEGER PRIMARY KEY CHECK(id=1), max_seen INTEGER NOT NULL);
INSERT INTO metadata VALUES (1, 0);
CREATE TABLE capsules (
 owner TEXT NOT NULL, id TEXT NOT NULL, incarnation TEXT NOT NULL UNIQUE,
 expires INTEGER NOT NULL, quota INTEGER NOT NULL, max_revisions INTEGER NOT NULL,
 head INTEGER NOT NULL DEFAULT 0, used INTEGER NOT NULL DEFAULT 0, deleted INTEGER,
 PRIMARY KEY(owner,id)
);
CREATE TABLE revisions (
 owner TEXT NOT NULL, capsule_id TEXT NOT NULL, revision INTEGER NOT NULL,
 previous_digest TEXT, sha TEXT NOT NULL, body BLOB NOT NULL,
 accepted_at TEXT NOT NULL, receipt_id TEXT NOT NULL,
 PRIMARY KEY(owner,capsule_id,revision),
 FOREIGN KEY(owner,capsule_id) REFERENCES capsules(owner,id)
);
CREATE TABLE grants (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, capsule_id TEXT NOT NULL, subject TEXT NOT NULL,
 scopes TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, expires INTEGER NOT NULL, revoked INTEGER,
 FOREIGN KEY(owner,capsule_id) REFERENCES capsules(owner,id)
);
CREATE TABLE idem (
 owner TEXT NOT NULL, principal TEXT NOT NULL, op TEXT NOT NULL, resource TEXT NOT NULL,
 key TEXT NOT NULL, fingerprint TEXT NOT NULL, result TEXT NOT NULL,
 PRIMARY KEY(owner,principal,op,resource,key)
);
PRAGMA user_version=1;
"""


def _name(value):
    if type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9_.:@-]{1,128}", value):
        fail("invalid-identifier")
    return value


def _key(value):
    if type(value) is not str or not re.fullmatch(r"[a-zA-Z0-9_.:-]{8,128}", value):
        fail("invalid-idempotency-key")
    return value


def _bounded_int(value, high):
    if type(value) is not int or not 1 <= value <= high:
        fail("invalid-limit")
    return value


def _token_hash(token) -> str:
    if type(token) is not str or TOKEN_RE.fullmatch(token) is None:
        fail("not-found")
    try:
        raw = base64.urlsafe_b64decode(token + "=")
    except ValueError:
        fail("not-found")
    if len(raw) != 32 or base64.urlsafe_b64encode(raw).decode().rstrip("=") != token:
        fail("not-found")
    return digest(token.encode("ascii"))


class CapsuleStore:
    """Trusted local API: owner identity is an externally attested argument.

    No network authentication, backup restore, payment, scheduling or execution.
    Opening an existing database verifies the local version, not its provenance.
    """

    @staticmethod
    def _create_file(path):
        path = Path(path).resolve()
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        return path

    @classmethod
    def create(cls, path, *, clock=time.time):
        path = cls._create_file(path)
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA_SQL + "\nCOMMIT;")
        except Exception:
            conn.close()
            path.unlink()
            raise
        finally:
            conn.close()
        return cls(path, clock=clock)

    def __init__(self, path, *, clock=time.time):
        self.path = Path(path).resolve()
        self.clock = clock
        conn = self._connect()
        try:
            self._check_version(conn)
        finally:
            conn.close()

    def _connect(self):
        conn = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        return conn

    @staticmethod
    def _check_version(conn):
        if conn.execute("PRAGMA user_version").fetchone()[0] != 1:
            fail("unsupported-store-version")

    @contextmanager
    def _tx(self):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._check_version(conn)
            raw = self.clock()
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0 <= raw < 253402214400 or not math.isfinite(raw):
                fail("invalid-clock")
            now = max(int(raw), conn.execute("SELECT max_seen FROM metadata WHERE id=1").fetchone()[0])
            conn.execute("UPDATE metadata SET max_seen=? WHERE id=1", (now,))
            # Fixed wall-clock monotonic observation; commit even denied domain operations
            # only if no other mutation takes place (use SAVEPOINT after clock update).
            conn.execute("SAVEPOINT operation")
            try:
                yield conn, now
            except CapsuleError:
                conn.execute("ROLLBACK TO operation")
                conn.execute("RELEASE operation")
                conn.commit()
                raise
            conn.execute("RELEASE operation")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _record(conn, owner, capsule_id):
        if not is_id(capsule_id):
            fail("not-found")
        row = conn.execute("SELECT * FROM capsules WHERE owner=? AND id=?", (owner, capsule_id)).fetchone()
        if row is None:
            fail("not-found")
        return row

    def _live(self, conn, now, owner, capsule_id):
        row = self._record(conn, owner, capsule_id)
        if row["deleted"] is not None or row["expires"] <= now:
            fail("not-found")
        return row

    @staticmethod
    def _meta(c):
        return {"capsule_id": c["id"], "etag": f'"{c["incarnation"]}:{c["head"]}"',
                "head": c["head"], "expires_at": c["expires"], "used_bytes": c["used"],
                "quota_bytes": c["quota"], "max_revisions": c["max_revisions"]}

    def _authorized(self, conn, now, capsule_id, token, scope, subject=None):
        if not is_id(capsule_id):
            fail("not-found")
        grant = conn.execute("SELECT * FROM grants WHERE token_hash=?", (_token_hash(token),)).fetchone()
        if grant is None or grant["capsule_id"] != capsule_id or grant["revoked"] is not None or grant["expires"] <= now:
            fail("not-found")
        if subject is not None and grant["subject"] != subject:
            fail("not-found")
        row = self._live(conn, now, grant["owner"], capsule_id)
        if scope not in json.loads(grant["scopes"]):
            fail("forbidden")
        return row, grant

    @staticmethod
    def _get_idem(conn, owner, principal, op, resource, key, fingerprint):
        r = conn.execute(
            "SELECT fingerprint,result FROM idem WHERE owner=? AND principal=? AND op=? AND resource=? AND key=?",
            (owner, principal, op, resource, key),
        ).fetchone()
        if r is None:
            return None
        if r["fingerprint"] != fingerprint:
            fail("idempotency-conflict")
        return json.loads(r["result"])

    @staticmethod
    def _save_idem(conn, owner, principal, op, resource, key, fingerprint, result):
        if conn.execute("SELECT COUNT(*) FROM idem").fetchone()[0] >= MAX_IDEMPOTENCY:
            fail("idempotency-limit")
        conn.execute("INSERT INTO idem VALUES (?,?,?,?,?,?,?)", (
            owner, principal, op, resource, key, fingerprint, json_bytes(result).decode("utf-8")
        ))

    @staticmethod
    def _can_allocate(conn, now, owner):
        if conn.execute("SELECT COUNT(*) FROM capsules").fetchone()[0] >= MAX_TOTAL_CAPSULES:
            fail("allocation-limit")
        if conn.execute(
            "SELECT COUNT(*) FROM capsules WHERE owner=? AND deleted IS NULL AND expires>?", (owner, now)
        ).fetchone()[0] >= MAX_OWNER_ACTIVE:
            fail("allocation-limit")

    def allocate(self, owner, key, *, ttl_seconds=MAX_TTL, quota_bytes=MAX_BYTES, max_revisions=MAX_REVISIONS):
        owner, key = _name(owner), _key(key)
        ttl = _bounded_int(ttl_seconds, MAX_TTL)
        quota = _bounded_int(quota_bytes, MAX_BYTES)
        count = _bounded_int(max_revisions, MAX_REVISIONS)
        fp = digest(json_bytes([ttl, quota, count]))
        with self._tx() as (conn, now):
            old = self._get_idem(conn, owner, owner, "allocate", "", key, fp)
            if old is not None:
                self._live(conn, now, owner, old["capsule_id"])
                return old
            self._can_allocate(conn, now, owner)
            cid = new_id()
            conn.execute(
                "INSERT INTO capsules(owner,id,incarnation,expires,quota,max_revisions) VALUES (?,?,?,?,?,?)",
                (owner, cid, new_id(), now+ttl, quota, count),
            )
            result = self._meta(self._record(conn, owner, cid))
            self._save_idem(conn, owner, owner, "allocate", "", key, fp, result)
            return result

    def grant(self, owner, capsule_id, subject, scopes, key, ttl_seconds, *, token):
        owner, subject, key = _name(owner), _name(subject), _key(key)
        ttl = _bounded_int(ttl_seconds, MAX_TTL)
        if type(scopes) not in (list, tuple) or not scopes or any(type(s) is not str or s not in SCOPES for s in scopes) or len(scopes)!=len(set(scopes)):
            fail("invalid-scope")
        scopes = sorted(scopes)
        th = _token_hash(token)
        fp = digest(json_bytes([subject, scopes, ttl, th]))
        with self._tx() as (conn, now):
            row = self._live(conn, now, owner, capsule_id)
            old = self._get_idem(conn, owner, owner, "grant", capsule_id, key, fp)
            if old is not None:
                current = conn.execute("SELECT * FROM grants WHERE id=?", (old["grant_id"],)).fetchone()
                if current is None or current["revoked"] is not None or current["expires"] <= now:
                    fail("not-found")
                return {**old, "token": token}
            if conn.execute("SELECT COUNT(*) FROM grants WHERE owner=? AND capsule_id=?", (owner,capsule_id)).fetchone()[0] >= MAX_GRANTS:
                fail("grant-limit")
            # Refuse token reuse globally, including revoked/expired grants.
            if conn.execute("SELECT 1 FROM grants WHERE token_hash=?", (th,)).fetchone():
                fail("token-reused")
            gid = new_id()
            expiry = min(row["expires"], now+ttl)
            conn.execute("INSERT INTO grants(id,owner,capsule_id,subject,scopes,token_hash,expires) VALUES (?,?,?,?,?,?,?)",
                         (gid, owner, capsule_id, subject, json_bytes(scopes).decode(), th, expiry))
            result = {"grant_id": gid, "expires_at": expiry}
            self._save_idem(conn, owner, owner, "grant", capsule_id, key, fp, result)
            return {**result, "token": token}

    def revoke(self, owner, capsule_id, grant_id):
        owner = _name(owner)
        if not is_id(grant_id):
            fail("not-found")
        with self._tx() as (conn, now):
            self._record(conn, owner, capsule_id)
            cur = conn.execute(
                "UPDATE grants SET revoked=COALESCE(revoked,?) WHERE owner=? AND capsule_id=? AND id=?",
                (now, owner, capsule_id, grant_id),
            )
            if cur.rowcount != 1:
                fail("not-found")

    def get(self, capsule_id, token, *, subject=None):
        with self._tx() as (conn, now):
            row, _ = self._authorized(conn, now, capsule_id, token, "read", subject)
            return self._meta(row)

    def checkpoint(self, capsule_id, token, *, subject=None):
        return self.checkpoint_snapshot(capsule_id, token, subject=subject)[1]

    def checkpoint_snapshot(self, capsule_id, token, *, subject=None):
        """Return metadata and exact checkpoint bytes from one authorized snapshot."""
        with self._tx() as (conn, now):
            c, _ = self._authorized(conn, now, capsule_id, token, "read", subject)
            if c["head"] == 0:
                fail("checkpoint-absent")
            row = conn.execute("SELECT * FROM revisions WHERE owner=? AND capsule_id=? AND revision=?",
                               (c["owner"], capsule_id, c["head"])).fetchone()
            return self._meta(c), self._revision_body(conn, row)

    @staticmethod
    def _revision_body(conn, row):
        return row["body"]

    @staticmethod
    def _insert_revision(conn, owner, capsule_id, revision, prior, sha, body, accepted_at, receipt):
        conn.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?)", (
            owner, capsule_id, revision, prior, sha, body, accepted_at, receipt
        ))

    def put(self, capsule_id, token, body: bytes, if_match: str, key: str, *, subject=None):
        key = _key(key)
        if if_match is None:
            fail("precondition-required")
        if type(if_match) is not str or len(if_match) > 128 or not if_match.isascii():
            fail("invalid-precondition")
        ensure_checkpoint(body)
        fp = digest(json_bytes([if_match, digest(body)]))
        with self._tx() as (conn, now):
            c, g = self._authorized(conn, now, capsule_id, token, "write", subject)
            owner, principal = c["owner"], g["subject"]
            old = self._get_idem(conn, owner, principal, "put", capsule_id, key, fp)
            if old is not None:
                return old
            if if_match != self._meta(c)["etag"]:
                fail("precondition-failed")
            if c["head"] >= c["max_revisions"] or c["used"] + len(body) > c["quota"]:
                fail("quota-exceeded")
            rev = c["head"]+1
            prior = None
            if c["head"]:
                prior = conn.execute("SELECT sha FROM revisions WHERE owner=? AND capsule_id=? AND revision=?",
                                     (owner,capsule_id,c["head"])).fetchone()[0]
            sha, receipt = digest(body), new_id()
            self._insert_revision(conn, owner, capsule_id, rev, prior, sha, body, utc_timestamp(now), receipt)
            conn.execute("UPDATE capsules SET head=?,used=used+? WHERE owner=? AND id=?",
                         (rev,len(body),owner,capsule_id))
            result = {**self._meta(self._record(conn,owner,capsule_id)), "receipt_id":receipt, "sha256":sha}
            self._save_idem(conn, owner, principal, "put", capsule_id, key, fp, result)
            return result

    def export(self, capsule_id, token, *, subject=None):
        with self._tx() as (conn, now):
            c, _ = self._authorized(conn, now, capsule_id, token, "export", subject)
            history = conn.execute("SELECT * FROM revisions WHERE owner=? AND capsule_id=? ORDER BY revision",
                                   (c["owner"], capsule_id)).fetchall()
            records = []
            for r in history:
                body = self._revision_body(conn, r)
                records.append({
                    "revision": r["revision"], "parent_revision": r["revision"]-1,
                    "previous_digest": r["previous_digest"], "length": len(body), "sha256": r["sha"],
                    "accepted_at": r["accepted_at"], "receipt_id": r["receipt_id"],
                    "checkpoint_b64": base64.b64encode(body).decode("ascii"),
                })
            v = {"schema":EXPORT_SCHEMA, "checkpoint_schema":CHECKPOINT_SCHEMA, "capsule_id":capsule_id,
                 "source_incarnation_id":c["incarnation"], "head":c["head"],
                 "coverage":{"first_revision":1 if c["head"] else 0,"last_revision":c["head"],"complete":True},
                 "revisions":records}
            result = json_bytes(v)
            verify_export(result)
            return result

    def import_capsule(self, owner, export_bytes: bytes, key, *, ttl_seconds=MAX_TTL):
        owner, key = _name(owner), _key(key)
        ttl = _bounded_int(ttl_seconds, MAX_TTL)
        data, bodies = verify_export(export_bytes)
        cid, fp = data["capsule_id"], digest(json_bytes([ttl, digest(export_bytes)]))
        with self._tx() as (conn, now):
            old = self._get_idem(conn, owner, owner, "import", cid, key, fp)
            if old is not None:
                self._live(conn, now, owner, cid)
                return old
            if conn.execute("SELECT 1 FROM capsules WHERE owner=? AND id=?", (owner,cid)).fetchone():
                fail("import-conflict")
            self._can_allocate(conn, now, owner)
            conn.execute(
                "INSERT INTO capsules(owner,id,incarnation,expires,quota,max_revisions,head,used) VALUES (?,?,?,?,?,?,?,?)",
                (owner,cid,new_id(),now+ttl,MAX_BYTES,MAX_REVISIONS,data["head"],sum(map(len,bodies))),
            )
            for r, body in zip(data["revisions"],bodies,strict=True):
                self._insert_revision(conn,
                    owner,cid,r["revision"],r["previous_digest"],r["sha256"],body,r["accepted_at"],r["receipt_id"]
                )
            result = self._meta(self._record(conn, owner, cid))
            self._save_idem(conn, owner, owner, "import", cid, key, fp, result)
            return result

    def _delete(self, conn, now, owner, capsule_id):
        self._record(conn, owner, capsule_id)
        conn.execute("UPDATE capsules SET deleted=COALESCE(deleted,?),used=0 WHERE owner=? AND id=?",
                     (now,owner,capsule_id))
        conn.execute("UPDATE grants SET revoked=COALESCE(revoked,?) WHERE owner=? AND capsule_id=?",
                     (now,owner,capsule_id))
        conn.execute("DELETE FROM revisions WHERE owner=? AND capsule_id=?", (owner,capsule_id))

    def delete(self, owner, capsule_id):
        owner = _name(owner)
        with self._tx() as (conn, now):
            self._delete(conn, now, owner, capsule_id)

    def purge_expired(self):
        """Operator maintenance; expiry itself denies access before this runs."""
        with self._tx() as (conn, now):
            rows = conn.execute("SELECT owner,id FROM capsules WHERE deleted IS NULL AND expires<=?", (now,)).fetchall()
            for row in rows:
                self._delete(conn, now, row["owner"],row["id"])
            return len(rows)
