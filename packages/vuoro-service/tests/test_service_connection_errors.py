from __future__ import annotations

import json
import sys
from types import ModuleType, SimpleNamespace
import logging
import traceback

import psycopg
import pytest

# Dummy values with characters that a connection string has to encode.
PASSWORDS = ["Qj7@Xk9wZv", "Hq4 Lm8tRb", "Wd3%zzNp6y", "Gc5/Vs2kJx"]


def dsns(password):
    return {
        "url": f"postgresql://u:{password}@127.0.0.1:1/db",
        "keyvalue": f"host=127.0.0.1 port=1 user=u password={password} dbname=db",
    }


CASES = [pytest.param(p, form, id=f"{i}-{form}") for i, p in enumerate(PASSWORDS) for form in ("url", "keyvalue")]


def check(password, capsys, caplog, error=None, values=()):
    """Compare everything observable with the dummy password."""
    captured = capsys.readouterr()
    texts = [captured.out, captured.err, repr(values)]
    formatter = logging.Formatter()
    texts += [formatter.format(record) for record in caplog.records]
    seen, pending = set(), [error]
    while pending:
        item = pending.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        texts += [str(item), repr(item), repr(item.args), "".join(traceback.format_exception(item))]
        pending += [item.__cause__, item.__context__]
    everything = "\n".join(texts)
    for start in range(len(password) - 2):
        assert password[start:start + 3] not in everything


def failure_of(action):
    try:
        action()
    except Exception as error:  # noqa: BLE001 - inspected by the caller
        return error
    pytest.fail("the connection did not fail")


@pytest.fixture(autouse=True)
def _record_everything(caplog):
    caplog.set_level(logging.DEBUG)
    # psycopg holds its own logger at WARNING unless an application lowers it.
    caplog.set_level(logging.DEBUG, logger="psycopg")


from vuoro_service import composition
from vuoro_service.ops.probes import compatibility


def stub(monkeypatch, name, **attributes):
    parts = name.split(".")
    for depth in range(1, len(parts)):
        parent = ".".join(parts[:depth])
        if parent not in sys.modules or depth == 1:
            monkeypatch.setitem(sys.modules, parent, sys.modules.get(parent) or ModuleType(parent))
    module = ModuleType(name)
    vars(module).update(attributes)
    monkeypatch.setitem(sys.modules, name, module)
    if len(parts) > 1:
        monkeypatch.setattr(sys.modules[".".join(parts[:-1])], parts[-1], module, raising=False)


def work_pg(opening=True):
    """Stands in for the work owner, which connects with the DSN itself."""

    def get_connection(dsn):
        if opening:
            psycopg.connect(dsn)
        return SimpleNamespace(connection_factory=lambda: psycopg.connect(dsn),
                               conn=SimpleNamespace(close=lambda: None), snapshot_admission=None)

    return SimpleNamespace(get_connection=get_connection)


def audit_factory(monkeypatch, dsn):
    composition._pg_connection_factory(dsn)()


def private_lease(monkeypatch, dsn, opening=True):
    lease = composition._bounded_store_lease_factory(
        work_pg=work_pg(opening), work_dsn=dsn, repository_ids=frozenset({"r"}))
    with lease("r") as store:
        store.connection_factory()


def private_lease_reconnect(monkeypatch, dsn):
    private_lease(monkeypatch, dsn, opening=False)


def lane(monkeypatch, dsn):
    stub(monkeypatch, "lanectl.stream_store", StreamStore=None, StreamError=RuntimeError)
    stub(monkeypatch, "lanectl.stream_postgres", PostgresStreamStore=lambda factory: factory())
    pin = SimpleNamespace(adapter_module="lanectl.vuoro_adapter", register="register_lane_catalog",
                          distribution="lanectl", api_version="v1", schema_version="1")
    monkeypatch.setattr(composition.sys, "version_info", (3, 13))
    composition._compose_lane(pin, object(), {"VUORO_LANE_POSTGRES_DSN": dsn})


def composed_app(monkeypatch, dsn):
    """Startup up to the first connection the work owner opens."""
    for name in ("verify_adapter_artifacts", "verify_installed_composition",
                 "_repository_authorities_for_composition"):
        monkeypatch.setattr(composition, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(composition.CompositionManifest, "load",
                        lambda path: SimpleNamespace(pin=lambda domain: None))
    stub(monkeypatch, "sprintctl.pg", get_connection=work_pg().get_connection)
    stub(monkeypatch, "sprintctl.pg_migrations")
    stub(monkeypatch, "sprintctl.application", ApplicationRejection=Exception,
         ProjectMemberApplication=None, ProjectWorkApplication=None, WorkApplication=None)
    composition.create_composed_app(
        manifest_path="m", wheel_dir="w", work_resource_observation_authorizer=object(),
        environ={"VUORO_ENVIRONMENT_NAME": "dev", "VUORO_ENVIRONMENT_CLASS": "development",
                 "VUORO_INSTALLED_COMPOSITION_PATH": "i", "VUORO_WORK_RUNTIME_DSN": dsn})


ENTRY_POINTS = {
    "audit": audit_factory,
    "private-lease": private_lease,
    "private-lease-reconnect": private_lease_reconnect,
    "lane": lane,
    "composed-app": composed_app,
}


@pytest.mark.parametrize("entry", ENTRY_POINTS)
@pytest.mark.parametrize("password,form", CASES)
def test_connection_errors_use_a_fixed_message(entry, password, form, monkeypatch, capsys, caplog):
    error = failure_of(lambda: ENTRY_POINTS[entry](monkeypatch, dsns(password)[form]))
    assert isinstance(error, (psycopg.OperationalError, psycopg.ProgrammingError))
    assert str(error).startswith("database connection failed (")
    assert error.__cause__ is None and error.__context__ is None
    check(password, capsys, caplog, error)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_a_refused_connection_keeps_its_class_and_kind(entry, monkeypatch):
    error = failure_of(lambda: ENTRY_POINTS[entry](monkeypatch, "host=127.0.0.1 port=1 user=u dbname=db"))
    assert type(error) is psycopg.OperationalError
    assert "connection refused" in str(error)


def probe_work(monkeypatch, dsn, opening=True):
    stub(monkeypatch, "sprintctl.pg", get_connection=work_pg(opening).get_connection)
    stub(monkeypatch, "sprintctl.pg_migrations",
         compatibility_handshake=lambda store: store.connection_factory())
    return "work", {"VUORO_OPS_WORK_DSN": dsn}


def probe_work_reconnect(monkeypatch, dsn):
    return probe_work(monkeypatch, dsn, opening=False)


def probe_audit(monkeypatch, dsn):
    class Adapter:
        def __init__(self, connection_factory, schema):
            self.compatibility = connection_factory

    stub(monkeypatch, "auditctl.vuoro_adapter", VuoroAuditAdapter=Adapter)
    return "audit", {"VUORO_OPS_AUDIT_DSN": dsn}


def probe_knowledge(monkeypatch, dsn):
    pytest.importorskip("vuoro_workspace")
    return "knowledge", {"VUORO_OPS_KNOWLEDGE_DSN": dsn, "VUORO_OPS_KNOWLEDGE_ROLE": "r"}


PROBES = {"work": probe_work, "work-reconnect": probe_work_reconnect,
          "audit": probe_audit, "knowledge": probe_knowledge}


@pytest.mark.parametrize("probe", PROBES)
@pytest.mark.parametrize("password,form", CASES)
def test_the_probe_records_a_fixed_message(probe, password, form, monkeypatch, capsys, caplog):
    domain, env = PROBES[probe](monkeypatch, dsns(password)[form])
    observation = compatibility.observe({"VUORO_OPS_PINS": json.dumps({}), **env})
    record = observation["domains"][domain]
    assert record["compatible"] is False and record["reason"] == "probe-error"
    assert record["error"].startswith("ConnectionError: database connection failed (")
    check(password, capsys, caplog, values=observation)
