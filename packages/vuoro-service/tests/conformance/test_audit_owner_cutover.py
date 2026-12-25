"""An audit consumer moves from auditctl 0.3.1 to the pinned release and back.

One database, the service's own HTTP route, and lines that `auditctl add` wrote.
Needs the released 0.3.1 wheel in VUORO_AUDIT_PREVIOUS_WHEEL. Once that is set,
nothing here is skipped.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest

PREVIOUS = os.environ.get("VUORO_AUDIT_PREVIOUS_WHEEL")
PREVIOUS_SHA256 = "e0c1329cdc5f5232f6ecd74b839037f22319c62dec55623c8f382f6b34615750"
SUBMIT, LIST, RECEIPT = "audit.observation.submit", "audit.observation.list", "audit.receipt.lookup"

pytestmark = pytest.mark.skipif(not PREVIOUS, reason="VUORO_AUDIT_PREVIOUS_WHEEL is not set")


@pytest.fixture
def ledger(tmp_path, request):
    """`ledger(release, calls)` runs the calls in a service that has that release."""
    import psycopg
    from psycopg import sql

    lease_pg_url = request.config.getoption("--lease-pg-url")
    assert lease_pg_url, "--lease-pg-url is required"
    wheel = Path(PREVIOUS)
    assert hashlib.sha256(wheel.read_bytes()).hexdigest() == PREVIOUS_SHA256
    zipfile.ZipFile(wheel).extractall(tmp_path / "previous")
    parts = urlsplit(lease_pg_url)
    assert parts.hostname in {"127.0.0.1", "localhost"} and parts.path.startswith("/lease_conformance")
    name = "audit_" + uuid.uuid4().hex[:12]
    owner, runtime = f"{name}_owner", f"{name}_runtime"

    def dsn(role):
        return parts._replace(netloc=f"{role}:{name}@{parts.hostname}:{parts.port or 5432}").geturl()

    def process(release, *command, **options):
        environment = {**os.environ, "AUDIT_DSN": dsn(runtime), "AUDIT_SCHEMA": name, **options.pop("env", {})}
        environment.pop("PYTHONPATH", None)
        if release == "0.3.1":
            environment["PYTHONPATH"] = str(tmp_path / "previous")
        done = subprocess.run([sys.executable, "-P", *command], env=environment, text=True,
                              capture_output=True, timeout=60, **options)
        assert done.returncode == 0, done.stderr[-3000:]
        return done.stdout

    def run(release, calls, **env):
        out = json.loads(process(release, str(Path(__file__).with_name("audit_consumer.py")),
                                 input=json.dumps(calls), env=env))
        assert out["auditctl"] == release
        return out["answers"]

    def add(release, *kinds, empty_detail=None):
        """The published lines of one producer stream, as `auditctl add` writes them."""
        repo = tmp_path / f"producer-{uuid.uuid4().hex[:6]}" / "repo"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        for kind in kinds:
            process(release, "-m", "auditctl.cli", "add", "--type", kind, "--actor", "tester", "--summary", kind,
                    *(("--detail", "") if kind == empty_detail else ()), cwd=repo, env={"AUDITCTL_DB": str(repo / "a.db"), "AUDITCTL_ARTIFACTS_ROOT": str(repo.parent)})
        [shard] = repo.parent.rglob("*.ndjson")
        return [json.loads(line) for line in shard.read_text().splitlines()]

    def stored():
        with psycopg.connect(dsn(runtime)) as conn:
            return conn.execute(sql.SQL("SELECT to_jsonb(o)::text FROM {}.ingest_observation o ORDER BY 1").format(
                sql.Identifier(name))).fetchall()

    def unreadable_after_rollback():
        """The query that docs/verification/audit-owner-cutover.md gives to operators."""
        document = Path(__file__).parents[4] / "docs/verification/audit-owner-cutover.md"
        [query] = re.findall(r"```sql\n(.*?)```", document.read_text(), re.S)
        with psycopg.connect(dsn(runtime)) as conn:
            return conn.execute(query.replace("audit.", f'"{name}".', 1)).fetchall()

    run.add, run.stored, run.unreadable_after_rollback = add, stored, unreadable_after_rollback
    with psycopg.connect(lease_pg_url, autocommit=True) as admin:
        created = []
        try:
            for role in (owner, runtime):
                admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(name)))
                created.append(role)
            admin.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(admin.info.dbname), sql.Identifier(owner)))
            process("0.3.1", "-m", "auditctl.central_schema", "migrate", "--schema", name, "--migration-role", owner,
                    "--runtime-role", runtime, "--dsn-env", "OWNER_DSN", env={"OWNER_DSN": dsn(owner)})
            yield run
        finally:
            admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(name)))
            for role in created:
                admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def submit(line):
    return [SUBMIT, {"observation": line}]


def without_context(line):
    return {name: value for name, value in line.items() if name != "resolved_context"}


def pinned():
    from importlib.metadata import version
    return version("auditctl")


@pytest.mark.parametrize("writer", ["previous", "pinned"])
def test_a_line_from_auditctl_add_is_refused_before_and_stored_after_the_cutover(ledger, writer):
    [line] = ledger.add("0.3.1" if writer == "previous" else pinned(), "note")
    assert line["resolved_context"]["repo_root"]
    [refused] = ledger("0.3.1", [submit(line)])
    assert (refused["status"], refused["error"]) == (422, "schema-validation-failed")
    assert ledger.stored() == []

    stored, page = ledger(pinned(), [submit(line), [LIST, {}]])
    assert stored["status"] == page["status"] == 200
    [record] = page["result"]["observations"]
    assert record["event_id"] == line["event_id"] and record["payload"] == line["payload"]
    # It can hold local paths: not stored, not returned.
    assert "resolved_context" not in record
    for seen in (str(ledger.stored()), str(page), str(stored)):
        assert "resolved_context" not in seen and "producer-" not in seen


def test_cutover_rollback_and_a_second_cutover_keep_every_record(ledger):
    first, second, third, fourth = ledger.add("0.3.1", "a", "b", "c", "d")
    old_receipt, before = ledger("0.3.1", [submit(without_context(first)), [LIST, {}]])
    assert old_receipt["status"] == before["status"] == 200
    [record] = before["result"]["observations"]

    # Cutover. The old record reads the same, and a retry finds its old receipt.
    page, retry, added = ledger(pinned(), [[LIST, {}], submit(first), submit(second)])
    assert page["result"]["observations"] == [record]
    assert page["result"]["missing_observations"] == "unknown"
    receipt = retry["result"]["receipt"]
    assert receipt["duplicate"] and receipt["receipt_id"] == old_receipt["result"]["receipt"]["receipt_id"]
    assert added["status"] == 200
    rows = ledger.stored()

    # Rollback: the old release reads both and goes on in the same stream.
    page, added = ledger("0.3.1", [[LIST, {}], submit(without_context(third))])
    assert [item["event_id"] for item in page["result"]["observations"]] == [first["event_id"], second["event_id"]]
    assert added["status"] == 200
    assert set(rows) <= set(ledger.stored())

    page, added = ledger(pinned(), [[LIST, {}], submit(fourth)])
    assert [item["origin_seq"] for item in page["result"]["observations"]] == [1, 2, 3]
    assert added["status"] == 200


@pytest.mark.parametrize("kind", ["decision", "empty detail"])
def test_the_way_back_cannot_return_a_page_that_holds_what_the_old_schema_refuses(ledger, kind):
    note, newer, last = ledger.add(pinned(), "note", "ruling", "note",
                                   empty_detail="ruling" if kind == "empty detail" else None)
    if kind == "decision":
        newer["record_class"] = "decision"
    assert (newer["payload"]["detail"] == "") is (kind == "empty detail")
    answers = ledger(pinned(), [submit(note), submit(newer), submit(last), [LIST, {}]])
    assert [answer["status"] for answer in answers] == [200] * 4
    assert [item["record_class"] for item in answers[3]["result"]["observations"]] == [
        "observation", newer["record_class"], "observation"]
    rows = ledger.stored()
    assert ledger.unreadable_after_rollback() == [(2, newer["event_id"])]

    whole, first, middle, rest, receipt = ledger("0.3.1", [
        [LIST, {}], [LIST, {"limit": 1}], [LIST, {"after_offset": 1, "limit": 1}], [LIST, {"after_offset": 2}],
        [RECEIPT, {"event_id": newer["event_id"]}]])
    for page in (whole, middle):
        assert (page["status"], page["error"], page["result"]) == (500, "adapter-result-invalid", None)
    # A reader that knows the offset can step over it; the receipt is still there.
    assert [len(page["result"]["observations"]) for page in (first, rest)] == [1, 1]
    assert receipt["result"]["receipt"]["event_id"] == newer["event_id"]
    assert ledger.stored() == rows

    [page] = ledger(pinned(), [[LIST, {}]])
    assert len(page["result"]["observations"]) == 3


def test_a_submission_whose_answer_was_lost_may_be_stored(ledger):
    """The same line again settles it. The error table calls this effect unknown."""
    [line] = ledger.add(pinned(), "note")
    [lost] = ledger(pinned(), [submit(line)], AUDIT_LOSE_COMMIT_ANSWER="1")
    assert (lost["status"], lost["error"]) == (503, "audit-database-unavailable")
    assert len(ledger.stored()) == 1
    [again] = ledger(pinned(), [submit(line)])
    assert again["result"]["receipt"]["duplicate"] is True
