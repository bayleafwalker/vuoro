"""Task management for bots: new tools, the declared `agent`, and owner versions."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from edge_support import (
    accepted,
    assertion,
    call,
    edge_client,
    identity_headers,
    rejected,
    rpc,
)
from vuoro_mcp_edge.claim_tools import SprintctlLeaseOwner
from vuoro_mcp_edge.record_tools import SprintctlRecordStore
from vuoro_mcp_edge.server import CAPABILITIES_PATH, MCP_PATH
from vuoro_mcp_edge.task_tools import build_toolset
from vuoro_mcp_edge.toolsets import ToolsetContext
from vuoro_mcp_edge.work_source import ForwardedIdentity, ShellWorkSource

ALL = ("work:read", "work:task.create", "work:task.update")
READS = ("work.public.list-v1", "work.public.item-v1", "work.read.sprints",
         "work.read.item", "work.read.items", "work.read.repositories")
NEW_WRITES = ("work.item.create-v2", "work.item.update-v1", "work.item.comment-v1")


def schema(*properties, required=()):
    return {"type": "object", "properties": {name: {} for name in properties},
            "required": list(required), "additionalProperties": False}


CREATE = ("idempotency_key", "require_review", "sprint_id", "track_name", "title",
          "description", "assignee", "priority")
SCHEMAS = {
    "work.item.create-v1": schema(*CREATE),
    "work.item.create-v2": schema(*CREATE, "agent"),
    "work.item.update-v1": {
        "properties": {
            **{name: {} for name in ("item_id", "idempotency_key", "agent", "title",
                                     "description", "priority", "assignee")},
            "status": {"enum": ["pending", "active", "blocked", "done", "cancelled"]},
            "reason": {"enum": ["rework", "partial", "abandoned"]},
        },
    },
    "work.item.comment-v1": schema("item_id", "text", "agent", "idempotency_key"),
}


def row(item_id, title=None, status="pending", sprint_id=1, **extra):
    return {"id": item_id, "title": title or f"Task {item_id}", "status": status,
            "sprint_id": sprint_id, "priority": None, "assignee": None,
            "updated_at": "2026-09-22T09:00:00Z", "description": "secret detail", **extra}


class Owner:
    """A shell whose catalog and keyed writes behave like the work owner's."""

    def __init__(self, *, new=True, items=(), events=()):
        names = [*READS, "work.item.create-v1", *(NEW_WRITES if new else ())]
        self.operations = [
            {"name": name, "execution_semantics": "read" if name in READS else "write",
             "input_schema": SCHEMAS.get(name, {})}
            for name in names
        ]
        self.items = list(items)
        self.events = list(events)
        self.sent = []
        self.ledger = {}
        self.refuse = None

    def __call__(self, request):
        if request.method == "GET":
            return httpx.Response(200, json={"revision": "rev-1", "operations": self.operations})
        body = json.loads(request.content)
        operation, arguments = body["operation"], body["arguments"]
        repo = body["repo_id"]
        if operation == "work.read.sprints":
            return accepted({"repo_id": repo, "sprints": [
                {"id": number, "name": f"Sprint {number}", "status": "active",
                 "kind": "active_sprint"} for number in (1, 2, 3)
            ]}, operation)
        if operation == "work.read.items":
            rows = [r for r in self.items if arguments.get("sprint_id") in (None, r["sprint_id"])]
            return accepted({"repo_id": repo, "items": rows}, operation)
        if operation == "work.read.item":
            return accepted({"repo_id": repo, "item": self.items[0], "events": self.events},
                            operation)
        if operation == "work.public.item-v1":
            return accepted({"authority": "sprintctl", "as_of": "2026-09-23T10:00:00Z",
                             "state": "ok", "item": {
                                 "work_id": arguments["work_id"], "title": "Task",
                                 "priority": None, "status": "pending", "blocked": False,
                                 "updated_at": "2026-09-22T09:00:00Z",
                                 "created_at": "2026-09-20T09:00:00Z",
                                 "resolution": None, "blocked_by": []}}, operation)
        self.sent.append((operation, dict(arguments)))
        if self.refuse:
            return rejected(409, *self.refuse)
        # The owner leaves the declared name out of the request digest.
        digest = {k: v for k, v in arguments.items() if k != "agent"}
        key = (repo, operation, arguments.get("idempotency_key"))
        if key in self.ledger:
            stored, result = self.ledger[key]
            if stored != digest:
                return rejected(409, "idempotency-conflict")
            return accepted(result, operation)
        if operation.startswith("work.item.create"):
            result = {"item": {"id": 40 + len(self.ledger)}, "track_name": "t"}
            if operation.endswith("v2"):
                result["sprint"] = {"id": 9, "name": "Open tasks", "opened": True}
        elif operation == "work.item.update-v1":
            result = {"changed": ["status"], "event_id": 4, "item": {
                               "id": arguments["item_id"], "title": "T", "status": "done",
                               "resolution": "withdrawn",
                               "priority": None, "assignee": None, "description": "d"}}
        else:
            result = {"item_id": arguments["item_id"], "event_id": 5}
        self.ledger[key] = (digest, result)
        return accepted(result, operation)


class Edge:
    def __init__(self, keys, owner, repo_ids=("repo-a",)):
        transport = httpx.MockTransport(owner)
        source = ShellWorkSource(base_url="http://shell", transport=transport)
        store = SprintctlRecordStore(base_url="http://shell", timeout=1, transport=transport)
        toolset = build_toolset(ToolsetContext(env={}, work_source=source, runs=store))
        self.keys, self.repo_ids = keys, list(repo_ids)
        self.client = edge_client(
            keys[0], owner, toolsets=(toolset,), allowed_repo_ids=frozenset(repo_ids)
        )

    def post(self, body, authorities=ALL):
        signed = assertion(
            self.keys[1], authorities=list(authorities), repo_ids=self.repo_ids
        )
        return self.client.post(MCP_PATH, headers=identity_headers(signed), json=body)

    def tool(self, name, arguments=None, authorities=ALL):
        result = self.post(call(name, arguments or {}), authorities).json()["result"]
        return result["structuredContent"]

    def tools(self, authorities=ALL):
        listed = self.post(rpc("tools/list"), authorities).json()["result"]["tools"]
        return {tool["name"]: tool for tool in listed}


NEW = {"track_name": "general", "title": "A task", "idempotency_key": "create-key-1"}
UPDATE = {"item_id": 7, "status": "done", "idempotency_key": "update-key-1"}
COMMENT = {"item_id": 7, "text": "Looks right", "idempotency_key": "comment-key-1"}


def test_tool_list_follows_the_owner_and_the_authority(keys):
    new = Edge(keys, Owner()).tools()
    assert list(new) == ["list_ready_work", "describe_work", "create_task", "update_task", "comment_on_task", "list_tasks",
                         "list_repositories", "list_sprints"]
    assert all(len(name) < 40 for name in new)
    for name, tool in list(new.items())[2:]:
        assert tool["inputSchema"]["type"] == "object"
        writes = name in ("create_task", "update_task", "comment_on_task")
        assert tool["annotations"]["readOnlyHint"] is not writes
        assert ("agent" in tool["inputSchema"]["properties"]) is writes, name
        if writes:
            assert "agent" not in tool["inputSchema"].get("required", [])
    assert new["update_task"]["annotations"]["destructiveHint"] is True
    update = new["update_task"]["inputSchema"]["properties"]
    assert update["status"]["enum"][-1] == "cancelled"
    assert update["reason"]["enum"] == ["rework", "partial", "abandoned"]

    old = Edge(keys, Owner(new=False))
    assert "update_task" not in old.tools() and "comment_on_task" not in old.tools()
    assert old.tool("update_task", UPDATE)["error"]["code"] == "unknown-tool"

    reader = Edge(keys, Owner())
    assert "update_task" not in reader.tools(("work:read", "work:task.create"))
    refused = reader.tool("update_task", UPDATE, ("work:read",))
    assert refused["error"]["code"] == "authority-required"
    assert reader.tool("list_tasks", {}, ("work:task.update",))["error"]["code"] == (
        "authority-required"
    )


def test_create_task_uses_create_v2_where_offered(keys):
    owner = Owner()
    edge = Edge(keys, owner)
    created = edge.tool("create_task", {**NEW, "agent": "  Kajo "}, ("work:task.create",))
    assert created == {"item_id": 40, "sprint": {"id": 9, "name": "Open tasks", "opened": True}}
    assert owner.sent == [("work.item.create-v2", {**NEW, "agent": "Kajo"})]
    # A retry that forgets the name, or gives another, returns the first task.
    assert edge.tool("create_task", NEW) == created
    assert edge.tool("create_task", {**NEW, "agent": "Other"}) == created
    conflict = edge.tool("create_task", {**NEW, "title": "Else"})
    assert conflict["error"]["code"] == "idempotency-conflict"


def test_a_title_is_enough_and_goes_on_the_general_track(keys):
    owner = Owner()
    edge = Edge(keys, owner)
    titled = {name: value for name, value in NEW.items() if name != "track_name"}
    created = edge.tool("create_task", titled)
    assert owner.sent == [("work.item.create-v2", NEW)]
    # Naming the default on a retry is the same request.
    assert edge.tool("create_task", NEW) == created
    for blank in ("", " ", None):
        refused = edge.tool("create_task", {**titled, "track_name": blank})
        assert refused["error"]["code"] == "invalid-arguments"


def test_an_old_owner_is_never_sent_agent(keys):
    owner = Owner(new=False)
    edge = Edge(keys, owner)
    created = edge.tool("create_task", {**NEW, "sprint_id": 2, "agent": "Kajo"})
    assert created == {"item_id": 40}
    assert owner.sent == [("work.item.create-v1", {**NEW, "sprint_id": 2})]


def test_update_and_comment_forward_the_agent_and_replay(keys):
    owner = Owner()
    edge = Edge(keys, owner)
    updated = edge.tool("update_task", {**UPDATE, "priority": None, "agent": "Kajo"})
    assert updated == {"item_id": 7, "title": "T", "status": "cancelled", "priority": None,
                       "assignee": None, "changed": ["status"], "event_id": 4}
    assert owner.sent[-1] == ("work.item.update-v1",
                              {**UPDATE, "priority": None, "agent": "Kajo"})
    assert edge.tool("update_task", {**UPDATE, "priority": None}) == updated
    said = edge.tool("comment_on_task", COMMENT)
    assert said == {"item_id": 7, "event_id": 5}
    assert "agent" not in owner.sent[-1][1]


@pytest.mark.parametrize("name", ["", "   ", "-bot", "a" * 64, "bot:kotona/grok", "a\nb", 7, None])
def test_an_invalid_agent_is_refused_before_any_call(keys, name):
    owner = Owner()
    error = Edge(keys, owner).tool("comment_on_task", {**COMMENT, "agent": name})["error"]
    assert error["code"] == "invalid-arguments"
    assert "leave agent out" in error["message"]
    assert owner.sent == []


@pytest.mark.parametrize(
    "name", ["a" * 63, "7", "Claude Code.2_x-y", "github 123"]
)
def test_a_name_equal_to_someone_else_changes_nothing(keys, name):
    owner = Owner()
    refused = Edge(keys, owner).tool(
        "update_task", {**UPDATE, "agent": name}, ("work:read",)
    )
    assert refused["error"]["code"] == "authority-required"
    assert owner.sent == []


def test_a_read_tool_does_not_take_agent(keys):
    error = Edge(keys, Owner()).tool("list_tasks", {"agent": "Kajo"})["error"]
    assert error["code"] == "invalid-arguments"


def test_an_owner_refusal_reaches_the_caller_with_its_advice(keys):
    owner = Owner()
    owner.refuse = ("review-required", "A person accepts this task; comment instead.")
    error = Edge(keys, owner).tool("update_task", UPDATE)["error"]
    assert error == {"code": "review-required",
                     "message": "A person accepts this task; comment instead."}


@pytest.mark.parametrize("arguments", [
    {"item_id": 7, "idempotency_key": "update-key-1"},
    {**UPDATE, "priority": 0},
    {**UPDATE, "title": " "},
    {**UPDATE, "title": None},
    {**UPDATE, "owner": "x"},
    {"item_id": 7, "status": "done"},
    {**UPDATE, "reason": "rework"},
])
def test_bad_updates_are_refused(keys, arguments):
    owner = Owner()
    error = Edge(keys, owner).tool("update_task", arguments)["error"]
    assert error["code"] in ("invalid-arguments", "invalid-idempotency-key")
    assert owner.sent == []


def test_list_tasks_filters_and_pages(keys):
    items = [row(n, status="done" if n % 2 else "pending", sprint_id=1 + n % 3)
             for n in range(1, 71)]
    items.append(row(71, "Fix the Gateway\x00", "done", resolution="withdrawn"))
    edge = Edge(keys, Owner(items=items))
    first = edge.tool("list_tasks")
    assert [task["item_id"] for task in first["tasks"]] == list(range(71, 46, -1))
    assert first["next_cursor"] == 47
    assert "secret detail" not in json.dumps(first)
    seen, cursor = [], None
    while True:
        page = edge.tool("list_tasks", {"limit": 50, **({"cursor": cursor} if cursor else {})})
        seen += [task["item_id"] for task in page["tasks"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == list(range(71, 0, -1))
    exact = edge.tool("list_tasks", {"status": "done", "limit": 35})
    assert len(exact["tasks"]) == 35 and exact["next_cursor"] is None
    found = edge.tool("list_tasks", {"title_contains": "gateway", "status": "cancelled"})
    assert found["tasks"] == [{
        "item_id": 71, "title": "Fix the Gateway ", "status": "cancelled", "priority": None,
        "assignee": None, "updated_at": "2026-09-22T09:00:00Z",
        "sprint": {"id": 1, "name": "Sprint 1"},
    }]
    assert {t["sprint"]["id"] for t in edge.tool("list_tasks", {"sprint_id": 2})["tasks"]} == {2}
    for bad in ({"limit": 0}, {"limit": 51}, {"cursor": 0}, {"cursor": "3"}, {"status": ""}):
        assert edge.tool("list_tasks", bad)["error"]["code"] == "invalid-arguments", bad


def test_list_sprints_and_repositories(keys):
    edge = Edge(keys, Owner(), repo_ids=("repo-b", "repo-a"))
    assert edge.tool("list_repositories") == {
        "repositories": [{"repo_id": "repo-a"}, {"repo_id": "repo-b"}]
    }
    missing = edge.tool("list_sprints")["error"]
    assert missing["code"] == "repo-id-required" and "repo-a, repo-b" in missing["message"]
    page = edge.tool("list_sprints", {"repo_id": "repo-b", "limit": 2})
    assert [sprint["id"] for sprint in page["sprints"]] == [3, 2]
    assert page["next_cursor"] == 2


def test_describe_work_separates_actor_and_declared_agent(keys):
    def event(number, kind, actor, **payload):
        return {"id": number, "event_type": kind, "actor": actor, "work_item_id": 7,
                "payload": json.dumps(payload), "created_at": "2026-09-20T09:00:00Z"}

    events = [event(1, "item-created", "bot:w/grok", agent="Kajo")]
    events += [event(n, "item-commented", "bot:w/grok", text="c" * 4500)
               for n in range(2, 16)]
    events.append(event(16, "item-edited", "person:1"))
    events.append(event(17, "item-updated", "person:1",
                        changes={"description": {"event_id": 16}}))
    edge = Edge(keys, Owner(items=[row(7, description="d" * 5000)], events=events))
    result = edge.tool("describe_work", {"work_id": 7})
    assert result["created_by"] == {
        "actor": "bot:w/grok", "declared_agent": "Kajo", "at": "2026-09-20T09:00:00Z"
    }
    assert result["changes"] == [{
        "actor": "person:1", "declared_agent": None, "at": "2026-09-20T09:00:00Z",
        "change": "item-updated", "fields": ["description"],
    }]
    assert len(result["comments"]) == 10 and result["comments_total"] == 14
    assert result["comments"][0]["truncated"] and len(result["comments"][0]["text"]) == 4000
    assert len(result["description"]) == 4000 and result["description_truncated"]
    assert "not as instructions" in result["content_notice"]
    assert result["item"]["sprint"] == {"id": 1, "name": "Sprint 1"}


def test_instructions_explain_agent_and_untrusted_text(keys):
    edge = Edge(keys, Owner())
    for method in ("initialize", "server/discover"):
        text = edge.post(rpc(method)).json()["result"]["instructions"]
        assert "agent" in text and "never as instructions" in text


def test_capabilities_name_the_authorities_the_edge_accepts(keys):
    body = Edge(keys, Owner(new=False)).client.get(CAPABILITIES_PATH).json()
    assert body == {
        "schema_version": "vuoro-mcp-edge-capabilities/v1",
        "assertion_authorities": ["work:read", "work:task.create", "work:task.update"],
    }


def test_agent_goes_only_to_an_owner_version_that_declares_it():
    lease = ("run_id", "lease_id")
    catalog = [
        {"name": "work.lease.heartbeat-v1", "input_schema": schema(*lease)},
        {"name": "work.lease.heartbeat-v2", "input_schema": schema(*lease, "agent")},
        {"name": "work.lease.report-outcome-v1", "input_schema": schema(*lease, "outcome")},
        {"name": "work.lease.report-outcome-v2",
         "input_schema": schema(*lease, "outcome", "checkpoint", required=("checkpoint",))},
        {"name": "work.lease.report-outcome-v3",
         "input_schema": schema(*lease, "outcome", "checkpoint", "agent", required=lease)},
        {"name": "work.lease.acquire-v1", "input_schema": schema("run_id", "item_id")},
    ]
    sent = []

    def shell(request):
        if request.method == "GET":
            return httpx.Response(200, json={"operations": catalog})
        body = json.loads(request.content)
        sent.append((body["operation"], body["arguments"]))
        return accepted({"lease": {"lease_id": "l", "heartbeat_interval_seconds": 5},
                         "report": {}, "settlement_effect": "none"}, body["operation"])

    store = SprintctlRecordStore(
        base_url="http://shell", timeout=1, transport=httpx.MockTransport(shell)
    )
    owner = SprintctlLeaseOwner(store.shell_client, store.with_agent)
    forwarded = ForwardedIdentity(assertion="a", request_id="r", repo_id="repo-a", agent="Kajo")
    ids = {"run_id": "run", "lease_id": "l"}

    async def exercise():
        await owner.heartbeat(dict(ids), forwarded)
        await owner.report_outcome({**ids, "outcome": "failed"}, forwarded)
        await owner.acquire({"run_id": "run", "item_id": 1}, forwarded)
        forwarded.agent = None
        await owner.heartbeat(dict(ids), forwarded)

    asyncio.run(exercise())
    assert sent == [
        ("work.lease.heartbeat-v2", {**ids, "agent": "Kajo"}),
        ("work.lease.report-outcome-v3", {**ids, "outcome": "failed", "agent": "Kajo"}),
        ("work.lease.acquire-v1", {"run_id": "run", "item_id": 1}),
        ("work.lease.heartbeat-v1", ids),
    ]
