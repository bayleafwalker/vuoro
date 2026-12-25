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
# These Secret keys hold role names. The audit owner takes them only as options.
ROLE_NAMES = {("vuoro-migration-roles", "audit-migration-role"), ("vuoro-runtime-roles", "audit-runtime-role")}
SECRET_NAME = re.compile(r"PASS|PWD|PW$|SECRET|TOKEN|KEY|DSN|URL|CREDENTIAL", re.I)
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)=(.*)", re.S)
KEYWORDS = {"if", "then", "elif", "else", "while", "until", "do", "!", "{", "export"}
# The shell runs these itself, so no process has their arguments.
BUILTINS = {":", "[", "test", "echo", "printf", "read", "unset"}


def names_in(text: str, pattern: str) -> set[str]:
    return {name for match in re.finditer(pattern, text) for name in match.groups() if name}


def shell_names(text: str) -> set[str]:
    return names_in(text, r"\$(?:([A-Za-z_]\w*)|\{[#!]?([A-Za-z_]\w*))")


def shell_leaks(script: str, secrets: set[str]) -> set[str]:
    """Names of secrets in the arguments of the script's commands.

    It would rather report too much. The result of a command substitution counts
    as a secret, because it can read one from a file or the environment.
    """
    script = re.sub(r"(?m)^\s*#.*$", "", script.replace("\\\n", " "))
    lexer = shlex.shlex(script, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t", True, ""

    def secret_names(text: str) -> set[str]:
        substitution = {"$(...)"} if "$(" in text or "`" in text or text.endswith("$") else set()
        return shell_names(text) & secrets | substitution

    secrets, found, place = set(secrets), set(), "start"
    for token in lexer:
        for inner in re.split(r"\$\(|`", token)[1:]:  # commands inside a quoted substitution
            found |= shell_leaks(inner, secrets)
        if set(token) <= set(";&|()\n"):
            place = "start"
        elif place == "start" and (assigned := ASSIGNMENT.fullmatch(token)):
            if secret_names(assigned[2]):
                secrets.add(assigned[1])
        elif place == "start" and token in KEYWORDS:
            pass
        elif place == "start" and token in BUILTINS:
            place = "builtin"
        elif place != "builtin":
            place = "arguments"
            found |= secret_names(token)
    return found


def leaks(command: list[str], secrets: set[str], reference: str) -> set[str]:
    """`reference` is how the runtime itself expands a name into an argument.

    Every word is also read as a shell script: which one is the script depends on
    the shell, its options and any wrapper before it.
    """
    found = {name for word in command for name in names_in(word, reference) if name in secrets}
    # The runtime has already expanded $(NAME); what is left is for the shell.
    return found.union(*(shell_leaks(re.sub(reference, "", word), secrets) for word in command))


def kubernetes_secrets(container: dict) -> set[str]:
    secrets = set()
    for item in container.get("env", []):
        source = item.get("valueFrom", {}).get("secretKeyRef")
        if source and (source["name"], source["key"]) not in ROLE_NAMES or \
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
    command = words(service.get("entrypoint")) + words(service.get("command")) + \
        words((service.get("healthcheck") or {}).get("test"))
    if "env_file" in service:  # what it sets is unknown here
        secrets |= {name for word in command for name in shell_names(word)} - set(environment)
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
    (["/bin/sh", "-e", "-c", 'tool --url "$DSN"'], True),
    (["/bin/bash", "-euo", "pipefail", "-c", 'tool --url "$DSN"'], True),
    (["/usr/bin/env", "sh", "-c", 'tool --url "$DSN"'], True),
    (["/busybox/ash", "-c", 'tool --url "$DSN"'], True),
    (["/bin/sh", "-ec", 'tool --url "$(printenv DSN)"'], True),
    (["/bin/sh", "-ec", "tool --url $(cat /secrets/dsn)"], True),
    (["/bin/sh", "-ec", "tool --url `cat /secrets/dsn`"], True),
    (["/bin/sh", "-ec", 'A=$(cat /secrets/dsn); tool --url "$A"'], True),
    (["/bin/sh", "-ec", 'if true; then tool --url "$DSN"; fi'], True),
    (["/bin/sh", "-ec", 'A="$(tool --url "$DSN")"'], True),
    (["/bin/sh", "-ec", 'A="`tool --url $DSN`"'], True),
    (["/bin/sh", "-ec", 'echo "$(tool --url $DSN)"'], True),
    (["/bin/sh", "-ec", 'A="$(TOOL_URL=$DSN tool)"'], False),
    (["/bin/sh", "-ec", 'export A="$DSN"; tool --url "$A"'], True),
    (["/bin/sh", "-ec", 'tool --password "$OTHER"'], True),
    (["/bin/sh", "-e", "-c", 'TOOL_URL="$DSN" tool --json'], False),
    (["/bin/sh", "-ec", 'export TOOL_URL="$DSN"\ntool --json'], False),
    (["/bin/sh", "-ec", '[ -n "$DSN" ] || exit 1\n: "${DSN:?}"\ntool'], False),
    (["/bin/sh", "-ec", 'if true; then TOOL_URL="$DSN" tool; fi'], False),
    (["/bin/sh", "-ec", "# don't pass $DSN\ntool"], False),
])
def test_the_check_tells_an_argument_from_an_environment(command, leaking) -> None:
    def secret(name, source, key):
        return {"name": name, "valueFrom": {"secretKeyRef": {"name": source, "key": key}}}

    container = {"name": "c", "command": command[:1], "args": command[1:], "env": [
        secret("DSN", "vuoro-migration-dsns", "work"),
        secret("ROLE", "vuoro-migration-roles", "audit-migration-role"),
        secret("OTHER", "vuoro-migration-roles", "password"),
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
    split = service | {"entrypoint": ["/bin/sh", "-e", "-c"]}
    assert bool(service_leaks(split)) is leaking


def test_the_check_reads_env_files_and_health_checks() -> None:
    command = {"entrypoint": ["sh", "-c"], "command": ["tool $$FROM_FILE $$MODE"], "environment": {"MODE": "a"}}
    assert service_leaks(command) == set()
    assert service_leaks(command | {"env_file": "x.env"}) == {"FROM_FILE"}
    health = {"environment": {"POSTGRES_PW": "${HOST:?x}"},
              "healthcheck": {"test": ["CMD-SHELL", "tool --password $$POSTGRES_PW"]}}
    assert service_leaks(health) == {"POSTGRES_PW"}
