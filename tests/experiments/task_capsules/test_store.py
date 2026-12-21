"""Conformance for the isolated v1 candidate; stdlib unittest or pytest."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest

from .store import CapsuleStore, CapsuleError, ensure_checkpoint, json_bytes, new_token, verify_export
from .make_fixture import FIRST, SECOND, generate

A = b'{ "schema": "vuoro-task-capsule/v1", "objective":"Check snow count", "checkpoint":{"found":1} }\n'
B = b'{"schema":"vuoro-task-capsule/v1","checkpoint":{"found":2},"assertion_scope":"client-reported"}'


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = 1800000000
        self.clock = lambda: self.now
        self.store = CapsuleStore.create(self.root / "source.sqlite", clock=self.clock)

    def rejected(self, code, fn, *args, **kwargs):
        with self.assertRaises(CapsuleError) as error:
            fn(*args, **kwargs)
        self.assertEqual(error.exception.code, code)

    def allocate(self, **kw):
        return self.store.allocate("alice", "allocate-0001", **kw)

    def grant(self, cid, *, subject="harness-a", scopes=("read","write","export"),
              key="grant-key-a", ttl=60, token=None):
        token = token or new_token()
        return self.store.grant("alice", cid, subject, scopes, key, ttl, token=token)

    def test_exact_bytes_and_idempotent_after_head_advance(self):
        c = self.allocate()
        cid = c["capsule_id"]
        self.assertEqual(self.allocate(), c)
        self.rejected("idempotency-conflict", self.allocate, quota_bytes=500)
        token = self.grant(cid)["token"]
        self.rejected("checkpoint-absent", self.store.checkpoint, cid, token)
        p = self.store.put(cid,token,A,c["etag"],"checkpoint-one")
        q = self.store.put(cid,token,B,p["etag"],"checkpoint-two")
        self.assertEqual(self.store.put(cid,token,A,c["etag"],"checkpoint-one"), p)
        self.rejected("idempotency-conflict", self.store.put,cid,token,B,c["etag"],"checkpoint-one")
        self.rejected("precondition-failed", self.store.put,cid,token,A,c["etag"],"checkpoint-three")
        self.rejected("precondition-required", self.store.put,cid,token,A,None,"checkpoint-three")
        self.assertEqual(self.store.get(cid,token), {k:v for k,v in q.items() if k not in ("receipt_id","sha256")})
        self.assertEqual(self.store.checkpoint(cid,token),B)
        manifest, bodies = verify_export(self.store.export(cid,token))
        self.assertEqual(bodies,[A,B])
        self.assertEqual(manifest["revisions"][0]["receipt_id"], p["receipt_id"])
        self.assertEqual(manifest["revisions"][1]["previous_digest"], p["sha256"])

    def test_read_only_and_tenant_bound_capabilities(self):
        c = self.allocate()
        cid=c["capsule_id"]
        token=self.grant(cid,scopes=("read",))["token"]
        self.rejected("forbidden",self.store.put,cid,token,A,c["etag"],"checkpoint-one")
        self.rejected("forbidden",self.store.export,cid,token)
        other=self.store.allocate("bob","allocate-other")
        self.rejected("not-found",self.store.get,other["capsule_id"],token)
        self.rejected("not-found",self.store.delete,"bob",cid)
        self.rejected("not-found",self.store.get,cid,new_token())
        self.rejected("not-found",self.store.get,cid,cid)

    def test_revoke_replay_and_new_harness(self):
        c=self.allocate()
        cid=c["capsule_id"]
        g=self.grant(cid)
        t=g["token"]
        p=self.store.put(cid,t,A,c["etag"],"checkpoint-one")
        self.assertEqual(self.grant(cid,token=t),g)
        self.store.revoke("alice",cid,g["grant_id"])
        self.rejected("not-found",self.store.put,cid,t,A,c["etag"],"checkpoint-one")
        self.rejected("not-found",self.store.get,cid,t)
        self.rejected("not-found",self.grant,cid,token=t)
        self.rejected("token-reused",self.grant,cid,token=t,key="grant-key-b")
        # Fresh process/reference instance sees only committed work, old token still denied.
        self.store=CapsuleStore(self.root/"source.sqlite",clock=self.clock)
        successor=self.grant(cid,subject="harness-b",key="grant-key-b")["token"]
        self.assertEqual(self.store.checkpoint(cid,successor),A)
        self.assertEqual(self.store.get(cid,successor)["etag"],p["etag"])
        self.store.put(cid,successor,B,p["etag"],"checkpoint-two")
        self.assertEqual(self.store.checkpoint(cid,successor),B)

    def test_concurrent_retries_and_conflicting_updates(self):
        c=self.allocate()
        cid=c["capsule_id"]
        t=self.grant(cid)["token"]
        sync=threading.Barrier(2)
        def run(body,key):
            sync.wait()
            try:
                return self.store.put(cid,t,body,c["etag"],key)
            except CapsuleError as e:
                return e.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            p=pool.submit(run,A,"checkpoint-one")
            q=pool.submit(run,A,"checkpoint-one")
            self.assertEqual(p.result(),q.result())
        head=self.store.get(cid,t)
        sync=threading.Barrier(2)
        def next_update(body,key):
            sync.wait()
            try:
                return self.store.put(cid,t,body,head["etag"],key)
            except CapsuleError as e:
                return e.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            p=pool.submit(next_update,A,"checkpoint-two")
            q=pool.submit(next_update,B,"checkpoint-three")
            r=[p.result(),q.result()]
        self.assertEqual(sum(isinstance(x,dict) for x in r),1)
        self.assertIn("precondition-failed",r)
        self.assertEqual(self.store.get(cid,t)["head"],2)

    def test_concurrent_allocate_single_record(self):
        sync=threading.Barrier(2)
        def run():
            sync.wait()
            return self.allocate()
        with ThreadPoolExecutor(max_workers=2) as pool:
            p=pool.submit(run)
            q=pool.submit(run)
            self.assertEqual(p.result(),q.result())
        with sqlite3.connect(self.store.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM capsules").fetchone()[0],1)

    def test_revoke_and_commit_have_serial_order(self):
        c=self.allocate()
        cid=c["capsule_id"]
        g=self.grant(cid)
        sync=threading.Barrier(2)
        def writer():
            sync.wait()
            try:
                return self.store.put(cid,g["token"],A,c["etag"],"checkpoint-one")
            except CapsuleError as e:
                return e.code
        def revoker():
            sync.wait()
            self.store.revoke("alice",cid,g["grant_id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(writer)
            b=pool.submit(revoker)
            r=a.result()
            b.result()
        self.assertTrue(isinstance(r,dict) or r=="not-found")
        self.rejected("not-found",self.store.put,cid,g["token"],A,c["etag"],"checkpoint-two")
        t=self.grant(cid,key="grant-key-b",subject="successor")["token"]
        self.assertEqual(self.store.get(cid,t)["head"],int(isinstance(r,dict)))

    def test_quota_and_expiry_and_clock_non_resurrection(self):
        c=self.allocate(ttl_seconds=20,quota_bytes=len(A),max_revisions=1)
        cid=c["capsule_id"]
        g=self.grant(cid,ttl=60)
        self.assertEqual(g["expires_at"],self.now+20)
        t=g["token"]
        p=self.store.put(cid,t,A,c["etag"],"checkpoint-one")
        self.rejected("quota-exceeded",self.store.put,cid,t,B,p["etag"],"checkpoint-two")
        self.now+=20
        self.rejected("not-found",self.store.get,cid,t)
        self.rejected("not-found",self.allocate,ttl_seconds=20,quota_bytes=len(A),max_revisions=1)
        self.now-=10
        self.rejected("not-found",self.store.get,cid,t)
        self.assertEqual(self.store.purge_expired(),1)
        self.assertEqual(self.store.purge_expired(),0)
        with sqlite3.connect(self.store.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM revisions").fetchone()[0],0)

    def test_portable_fresh_incarnation_and_conflicting_import(self):
        c=self.allocate()
        cid=c["capsule_id"]
        t=self.grant(cid)["token"]
        p=self.store.put(cid,t,A,c["etag"],"checkpoint-one")
        self.store.put(cid,t,B,p["etag"],"checkpoint-two")
        data=self.store.export(cid,t)
        original,bodies=verify_export(data)
        dst=CapsuleStore.create(self.root/"destination.sqlite",clock=self.clock)
        d=dst.import_capsule("new-owner",data,"import-key-1")
        self.assertEqual(dst.import_capsule("new-owner",data,"import-key-1"),d)
        self.rejected("import-conflict",dst.import_capsule,"new-owner",data,"import-key-2")
        self.rejected("not-found",dst.get,cid,t)
        new=new_token()
        dst.grant("new-owner",cid,"next",("read","write","export"),"grant-key-c",60,token=new)
        self.assertEqual(dst.checkpoint(cid,new),B)
        self.rejected("precondition-failed",dst.put,cid,new,A,self.store.get(cid,t)["etag"],"checkpoint-three")
        exported,b2=verify_export(dst.export(cid,new))
        self.assertEqual(b2,bodies)
        self.assertEqual(exported["revisions"],original["revisions"])
        self.assertEqual(exported["capsule_id"],cid)
        self.assertNotEqual(exported["source_incarnation_id"],original["source_incarnation_id"])
        dst.put(cid,new,A,d["etag"],"checkpoint-three")
        self.store.delete("alice",cid)
        self.rejected("not-found",self.store.export,cid,t)
        # Already exported copies cannot be recalled.
        self.assertEqual(dst.checkpoint(cid,new),A)

    def test_delete_is_idempotent_and_prunes(self):
        c=self.allocate()
        cid=c["capsule_id"]
        g=self.grant(cid)
        t=g["token"]
        self.store.put(cid,t,A,c["etag"],"checkpoint-one")
        self.store.delete("alice",cid)
        self.store.delete("alice",cid)
        for f,args in (
            (self.store.get,(cid,t)),(self.store.export,(cid,t)),
            (self.store.put,(cid,t,A,c["etag"],"checkpoint-one")),(self.allocate,()),
        ):
            self.rejected("not-found",f,*args)
        with sqlite3.connect(self.store.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM revisions").fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT used FROM capsules").fetchone()[0],0)
            values=" ".join(
                str(x) for row in conn.execute("SELECT result FROM idem") for x in row
            )
            self.assertNotIn(t,values)
            self.assertNotIn(A.decode().strip(),values)

    def test_global_and_per_owner_caps(self):
        for i in range(5):
            self.store.allocate("alice",f"allocate-{i:08d}")
        self.rejected("allocation-limit",self.store.allocate,"alice","allocate-over")
        for i in range(95):
            self.store.allocate(f"owner-{i}",f"allocate-{i:08d}")
        self.rejected("allocation-limit",self.store.allocate,"other","allocate-over")

    def test_token_hash_not_raw_persisted(self):
        c=self.allocate()
        t=self.grant(c["capsule_id"])["token"]
        with sqlite3.connect(self.store.path) as conn:
            self.assertTrue(conn.execute("SELECT token_hash FROM grants").fetchone()[0].startswith("sha256:"))
            self.assertNotIn(t,"\n".join(conn.iterdump()))

    def test_malformed_checkpoint_parser(self):
        malformed = [
            b'{"schema":"vuoro-task-capsule/v2"}', b'{"schema":"vuoro-task-capsule/v1","schema":"vuoro-task-capsule/v1"}',
            b'{"schema":"vuoro-task-capsule/v1","n":NaN}', b'{"schema":"vuoro-task-capsule/v1","n":1e9999}',
            b'{"schema":"vuoro-task-capsule/v1","n":9007199254740992}', b'{"schema":"vuoro-task-capsule/v1","s":"\\ud800"}',
            b'{"schema":"vuoro-task-capsule/v1","sources":[1]}', b'{"schema":"vuoro-task-capsule/v1","x":'+b'['*20+b'0'+b']'*20+b'}',
            b'\xff', b'{}', b'['*33000,
        ]
        for data in malformed:
            with self.subTest(data=data[:80]):
                with self.assertRaises(CapsuleError):
                    ensure_checkpoint(data)

    def test_export_corruption_and_empty_history(self):
        c=self.allocate()
        cid=c["capsule_id"]
        t=self.grant(cid)["token"]
        empty,bodies=verify_export(self.store.export(cid,t))
        self.assertEqual(empty["head"],0)
        self.assertEqual(empty["coverage"],{"first_revision":0,"last_revision":0,"complete":True})
        self.assertEqual(bodies,[])
        p=self.store.put(cid,t,A,c["etag"],"checkpoint-one")
        self.store.put(cid,t,B,p["etag"],"checkpoint-two")
        data=self.store.export(cid,t)
        for mutate in (
            lambda v:v.update(head=1),lambda v:v["revisions"].reverse(),
            lambda v:v["revisions"][1].update(previous_digest=None),
            lambda v:v["revisions"][0].update(sha256="sha256:"+"0"*64),
            lambda v:v["revisions"][0].update(checkpoint_b64=v["revisions"][0]["checkpoint_b64"]+"="),
            lambda v:v["revisions"][0].update(accepted_at="2026-02-31T12:00:00Z"),
            lambda v:v["revisions"][1].update(receipt_id=v["revisions"][0]["receipt_id"]),
            lambda v:v.update(token="bogus"),lambda v:v["coverage"].update(complete=False),
        ):
            v=json.loads(data)
            mutate(v)
            with self.assertRaises(CapsuleError):
                verify_export(json_bytes(v))

    def test_checked_in_fixture_and_generated_pair(self):
        for data in ((Path(__file__).parent / "fixture-export-v1.json").read_bytes(), generate()):
            manifest, bodies = verify_export(data)
            self.assertEqual(manifest["head"], 2)
            self.assertEqual(bodies, [FIRST, SECOND])

    def test_invalid_local_arguments(self):
        c = self.allocate()
        cid = c["capsule_id"]
        token = self.grant(cid)["token"]
        for invalid in ([], "bad", None):
            self.rejected("not-found", self.store.delete, "alice", invalid)
            self.rejected("not-found", self.store.revoke, "alice", cid, invalid)
            self.rejected("not-found", self.grant, invalid)
        self.rejected("invalid-precondition", self.store.put, cid, token, A, "\ud800", "checkpoint-one")
        self.now = 10**400
        self.rejected("invalid-clock", self.store.get, cid, token)

    def test_open_never_auto_provisions_or_overwrites(self):
        missing=self.root/"missing"
        with self.assertRaises(sqlite3.OperationalError):
            CapsuleStore(missing,clock=self.clock)
        self.assertFalse(missing.exists())
        with self.assertRaises(FileExistsError):
            CapsuleStore.create(self.store.path,clock=self.clock)
        bad=self.root/"bad.sqlite"
        sqlite3.connect(bad).close()
        self.rejected("unsupported-store-version",CapsuleStore,bad,clock=self.clock)


if __name__=="__main__":
    unittest.main()
