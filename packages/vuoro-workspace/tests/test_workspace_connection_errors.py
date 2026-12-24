from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
from types import SimpleNamespace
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


from vuoro_workspace import cli
from vuoro_workspace._connect import connect
from vuoro_workspace.store import WorkspaceStore
from vuoro_workspace.vuoro_adapter import KnowledgeApplication


def served(dsn):
    return KnowledgeApplication.from_dsn(dsn, None, runtime_role="knowledge_runtime")


ENTRY_POINTS = {
    "check": lambda dsn: cli.main(["check", "--dsn", dsn]),
    "migrate": lambda dsn: cli.main(["migrate", "--dsn", dsn]),
    "store": lambda dsn: WorkspaceStore.connect(dsn, None),
    "served-gate": lambda dsn: served(dsn).compatibility(),
    "served-call": lambda dsn: served(dsn)._call(
        SimpleNamespace(identity=SimpleNamespace(actor="a", workspace_id="w", kind="agent")),
        lambda store, principal: {}),
}


@pytest.mark.parametrize("entry", ENTRY_POINTS)
@pytest.mark.parametrize("password,form", CASES)
def test_connection_errors_use_a_fixed_message(entry, password, form, capsys, caplog, monkeypatch):
    monkeypatch.setattr("vuoro_workspace.vuoro_adapter.principal_from_identity", lambda identity: None)
    error = failure_of(lambda: ENTRY_POINTS[entry](dsns(password)[form]))
    assert isinstance(error, (psycopg.OperationalError, psycopg.ProgrammingError))
    assert str(error).startswith("database connection failed (")
    assert error.__cause__ is None and error.__context__ is None
    check(password, capsys, caplog, error)


@pytest.mark.parametrize("entry", ENTRY_POINTS)
def test_a_refused_connection_keeps_its_class_and_kind(entry, monkeypatch):
    monkeypatch.setattr("vuoro_workspace.vuoro_adapter.principal_from_identity", lambda identity: None)
    error = failure_of(lambda: ENTRY_POINTS[entry]("host=127.0.0.1 port=1 user=u dbname=db"))
    assert type(error) is psycopg.OperationalError
    assert "(OperationalError): connection refused." in str(error)


def test_a_wrong_password_is_named_as_such(tmp_path_factory, capsys, caplog):
    binaries = os.environ.get("VUORO_WORKSPACE_TEST_PG_BIN")
    if not binaries:
        pytest.skip("VUORO_WORKSPACE_TEST_PG_BIN is not set")
    root = tmp_path_factory.mktemp("pg")
    data, secret = root / "data", root / "secret"
    secret.write_text("right-password\n")

    def run(*command):
        subprocess.run([str(Path(binaries) / command[0]), *command[1:]], check=True, capture_output=True)

    run("initdb", "-D", str(data), "-U", "owner", "--auth=scram-sha-256", f"--pwfile={secret}")
    socket = tmp_path_factory.mktemp("s")
    run("pg_ctl", "-D", str(data), "-l", str(root / "log"), "-w", "-o", f"-k {socket} -c listen_addresses=''", "start")
    try:
        password = "Qj7@Xk9wZv"
        error = failure_of(lambda: connect(
            psycopg.connect, f"host={socket} user=owner dbname=postgres password={password}"))
        assert type(error) is psycopg.OperationalError
        assert "password authentication failed" in str(error)
        capsys.readouterr()
        check(password, capsys, caplog, error)
    finally:
        run("pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop")


@pytest.mark.parametrize("raised,expected", [
    (psycopg.errors.InvalidPassword("Qj7@Xk9wZv"), psycopg.errors.InvalidPassword),
    (UnicodeDecodeError("utf-8", b"Qj7@Xk9wZv\xff", 10, 11, "invalid start byte"), ValueError),
])
def test_the_replacement_names_class_and_sqlstate(raised, expected, capsys, caplog):
    def operation():
        raise raised

    error = failure_of(lambda: connect(operation))
    assert type(error) is expected
    if getattr(raised, "sqlstate", None):
        assert "SQLSTATE 28P01" in str(error)
    check("Qj7@Xk9wZv", capsys, caplog, error)


def test_an_unrelated_error_is_left_alone():
    def operation():
        raise KeyError("name")

    assert type(failure_of(lambda: connect(operation))) is KeyError


@pytest.mark.parametrize("setting", ["port=abc", "sslmode=abc", "connect_timeout=abc"])
def test_an_invalid_setting_is_labelled(setting):
    error = failure_of(lambda: connect(psycopg.connect, f"host=127.0.0.1 user=u dbname=db {setting}"))
    assert "invalid connection string" in str(error)


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """A throwaway server on 127.0.0.1 only, with TLS and password login."""
    binaries = os.environ.get("VUORO_WORKSPACE_TEST_PG_BIN")
    if not binaries or not shutil.which("openssl"):
        pytest.skip("needs VUORO_WORKSPACE_TEST_PG_BIN and openssl")
    root = tmp_path_factory.mktemp("tcp")
    data, secret = root / "data", root / "secret"
    secret.write_text("right-password\n")

    def run(*command):
        subprocess.run(command, check=True, capture_output=True)

    run(str(Path(binaries) / "initdb"), "-D", str(data), "-U", "owner", "--auth=scram-sha-256",
        f"--pwfile={secret}")
    run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
        "-keyout", str(data / "server.key"), "-out", str(data / "server.crt"))
    (data / "server.key").chmod(0o600)
    port, sockets = free_port(), tmp_path_factory.mktemp("ts")
    control = str(Path(binaries) / "pg_ctl")
    run(control, "-D", str(data), "-l", str(root / "log"), "-w", "-o",
        f"-k {sockets} -p {port} -c listen_addresses=127.0.0.1 -c ssl=on", "start")
    try:
        yield SimpleNamespace(port=port, closed=free_port(), sockets=sockets)
    finally:
        run(control, "-D", str(data), "-m", "immediate", "-w", "stop")


LOGIN = "user=owner dbname=postgres password=right-password"
WRONG = "user=owner dbname=postgres password=Qj7@Xk9wZv"
SERVER_CASES = {
    # Two addresses for one name, the first with nothing listening.
    "second-address": ("host=localhost,localhost hostaddr=::1,127.0.0.1 port={port} " + WRONG,
                       "password authentication failed"),
    "second-port": ("host=127.0.0.1,127.0.0.1 port={closed},{port} " + WRONG, "password authentication failed"),
    "last-refused": ("host=127.0.0.1,127.0.0.1 port={port},{closed} " + WRONG, "connection refused"),
    "all-refused": ("host=127.0.0.1,127.0.0.1 port={closed},{closed} " + WRONG, "connection refused"),
    "no-database": ("host=127.0.0.1 port={port} user=owner dbname=absent password=right-password",
                    "database or role does not exist"),
    "no-socket": ("host={sockets} port={closed} " + LOGIN, "server socket not found"),
    "no-root-certificate": ("host=127.0.0.1 port={port} sslmode=verify-full sslrootcert=/nope/ca.crt " + LOGIN,
                            "cause not reported"),
    "no-preload-library": ("host=127.0.0.1 port={port} options='-c session_preload_libraries=nolib' " + LOGIN,
                           "cause not reported"),
}


@pytest.mark.parametrize("case", SERVER_CASES)
def test_the_kind_is_that_of_the_final_attempt(case, server, capsys, caplog):
    from vuoro_service.ops.probes import compatibility

    template, kind = SERVER_CASES[case]
    dsn = template.format(**vars(server))
    for opener, expected in ((connect, psycopg.OperationalError), (compatibility._connect, ConnectionError)):
        error = failure_of(lambda: opener(psycopg.connect, dsn))
        assert type(error) is expected
        message = str(error)
        assert message.split(": ", 1)[1].split(".")[0] == kind, message
        assert "Percent-encode" not in message
        check("Qj7@Xk9wZv", capsys, caplog, error)


def test_the_throwaway_server_accepts_a_good_login(server):
    with connect(psycopg.connect, f"host=127.0.0.1 port={server.port} sslmode=require {LOGIN}") as connection:
        assert connection.execute("SELECT 1").fetchone() == (1,)
