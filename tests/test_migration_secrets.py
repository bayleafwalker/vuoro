"""A migration job in deploy/ never puts a secret into a process argument.

Other processes on a host can read arguments, so a secret goes through the
environment: ``NAME="$SECRET" command`` is fine, ``command --url "$SECRET"`` and
``env NAME="$SECRET" command`` are not.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).parents[1] / "deploy"
# These Secrets hold role names. The audit owner takes them only as options.
ROLE_NAMES = {"vuoro-migration-roles", "vuoro-runtime-roles"}
SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|KEY|DSN|URL|CREDENTIAL", re.I)
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.S)
CONTROL = {";", "&", "&&", "||", "|", "(", ")", "\n"}


def names_in(text: str, pattern: str) -> set[str]:
    return {name for match in re.finditer(pattern, text) for name in match.groups() if name}


def shell_names(text: str) -> set[str]:
    return names_in(text, r"\$(?:([A-Za-z_]\w*)|\{[#!]?([A-Za-z_]\w*))")


def shell_leaks(script: str, secrets: set[str]) -> set[str]:
    lexer = shlex.shlex(script.replace("\\\n", " "), posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t", True, ""
    secrets, leaks, prefix = set(secrets), set(), True
    for token in lexer:
        if token in CONTROL or set(token) <= set(";&|()\n"):
            prefix = True
        elif prefix and (assigned := ASSIGNMENT.fullmatch(token)):
            if shell_names(assigned[2]) & secrets:
                secrets.add(assigned[1])
        else:
            prefix = False
            leaks |= shell_names(token) & secrets
    return leaks


def leaks(command: list[str], secrets: set[str], reference: str) -> set[str]:
    """`reference` is how the runtime itself expands a name into an argument."""
    found = {name for word in command for name in names_in(word, reference) if name in secrets}
    if Path(command[0]).name in {"sh", "bash", "dash"} and len(command) > 2:
        found |= shell_leaks(command[2], secrets)
    return found


def kubernetes_secrets(container: dict) -> set[str]:
    secrets = set()
    for item in container.get("env", []):
        source = item.get("valueFrom", {}).get("secretKeyRef")
        if source and source["name"] not in ROLE_NAMES or \
                names_in(item.get("value", ""), r"\$\(([\w.-]+)\)") & secrets:
            secrets.add(item["name"])
    return secrets


def job_leaks(document: dict) -> dict[str, set[str]]:
    spec = document["spec"]
    if document["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    pod, result = spec["template"]["spec"], {}
    for container in pod["containers"] + pod.get("initContainers", []):
        assert "envFrom" not in container, "name each variable, so that this test can see the secrets"
        command = container.get("command", []) + container.get("args", [])
        result[container["name"]] = leaks(command, kubernetes_secrets(container), r"\$\(([\w.-]+)\)")
    return result


def service_leaks(service: dict) -> set[str]:
    def words(value):
        return shlex.split(value) if isinstance(value, str) else list(value or [])

    environment = service.get("environment") or {}
    assert isinstance(environment, dict)
    secrets = {name for name, value in environment.items()
               if SECRET_NAME.search(name) or SECRET_NAME.search(" ".join(shell_names(str(value))))}
    command = words(service.get("entrypoint")) + words(service.get("command"))
    if not command:
        return set()
    # Compose itself expands one dollar sign; it leaves "$$NAME" to the shell as "$NAME".
    host = {name for word in command for name in shell_names(word.replace("$$", ""))
            if SECRET_NAME.search(name)}
    return host | leaks([word.replace("$$", "$") for word in command], secrets, r"(?!)")


def kubernetes_jobs() -> dict[str, dict]:
    return {document["metadata"]["name"]: document
            for path in sorted(DEPLOY.rglob("*.yaml")) if "compose" not in path.name
            for document in yaml.safe_load_all(path.read_text(encoding="utf-8"))
            if document and document.get("kind") in {"Job", "CronJob"}}


def compose_services() -> dict[str, dict]:
    return {f"{path.parent.name}/{name}": service
            for path in sorted(DEPLOY.rglob("*compose*.yaml"))
            for name, service in yaml.safe_load(path.read_text(encoding="utf-8"))["services"].items()}


def test_no_job_or_service_in_deploy_puts_a_secret_into_an_argument() -> None:
    jobs, services = kubernetes_jobs(), compose_services()
    # The check is worth nothing if it does not find the migrations.
    assert {"vuoro-migrate-work", "vuoro-migrate-audit"} <= set(jobs)
    assert "compose/migrate" in services
    for name, job in jobs.items():
        assert not any(job_leaks(job).values()), (name, job_leaks(job))
    for name, service in services.items():
        assert not service_leaks(service), (name, service_leaks(service))


def test_the_migrations_have_their_secrets_in_the_environment() -> None:
    [work] = kubernetes_jobs()["vuoro-migrate-work"]["spec"]["template"]["spec"]["containers"]
    assert work["command"] == ["sprintctl", "remote-schema", "migrate", "--json"]
    assert kubernetes_secrets(work) == {"VUORO_WORK_MIGRATION_DSN", "SPRINTCTL_URL"}
    # Kubernetes expands $(NAME) only from a variable listed earlier.
    assert [item["name"] for item in work["env"]] == ["VUORO_WORK_MIGRATION_DSN", "SPRINTCTL_URL"]


@pytest.mark.parametrize(("command", "leaking"), [
    (["tool", "--url", "$(DSN)"], True),
    (["tool", "--url=$(DSN)"], True),
    (["tool", "--url", "$(COPY)"], True),
    (["tool", "--json"], False),
    (["tool", "--role", "$(ROLE)"], False),
    (["/bin/sh", "-ec", 'tool --url "$DSN"'], True),
    (["/bin/sh", "-ec", "tool --url ${DSN}"], True),
    (["/bin/sh", "-ec", 'cd /x && tool "--url=$DSN"'], True),
    (["/bin/sh", "-ec", 'env TOOL_URL="$DSN" tool'], True),
    (["/bin/sh", "-ec", 'TOOL_URL="$DSN" tool --url "$DSN"'], True),
    (["/bin/sh", "-ec", 'A="$DSN"\ntool --url "$A"'], True),
    (["/bin/sh", "-ec", 'TOOL_URL="$DSN" tool --json\nother --dsn-env DSN'], False),
    (["/bin/sh", "-ec", 'tool --role "$ROLE"'], False),
])
def test_the_check_tells_an_argument_from_an_environment(command, leaking) -> None:
    def secret(name, source):
        return {"name": name, "valueFrom": {"secretKeyRef": {"name": source, "key": "k"}}}

    container = {"name": "c", "command": command[:1], "args": command[1:], "env": [
        secret("DSN", "vuoro-migration-dsns"), secret("ROLE", "vuoro-migration-roles"),
        {"name": "COPY", "value": "$(DSN)"}]}
    job = {"kind": "Job", "spec": {"template": {"spec": {"containers": [container]}}}}
    assert bool(job_leaks(job)["c"]) is leaking
    assert bool(job_leaks({"kind": "CronJob", "spec": {"jobTemplate": job}})["c"]) is leaking


@pytest.mark.parametrize(("command", "leaking"), [
    ('tool --url "$$WORK_DSN"', True),
    ('tool --password "${HOST_PASSWORD:?set it}"', True),
    ('TOOL_URL="$$WORK_DSN" tool --json', False),
    ('tool --mode "$$MODE"', False),
])
def test_the_check_reads_compose_commands(command, leaking) -> None:
    service = {"entrypoint": ["/bin/sh", "-ec"], "command": [command],
               "environment": {"WORK_DSN": "postgresql://u:${HOST_PASSWORD:?x}@db/x", "MODE": "a"}}
    assert bool(service_leaks(service)) is leaking
