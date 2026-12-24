"""Scripted participant for the supplier swap rehearsal. Not a model session.

Standard library only. Run as ``python -I swap_participant.py`` it is the cold
participant: it reads one endpoint, one token and the title of its assignment
from stdin and learns everything else from what that endpoint serves.
"""
import base64
import hashlib
import json
import sys
import urllib.error
import urllib.request
import uuid

HARNESS_BUILD = "swap-rehearsal-script/1"


class Refused(Exception):
    def __init__(self, status, error):
        self.status, self.code = status, error.get("code")
        super().__init__(f"{status} {error}")


class Client:
    def __init__(self, endpoint, token, repo_id):
        self.endpoint, self.token, self.repo_id = endpoint, token, repo_id

    def request(self, path, body=None):
        request = urllib.request.Request(
            self.endpoint + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + self.token, "X-Vuoro-Client-Protocol": "1",
                     "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            body = json.load(error)
            raise Refused(error.code, body.get("error") or body) from None

    def call(self, operation, arguments, key=None):
        body = {"schema_version": "invocation/v1", "request_id": uuid.uuid4().hex,
                "repo_id": self.repo_id, "operation": operation, "arguments": arguments}
        if key is not None:
            body["idempotency_key"] = key
        return self.request("/api/invoke/v1", body)["result"]


def attempt(call):
    """'ok', or the owner's refusal code."""
    try:
        call()
    except Refused as error:
        return error.code
    return "ok"


def digest(value):
    return "sha256:" + hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def register(client, harness_id, predecessor=None):
    arguments = {
        "harness_id": harness_id, "harness_build": HARNESS_BUILD, "model_id": "none-scripted",
        "recipe_id": "supplier-swap-rehearsal/v1",
        "observed_profile": {"instruction_digest": digest("scripted"), "skill_digests": []},
        "idempotency_key": uuid.uuid4().hex,
    }
    if predecessor is not None:
        arguments["predecessor_run_id"] = predecessor
    return client.call("work.run.register-v1", arguments)["run"]


def register_run(client, harness_id, predecessor=None):
    return register(client, harness_id, predecessor)["run_id"]


def claim(client, item_id, run_id):
    return client.call("work.lease.acquire-v1", {
        "item_id": item_id, "run_id": run_id, "idempotency_key": uuid.uuid4().hex})


def report(client, lease_id, run_id, payload):
    return client.call("work.lease.report-outcome-v1", {
        "lease_id": lease_id, "run_id": run_id, "outcome": "succeeded", "summary": "scripted result",
        "payload": payload, "checks": [{"name": "tests", "status": "passed"}],
        "idempotency_key": uuid.uuid4().hex})


def continue_item(client, item_id, harness_id, predecessor=None):
    """Take over the abandoned item, report a result, and stop at the review boundary."""
    run = register(client, harness_id, predecessor)
    run_id = run["run_id"]
    client.call("work.session-note.write-v1", {
        "run_id": run_id, "note": f"{harness_id} continues item {item_id}",
        "idempotency_key": uuid.uuid4().hex})
    taken = claim(client, item_id, run_id)
    lease_id = taken["lease"]["lease_id"]
    client.call("work.lease.heartbeat-v1", {"lease_id": lease_id, "run_id": run_id})
    result = report(client, lease_id, run_id, {"continued": True})
    return {"run": run, "run_id": run_id, "lease_id": lease_id, "took_over": taken["took_over"] is not None,
            "settled": result["settled"], "disposition": result["report"]["disposition"],
            "report_id": result["report"]["report_id"], "payload_digest": result["report"]["payload_digest"]}


def read_handover(client, workspace_id):
    """Find the approved handover artifact by search and return it with its served digest."""
    hits = client.call("knowledge.workspace.search-v1", {
        "workspace_id": workspace_id, "query": "handover"})["results"]
    artifact_id = next(hit["id"] for hit in hits if hit["kind"] == "artifact")
    served = client.call("knowledge.artifact.download-v1", {
        "workspace_id": workspace_id, "artifact_id": artifact_id})
    data = base64.b64decode(served["content_base64"])
    return json.loads(data), hashlib.sha256(data).hexdigest()


def main():
    given = json.load(sys.stdin)
    client = Client(given["endpoint"], given["token"], given["repo_id"])
    items = client.call("work.read.items", {})["items"]
    item = next(row for row in items if row["title"] == given["title"])
    settled = [client.call("work.read.item-decisions", {"item_id": row["id"]})
               for row in items if row["status"] == "done"]
    handover, handover_sha256 = read_handover(client, given["workspace_id"])
    old_run = handover["run"]["run_id"]
    old_lease = next(row["lease_id"] for row in handover["leases"])
    run_id = register_run(client, given["harness_id"])
    result = {
        "assigned": item, "settled_before": settled, "handover": handover, "handover_sha256": handover_sha256,
        # Everything the source environment issued, tried here as if it were live.
        "source_authority": {
            "run_as_predecessor": attempt(lambda: register_run(client, given["harness_id"], old_run)),
            "run_resolved": attempt(lambda: client.call("work.run.resolve-v2", {"run_id": old_run})),
            "lease_reported_with_own_run": attempt(lambda: report(client, old_lease, run_id, {})),
            "restored_history": attempt(lambda: client.call("work.archive.restored-source-v1", {})),
        },
        "continued": continue_item(client, item["id"], given["harness_id"]),
    }
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
