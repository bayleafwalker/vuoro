"""Repository selection for the run, work-link and owner-preview tools.

An assertion may name several repositories.  These tools then need an explicit
`repo_id`; one outside the assertion is refused before any upstream call, and
a run, intent or link of another repository than the selected one is refused.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from edge_support import (
    CATALOG_REVISION,
    ISSUER,
    SUBJECT,
    WORKSPACE_ID,
    accepted,
    assertion,
    call,
    edge_client,
    identity_headers,
    key_pair,
    rejected,
    rpc,
)
from test_effect_preview import projection
from vuoro_mcp_edge import read_tools, record_tools, work_link_tools
from vuoro_mcp_edge.record_tools import SprintctlRecordStore
from vuoro_mcp_edge.server import MCP_PATH
from vuoro_mcp_edge.toolsets import ToolsetContext

REPO_A = "repo-a"
REPO_B = "repo-b"
RUN = {REPO_A: "run_" + "A" * 26, REPO_B: "run_" + "B" * 26}
INTENT = {REPO_A: "intent_" + "A" * 26, REPO_B: "intent_" + "B" * 26}
ITEM = {REPO_A: 11, REPO_B: 22}
#: issuer:subject:epoch, as the gateway resolver builds it.
PRINCIPAL = f"{ISSUER}:{SUBJECT}:0"
AUTHORITIES = ["work:read", "work:evidence", "work.effect.get"]

TOOLS = (
    "append_evidence",
    "write_session_note",
    "read_predecessor_context",
    "make_work_link",
    "read_work_link",
    "inspect_work_link",
    "preview_acceptance",
    "preview_effect",
)
#: The tools that take a run id or an intent id that belongs to one repository.
OWNED_ID_TOOLS = tuple(name for name in TOOLS if name != "inspect_work_link")


class Owner:
    """A runtime shell that keeps every run and intent inside one repository."""

    OPERATIONS = (
        "work.public.list-v1",
        "work.public.item-v1",
        "work.run.register-v1",
        "work.run.resolve-v1",
        "work.run.predecessor-context-v1",
        "work.run.continuation-delta-v1",
        "work.evidence.tail-v1",
        "work.evidence.append-v1",
        "work.session-note.write-v1",
        "work.effect.acceptance-snapshot-v1",
        "work.effect.preview-v1",
    )

    def __init__(self) -> None:
        #: Every invoke envelope that reached the owner.
        self.invocations: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/catalog/v1":
            return httpx.Response(200, json={
                "revision": CATALOG_REVISION,
                "operations": [
                    {"name": name, "execution_semantics": "read"} for name in self.OPERATIONS
                ],
            })
        envelope = json.loads(request.content)
        self.invocations.append(envelope)
        operation = envelope["operation"]
        repo = envelope["repo_id"]
        args = envelope["arguments"]
        if "run_id" in args and args["run_id"] != RUN[repo]:
            return rejected(404, "run-not-found")
        if "intent_id" in args and args["intent_id"] != INTENT[repo]:
            return rejected(404, "effect-not-found")
        return accepted(self._result(operation, repo, args), operation)

    def _result(self, operation: str, repo: str, args: dict[str, Any]) -> dict[str, Any]:
        if operation == "work.run.resolve-v1":
            return {
                "repo_id": repo, "run_id": args["run_id"], "principal_id": PRINCIPAL,
                "workspace_id": WORKSPACE_ID, "client_id": None, "grant_id": None,
            }
        if operation == "work.run.predecessor-context-v1":
            return {
                "repo_id": repo, "run_id": args["run_id"], "predecessor_run_id": None,
                "session_notes": [], "evidence": [],
                "next_after_note_id": None, "next_after_chain_seq": None,
            }
        if operation == "work.evidence.tail-v1":
            return {"item": None}
        if operation == "work.evidence.append-v1":
            return {"item": {"item_id": args["item_id"], "repo": repo}}
        if operation == "work.session-note.write-v1":
            return {"note_id": 1, "repo": repo}
        if operation == "work.run.continuation-delta-v1":
            current = {
                "repo_id": repo, "item_id": args["item_id"],
                "work_edit_revision": "edit:1", "status_revision": "status:1",
                "current_release_digest": None, "current_decision_digest": None,
                "current_reference_set_digest": None,
            }
            return {"repo_id": repo, "delta": {
                "schema": "sprintctl-work-continuation-delta/v1",
                "authorization_scope": {
                    "repo_id": repo, "run_id": args["run_id"], "run_owned": True,
                },
                "predecessor_run_id": RUN[repo],
                "work": {"item_id": args["item_id"]},
                "current": current,
                "authorizes_action": False,
            }}
        if operation == "work.effect.acceptance-snapshot-v1":
            return {"repo_id": repo, "snapshot": {
                "schema": "sprintctl-effect-acceptance-snapshot/v1", "repo": repo,
            }}
        assert operation == "work.effect.preview-v1"
        preview = projection()
        preview["basis"]["intent_id"] = args["intent_id"]
        return {"repo_id": repo, "preview": preview}


def _toolsets(owner: Owner):
    from vuoro_mcp_edge.work_source import ShellWorkSource

    transport = httpx.MockTransport(owner)
    context = ToolsetContext(
        env={},
        work_source=ShellWorkSource(base_url="http://127.0.0.1:8080", transport=transport),
        runs=SprintctlRecordStore(
            base_url="http://127.0.0.1:8080", timeout=1.0, transport=transport
        ),
    )
    return (
        record_tools.build_toolset(context),
        read_tools.build_toolset(context),
        work_link_tools.build_toolset(context),
    )


def _link(repo: str) -> str:
    return work_link_tools.encode_work_link({
        "schema": work_link_tools.LINK_SCHEMA, "workspace_id": WORKSPACE_ID,
        "repo_id": repo, "item_id": ITEM[repo], "predecessor_run_id": RUN[repo],
    })


def _arguments(tool: str, repo: str) -> dict[str, Any]:
    """Arguments naming the run, intent, item or link of `repo`."""

    run = {"run_id": RUN[repo]}
    return {
        "append_evidence": {
            **run, "kind": "test-report", "ref": "report:1", "digest": "sha256:" + "0" * 64,
            "collector": "test", "idempotency_key": "evidence-key-1",
            "validity": {"basis": "indefinite", "valid_from": "2026-09-23T10:00:00Z"},
        },
        "write_session_note": {**run, "note": "a note", "idempotency_key": "note-key-1"},
        "read_predecessor_context": run,
        "make_work_link": {**run, "item_id": ITEM[repo]},
        "read_work_link": {**run, "work_link": _link(repo)},
        "inspect_work_link": {"work_link": _link(repo)},
        "preview_acceptance": {
            "intent_id": INTENT[repo], "revision": 1,
            "canonical_intent_digest": "a" * 64, "artifact_sha256": "sha256:" + "b" * 64,
        },
        "preview_effect": {"intent_id": INTENT[repo]},
    }[tool]


def _post(
    tmp_path: Path, owner: Owner, repo_ids: tuple[str, ...], body: dict[str, Any]
) -> dict[str, Any]:
    key_path, private = key_pair(tmp_path)
    token = assertion(
        private, repo_ids=list(repo_ids), authorities=AUTHORITIES, subject=SUBJECT
    )
    with edge_client(
        key_path, owner, toolsets=_toolsets(owner),
        allowed_repo_ids=frozenset({REPO_A, REPO_B}),
    ) as client:
        response = client.post(MCP_PATH, json=body, headers=identity_headers(token))
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _error(result: dict[str, Any]) -> str:
    assert result["isError"] is True, result
    return result["structuredContent"]["error"]["code"]


@pytest.mark.parametrize("tool", TOOLS)
def test_one_authorized_repository_needs_no_repo_id(tmp_path, tool):
    owner = Owner()
    result = _post(tmp_path, owner, (REPO_A,), call(tool, _arguments(tool, REPO_A)))
    assert result["isError"] is False, result
    assert {sent["repo_id"] for sent in owner.invocations} <= {REPO_A}
    # Every tool but the local link inspection reads or writes through the owner.
    assert bool(owner.invocations) is (tool != "inspect_work_link")


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("selected", [REPO_A, REPO_B])
def test_several_repositories_use_the_selected_one(tmp_path, tool, selected):
    owner = Owner()
    arguments = {**_arguments(tool, selected), "repo_id": selected}
    result = _post(tmp_path, owner, (REPO_A, REPO_B), call(tool, arguments))
    assert result["isError"] is False, result
    assert {sent["repo_id"] for sent in owner.invocations} <= {selected}
    assert bool(owner.invocations) is (tool != "inspect_work_link")
    # The selection stays out of the owner's versioned arguments.
    assert all("repo_id" not in sent["arguments"] for sent in owner.invocations)


@pytest.mark.parametrize("tool", TOOLS)
def test_several_repositories_without_repo_id_are_refused(tmp_path, tool):
    owner = Owner()
    result = _post(
        tmp_path, owner, (REPO_A, REPO_B), call(tool, _arguments(tool, REPO_A))
    )
    assert _error(result) == "repo-id-required"
    assert owner.invocations == []


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("repo_ids", [(REPO_A,), (REPO_A, REPO_B)])
def test_repo_id_outside_the_assertion_sends_nothing_upstream(tmp_path, tool, repo_ids):
    owner = Owner()
    arguments = {**_arguments(tool, REPO_A), "repo_id": "repo-other"}
    result = _post(tmp_path, owner, repo_ids, call(tool, arguments))
    assert _error(result) == "repo-not-authorized"
    assert owner.invocations == []


@pytest.mark.parametrize("tool", OWNED_ID_TOOLS)
def test_an_id_from_another_repository_is_refused_without_data(tmp_path, tool):
    owner = Owner()
    arguments = {**_arguments(tool, REPO_B), "repo_id": REPO_A}
    if tool == "read_work_link":
        # A link of the selected repository, so that the foreign run is what refuses.
        arguments["work_link"] = _link(REPO_A)
    result = _post(tmp_path, owner, (REPO_A, REPO_B), call(tool, arguments))
    expected = "work-not-found" if tool.startswith("preview_") else "run-not-found"
    assert _error(result) == expected
    assert set(result["structuredContent"]) == {"error"}
    # Refused by the owner, asked in the selected repository only, at the first call.
    assert [sent["repo_id"] for sent in owner.invocations] == [REPO_A]


@pytest.mark.parametrize("tool", ["read_work_link", "inspect_work_link"])
def test_a_link_from_another_repository_is_refused_without_an_owner_call(tmp_path, tool):
    owner = Owner()
    arguments = {**_arguments(tool, REPO_A), "work_link": _link(REPO_B), "repo_id": REPO_A}
    result = _post(tmp_path, owner, (REPO_A, REPO_B), call(tool, arguments))
    assert _error(result) == "work-link-scope-mismatch"
    assert set(result["structuredContent"]) == {"error"}
    assert owner.invocations == []


@pytest.mark.parametrize("tool", TOOLS)
def test_published_schema_offers_an_optional_repo_id(tmp_path, tool):
    listed = _post(tmp_path, Owner(), (REPO_A, REPO_B), rpc("tools/list"))["tools"]
    schema = next(row for row in listed if row["name"] == tool)["inputSchema"]
    assert schema["properties"]["repo_id"]["type"] == "string"
    assert schema["properties"]["repo_id"]["minLength"] == 1
    assert "repo_id" not in schema.get("required", [])
    assert schema["additionalProperties"] is False
