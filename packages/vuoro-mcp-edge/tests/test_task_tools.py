"""Task creation is opt-in and uses the owner operation and ledger."""

import json
import os

import httpx
import pytest

from authority_pg_binding import connect
from edge_support import (
    REQUEST_ID,
    FakeShell,
    accepted,
    assertion,
    call,
    edge_client,
    identity_headers,
    rejected,
    rpc,
)
from vuoro_mcp_edge import claim_tools, record_tools
from vuoro_mcp_edge.record_tools import SprintctlRecordStore
from vuoro_mcp_edge.server import MCP_PATH
from vuoro_mcp_edge.task_tools import OPERATION, OPERATION_V2, build_toolset
from vuoro_mcp_edge.toolsets import ToolsetContext
from vuoro_mcp_edge.work_source import ShellWorkSource

ARGS = {
    "sprint_id": 17,
    "track_name": "release",
    "title": "Review acceptance evidence",
    "idempotency_key": "create-task-17",
}


@pytest.mark.parametrize(
    ("advertised", "authorities", "expected"),
    [
        (False, ["work:task.create"], "unknown-tool"),
        (True, ["work:read"], "authority-required"),
        (True, ["work:task.create"], None),
    ],
)
def test_task_creation_requires_owner_capability_and_narrow_authority(
    keys, advertised, authorities, expected
):
    writes = []

    def shell(request):
        if request.method == "GET":
            return httpx.Response(200, json={
                "operations": [{"name": OPERATION}] if advertised else [],
            })
        writes.append((json.loads(request.content), request.headers))
        return httpx.Response(200, json={"status": "accepted", "result": {
            "item": {"id": 42}, "track_name": "release",
        }})

    store = SprintctlRecordStore(
        base_url="http://shell", timeout=1, transport=httpx.MockTransport(shell)
    )
    toolset = build_toolset(ToolsetContext(env={}, work_source=None, runs=store))
    client = edge_client(
        keys[0], FakeShell(), toolsets=(toolset,),
        allowed_repo_ids=frozenset({"repo-a", "repo-b"}),
    )

    def post(body, repo_ids=("repo-a",)):
        signed = assertion(keys[1], authorities=authorities, repo_ids=list(repo_ids))
        return client.post(MCP_PATH, headers=identity_headers(signed), json=body).json()

    tools = post(rpc("tools/list"))["result"]["tools"]
    assert ("create_task" in [tool["name"] for tool in tools]) is (expected is None)
    result = post(call("create_task", ARGS))
    if expected is not None:
        error = result.get("result", {}).get("structuredContent", {}).get("error", {})
        assert error.get("code") == expected
        assert writes == []
        return

    assert result["result"]["structuredContent"] == {"item_id": 42}
    assert post(call("create_task", ARGS))["result"]["structuredContent"] == {"item_id": 42}
    assert len(writes) == 2
    for envelope, headers in writes:
        assert envelope["operation"] == OPERATION
        assert envelope["repo_id"] == "repo-a"
        assert envelope["arguments"] == ARGS
        assert envelope["idempotency_key"] == ARGS["idempotency_key"]
        assert "X-Vuoro-Identity" in headers

    invalid = post(call("create_task", {**ARGS, "repo_id": "other"}))
    assert invalid["result"]["structuredContent"]["error"]["code"] == "repo-not-authorized"
    assert len(writes) == 2

    multiple = ("repo-a", "repo-b")
    unspecified = post(call("create_task", ARGS), multiple)
    assert unspecified["result"]["structuredContent"]["error"]["code"] == "repo-id-required"
    assert len(writes) == 2
    selected = post(call("create_task", {**ARGS, "repo_id": "repo-b"}), multiple)
    assert selected["result"]["structuredContent"] == {"item_id": 42}
    assert writes[-1][0]["repo_id"] == "repo-b"
    assert writes[-1][0]["arguments"] == ARGS


class CreateV1Store(SprintctlRecordStore):
    """A store that sees a `create-v1` owner, whatever the installed one offers."""

    async def operation_available(self, operation):
        return operation != OPERATION_V2 and await super().operation_available(operation)


def _composed_edge(keys, owner, repo_ids, store_class=CreateV1Store, builders=(build_toolset,)):
    """The edge over the real runtime shell and Sprintctl's PostgreSQL owner."""

    import secrets

    from edge_support import ENVIRONMENT, resolver
    from sprintctl import pg
    from sprintctl.application import WorkApplication
    from sprintctl.vuoro_adapter import register_work_catalog
    from vuoro_mcp_edge.edge_proof_auth import EdgeProofAuth
    from vuoro_mcp_edge.server import create_edge_app
    from vuoro_service.app import ServiceSettings, create_app
    from vuoro_service.catalog import CatalogRegistry
    from vuoro_service.edge_proof import EdgeProofVerifier

    pg.require_compatible_schema(owner)
    registry = CatalogRegistry()
    register_work_catalog(registry, WorkApplication.postgres(owner))
    proof_key = secrets.token_bytes(32)
    shell = create_app(
        settings=ServiceSettings(
            environment_name=ENVIRONMENT,
            environment_class="development", compatibility_state="compatible",
        ),
        registry=registry,
        identity_resolver=resolver(
            keys[0], allowed_repo_ids=repo_ids, edge_proofs=EdgeProofVerifier(proof_key),
        ),
    )
    transport = httpx.ASGITransport(app=shell)
    auth = EdgeProofAuth(proof_key)
    source = ShellWorkSource(base_url="http://shell", transport=transport, auth=auth)
    store = store_class(
        base_url="http://shell", timeout=5, transport=transport, auth=auth
    )
    context = ToolsetContext(env={}, work_source=source, runs=store)
    edge = create_edge_app(
        identity_resolver=resolver(keys[0], allowed_repo_ids=repo_ids),
        work_source=source, toolsets=tuple(build(context) for build in builders),
    )
    return edge, shell, (store, source)


@pytest.mark.skipif(
    not os.environ.get("VUORO_AUTHORITY_TEST_PG_URL"),
    reason="disposable Sprintctl owner required",
)
def test_mcp_create_and_http_retry_share_the_owner_receipt(keys):
    import asyncio

    from sprintctl import pg

    owner = connect(os.environ["VUORO_AUTHORITY_TEST_PG_URL"])
    try:
        sprint = pg.create_sprint(
            owner, "Task retry", "Verify one durable task", "2026-01-01", "2026-12-31", "active"
        )
        repo = owner.repo_id
        repo_ids = frozenset({repo, "another-repository"})
        edge, shell, (store, source) = _composed_edge(keys, owner, repo_ids)
        transport = httpx.ASGITransport(app=shell)

        def headers():
            return identity_headers(assertion(
                keys[1], authorities=["work:task.create"], repo_ids=sorted(repo_ids),
            ))

        async def exercise():
            args = {**ARGS, "sprint_id": sprint, "require_review": True}
            try:
                async with httpx.AsyncClient(
                    base_url="http://edge", transport=httpx.ASGITransport(app=edge),
                ) as client:
                    rpc_result = await client.post(
                        MCP_PATH, json=call("create_task", dict(args, repo_id=repo)),
                        headers=headers(),
                    )
                    result = rpc_result.json()["result"]["structuredContent"]
                    assert isinstance(result.get("item_id"), int), rpc_result.text
                async with httpx.AsyncClient(
                    base_url="http://shell", transport=transport,
                    headers={"X-Vuoro-Client-Protocol": "1"},
                ) as api:
                    envelope = {
                        "schema_version": "invocation/v1", "request_id": REQUEST_ID,
                        "operation": OPERATION, "repo_id": repo,
                        "idempotency_key": args["idempotency_key"],
                        "arguments": dict(args, description=None, priority=None),
                    }
                    replay = await api.post("/api/invoke/v1", json=envelope, headers=headers())
                    assert replay.status_code == 200, replay.text
                    assert replay.json()["result"]["item"]["id"] == result["item_id"]
                    assert replay.json()["result"]["review_release_digest"] == result["review_release_digest"]
                    release = pg.current_release(owner, result["item_id"])
                    assert release["release_digest"] == result["review_release_digest"]
                    assert release["acceptance_contract"]["review_protocol"] == "browser-outcome-v1"
                    envelope["arguments"]["title"] = "A different task"
                    conflict = await api.post("/api/invoke/v1", json=envelope, headers=headers())
                    assert conflict.status_code == 409, conflict.text
                    assert conflict.json()["error"]["code"] == "idempotency-conflict"
                assert [row["id"] for row in pg.list_work_items(owner, sprint_id=sprint)] == [
                    result["item_id"]
                ]
            finally:
                await store.aclose()
                await source.aclose()

        asyncio.run(exercise())
    finally:
        owner.conn.close()


def _sprint(sprint_id, name, status="active", kind="active_sprint"):
    return {"id": sprint_id, "name": name, "status": status, "kind": kind, "end_date": None}


class SprintOwner:
    """A shell with sprint reads and the owner's keyed-create ledger rule."""

    def __init__(self, *sprints):
        self.sprints = list(sprints)
        self.ledger = {}
        self.created = []

    def __call__(self, request):
        if request.method == "GET":
            return httpx.Response(200, json={"revision": "rev-1", "operations": [
                {"name": name, "execution_semantics": "read"}
                for name in ("work.public.list-v1", "work.public.item-v1", "work.read.sprints")
            ] + [{"name": OPERATION}]})
        body = json.loads(request.content)
        arguments = body["arguments"]
        if body["operation"] == "work.read.sprints":
            return accepted({"repo_id": body["repo_id"], "sprints": self.sprints},
                            "work.read.sprints")
        key = (body["repo_id"], arguments["idempotency_key"])
        if key in self.ledger:
            stored, item_id = self.ledger[key]
            if stored != arguments:
                return rejected(409, "idempotency-conflict")
        elif arguments["sprint_id"] not in {row["id"] for row in self.sprints}:
            return rejected(404, "sprint-not-found")
        else:
            self.created.append(arguments)
            item_id = 40 + len(self.created)
            self.ledger[key] = (arguments, item_id)
        return accepted({"item": {"id": item_id}, "track_name": "release"}, OPERATION)


def _sprint_client(keys, owner):
    transport = httpx.MockTransport(owner)
    source = ShellWorkSource(base_url="http://shell", transport=transport)
    store = SprintctlRecordStore(base_url="http://shell", timeout=1, transport=transport)
    toolset = build_toolset(ToolsetContext(env={}, work_source=source, runs=store))
    client = edge_client(keys[0], source, toolsets=(toolset,))

    def create(*, authorities=("work:read", "work:task.create"), **changes):
        arguments = {name: value for name, value in ARGS.items() if name != "sprint_id"}
        signed = assertion(keys[1], authorities=list(authorities))
        return client.post(
            MCP_PATH, headers=identity_headers(signed),
            json=call("create_task", {**arguments, **changes}),
        ).json()["result"]["structuredContent"]

    return create


def test_omitted_sprint_is_the_one_active_sprint_and_retries_survive_a_change(keys):
    owner = SprintOwner(
        _sprint(1, "Old", "closed"), _sprint(2, "Now"), _sprint(3, "Later", "planned"),
        _sprint(4, "Someday", kind="backlog"),
    )
    create = _sprint_client(keys, owner)
    first = create()
    assert first == {"item_id": 41, "sprint": {"id": 2, "name": "Now"}}

    for statuses in (("closed", "active"), ("active", "active"), ("closed", "closed")):
        owner.sprints[1]["status"], owner.sprints[2]["status"] = statuses
        assert create() == first, statuses
        assert create(title="Different")["error"]["code"] in (
            "idempotency-conflict", "sprint-id-required",
        ), statuses
    assert len(owner.created) == 1


@pytest.mark.parametrize(
    ("sprints", "choices", "absent"),
    [
        ((_sprint(1, "Alpha"), _sprint(2, "Beta"), _sprint(3, "Gamma", "planned")),
         ('1 "Alpha"', '2 "Beta"'), ("Gamma",)),
        ((_sprint(1, "Done", "closed"), _sprint(3, "Next", "planned"),
          _sprint(5, "Pile", kind="backlog")),
         ("no active sprint", '3 "Next"', '5 "Pile"'), ("Done",)),
        ((), ("no active sprint", "has to be created"), ()),
    ],
)
def test_without_exactly_one_active_sprint_nothing_is_created(keys, sprints, choices, absent):
    owner = SprintOwner(*sprints)
    error = _sprint_client(keys, owner)()["error"]
    assert error["code"] == "sprint-id-required"
    for text in choices:
        assert text in error["message"]
    for text in absent:
        assert text not in error["message"]
    assert owner.created == []


def test_a_caller_without_work_read_is_shown_no_sprint(keys):
    owner = SprintOwner(_sprint(1, "Alpha"))
    create = _sprint_client(keys, owner)
    error = create(authorities=("work:task.create",))["error"]
    assert error["code"] == "sprint-id-required"
    assert "Alpha" not in error["message"]
    assert owner.created == []


@pytest.mark.skipif(
    not os.environ.get("VUORO_AUTHORITY_TEST_PG_URL"),
    reason="disposable Sprintctl owner required",
)
def test_a_new_client_creates_and_finds_a_task_on_the_real_owner(keys):
    """Only the tool list to go on: no sprint id, two repositories."""

    import asyncio

    from sprintctl import pg

    url = os.environ["VUORO_AUTHORITY_TEST_PG_URL"]
    owner = connect(url)
    hidden = connect(url)
    try:
        def sprint(store, name, status):
            return pg.create_sprint(store, name, "", "2026-01-01", "2026-01-31", status)

        first = sprint(owner, "First", "planned")
        sprint(hidden, "Hidden elsewhere", "active")
        repo = owner.repo_id
        edge, _shell, closers = _composed_edge(
            keys, owner, frozenset({repo, "another-repository"})
        )

        async def exercise():
            async with httpx.AsyncClient(
                base_url="http://edge", transport=httpx.ASGITransport(app=edge),
            ) as client:
                async def send(body, repo_ids=(repo,)):
                    signed = assertion(
                        keys[1], authorities=["work:read", "work:task.create"],
                        repo_ids=sorted(repo_ids),
                    )
                    response = await client.post(
                        MCP_PATH, json=body, headers=identity_headers(signed)
                    )
                    return response.json()["result"]

                async def tool(name, arguments, repo_ids=(repo,)):
                    return (await send(call(name, arguments), repo_ids))["structuredContent"]

                tools = {row["name"]: row for row in (await send(rpc("tools/list")))["tools"]}
                schema = tools["create_task"]["inputSchema"]
                assert "sprint_id" not in schema["required"]
                new = {name: "general" for name in schema["required"]}
                new["idempotency_key"] = "new-client-1"

                both = (repo, "another-repository")
                unselected = (await tool("create_task", new, both))["error"]
                assert unselected["code"] == "repo-id-required"
                assert repo in unselected["message"]

                refused = (await tool("create_task", new))["error"]
                assert refused["code"] == "sprint-id-required"
                assert f'{first} "First"' in refused["message"]
                assert "Hidden" not in refused["message"]
                assert pg.list_work_items(owner) == []

                # Dates are not consulted: status alone makes a sprint active.
                second = sprint(owner, "Second", "active")
                created = await tool("create_task", new)
                assert created["sprint"] == {"id": second, "name": "Second"}, created
                item_id = created["item_id"]

                listed = (await tool("list_ready_work", {}))["items"]
                assert [(row["work_id"], row["sprint"]) for row in listed] == [
                    (item_id, created["sprint"])
                ]
                described = (await tool("describe_work", {"work_id": item_id}))["item"]
                assert described["sprint"] == created["sprint"]

                third = sprint(owner, "Third", "active")
                assert await tool("create_task", new) == created
                several = (await tool("create_task", dict(new, idempotency_key="new-client-2")))
                assert f'{second} "Second"' in several["error"]["message"]
                assert f'{third} "Third"' in several["error"]["message"]
                pg.set_sprint_status(owner, second, "closed")
                assert await tool("create_task", new) == created
                pg.set_sprint_status(owner, third, "closed")
                assert await tool("create_task", new) == created
                different = await tool("create_task", dict(new, title="Another"))
                assert different["error"]["code"] in (
                    "idempotency-conflict", "sprint-id-required",
                )
                assert [row["id"] for row in pg.list_work_items(owner)] == [item_id]

                # An unauthorized repository: the same refusal whether it exists.
                refusals = [
                    await tool("create_task", dict(new, repo_id=other))
                    for other in (hidden.repo_id, "no-such-repository")
                ]
                assert refusals[0] == refusals[1]
                assert refusals[0]["error"]["code"] == "repo-not-authorized"

        async def run():
            try:
                await exercise()
            finally:
                for closer in closers:
                    await closer.aclose()

        asyncio.run(run())
    finally:
        owner.conn.close()
        hidden.conn.close()


@pytest.mark.skipif(
    not os.environ.get("VUORO_AUTHORITY_TEST_PG_URL"),
    reason="disposable Sprintctl owner required",
)
@pytest.mark.parametrize("total", [8, 30])
def test_retries_with_many_sprints_stay_within_the_shell_call_cap(keys, total):
    """The real shell refuses the eighth call of one assertion."""

    import asyncio

    from sprintctl import pg

    owner = connect(os.environ["VUORO_AUTHORITY_TEST_PG_URL"])
    try:
        def sprint(name, status, end="2026-01-31"):
            return pg.create_sprint(owner, name, "", "2026-01-01", end, status)

        repo = owner.repo_id
        edge, _shell, closers = _composed_edge(keys, owner, frozenset({repo}))
        original = sprint("Original", "active")

        async def exercise():
            async with httpx.AsyncClient(
                base_url="http://edge", transport=httpx.ASGITransport(app=edge),
            ) as client:
                async def create(**changes):
                    arguments = {k: v for k, v in ARGS.items() if k != "sprint_id"}
                    signed = assertion(
                        keys[1], authorities=["work:read", "work:task.create"],
                        repo_ids=[repo],
                    )
                    response = await client.post(
                        MCP_PATH, headers=identity_headers(signed),
                        json=call("create_task", {**arguments, **changes}),
                    )
                    return response.json()["result"]["structuredContent"]

                first = await create()
                assert first["sprint"]["id"] == original, first
                for number in range(total - 2):
                    sprint(f"Planned {number}", "planned")
                pg.set_sprint_status(owner, original, "closed")
                following = sprint("Next", "active")

                assert await create() == first
                conflict = (await create(title="Other content"))["error"]
                assert conflict["code"] == "idempotency-conflict", conflict
                assert "already been used" in conflict["message"]

                # The task's sprint is no longer among those tried.
                for number in range(5):
                    later = sprint(f"Later {number}", "planned", "2026-12-31")
                    pg.set_sprint_status(owner, later, "active")
                    pg.set_sprint_status(owner, later, "closed")
                assert await create() == {"error": conflict}
                assert [row["sprint_id"] for row in pg.list_work_items(owner)] == [original]
                assert following != original

        async def run():
            try:
                await exercise()
            finally:
                for closer in closers:
                    await closer.aclose()

        asyncio.run(run())
    finally:
        owner.conn.close()


@pytest.mark.skipif(
    not os.environ.get("VUORO_AUTHORITY_TEST_PG_URL"),
    reason="disposable Sprintctl owner required",
)
def test_a_bot_manages_a_task_on_an_owner_with_the_task_operations(keys):
    import asyncio

    pytest.importorskip("sprintctl")
    from sprintctl import vuoro_adapter

    offered = {contract.name for contract in vuoro_adapter.WORK_OPERATION_CONTRACTS}
    if OPERATION_V2 not in offered:
        pytest.skip("the installed Sprintctl has no task operations")
    owner = connect(os.environ["VUORO_AUTHORITY_TEST_PG_URL"])
    try:
        repo = owner.repo_id
        edge, _shell, closers = _composed_edge(
            keys, owner, frozenset({repo}), store_class=SprintctlRecordStore
        )

        async def exercise():
            async with httpx.AsyncClient(
                base_url="http://edge", transport=httpx.ASGITransport(app=edge),
            ) as client:
                async def tool(name, arguments):
                    signed = assertion(keys[1], authorities=[
                        "work:read", "work:task.create", "work:task.update",
                    ], repo_ids=[repo])
                    response = await client.post(
                        MCP_PATH, json=call(name, arguments), headers=identity_headers(signed)
                    )
                    return response.json()["result"]["structuredContent"]

                new = {"track_name": "general", "title": "First", "idempotency_key": "v2-create-1"}
                made = await tool("create_task", {**new, "agent": "Kajo"})
                assert made["sprint"]["opened"] is True, made
                assert await tool("create_task", new) == made
                item_id = made["item_id"]
                said = {"item_id": item_id, "text": "Looks right", "idempotency_key": "v2-say-01"}
                first = await tool("comment_on_task", {**said, "agent": "Bo"})
                assert await tool("comment_on_task", said) == first
                updated = await tool("update_task", {
                    "item_id": item_id, "status": "cancelled", "idempotency_key": "v2-change-1",
                })
                assert updated["status"] == "cancelled", updated
                listed = await tool("list_tasks", {"status": "cancelled"})
                assert [task["item_id"] for task in listed["tasks"]] == [item_id]
                seen = await tool("describe_work", {"work_id": item_id})
                assert seen["created_by"]["declared_agent"] == "Kajo"
                assert [row["declared_agent"] for row in seen["comments"]] == ["Bo"]
                assert seen["changes"][-1]["declared_agent"] is None

        async def run():
            try:
                await exercise()
            finally:
                for closer in closers:
                    await closer.aclose()

        asyncio.run(run())
    finally:
        owner.conn.close()


@pytest.mark.skipif(
    not os.environ.get("VUORO_AUTHORITY_TEST_PG_URL"),
    reason="disposable Sprintctl owner required",
)
def test_two_bots_on_one_connection_stay_apart_in_the_history(keys):
    """One principal, two declared names and one call without a name."""

    import asyncio

    pytest.importorskip("sprintctl")
    from sprintctl import pg, vuoro_adapter

    if OPERATION_V2 not in {row.name for row in vuoro_adapter.WORK_OPERATION_CONTRACTS}:
        pytest.skip("the installed Sprintctl has no task operations")
    owner = connect(os.environ["VUORO_AUTHORITY_TEST_PG_URL"])
    try:
        repo = owner.repo_id
        builders = (record_tools.build_toolset, claim_tools.build_toolset, build_toolset)
        edge, _shell, closers = _composed_edge(
            keys, owner, frozenset({repo}), store_class=SprintctlRecordStore, builders=builders
        )
        old_edge, _old_shell, old_closers = _composed_edge(
            keys, owner, frozenset({repo}), builders=builders
        )

        async def tool(app, name, arguments, agent=None, **claims):
            if agent is not None:
                arguments = {**arguments, "agent": agent}
            signed = assertion(
                keys[1], repo_ids=[repo], client_id="client", grant_id="grant",
                authorities=[
                    "work:read", "work:task.create", "work:task.update",
                    "work:claim", "work:evidence",
                ],
                **claims,
            )
            async with httpx.AsyncClient(
                base_url="http://edge", transport=httpx.ASGITransport(app=app),
            ) as client:
                response = await client.post(
                    MCP_PATH, json=call(name, arguments), headers=identity_headers(signed)
                )
            return response.json()["result"]["structuredContent"]

        def task(key, title):
            return {"track_name": "general", "title": title, "idempotency_key": key}

        async def run_id(key, agent=None, **claims):
            registered = await tool(edge, "register_run", {
                "harness_id": "h", "harness_build": "1", "model_id": "m", "recipe_id": "r",
                "observed_profile": {"instruction_digest": "0" * 64, "skill_digests": []},
                "idempotency_key": key,
            }, agent, **claims)
            return registered["run_id"]

        async def two_bots():
            assert pg.list_sprints(owner) == []
            made = await tool(edge, "create_task", task("bots-create-1", "Shared"), "Flake")
            assert made["sprint"]["opened"] is True, made
            item = made["item_id"]
            # A retry replays, with another name or none; the first name stands.
            for agent in (None, "Kajo", "Flake"):
                assert await tool(
                    edge, "create_task", task("bots-create-1", "Shared"), agent
                ) == made
            said = {"item_id": item, "text": "from Kajo", "idempotency_key": "bots-say-01"}
            comment = await tool(edge, "comment_on_task", said, "Kajo")
            assert await tool(edge, "comment_on_task", said) == comment
            unsigned = {"item_id": item, "text": "unsigned", "idempotency_key": "bots-say-02"}
            first = await tool(edge, "comment_on_task", unsigned)
            assert await tool(edge, "comment_on_task", unsigned, "Flake") == first
            for key, agent, change in (
                ("bots-title-1", "Kajo", {"title": "Renamed"}),
                ("bots-text-01", "Flake", {"description": "New text"}),
                ("bots-prio-01", None, {"priority": 3}),
            ):
                changed = await tool(
                    edge, "update_task", {"item_id": item, "idempotency_key": key, **change}, agent
                )
                assert changed["changed"] == list(change), changed
            run = await run_id("bots-run-001", "Flake")
            claim = await tool(edge, "claim_work", {
                "item_id": item, "run_id": run, "idempotency_key": "bots-claim-1",
            }, "Flake")
            assert claim["lease"]["state"] == "active", claim
            closed = await tool(edge, "update_task", {
                "item_id": item, "status": "done", "idempotency_key": "bots-close-1",
            }, "Kajo")
            assert closed["status"] == "done", closed

            seen = await tool(edge, "describe_work", {"work_id": item})
            actor = seen["created_by"]["actor"]
            assert seen["created_by"]["declared_agent"] == "Flake"
            assert [(row["text"], row["actor"], row["declared_agent"])
                    for row in seen["comments"]] == [
                ("from Kajo", actor, "Kajo"), ("unsigned", actor, None),
            ]
            assert {row["actor"] for row in seen["changes"]} == {actor}
            updates = [
                (row["fields"], row["declared_agent"])
                for row in seen["changes"] if row["change"] == "item-updated"
            ]
            assert updates == [
                (["title"], "Kajo"), (["description"], "Flake"),
                (["priority"], None), (["status"], "Kajo"),
            ]
            # The description edit is listed once, and the owner's own records
            # carry no name field at all rather than "unidentified".
            assert not [row for row in seen["changes"] if row["change"] == "item-edited"]
            for row in seen["changes"]:
                named = row["change"] in ("item-updated", "agent-declared")
                assert ("declared_agent" in row) is named, row
            assert [row["declared_agent"] for row in seen["changes"]
                    if row["change"] == "agent-declared"] == ["Flake"]
            # A list has no history, so it names no bot.
            listed = await tool(edge, "list_tasks", {"status": "done"})
            assert [(row["item_id"], row["title"], row["priority"])
                    for row in listed["tasks"]] == [(item, "Renamed", 3)]
            assert "Kajo" not in str(listed) and "Flake" not in str(listed)

        async def concurrently():
            names = ["Flake", "Kajo", None] * 4
            made = await asyncio.gather(*(
                tool(edge, "create_task", task(f"crowd-make-{n:02}", f"Task {n}"), agent)
                for n, agent in enumerate(names)
            ))
            await asyncio.gather(*(
                tool(edge, "comment_on_task", {
                    "item_id": row["item_id"], "text": f"note {n}",
                    "idempotency_key": f"crowd-say-{n:02}",
                }, names[n - 1])
                for n, row in enumerate(made)
            ))
            actors = set()
            for n, row in enumerate(made):
                seen = await tool(edge, "describe_work", {"work_id": row["item_id"]})
                assert seen["created_by"]["declared_agent"] == names[n], n
                assert [(c["text"], c["declared_agent"]) for c in seen["comments"]] == [
                    (f"note {n}", names[n - 1])
                ]
                actors |= {seen["created_by"]["actor"], seen["comments"][0]["actor"]}
            assert len(actors) == 1

        async def a_name_grants_nothing():
            other = {"sub": "alice", "actor": "alice", "subject": "01K55555555555555555555555"}
            made = await tool(edge, "create_task", task("alice-make-1", "Held"))
            item = made["item_id"]
            run = await run_id("alice-run-01", **other)
            held = await tool(edge, "claim_work", {
                "item_id": item, "run_id": run, "idempotency_key": "alice-claim-1",
            }, **other)
            assert held["lease"]["state"] == "active", held
            change = {"item_id": item, "status": "done", "idempotency_key": "bots-steal-1"}
            refused = await tool(edge, "update_task", change, "alice")
            assert refused["error"]["code"] == "lease-held", refused
            mine = await run_id("bots-run-002", "alice")
            taken = await tool(edge, "claim_work", {
                "item_id": item, "run_id": mine, "idempotency_key": "bots-claim-2",
            }, "alice")
            assert taken["error"]["code"] == "lease-held", taken
            # An actor in the gateway's own form is not even a valid name.
            forged = await tool(edge, "update_task", change, "bot:kotona/grok")
            assert forged["error"]["code"] == "invalid-arguments", forged

        async def across_the_upgrade():
            # create-v1 and create-v2 are separate tools in the owner's ledger,
            # so a create retried across the upgrade makes a second task.
            new = task("upgrade-make-1", "Upgraded")
            before = await tool(old_edge, "create_task", new, "Flake")
            assert "item_id" in before, before
            after = await tool(edge, "create_task", new, "Flake")
            assert after["item_id"] != before["item_id"], (before, after)
            assert await tool(edge, "create_task", new) == after
            assert await tool(old_edge, "create_task", new) == before

        async def run():
            try:
                await two_bots()
                await concurrently()
                await a_name_grants_nothing()
                await across_the_upgrade()
            finally:
                for closer in (*closers, *old_closers):
                    await closer.aclose()

        asyncio.run(run())
    finally:
        owner.conn.close()
