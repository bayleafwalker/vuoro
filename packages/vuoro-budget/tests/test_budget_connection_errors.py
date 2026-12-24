from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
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


from vuoro_budget import cli
from vuoro_budget.vuoro_adapter import AUTHORITIES, BudgetApplication, OwnerScope


@pytest.mark.parametrize("command", ["check", "migrate"])
@pytest.mark.parametrize("password,form", CASES)
def test_connection_errors_use_a_fixed_message(command, password, form, capsys, caplog):
    error = failure_of(lambda: cli.main([command, "--dsn", dsns(password)[form]]))
    assert isinstance(error, (psycopg.OperationalError, psycopg.ProgrammingError))
    assert str(error).startswith("database connection failed (")
    assert error.__cause__ is None and error.__context__ is None
    check(password, capsys, caplog, error)


def test_a_refused_connection_keeps_its_class_and_kind():
    error = failure_of(lambda: cli.main(["check", "--dsn", "host=127.0.0.1 port=1 user=u dbname=db"]))
    assert type(error) is psycopg.OperationalError
    assert "connection refused" in str(error)


def application(dsn):
    def resolver(**scope):
        return OwnerScope(**{name: scope[name] for name in
                             ("workspace_id", "principal_id", "repo_id", "work_item_id", "attempt_id")})

    return BudgetApplication.from_dsn(dsn, runtime_role="budget_runtime", owner_resolver=resolver)


def status(app):
    context = SimpleNamespace(repo_id="repo-1", identity=SimpleNamespace(
        workspace_id="w", principal_id="p", authorities=frozenset({AUTHORITIES["read"]})))
    arguments = {"repo_id": "repo-1", "work_item_id": "7", "budget_id": "b"}
    return asyncio.run(app.invoke("status", arguments, context))


# compatibility() turns only a SchemaCompatibilityError into a "reason", so a
# failed connect is raised from it and no record is built from its text.
SERVED = {"compatibility": lambda app: app.compatibility(), "operation": status}


@pytest.mark.parametrize("entry", SERVED)
@pytest.mark.parametrize("password,form", CASES)
def test_the_served_application_raises_a_fixed_message(entry, password, form, capsys, caplog):
    error = failure_of(lambda: SERVED[entry](application(dsns(password)[form])))
    assert isinstance(error, (psycopg.OperationalError, psycopg.ProgrammingError))
    assert str(error).startswith("database connection failed (")
    assert error.__cause__ is None and error.__context__ is None
    check(password, capsys, caplog, error)


@pytest.mark.parametrize("entry", SERVED)
def test_the_served_application_keeps_the_class_and_kind(entry):
    error = failure_of(lambda: SERVED[entry](application("host=127.0.0.1 port=1 user=u dbname=db")))
    assert type(error) is psycopg.OperationalError
    assert "connection refused" in str(error)
