from __future__ import annotations

import importlib.util
from pathlib import Path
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


ROOT = Path(__file__).resolve().parents[1]


class Anything(ModuleType):
    def __getattr__(self, name):
        return None


def stub(monkeypatch, name, **attributes):
    module = Anything(name)
    vars(module).update(attributes)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def load(monkeypatch, name):
    spec = importlib.util.spec_from_file_location(f"script_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def capability_probe(monkeypatch, tmp_path, dsn):
    pg = stub(monkeypatch, "sprintctl.pg")
    stub(monkeypatch, "sprintctl", pg=pg)
    stub(monkeypatch, "sprintctl.maintenance_capability")
    monkeypatch.setenv("URL", dsn)
    load(monkeypatch, "capability_safety_probe").main()


def settlement_stack(monkeypatch, tmp_path, dsn):
    pytest.importorskip("vuoro_mcp_edge")
    pg = stub(monkeypatch, "sprintctl.pg", get_connection=psycopg.connect)
    stub(monkeypatch, "sprintctl", pg=pg)
    stub(monkeypatch, "sprintctl.application")
    stub(monkeypatch, "sprintctl.vuoro_adapter")
    monkeypatch.setenv("SPRINTCTL_LEASE_TTL_SECONDS", "60")
    load(monkeypatch, "settlement_scenario").start_local_stack(dsn, tmp_path, 60)


def delegation_owner(monkeypatch, tmp_path, dsn, reconnect=False):
    script = load(monkeypatch, "qualify_run_delegation_owner")
    monkeypatch.setattr(script.subprocess, "check_output",
                        lambda command, **kwargs: "abc" if "rev-parse" in command else "")
    monkeypatch.setattr(sys, "argv", ["q", "--owner-source", str(tmp_path), "--owner-commit", "abc"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("SPRINTCTL_TEST_PG_URL", dsn)
    pg = stub(monkeypatch, "sprintctl.pg", PgStore=SimpleNamespace,
              init_db=lambda store: store.connection_factory())
    stub(monkeypatch, "sprintctl", pg=pg)
    stub(monkeypatch, "sprintctl.pg_testing", new_test_repo_id=lambda name: name,
         assert_disposable_connection=lambda conn: None)
    stub(monkeypatch, "sprintctl.vuoro_adapter")
    stub(monkeypatch, "tests.pg.test_run_delegation")
    if reconnect:
        real, opened = psycopg.connect, []

        class First:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def connect(*args, **kwargs):
            opened.append(1)
            return First() if len(opened) == 1 else real(*args, **kwargs)

        monkeypatch.setattr(psycopg, "connect", connect)
    script.main()


def delegation_owner_reconnect(monkeypatch, tmp_path, dsn):
    delegation_owner(monkeypatch, tmp_path, dsn, reconnect=True)


ENTRY_POINTS = {
    "capability-probe": capability_probe,
    "settlement-stack": settlement_stack,
    "delegation-owner": delegation_owner,
    "delegation-owner-reconnect": delegation_owner_reconnect,
}


@pytest.mark.parametrize("entry", ENTRY_POINTS)
@pytest.mark.parametrize("password,form", CASES)
def test_connection_errors_use_a_fixed_message(entry, password, form, monkeypatch, tmp_path, capsys, caplog):
    error = failure_of(lambda: ENTRY_POINTS[entry](monkeypatch, tmp_path, dsns(password)[form]))
    assert isinstance(error, (psycopg.OperationalError, psycopg.ProgrammingError))
    assert str(error).startswith("database connection failed (")
    assert error.__cause__ is None and error.__context__ is None
    check(password, capsys, caplog, error)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_a_refused_connection_keeps_its_class(entry, monkeypatch, tmp_path):
    error = failure_of(lambda: ENTRY_POINTS[entry](monkeypatch, tmp_path, "host=127.0.0.1 port=1 user=u dbname=db"))
    assert type(error) is psycopg.OperationalError
    assert str(error).startswith("database connection failed (OperationalError")


REFUSED = ('connection to server at "127.0.0.1", port 1 failed: Connection refused\n'
           "\tIs the server running on that host and accepting TCP/IP connections?")


def reported(message):
    return f'connection failed: connection to server at "127.0.0.1", port 5 failed: {message}'


SAMPLES = [
    ("connection failed: " + REFUSED, "connection refused"),
    (reported('FATAL:  password authentication failed for user "x"'), "password authentication failed"),
    (reported("fe_sendauth: no password supplied"), "no password supplied"),
    (reported('FATAL:  database "x" does not exist'), "database or role does not exist"),
    (reported('FATAL:  role "x" does not exist'), "database or role does not exist"),
    ('connection failed: connection to server on socket "/s/.s.PGSQL.5" failed: No such file or directory\n'
     "\tIs the server running locally and accepting connections on that socket?", "server socket not found"),
    (reported('root certificate file "/nope/ca.crt" does not exist\n\tEither provide the file.'),
     "cause not reported"),
    (reported('FATAL:  could not access file "nolib": No such file or directory'), "cause not reported"),
    (reported('FATAL:  password authentication failed for user "x"')
     + "\nMultiple connection attempts failed. All failures were:\n- host: 'a': " + REFUSED,
     "password authentication failed"),
    (reported("FATAL:  the database system is starting up\n") + REFUSED, "connection refused"),
    ("connection timeout expired", "timed out"),
    ("connection timeout expired\nMultiple connection attempts failed. All failures were:\n- host: 'a': "
     + REFUSED, "timed out"),
    ("failed to resolve host 'x': [Errno -2] Name or service not known", "host name not resolved"),
    ('could not translate host name "x" to address: Name or service not known', "host name not resolved"),
    ('connection is bad: invalid sslmode value: "x"', "invalid connection string"),
    ('connection is bad: invalid integer value "x" for connection option "port"', "invalid connection string"),
    ("something not seen before: Connection refused, does not exist, timeout expired", "cause not reported"),
]
GOOD = "host=127.0.0.1 port=1 user=u dbname=db"


def openers(monkeypatch):
    """The helper, the compatibility probe and the capability probe, each opening GOOD."""
    from vuoro_service._connect import connect
    from vuoro_service.ops.probes import compatibility

    pg = stub(monkeypatch, "sprintctl.pg")
    stub(monkeypatch, "sprintctl", pg=pg)
    stub(monkeypatch, "sprintctl.maintenance_capability")
    capability = load(monkeypatch, "capability_safety_probe")
    # Another test may have dropped psycopg from sys.modules since this file
    # imported it; the script has to use the module that is patched here.
    monkeypatch.setattr(capability, "psycopg", psycopg)
    return {
        "helper": lambda dsn=GOOD: connect(psycopg.connect, dsn),
        "compatibility-probe": lambda dsn=GOOD: compatibility._connect(psycopg.connect, dsn),
        "capability-probe": lambda dsn=GOOD: capability.open_connection(dsn),
    }


def raising(error):
    def connect(*args, **kwargs):
        raise error

    return connect


@pytest.mark.parametrize("text,kind", SAMPLES)
def test_the_helper_and_the_probes_label_a_report_alike(text, kind, monkeypatch):
    opening = openers(monkeypatch)
    monkeypatch.setattr(psycopg, "connect", raising(psycopg.OperationalError(text)))
    hinted = kind in ("invalid connection string", "host name not resolved")
    for name, opener in opening.items():
        message = str(failure_of(opener))
        assert message.split(": ", 1)[1].split(".")[0] == kind, (name, message)
        # Only the helper adds advice; the probes record the label alone.
        assert ("Percent-encode" in message) is (hinted and name == "helper"), (name, message)


@pytest.mark.parametrize("password,form", [("Hq4 Lm8tRb", "url"), ("Wd3%zzNp6y", "url")])
def test_a_string_that_does_not_parse_is_labelled_alike(password, form, monkeypatch, capsys, caplog):
    for name, opener in openers(monkeypatch).items():
        dsn = dsns(password)[form]
        error = failure_of(lambda: opener(dsn))
        assert "invalid connection string" in str(error), (name, str(error))
        check(password, capsys, caplog, error)


@pytest.mark.parametrize("name", ["helper", "compatibility-probe", "capability-probe"])
def test_an_encoding_error_gets_a_fixed_message(name, monkeypatch, capsys, caplog):
    opener = openers(monkeypatch)[name]
    raised = UnicodeDecodeError("utf-8", b"Qj7@Xk9wZv\xff", 10, 11, "invalid start byte")
    monkeypatch.setattr(psycopg, "connect", raising(raised))
    error = failure_of(opener)
    assert type(error) is (ConnectionError if name == "compatibility-probe" else ValueError)
    assert "(UnicodeDecodeError): cause not reported" in str(error)
    assert error.__context__ is None
    check("Qj7@Xk9wZv", capsys, caplog, error)
    # And one that the parser itself cannot decode.
    undecodable = dsns("Qj7%ffXk9wZv")["url"]
    error = failure_of(lambda: opener(undecodable))
    assert "invalid connection string" in str(error)
    check("Qj7%ffXk9wZv", capsys, caplog, error)


class MarkerError(ValueError):
    """Stands for the owner's own configuration error, raised before it connects."""


def test_an_owner_configuration_error_keeps_its_class_and_message():
    from vuoro_service._connect import open_work_store
    from vuoro_service.ops.probes import compatibility

    def get_connection(dsn):
        raise MarkerError("invalid backend marker")

    for action in (lambda: open_work_store(SimpleNamespace(get_connection=get_connection), GOOD),
                   lambda: compatibility._connect(get_connection, GOOD)):
        error = failure_of(action)
        assert type(error) is MarkerError and str(error) == "invalid backend marker"


def test_a_class_that_needs_more_than_a_message_is_replaced(capsys, caplog):
    from vuoro_service._connect import connect

    class Odd(psycopg.OperationalError):
        def __init__(self, message, more):
            super().__init__(message)

    def operation():
        raise Odd("Qj7@Xk9wZv", 1)

    error = failure_of(lambda: connect(operation))
    assert type(error) is psycopg.OperationalError
    assert error.__cause__ is None and error.__context__ is None
    check("Qj7@Xk9wZv", capsys, caplog, error)
