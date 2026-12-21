"""Generate an actual store export from two synthetic checkpoint producers.

No real external tasks, credentials or services are used. The result is a
fixture for independent export readers, not a harness/provider qualification.
"""
import argparse
from pathlib import Path
import tempfile

from .store import CapsuleStore, new_token

FIRST = b'{ "schema": "vuoro-task-capsule/v1", "objective":"Check three references", "checkpoint":{"read":1}, "pending":["second reference","third reference"], "producer":{"harness":"fixture-a"}, "assertion_scope":"client-reported" }\n'
SECOND = ('{"schema":"vuoro-task-capsule/v1","objective":"Check three references",'
          '"checkpoint":{"read":2,"note":"hypothesis – not accepted"},'
          '"pending":["third reference"],"producer":{"harness":"fixture-b"},'
          '"assertion_scope":"client-reported"}').encode("utf-8")


def generate() -> bytes:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "capsule.sqlite"
        store = CapsuleStore.create(path, clock=lambda: 1760000000)
        c = store.allocate("fixture-owner", "allocation-fixture")
        cid = c["capsule_id"]
        token = new_token()
        grant = store.grant("fixture-owner", cid, "first", ("read","write"), "first-grant", 300, token=token)
        store.put(cid,token,FIRST,c["etag"],"first-checkpoint")
        store.revoke("fixture-owner",cid,grant["grant_id"])
        del store, token
        store = CapsuleStore(path,clock=lambda:1760000001)
        token = new_token()
        store.grant("fixture-owner", cid, "second", ("read","write","export"), "second-grant", 300, token=token)
        assert store.checkpoint(cid,token)==FIRST
        store.put(cid,token,SECOND,store.get(cid,token)["etag"],"second-checkpoint")
        return store.export(cid,token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.output.open("xb") as file:
        file.write(generate())


if __name__=="__main__":
    main()
