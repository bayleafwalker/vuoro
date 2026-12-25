"""Reading a snapshot and then changes with the strict client, over a real server.

The owner here is a stand-in: it keeps the events and decides what a cursor
means. The operations and envelopes are the catalog's existing ones.
"""
from __future__ import annotations

import asyncio
import socket

import pytest

from loopback import LIMIT, Served, serve_settings
from strict_shell import SCHEMA, definition
from vuoro_client import ClientIncompatibleError
from vuoro_client.strict import DiscoveryRequiredError, StrictCallError
from vuoro_service.app import ServiceSettings, create_app
from vuoro_service.catalog import CatalogRegistry, OperationRejectedError
from vuoro_service.contracts import BoundedLongPollCapability, ResourceKindDefinition
from vuoro_service.identity import Identity

KIND, REF, GET, CHANGES = "demo.job", "job-1", "demo.job.get-v1", "demo.job.changes-v1"
INVOKE = "/api/strict/v1/invoke"


@pytest.fixture
def settings(monkeypatch):
    return serve_settings(monkeypatch)


class Owner:
    """Durable across restarts of the service. Cursor `c<n>` means: after event n."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.oldest = 0  # events up to here are compacted
        self.batch = 2
        self.reply = None  # replaces the next answer about changes

    def add(self, *names: str) -> None:
        self.events.extend(names)

    def snapshot(self, arguments, _context):
        end = len(self.events)
        return {"schema_version": "resource-snapshot/v1", "reference": arguments["resource_ref"],
                "revision": f"r{end}", "cursor": f"c{end}", "terminal": False, "state": {"seen": end}}

    def changes(self, arguments, _context):
        if self.reply is not None:
            return self.reply
        after = int(arguments["cursor"][1:])
        if after < self.oldest:
            raise OperationRejectedError("cursor_expired", "read a new snapshot", http_status=409,
                                         details={"snapshot_required": True})
        names = self.events[after:after + self.batch]
        return {"schema_version": "resource-changes/v1", "reference": arguments["resource_ref"],
                "next_cursor": f"c{after + len(names)}",
                "events": [{"event_id": name, "terminal": False, "data": {}} for name in names]}

    def app(self, *, extra: bool = False):
        registry = CatalogRegistry()
        for name, handler, members in (
                (GET, self.snapshot, {"resource_ref": "string"}),
                (CHANGES, self.changes, {"resource_ref": "string", "cursor": "string", "wait_seconds": "integer"})):
            registry.register(definition(name, "read", "not-allowed", repo_scoped=False, input_schema={
                "$schema": SCHEMA, "type": "object", "required": list(members), "additionalProperties": False,
                "properties": {member: {"type": kind} for member, kind in members.items()}}), handler)
        if extra:
            registry.register(definition("demo.job.other-v1", "read", "not-allowed"), self.snapshot)
        registry.register_resource_kind(ResourceKindDefinition(resource_kind=KIND, observation={
            "snapshot_operation": GET, "changes_operation": CHANGES,
            "cursor_schema": "demo-cursor/v1", "supports_terminality": False}))
        registry.register_observation_transport(
            BoundedLongPollCapability(transport="bounded-long-poll", maximum_wait_seconds=30))
        return create_app(
            settings=ServiceSettings(environment_name="test", compatibility_state="compatible",
                                     strict_transport=True),
            registry=registry, identity_resolver=lambda _request: Identity(
                actor="tester", environment="test", authorities=frozenset({"demo:read"}), repo_ids=frozenset()))


def with_client(served: Served, steps):
    async def run():
        async with served.client() as client:
            await client.discover()
            return await steps(client)
    return asyncio.run(run())


def ids(batch) -> list[str]:
    return [event["event_id"] for event in batch["events"]]


async def refused(call) -> StrictCallError:
    with pytest.raises(StrictCallError) as caught:
        await call
    return caught.value


def test_snapshot_then_changes_delivers_each_later_event(settings):
    owner = Owner()
    owner.add("e1")

    async def steps(client):
        cursor = (await client.snapshot(KIND, REF))["cursor"]
        owner.add("e2", "e3", "e4")
        seen = []
        while batch := await client.changes(KIND, REF, cursor):
            if not batch["events"]:
                return seen, cursor, batch["next_cursor"]
            seen += ids(batch)
            cursor = batch["next_cursor"]

    with Served(owner.app(), settings) as served:
        seen, held, last = with_client(served, steps)
    assert seen == ["e2", "e3", "e4"] and held == last == "c4"


def test_a_lost_response_leaves_the_cursor_to_read_again(settings):
    owner = Owner()
    owner.add("e1", "e2")

    async def steps(client):
        served.cut_next_response = True
        error = await refused(client.changes(KIND, REF, "c0"))
        return error, await client.changes(KIND, REF, "c0")

    with Served(owner.app(), settings) as served:
        error, batch = with_client(served, steps)
        assert served.requests.count(INVOKE) == 2
    assert (error.classification.effect, error.classification.retry) == ("none", "retry-later")
    assert ids(batch) == ["e1", "e2"] and batch["next_cursor"] == "c2"


def test_the_same_client_resumes_after_a_restart(settings):
    owner = Owner()
    owner.add("e1")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    async def run():
        first = Served(owner.app(), settings, port=port)
        second = Served(owner.app(), settings, port=port)
        with first:
            client = first.client()
            await client.discover()
            batch = await client.changes(KIND, REF, "c0")
        owner.add("e2", "e3")
        down = await refused(client.changes(KIND, REF, batch["next_cursor"]))
        with second:
            resumed = await client.changes(KIND, REF, batch["next_cursor"])
            await client.aclose()
            return batch, down, resumed, second.requests.count(INVOKE)

    batch, down, resumed, sent = asyncio.run(run())
    assert ids(batch) == ["e1"] and ids(resumed) == ["e2", "e3"] and sent == 1
    assert (down.classification.effect, down.classification.retry) == ("none", "retry-later")


def test_an_event_can_be_delivered_again_and_keeps_its_id(settings):
    owner = Owner()
    owner.add("e1", "e2")

    async def steps(client):
        # A caller that stopped before it stored the cursor reads the same events.
        return await client.changes(KIND, REF, "c0"), await client.changes(KIND, REF, "c0")

    with Served(owner.app(), settings) as served:
        first, again = with_client(served, steps)
    assert first == again and ids(again) == ["e1", "e2"]


def test_the_envelope_cannot_show_a_gap_or_a_wrong_order(settings):
    """A limitation: ids and cursors are opaque, so only the owner can keep events complete."""
    owner = Owner()
    owner.reply = {"schema_version": "resource-changes/v1", "reference": REF, "next_cursor": "c9",
                   "events": [{"event_id": name, "terminal": False, "data": {}} for name in ("e3", "e1", "e1")]}

    with Served(owner.app(), settings) as served:
        batch = with_client(served, lambda client: client.changes(KIND, REF, "c0"))
    assert ids(batch) == ["e3", "e1", "e1"] and batch["next_cursor"] == "c9"


def test_a_compacted_cursor_is_refused_until_the_caller_reads_a_snapshot(settings):
    owner = Owner()
    owner.add("e1", "e2", "e3")
    owner.oldest = 2

    async def steps(client):
        error = await refused(client.changes(KIND, REF, "c0"))
        again = await refused(client.changes(KIND, REF, "c0"))
        sent = served.requests.count(INVOKE)
        cursor = (await client.snapshot(KIND, REF))["cursor"]
        owner.add("e4")
        return error, again, sent, await client.changes(KIND, REF, cursor)

    with Served(owner.app(), settings) as served:
        error, again, sent, batch = with_client(served, steps)
    assert error.code == again.code == "cursor_expired" and error.details == {"snapshot_required": True}
    assert (error.classification.category, error.classification.retry) == ("stale-revision", "refresh-first")
    assert sent == 2 and ids(batch) == ["e4"]


def test_a_new_catalog_in_the_middle_needs_discovery_and_keeps_the_cursor(settings):
    owner = Owner()
    owner.add("e1", "e2", "e3")
    old, new = owner.app(), owner.app(extra=True)

    async def steps(client):
        cursor = (await client.changes(KIND, REF, "c0"))["next_cursor"]
        served.app = new
        stale = await refused(client.changes(KIND, REF, cursor))
        sent = served.requests.count(INVOKE)
        with pytest.raises(DiscoveryRequiredError):
            await client.changes(KIND, REF, cursor)
        assert served.requests.count(INVOKE) == sent == 2
        await client.discover()
        return stale, await client.changes(KIND, REF, cursor)

    with Served(old, settings) as served:
        stale, batch = with_client(served, steps)
    assert stale.code == "stale-catalog" and ids(batch) == ["e3"]


@pytest.mark.parametrize("change", [
    {"reference": "job-2"}, {"next_cursor": ""}, {"events": [{"terminal": False, "data": {}}]}])
def test_an_unusable_envelope_gives_no_cursor(settings, change):
    owner = Owner()
    owner.reply = {"schema_version": "resource-changes/v1", "reference": REF, "next_cursor": "c1",
                   "events": [], **change}

    async def steps(client):
        with pytest.raises(ClientIncompatibleError):
            await client.changes(KIND, REF, "c0")

    with Served(owner.app(), settings) as served:
        with_client(served, steps)


def test_a_batch_over_the_limit_is_refused_and_not_shortened(settings):
    owner = Owner()
    owner.add("x" * LIMIT)

    async def steps(client):
        return [await refused(client.changes(KIND, REF, "c0")) for _ in range(2)]

    with Served(owner.app(), settings) as served:
        errors = with_client(served, steps)
    assert [error.code for error in errors] == ["adapter-result-invalid"] * 2


def test_what_is_refused_locally_sends_nothing(settings):
    owner = Owner()

    async def steps(client):
        with pytest.raises(ClientIncompatibleError, match="not advertised"):
            await client.snapshot("demo.other", REF)
        with pytest.raises(ClientIncompatibleError, match="wait_seconds=31"):
            await client.changes(KIND, REF, "c0", wait_seconds=31)
        assert served.requests.count(INVOKE) == 0
        return await client.changes(KIND, REF, "c0", wait_seconds=30)

    with Served(owner.app(), settings) as served:
        assert with_client(served, steps)["events"] == []


def test_a_long_poll_gets_more_time_than_it_may_wait(settings):
    owner = Owner()
    deadlines = []

    async def steps(client):
        real = client.invoke

        async def invoke(*args, deadline_seconds, **options):
            deadlines.append(deadline_seconds)
            return await real(*args, deadline_seconds=deadline_seconds, **options)

        client.invoke = invoke
        await client.changes(KIND, REF, "c0", wait_seconds=30)
        await client.changes(KIND, REF, "c0", wait_seconds=30, deadline_seconds=5)

    with Served(owner.app(), settings) as served:
        with_client(served, steps)
    assert deadlines == [60.0, 5]


@pytest.mark.parametrize("damage", [
    lambda catalog: catalog["resource_kinds"][0].pop("observation"),
    lambda catalog: catalog["resource_kinds"][0].update(observation=None),
    lambda catalog: catalog["resource_kinds"][0]["observation"].pop("changes_operation"),
    lambda catalog: catalog["observation_transports"][0].pop("maximum_wait_seconds"),
    lambda catalog: catalog["observation_transports"][0].update(maximum_wait_seconds="30"),
])
def test_an_incomplete_catalog_entry_is_incompatible_and_sends_nothing(settings, damage):
    owner = Owner()

    async def steps(client):
        damage(client._catalog)
        with pytest.raises(ClientIncompatibleError):
            await client.changes(KIND, REF, "c0", wait_seconds=1)

    with Served(owner.app(), settings) as served:
        with_client(served, steps)
        assert served.requests.count(INVOKE) == 0
