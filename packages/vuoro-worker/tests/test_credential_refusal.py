"""The execution-composing processes fail closed on a repository credential."""

from __future__ import annotations

import pytest

from vuoro_worker import cli


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A complete, otherwise valid deployment environment; records what starts."""
    calls: list[str] = []
    for name in cli.REPOSITORY_WRITE_CREDENTIALS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "_run_poll", lambda *_: calls.append("poll") or 0)
    monkeypatch.setattr(cli, "_run_serve_internal_mcp", lambda *_: calls.append("serve-internal-mcp") or 0)
    return calls


@pytest.mark.parametrize("command", ["poll", "serve-internal-mcp"])
def test_starts_without_a_repository_credential(started: list[str], command: str) -> None:
    assert cli.main([command]) == 0
    assert started == [command]


@pytest.mark.parametrize("command", ["poll", "serve-internal-mcp"])
@pytest.mark.parametrize("name", cli.REPOSITORY_WRITE_CREDENTIALS)
def test_refuses_a_repository_credential_before_starting(
    started: list[str], monkeypatch: pytest.MonkeyPatch, command: str, name: str
) -> None:
    monkeypatch.setenv(name, "secret-value")
    with pytest.raises(SystemExit) as refused:
        cli.main([command])
    assert name in str(refused.value) and "secret-value" not in str(refused.value)
    assert started == []
