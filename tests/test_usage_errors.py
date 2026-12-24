"""Usage and setting errors use fixed text."""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

PASSWORD = "Qj7@Xk9wZv"
URL = f"postgresql://u:{PASSWORD}@127.0.0.1:1/db"
KEYVALUE = f"host=127.0.0.1 port=1 user=u password={PASSWORD} dbname=db"
DSNS = pytest.mark.parametrize("dsn", [URL, KEYVALUE], ids=["url", "keyvalue"])
COMMAND_LINES = pytest.mark.parametrize("module", ["vuoro_budget.cli", "vuoro_workspace.cli"])


def assert_no_password(text):
    for start in range(len(PASSWORD) - 2):
        assert PASSWORD[start:start + 3] not in text


def usage_error(module, arguments, capsys):
    with pytest.raises(SystemExit):
        importlib.import_module(module).main(arguments)
    captured = capsys.readouterr()
    return captured.out + captured.err


@DSNS
@COMMAND_LINES
@pytest.mark.parametrize("arguments", [
    lambda dsn: [dsn],
    lambda dsn: ["check", "--no-such-option", dsn],
    lambda dsn: ["check", "--no-such-option=" + dsn],
    lambda dsn: ["check", "--dsn", *dsn.replace("@", " @").split()],
], ids=["as-command", "after-unknown-option", "inside-unknown-option", "unquoted"])
def test_usage_errors_have_fixed_text(module, arguments, dsn, capsys):
    assert_no_password(usage_error(module, arguments(dsn), capsys))


@COMMAND_LINES
@pytest.mark.parametrize("arguments,expected", [
    (["chek"], "invalid choice (choose from"),
    (["check", "--bogus"], "unrecognized arguments"),
])
def test_a_usage_error_still_says_what_was_wrong(module, arguments, expected, capsys):
    assert expected in usage_error(module, arguments, capsys)


REFUSED = "a connection string is not accepted here"


@DSNS
@pytest.mark.parametrize("module,arguments", [
    ("vuoro_workspace.cli", ["check", "--runtime-role"]),
    ("vuoro_workspace.cli", ["migrate", "--schema"]),
    ("vuoro_budget.cli", ["check", "--runtime-role"]),
    ("vuoro_budget.cli", ["runtime-grants", "--role"]),
    ("vuoro_budget.cli", ["inventory", "--file"]),
    ("vuoro_service.cli", ["serve", "--host"]),
    ("settlement_scenario", ["run", "--out"]),
])
def test_an_option_for_something_else_refuses_a_connection_string(module, arguments, dsn, capsys, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    for given in ([*arguments, dsn], [*arguments[:-1], f"{arguments[-1]}={dsn}"]):
        text = usage_error(module, given, capsys)
        assert REFUSED in text
        assert_no_password(text)


@DSNS
def test_every_ops_option_refuses_a_connection_string(dsn, capsys, monkeypatch, tmp_path):
    from vuoro_service.ops import cli

    monkeypatch.chdir(tmp_path)
    commands = cli.build_parser()._subparsers._group_actions[0].choices
    options = [(command, action.option_strings[0]) for command, parser in commands.items()
               for action in parser._actions
               if action.option_strings and action.nargs != 0 and action.type is not int and not action.choices]
    assert len(options) > 30
    for command, option in options:
        text = usage_error("vuoro_service.ops.cli", [command, option, dsn], capsys)
        assert REFUSED in text, (command, option)
        assert_no_password(text)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("value", ["owner", "work=runtime_role", "work-item:2600", "/srv/postgres/dump",
                                   "https://example.test/path?host=a", "registry.test/postgres@sha256:00"])
def test_ordinary_values_are_accepted(value):
    from vuoro_service._usage import Parser

    parser = Parser()
    parser.add_argument("--value")
    parser.add_argument("--dsn", default=URL)
    assert parser.parse_args(["--value", value]).value == value
    assert parser.parse_args(["--dsn", KEYVALUE]).dsn == KEYVALUE
    assert parser.parse_args([]).dsn == URL


@DSNS
@pytest.mark.parametrize("module,arguments", [
    ("vuoro_service.cli", []),
    ("vuoro_service.cli", ["serve"]),
    ("vuoro_service.cli", ["serve", "--port"]),
    ("vuoro_service.ops.cli", []),
    ("vuoro_service.ops.cli", ["isolated-restore", "--dump", "file"]),
    ("vuoro_service.ops.cli", ["migration-preflight", "--target-schema"]),
    ("settlement_scenario", []),
    ("settlement_scenario", ["run"]),
    ("settlement_scenario", ["run", "--ttl"]),
])
def test_service_and_script_usage_errors_have_fixed_text(module, arguments, dsn, capsys, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    text = usage_error(module, [*arguments, dsn], capsys)
    assert "error: " in text
    assert_no_password(text)


@DSNS
def test_an_ops_role_without_a_domain_gets_a_fixed_message(dsn):
    from vuoro_service.ops import cli

    with pytest.raises(SystemExit) as raised:
        cli._pairs([dsn.split("=")[0]])
    assert str(raised.value) == "expected DOMAIN=VALUE"


@DSNS
def test_an_invalid_schema_mode_gets_a_fixed_message(dsn):
    from vuoro_workspace.migrations import STARTUP_MODE_ENV, startup_schema_handshake

    with pytest.raises(Exception, match=STARTUP_MODE_ENV) as raised:
        startup_schema_handshake(None, {STARTUP_MODE_ENV: dsn})
    assert_no_password(str(raised.value))
