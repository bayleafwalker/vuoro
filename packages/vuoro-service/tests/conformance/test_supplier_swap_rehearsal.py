"""VU-K10: export, import and row-by-row replacement rehearsal (agentops#2484).

Environment A holds one settled item (a rejected and an accepted report, a
decision, a run with evidence, a knowledge artifact) and open dependants. Its
history is exported through the owners' export operations and imported into
environment B: another database, other roles, other principals. One leg per row
changes only that row. The last leg drops A's database and lets a cold process
that knows only B's endpoint continue.

Every participant is scripted. No leg here replaces a supplier; the row table in
docs/verification/supplier-swap-rehearsal.md says what each leg moved. Two tests
hold its verdicts and its list of losses to the observed facts.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

import pytest

from . import swap_participant as participant
from .knowledge_fixture import provision_knowledge
from .swap_participant import Client, attempt
from .test_bound_proposal_http import assert_installed_composition

REPO = "swap-rehearsal"
PROOF = "VUORO_SWAP_REHEARSAL_PROOF"
DOCUMENT = Path(__file__).resolve().parents[4] / "docs/verification/supplier-swap-rehearsal.md"
LEGS = ("baseline", "harness", "telemetry", "work-provider", "knowledge-store", "cold")
AT = datetime(2026, 12, 23, tzinfo=timezone.utc)
KNOWLEDGE = ("knowledge:read", "knowledge:contribute", "knowledge:review", "knowledge:admin")

#: What acceptance means, pinned. Every leg must produce exactly this.
SEMANTICS = {
    "second_claim_while_held": "lease-held",
    "took_over_when_stale": True,
    "executor_report": ("awaiting-verification", False),
    "stale_report": "claim-superseded",
    "status_after_reports": "active",
    "decisions_after_reports": 0,
    "accept_without_browser_review": "review-identity-required",
    "accept_by_executor": "independent-review-required",
    "accept_rejected_report": "review-basis-stale",
    "accept_other_payload": "review-basis-stale",
    "accept_other_release": "review-basis-stale",
    "independent_accept": "ok",
    "status_after_accept": "done",
    "decision": ("accept", True, True, True),
    "stale_report_after_accept": "claim-superseded",
    "decisions_at_end": 1,
    "dispositions": ["rejected", "settled"],
}


# ---------------------------------------------------------------- environments


class Side:
    """One environment's stores: its own database, roles, objects and principals."""

    def __init__(self, admin_url, name, number, tmp_path):
        from sprintctl import pg

        parsed = urlsplit(admin_url)
        if parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or not parsed.path.startswith(
                "/lease_conformance"):
            raise ValueError("the rehearsal requires a loopback lease_conformance* database")
        self.pg, self.name, self.number, self.admin_url = pg, name, number, admin_url
        suffix = f"{name}_{secrets.token_hex(4)}"
        self.database = "lease_conformance_swap_" + suffix
        self.roles = {kind: (f"swap_{kind}_{suffix}", secrets.token_hex(16)) for kind in ("owner", "runtime")}
        self.workspace = f"swap-{name}"

        def url(kind):
            user, password = self.roles[kind]
            return urlunsplit(parsed._replace(
                netloc=f"{user}:{password}@{parsed.hostname}:{parsed.port or 5432}", path="/" + self.database))

        self.owner_url, self.runtime_url = url("owner"), url("runtime")
        self.closers = []
        try:
            self._set_up(url, tmp_path)
        except BaseException:
            self.destroy()  # the fixture does not know this side yet
            raise

    def _set_up(self, url, tmp_path):
        import psycopg
        from psycopg import sql
        from sprintctl import pg
        from sprintctl.application import WorkApplication
        from vuoro_workspace import FsObjectStore, WorkspaceStore
        from vuoro_workspace.store import Principal
        from vuoro_workspace.vuoro_adapter import KnowledgeApplication

        with psycopg.connect(self.admin_url, autocommit=True) as admin:
            for user, password in self.roles.values():
                admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE")
                              .format(sql.Identifier(user), sql.Literal(password)))
            admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(self.database), sql.Identifier(self.roles["owner"][0])))
            admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(
                sql.Identifier(self.database)))
            admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(self.database), sql.Identifier(self.roles["runtime"][0])))
        runtime = sql.Identifier(self.roles["runtime"][0])
        # The owner role migrates and stands in for time passing; it serves nothing.
        self.owner = pg.get_connection(self.owner_url)
        self.closers.append(self.owner.conn.close)
        self.owner.repo_id = REPO
        pg.init_db(self.owner)
        with self.owner.conn.cursor() as cur:
            for grant in ("USAGE ON SCHEMA public", "SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public",
                          "USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public",
                          "EXECUTE ON ALL FUNCTIONS IN SCHEMA public"):
                cur.execute(sql.SQL("GRANT " + grant + " TO {}").format(runtime))
        self.owner.conn.commit()
        store = pg.get_connection(self.runtime_url)
        self.closers.append(store.conn.close)
        store.repo_id = REPO
        pg.require_compatible_schema(store)
        self.work = WorkApplication.postgres(store)
        objects = tmp_path / f"objects-{self.name}"
        provision_knowledge(self.owner_url, self.runtime_url, objects)
        self.objects = FsObjectStore(objects)
        self.knowledge = KnowledgeApplication.from_dsn(
            self.runtime_url, self.objects, runtime_role=self.roles["runtime"][0])
        self.closers.append(self.knowledge.close)
        self.knowledge_store = WorkspaceStore.connect(self.runtime_url, self.objects)
        self.closers.append(self.knowledge_store.close)
        self.admin = Principal(self.principal("admin"), frozenset(KNOWLEDGE))
        self.knowledge_workspace = None

    def principal(self, role):
        offset = {"first": 1, "second": 2, "reviewer": 3, "admin": 4}[role]
        return f"github:{self.number + offset}:0"

    def identities(self):
        from vuoro_service.identity import Identity

        def identity(role, authorities, browser=False):
            return Identity(
                actor=f"{self.name}-{role}", environment="swap-rehearsal", authorities=frozenset(authorities),
                repo_ids=frozenset({REPO}), workspace_id=self.workspace, principal_id=self.principal(role),
                browser_work_review=browser)

        worker = ("work:read", "work:claim", "work:evidence", "knowledge:read", "knowledge:contribute")
        review = ("work:read", "work:review.accept")
        return {
            "first": identity("first", worker), "second": identity("second", worker),
            "second-as-reviewer": identity("second", review, browser=True),
            "reviewer": identity("reviewer", review, browser=True),
            "reviewer-no-browser": identity("reviewer", review),
            "admin": identity("admin", (*review, "work:task.create", "knowledge:human", *KNOWLEDGE), browser=True),
        }

    def rows(self, query):
        """Read this side's tables, for facts that no served operation shows."""
        with self.owner.conn.cursor() as cur:
            cur.execute(query, (REPO,))
            found = [dict(row) for row in cur.fetchall()]
        self.owner.conn.commit()
        return found

    def ledger(self):
        """What the work move is said to lose or renew."""
        tables = ("event", "run", "work_lease", "session_note", "evidence_item", "work_outcome_report")
        return SimpleNamespace(
            counts={table: self.rows(f"SELECT count(*) AS n FROM {table} WHERE repo_id=%s")[0]["n"]
                    for table in tables},
            items={row["title"]: row for row in self.rows(
                "SELECT i.title, i.aggregate_uuid::text AS uuid, r.release_digest, r.actor FROM work_item i "
                "LEFT JOIN work_release r ON r.repo_id=i.repo_id AND r.work_item_id=i.id WHERE i.repo_id=%s")},
            decided=[row["created_at"] for row in self.rows(
                "SELECT created_at FROM work_decision WHERE repo_id=%s ORDER BY id")])

    def let_lease_lapse(self, lease_id):
        with self.owner.conn.cursor() as cur:
            cur.execute("UPDATE work_lease SET heartbeat_at = heartbeat_at - (ttl_seconds + 1) * interval "
                        "'1 second' WHERE repo_id = %s AND lease_id = %s", (REPO, lease_id))
            assert cur.rowcount == 1
        self.owner.conn.commit()

    def destroy(self):
        import psycopg
        from psycopg import sql

        while self.closers:
            self.closers.pop()()
        with psycopg.connect(self.admin_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(self.database)))
            for user, _ in self.roles.values():
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(user)))


@contextmanager
def serve(work, knowledge):
    """Serve one side's work ledger with one side's knowledge store on a loopback port."""
    from sprintctl.vuoro_adapter import register_work_catalog
    import uvicorn
    from vuoro_service.app import ServiceSettings, create_app
    from vuoro_service.catalog import CatalogRegistry
    from vuoro_service.identity import StaticBearerIdentityResolver
    from vuoro_workspace.vuoro_adapter import register_knowledge_catalog

    registry = CatalogRegistry()
    register_work_catalog(registry, work.work)
    register_knowledge_catalog(registry, knowledge.knowledge)
    tokens = {name: secrets.token_urlsafe(32) for name in work.identities()}
    app = create_app(
        settings=ServiceSettings(environment_name="swap-rehearsal"), registry=registry,
        identity_resolver=StaticBearerIdentityResolver(
            {tokens[name]: identity for name, identity in work.identities().items()}))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}"
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "loopback service did not start"
            time.sleep(0.02)
        yield SimpleNamespace(
            endpoint=endpoint, tokens=tokens, work=work, knowledge=knowledge,
            clients={name: Client(endpoint, token, REPO) for name, token in tokens.items()})
    finally:
        server.should_exit = True
        thread.join(timeout=15)
        listener.close()
        assert not thread.is_alive(), "loopback service did not stop"


# ----------------------------------------------------------- acceptance semantics


def settle(env, item, second, first_harness="scripted-first", before_review=lambda run_id: None):
    """Drive one item through every acceptance boundary; return its semantics and ids.

    ``before_review`` runs once the result is reported and before anyone reviews it.
    """
    first, reviewer = env.clients["first"], env.clients["reviewer"]
    run = participant.register_run(first, first_harness)
    lease = participant.claim(first, item, run)["lease"]["lease_id"]
    seen = {"second_claim_while_held": attempt(lambda: participant.claim(
        env.clients["second"], item, participant.register_run(env.clients["second"], "scripted-probe")))}
    env.work.let_lease_lapse(lease)
    continued = second(item, run)
    before_review(continued["run_id"])
    seen["took_over_when_stale"] = continued["took_over"]
    seen["executor_report"] = (continued["disposition"], continued["settled"])
    seen["stale_report"] = attempt(lambda: participant.report(first, lease, run, {"late": True}))

    def state():
        return reviewer.call("work.read.item-decisions", {"item_id": item})

    seen["status_after_reports"] = state()["status"]
    seen["decisions_after_reports"] = len(state()["decisions"])
    view = reviewer.call("work.outcome.review-v1", {"item_id": item})
    rejected = next(row for row in view["reports"] if row["disposition"] == "rejected")
    basis = {"item_id": item, "report_id": continued["report_id"], "payload_digest": continued["payload_digest"],
             "release_digest": view["release"]["release_digest"], "rationale": "Reviewed the scripted result."}

    def accept(who, **changes):
        key = secrets.token_hex(16)
        return env.clients[who].call("work.outcome.accept-v1", {**basis, **changes, "idempotency_key": key}, key)

    seen["accept_without_browser_review"] = attempt(lambda: accept("reviewer-no-browser"))
    seen["accept_by_executor"] = attempt(lambda: accept("second-as-reviewer"))
    seen["accept_rejected_report"] = attempt(lambda: accept(
        "reviewer", report_id=rejected["report_id"], payload_digest=rejected["payload_digest"]))
    seen["accept_other_payload"] = attempt(lambda: accept("reviewer", payload_digest="0" * 64))
    seen["accept_other_release"] = attempt(lambda: accept("reviewer", release_digest="0" * 64))
    seen["independent_accept"] = attempt(lambda: accept("reviewer"))
    settled = state()
    seen["status_after_accept"] = settled["status"]
    decision = settled["decisions"][-1]
    seen["decision"] = (
        decision["kind"], decision["actor"] == f"{env.work.name}-reviewer",
        decision["evidence_digests"] == [basis["payload_digest"]],
        decision["release_digest"] == basis["release_digest"])
    seen["stale_report_after_accept"] = attempt(lambda: participant.report(first, lease, run, {"later": True}))
    seen["decisions_at_end"] = len(state()["decisions"])
    reports = reviewer.call("work.outcome.review-v1", {"item_id": item})["reports"]
    seen["dispositions"] = sorted({row["disposition"] for row in reports})
    return SimpleNamespace(semantics=seen, basis=basis, decision=decision, reports=reports,
                           revision=view["release"]["item_revision"], **{k: continued[k] for k in ("run", "run_id", "lease_id")})


def in_process(env, harness, predecessor=False):
    """The second participant as a function of this process, optionally a declared successor."""
    return lambda item, first_run: participant.continue_item(
        env.clients["second"], item, harness, first_run if predecessor else None)


# -------------------------------------------------------------------- telemetry


def observation(source):
    """One supplied payload through the released decoder of that observation source."""
    from vuoro_evidence.ingress.provider import evidence_item_draft, normalize

    if source == "anthropic-managed-agents":
        event, payload = "span.outcome_evaluation_end", {
            "type": "span.outcome_evaluation_end", "id": "event_synthetic", "outcome_id": "outc_synthetic",
            "result": "satisfied", "explanation": "Criteria met"}
    else:
        event, payload = "check_run", {
            "action": "completed", "repository": {"full_name": "example/synthetic"},
            "check_run": {"id": 7, "name": "tests", "conclusion": "success", "head_sha": "a" * 40}}
    # The session reference was never captured. It must stay unknown everywhere.
    value = normalize(source, event, payload, delivery_id="delivery-" + source,
                      observed={"provider_build": "synthetic"})
    draft = evidence_item_draft(value, ref=f"synthetic:{source}", collected_at=AT)
    # Validity depends on a trace capture nobody supplied, so the owner must answer "unknown".
    draft["validity"].update(basis="until_inputs_change", component_digests={"trace-capture": "sha256:" + "b" * 64})
    return draft


def append_evidence(client, run_id, draft):
    from sprintctl.pg import evidence_entry_digest

    tail = client.call("work.evidence.tail-v1", {"run_id": run_id})["item"]
    return client.call("work.evidence.append-v1", {
        **draft, "run_id": run_id,
        "chain_seq": 0 if tail is None else tail["chain_seq"] + 1,
        "chain_prev_digest": None if tail is None else evidence_entry_digest(tail)})["item"]


def evaluate(client, item, leg, subject):
    """The owner's own verdict on the evidence when the trace capture is not supplied."""
    from sprintctl.pg import evidence_entry_digest

    tail = client.call("work.evidence.tail-v1", {"run_id": leg.run_id})["item"]
    return client.call("work.evidence.evaluate-v1", {
        "run_id": leg.run_id, "subject": subject, "as_of": "2026-12-24T00:00:00Z", "current_input_digests": {},
        "basis": release_basis(item, leg),
        "expected_tail": None if tail is None else {
            "item_id": tail["item_id"], "chain_seq": tail["chain_seq"], "entry_digest": evidence_entry_digest(tail)}})


def release_basis(item, leg):
    return {"item_id": item, "expected_revision": leg.revision, "release_digest": leg.basis["release_digest"]}


def missing(entry):
    """What an evidence entry itself says was not observed."""
    detail = entry["claims"][0]["detail"]
    return sorted(key for key, value in detail.items() if value == "unknown")


# --------------------------------------------------------------------- transfer


def store_artifact(env, name, data):
    """The executor stores it; the administrator approves it, because an author cannot."""
    author, ws = env.clients["second"], env.knowledge.knowledge_workspace
    begun = author.call("knowledge.artifact.begin-v1", {
        "workspace_id": ws, "expected_sha256": hashlib.sha256(data).hexdigest(), "expected_size": len(data),
        "media_type": "application/json", "name": name}, secrets.token_hex(16))
    version_ref = {"workspace_id": ws, "version_id": begun["version_id"]}
    author.call("knowledge.artifact.upload-v1", {**version_ref, "content_base64": base64.b64encode(data).decode()})
    author.call("knowledge.artifact.finalize-v1", version_ref, secrets.token_hex(16))
    env.clients["admin"].call(
        "knowledge.artifact.review-v1", {**version_ref, "decision": "approve"}, secrets.token_hex(16))
    return begun


def admit_workers(knowledge, work):
    for role in ("first", "second"):
        knowledge.knowledge_store.member_set(
            knowledge.admin, knowledge.knowledge_workspace, work.principal(role), "contributor",
            idempotency_key=secrets.token_hex(16), is_agent=True)


def populate(a):
    """Create the settled item, its open dependants, and the settled item's evidence in A."""
    pg, store = a.pg, a.owner
    # Another repository's rows first, so A's ids cannot match B's by luck.
    store.repo_id = "unrelated"
    sprint = pg.create_sprint(store, "Unrelated", "", "2026-01-01", "2026-12-31", "active")
    pg.create_work_item(store, sprint, pg.get_or_create_track(store, sprint, "x"), "Unrelated")
    store.repo_id = REPO
    sprint = pg.create_sprint(store, "Swap rehearsal", "", "2026-01-01", "2026-12-31", "active")
    pg.get_or_create_track(store, sprint, "swap")
    store.conn.commit()
    created = a.knowledge_store.workspace_create(a.admin, "Swap rehearsal", idempotency_key="swap-workspace-create")
    a.knowledge_workspace = created["workspace_id"]
    admit_workers(a, a)
    return sprint


def create_item(env, sprint, title, key=None):
    key = key or secrets.token_hex(16)
    return env.clients["admin"].call("work.item.create-v1", {
        "sprint_id": sprint, "track_name": "swap", "title": title, "require_review": True,
        "idempotency_key": key}, key)["item"]["id"]


@pytest.fixture(scope="module")
def rehearsal(request, tmp_path_factory):
    if os.environ.get(PROOF) != "1":
        pytest.skip(f"set {PROOF}=1 in an installed composition with --lease-pg-url")
    admin_url = request.config.getoption("--lease-pg-url")
    if admin_url is None:
        pytest.fail("the swap rehearsal requires --lease-pg-url")
    assert_installed_composition()
    tmp_path = tmp_path_factory.mktemp("swap")
    sides = []
    try:
        for name, number in (("a", 100), ("b", 500)):
            sides.append(Side(admin_url, name, number, tmp_path))
        yield run_rehearsal(*sides, tmp_path)
    finally:
        for side in sides:
            side.destroy()


def run_rehearsal(a, b, tmp_path):
    import psycopg

    out = SimpleNamespace(legs={}, a=a, b=b)
    out.stores = {row: tuple((type(getattr(side, row)).__module__, version(dist), side.database) for side in (a, b))
                  for row, dist in (("work", "sprintctl"), ("knowledge", "vuoro-workspace"))}
    sprint = populate(a)
    with serve(a, a) as env:
        # The accepted item, with a rejected late report beside the accepted one.
        create_key = secrets.token_hex(16)
        done = create_item(env, sprint, "settled-in-a", create_key)
        assert create_item(env, sprint, "settled-in-a", create_key) == done  # a retry in A is recognized
        open_items = {leg: create_item(env, sprint, "continue-" + leg) for leg in LEGS}
        for item in open_items.values():
            a.pg.add_dep(a.owner, done, item)
        a.owner.conn.commit()
        source = settle(env, done, in_process(env, "scripted-second", predecessor=True))
        out.source, out.source_item = source, done
        entry = append_evidence(env.clients["second"], source.run_id, observation("anthropic-managed-agents"))
        subject = entry["claims"][0]["subject"]
        out.source_evidence = entry
        out.resolved_run = env.clients["second"].call("work.run.resolve-v2", {"run_id": source.run_id})
        out.source_evaluation = evaluate(env.clients["second"], done, source, subject)
        out.source_assessment = env.clients["second"].call(
            "work.completion.assess-v1", release_basis(done, source))

        # The archive carries no run, lease, note or evidence entry, so those travel
        # as an ordinary artifact: read back through a successor run, never from tables.
        reader = participant.register_run(env.clients["first"], "scripted-exporter", source.run_id)
        context = env.clients["first"].call("work.run.predecessor-context-v1", {"run_id": reader})
        out.handover = {
            "title": "Handover", "work_item_title": "settled-in-a",
            # The registration answer: resolving a run later does not say which harness made it.
            "run": source.run,
            "session_notes": context["session_notes"], "evidence": context["evidence"],
            "leases": env.clients["first"].call("work.lease.read-v1", {"item_id": done})["leases"],
            "decision": source.decision, "reports": source.reports,
        }
        handover_bytes = json.dumps(out.handover, sort_keys=True).encode()
        out.handover_sha256 = hashlib.sha256(handover_bytes).hexdigest()
        store_artifact(env, "handover pack", handover_bytes)
        # An approved artifact whose bytes are gone before the move.
        lost = store_artifact(env, "lost capture", b'{"lost": true}')
        doomed = [info.key for info in a.objects.list("") if lost["version_id"] in info.key]
        assert len(doomed) == 1
        a.objects.delete(doomed[0])

        abandoned = participant.register_run(env.clients["first"], "scripted-first")
        out.abandoned = participant.claim(env.clients["first"], open_items["cold"], abandoned)["lease"]

        # Export. From here on, nothing is written back from B to A.
        out.ledger_a = a.ledger()
        out.archive = env.clients["admin"].call("work.archive.export-v1", {})
        bundle = tmp_path / "knowledge-bundle"
        a.knowledge_store.export(a.admin, a.knowledge_workspace, str(bundle))
        out.manifest = json.loads((bundle / "manifest.json").read_text())

        # Rows that change nothing but the participant or the observation source.
        out.legs["baseline"] = settle(env, open_items["baseline"], in_process(env, "scripted-second"))
        out.legs["harness"] = settle(
            env, open_items["harness"], in_process(env, "scripted-other-harness", predecessor=True))
        reader = participant.register_run(
            env.clients["first"], "scripted-exporter", out.legs["harness"].run_id)
        out.harness_context = env.clients["first"].call("work.run.predecessor-context-v1", {"run_id": reader})

        # In place before the review, so the leg shows that acceptance does not depend on it.
        def observe(run_id):
            out.telemetry_evidence = append_evidence(env.clients["second"], run_id, observation("github"))
            out.telemetry_observed_at = env.clients["reviewer"].call(
                "work.read.item-decisions", {"item_id": open_items["telemetry"]})["status"]

        leg = out.legs["telemetry"] = settle(
            env, open_items["telemetry"], in_process(env, "scripted-second"), before_review=observe)
        out.telemetry_evaluation = evaluate(
            env.clients["second"], open_items["telemetry"], leg,
            out.telemetry_evidence["claims"][0]["subject"])

    # Import into B with B's own administrator.
    with serve(b, b) as env:
        admin = env.clients["admin"]

        def restore(archive):
            key = secrets.token_hex(16)
            return admin.call("work.archive.restore-v1", {"archive": archive, "idempotency_key": key}, key)

        forged = deepcopy(out.archive)
        next(r for r in forged["reports"] if r["disposition"] == "rejected")["summary"] = "rewritten"
        out.forged_restore = attempt(lambda: restore(forged))
        out.foreign_restore = attempt(lambda: restore({**out.archive, "repo_id": "another-repository"}))
        assert b.ledger().items == {}  # neither refusal wrote anything
        out.restored = restore(out.archive)
        out.ledger_b = b.ledger()
        changed = {**out.archive, "observed_at": "2026-12-23T00:00:00+00:00"}
        out.second_restore = attempt(lambda: restore(changed))
        out.imported_status = env.clients["second"].call("work.read.item", {
            "item_id": out.restored["item_ids"][str(open_items["cold"])]})["item"]["status"]
        out.history = admin.call("work.archive.restored-source-v1", {})["history"]
    out.imported = b.knowledge_store.import_bundle(b.admin, str(bundle), idempotency_key="swap-knowledge-import")
    b.knowledge_workspace = out.imported["workspace_id"]
    ids = out.restored["item_ids"]
    out.lost = (lost["artifact_id"], out.imported["origin_map"]["artifact"][lost["artifact_id"]])

    # One row at a time: only the work ledger moved, then only the knowledge store.
    for leg, work, knowledge in (("work-provider", b, a), ("knowledge-store", a, b)):
        admit_workers(knowledge, work)
        with serve(work, knowledge) as env:
            item = ids[str(open_items[leg])] if work is b else open_items[leg]
            out.legs[leg] = settle(env, item, in_process(env, "scripted-second"))
            handover, sha256 = participant.read_handover(env.clients["second"], knowledge.knowledge_workspace)
            out.legs[leg].handover, out.legs[leg].handover_sha256 = handover, sha256

    try:
        psycopg.connect(b.runtime_url.replace(b.database, a.database)).close()
        out.b_role_on_a = "connected"
    except psycopg.OperationalError as error:
        out.b_role_on_a = str(error)

    # A is gone: service stopped above, database and roles dropped here.
    a.destroy()
    empty = tmp_path / "cold-cwd"
    empty.mkdir()
    admit_workers(b, b)
    with serve(b, b) as env:
        def cold(item, _first_run):
            given = {"endpoint": env.endpoint, "token": env.tokens["second"], "repo_id": REPO,
                     "workspace_id": b.knowledge_workspace, "title": "continue-cold", "harness_id": "scripted-cold"}
            done = subprocess.run(
                [sys.executable, "-I", participant.__file__], input=json.dumps(given), capture_output=True,
                text=True, timeout=120, cwd=empty, env={"PATH": os.defpath})
            assert done.returncode == 0, done.stderr
            out.cold = json.loads(done.stdout)
            return out.cold["continued"]

        leg = out.legs["cold"] = settle(env, ids[str(open_items["cold"])], cold)
        client = env.clients["second"]
        # The observation arrives in B as imported evidence, with nothing filled in.
        carried = {key: out.cold["handover"]["evidence"][0][key]
                   for key in ("item_id", "kind", "ref", "digest", "collector", "validity", "claims")}
        carried.update(provenance={"imported_from_run": out.cold["handover"]["run"]["run_id"]},
                       idempotency_key=secrets.token_hex(16))
        out.carried_evidence = append_evidence(client, leg.run_id, carried)
        out.carried_evaluation = evaluate(client, ids[str(open_items["cold"])], leg, subject)
        old_item = ids[str(done)]
        out.restored_assessment = client.call("work.completion.assess-v1", release_basis(old_item, source))
        key = secrets.token_hex(16)
        out.accept_restored_report = attempt(lambda: env.clients["reviewer"].call("work.outcome.accept-v1", {
            **source.basis, "item_id": old_item, "idempotency_key": key}, key))
        # The same key and title, sent to B after the move with B's sprint id.
        sprint_b = b.rows("SELECT sprint_id FROM work_item WHERE repo_id=%s ORDER BY id LIMIT 1")[0]["sprint_id"]
        before = {row["id"] for row in client.call("work.read.items", {})["items"]}
        out.retry_made_a_second_item = create_item(env, sprint_b, "settled-in-a", create_key) not in before
        out.restored_review = env.clients["reviewer"].call("work.outcome.review-v1", {"item_id": old_item})
        out.lost_download = attempt(lambda: client.call("knowledge.artifact.download-v1", {
            "workspace_id": b.knowledge_workspace, "artifact_id": out.lost[1]}))
    return out


# ------------------------------------------------------------------------ claims


@pytest.mark.parametrize("leg", LEGS)
def test_acceptance_semantics_are_the_same_in_every_leg(rehearsal, leg):
    assert rehearsal.source.semantics == SEMANTICS
    assert rehearsal.legs[leg].semantics == SEMANTICS


def test_accepted_decision_and_evidence_digests_survive(rehearsal):
    r = rehearsal
    history = r.history["source_archive"]
    assert history == r.archive and r.history["archive_digest"] == r.restored["archive_digest"]
    decision = next(row for row in history["decisions"] if row["work_item_id"] == r.source_item)
    for field in ("id", "kind", "actor", "rationale", "evidence_digests", "release_digest"):
        assert decision[field] == r.source.decision[field]
    reports = {row["report_id"]: (row["disposition"], row["payload_digest"], row["decision_id"])
               for row in history["reports"] if row["work_item_id"] == r.source_item}
    assert reports == {row["report_id"]: (row["disposition"], row["payload_digest"], row["decision_id"])
                       for row in r.source.reports}
    assert {row["blocked_item_id"] for row in history["dependencies"] if row["item_id"] == r.source_item} == {
        row["id"] for row in history["items"] if row["title"].startswith("continue-")}
    assert (r.forged_restore, r.second_restore) == ("archive-restore-invalid", "archive-restore-conflict")


def restored_item(r):
    """The settled source item as the cold participant read it in B."""
    return next(row for row in r.cold["settled_before"]
                if row["item_id"] == r.restored["item_ids"][str(r.source_item)])


def test_cold_participant_saw_only_b(rehearsal):
    r = rehearsal
    assert "permission denied for database" in r.b_role_on_a
    assert r.a.database != r.b.database
    assert not {r.a.principal(x) for x in ("first", "second", "reviewer", "admin")} & {
        r.b.principal(x) for x in ("first", "second", "reviewer", "admin")}
    settled = restored_item(r)
    assert settled["item_id"] != r.source_item
    assert (settled["status"], settled["resolution"]) == ("done", "accepted")
    assert r.cold["handover_sha256"] == r.handover_sha256 and r.cold["handover"] == r.handover


def test_restored_history_is_not_live_authority(rehearsal):
    r = rehearsal
    assert r.cold["source_authority"] == {
        "run_as_predecessor": "predecessor-not-eligible", "run_resolved": "run-not-found",
        "lease_reported_with_own_run": "lease-not-found", "restored_history": "authority-required"}
    assert r.accept_restored_report == "report-not-found"
    # B names its own importer and carries neither the source release nor a receipt.
    (decision,) = restored_item(r)["decisions"]
    assert decision["actor"] == "b-admin" and decision["legacy_source"] == "customer-work-archive/v1"
    assert decision["release_digest"] is None and not decision["evidence_digests"]
    assert r.restored_review["acceptance_receipt"] is None and r.restored_review["reports"] == []
    assert r.source_assessment["assessment"]["status"] == "accepted-current"
    assert r.restored_assessment["assessment"]["status"] == "missing-release"


def test_missing_observation_stays_missing(rehearsal):
    from vuoro_evidence.core.chain import verify_chain

    r = rehearsal
    assert "session_reference" in missing(r.source_evidence)
    (entry,) = r.cold["handover"]["evidence"]
    assert missing(entry) == missing(r.source_evidence) == missing(r.carried_evidence)
    assert verify_chain([SimpleNamespace(**entry)]).ok
    for evaluation in (r.source_evaluation, r.carried_evaluation):
        (validity,) = evaluation["evidence_validity"]
        assert (validity["status"], validity["missing_inputs"]) == ("unknown", ["trace-capture"])
        assert evaluation["authenticated_execution_facts"] == [] and evaluation["authorizes_execution"] is False
    # An artifact lost before the export is named by the bundle and still missing in B.
    assert [row["reason"] for row in r.manifest["missing"]] == ["object-missing"]
    assert r.lost_download == "knowledge-object-missing"


def test_work_in_progress_returns_unclaimed(rehearsal):
    r = rehearsal
    assert r.abandoned["state"] == "active"
    titles = {row["title"]: row["id"] for row in r.archive["items"]}
    assert next(row["status"] for row in r.archive["items"] if row["title"] == "continue-cold") == "active"
    assert r.cold["assigned"]["id"] == r.restored["item_ids"][str(titles["continue-cold"])]
    assert r.imported_status == "pending"


def test_harness_leg_changes_only_the_reported_harness(rehearsal):
    assert rehearsal.legs["harness"].run["harness_id"] != rehearsal.source.run["harness_id"]
    assert "harness_id" not in rehearsal.resolved_run
    context = rehearsal.harness_context
    assert context["predecessor_run_id"] == rehearsal.legs["harness"].run_id
    assert [note["note"].split()[0] for note in context["session_notes"]] == ["scripted-other-harness"]


def test_telemetry_leg_keeps_evidence_class_and_unknowns(rehearsal):
    before, after = rehearsal.source_evidence, rehearsal.telemetry_evidence
    details = [entry["claims"][0]["detail"] for entry in (before, after)]
    assert [d["provider"] for d in details] == ["anthropic-managed-agents", "github"]
    for entry, detail in zip((before, after), details, strict=True):
        claim = entry["claims"][0]
        assert (entry["kind"], claim["claim_type"], claim["confirms"], claim["grant_id"]) == (
            "provider-observation", "observation", None, None)
        assert detail["assurance"] == "unverified-supplied-payload"
        assert detail["session_reference"] == "unknown"
    # Recorded before the review, while the item was still open.
    assert rehearsal.telemetry_observed_at == "active"
    # Each source observes something the other does not; neither gap is filled.
    assert set(missing(before)) - set(missing(after)) == {"commit_reference", "repository"}
    assert set(missing(after)) - set(missing(before)) == {"explanation"}
    (validity,) = rehearsal.telemetry_evaluation["evidence_validity"]
    assert (validity["status"], validity["missing_inputs"]) == ("unknown", ["trace-capture"])


@pytest.mark.parametrize("leg", ["work-provider", "knowledge-store"])
def test_moved_row_reads_the_same_handover(rehearsal, leg):
    assert rehearsal.legs[leg].handover_sha256 == rehearsal.handover_sha256


def test_document_claims_only_what_was_swapped(rehearsal):
    r = rehearsal

    def store_verdict(row):
        (*product_a, database_a), (*product_b, database_b) = r.stores[row]
        assert database_a != database_b
        return "moved, not replaced" if product_a == product_b else "replaced"

    harnesses = [r.source.run["harness_id"], *(leg.run["harness_id"] for leg in r.legs.values())]
    assert all(harness.startswith("scripted-") for harness in harnesses)
    assert all(e["ref"].startswith("synthetic:") for e in (r.source_evidence, r.telemetry_evidence))
    observed = {"Harness": "not swapped", "Telemetry": "not swapped",
                "Work provider": store_verdict("work"), "Knowledge store": store_verdict("knowledge")}
    rows = re.findall(r"^\| (Harness|Telemetry|Work provider|Knowledge store) \| \*\*([^*]+)\*\* \|",
                      DOCUMENT.read_text(), re.M)
    assert dict(rows) == observed and len(rows) == len(observed)


def test_every_documented_loss_was_observed(rehearsal):
    """The page lists exactly these losses, and what each first sentence says happened in this run."""
    r, a, b = rehearsal, rehearsal.ledger_a, rehearsal.ledger_b
    source = r.cold["source_authority"]
    restored = next(row["created_at"] for row in r.archive["decisions"] if row["work_item_id"] == r.source_item)
    opened = ["continue-" + leg for leg in LEGS]
    carried = json.dumps(r.archive) + json.dumps(r.handover)
    losses = {
        "Runs, leases, session notes, evidence chains and reports do not exist in B as owner records.":
            all(a.counts[t] > 0 and b.counts[t] == 0 for t in a.counts if t != "event")
            and (source["run_resolved"], source["run_as_predecessor"]) == ("run-not-found", "predecessor-not-eligible"),
        "The event history stays behind.":
            a.counts["event"] > 0 and b.counts["event"] == 0 and "work.claim.taken-over" not in carried,
        "Every item gets a new UUID, and every open item a new release digest issued by B's administrator.":
            all(a.items[t]["uuid"] != b.items[t]["uuid"] for t in a.items)
            and all(b.items[t]["release_digest"] and b.items[t]["actor"] == "b-admin"
                    and a.items[t]["release_digest"] != b.items[t]["release_digest"] for t in opened),
        "The restored item is done and accepted, but its decision in B is a new record.":
            [d["actor"] for d in restored_item(r)["decisions"]] == ["b-admin"]
            and b.decided[0] > a.decided[0] and datetime.fromisoformat(restored) == a.decided[0],
        "Replay keys are not carried.": r.retry_made_a_second_item,
        "The restored source, including the old-to-new id map, is readable only by a browser reviewer.":
            source["restored_history"] == "authority-required",
        "The archive restores only into an empty repository with the same repository id.":
            (r.second_restore, r.foreign_restore) == ("archive-restore-conflict", "archive-restore-invalid"),
        "Work in progress returns as pending and must be claimed again.": r.imported_status == "pending",
    }
    assert [text for text, observed in losses.items() if not observed] == []
    section = DOCUMENT.read_text().split("## What the work move loses\n")[1].split("\n## ")[0]
    bullets = [" ".join(bullet.split()) for bullet in re.split(r"^- ", section, flags=re.M)[1:]]
    assert len(bullets) == len(losses)
    for bullet, text in zip(bullets, losses, strict=True):
        assert bullet.startswith(text)


def test_table_cells_name_what_was_lost(rehearsal):
    r = rehearsal
    text = DOCUMENT.read_text()
    row = {name: next(line for line in text.splitlines() if line.startswith(f"| {name} | **"))
           for name in ("Harness", "Telemetry", "Work provider", "Knowledge store")}
    assert "`work.run.resolve-v2` does not return it" in row["Harness"] and "harness_id" not in r.resolved_run
    assert "Lost the explanation text. Gained repository and commit reference." in row["Telemetry"]
    assert "Listed below" in row["Work provider"]
    old, new = r.lost
    assert "Ids change; bytes missing at export stay missing" in row["Knowledge store"]
    assert old != new and r.lost_download == "knowledge-object-missing"


def test_a_side_that_fails_to_set_up_leaves_nothing(rehearsal, request, tmp_path, monkeypatch):
    import psycopg

    admin_url = request.config.getoption("--lease-pg-url")

    name = "broken" + secrets.token_hex(4)  # another run may use the same server

    def left():
        with psycopg.connect(admin_url) as admin:
            return admin.execute(
                "SELECT datname FROM pg_database WHERE strpos(datname, %(name)s) > 0 "
                "UNION ALL SELECT rolname FROM pg_roles WHERE strpos(rolname, %(name)s) > 0", {"name": name}).fetchall()

    seen = []

    def fail(*_):
        seen.extend(left())
        raise RuntimeError("provisioning failed")

    monkeypatch.setitem(globals(), "provision_knowledge", fail)
    with pytest.raises(RuntimeError, match="provisioning failed"):
        Side(admin_url, name, 900, tmp_path)
    assert len(seen) == 3 and left() == []
