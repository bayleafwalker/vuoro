from __future__ import annotations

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


from vuoro_adapter_kit.adapters import audit, execution, knowledge, work


class Application:
    def __init__(self, **kwargs):
        self.connection_factory = kwargs["connection_factory"]


def stub(monkeypatch, name, **attributes):
    parts = name.split(".")
    for depth in range(1, len(parts)):
        parent = ".".join(parts[:depth])
        monkeypatch.setitem(sys.modules, parent, ModuleType(parent))
    module = ModuleType(name)
    vars(module).update(attributes)
    monkeypatch.setitem(sys.modules, name, module)
    if len(parts) > 1:
        setattr(sys.modules[".".join(parts[:-1])], parts[-1], module)


def runtime(dsn):
    values = {"dsn": dsn, "schema": "s", "repository_id": "r"}
    return SimpleNamespace(require=values.__getitem__, environment_name="e", environment_class="c")


def stub_work_owner(monkeypatch, opening):
    """An owner whose get_connection connects itself, then may reconnect."""

    class WorkApplication:
        postgres = staticmethod(lambda store: store)

    def get_connection(dsn):
        if opening:
            psycopg.connect(dsn)
        return SimpleNamespace(connection_factory=lambda: psycopg.connect(dsn))

    stub(monkeypatch, "sprintctl.application", WorkApplication=WorkApplication)
    monkeypatch.setattr(sys.modules["sprintctl"], "pg", SimpleNamespace(get_connection=get_connection), raising=False)


def open_factory(module, name, owner):
    def action(monkeypatch, dsn):
        stub(monkeypatch, owner, **{name: Application})
        module.build(runtime(dsn)).connection_factory()

    return action


def open_work(monkeypatch, dsn):
    stub_work_owner(monkeypatch, opening=True)
    work.build(runtime(dsn))


def reconnect_work(monkeypatch, dsn):
    stub_work_owner(monkeypatch, opening=False)
    work.build(runtime(dsn)).connection_factory()


ENTRY_POINTS = {
    "audit": open_factory(audit, "VuoroAuditAdapter", "auditctl.vuoro_adapter"),
    "execution": open_factory(execution, "ActionQApplication", "actionq.application"),
    "knowledge": open_factory(knowledge, "CentralKnowledgeApplication", "kctl.application"),
    "work": open_work,
    "work-reconnect": reconnect_work,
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
