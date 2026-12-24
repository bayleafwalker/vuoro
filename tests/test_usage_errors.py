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


@DSNS
@COMMAND_LINES
def test_a_runtime_role_that_is_not_a_name_is_refused(module, dsn, capsys):
    text = usage_error(module, ["check", "--dsn", "host=127.0.0.1", "--runtime-role", dsn], capsys)
    assert "--runtime-role: expected a role name" in text
    assert_no_password(text)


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
