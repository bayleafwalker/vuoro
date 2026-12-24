"""Database connections are opened through ``_connect.py``.

The helper gives a failed connect a fixed message. This test finds code that
reaches psycopg, a pool, or the work owner's ``get_connection`` without it, and
any import of another PostgreSQL driver.

It reads syntax trees of ``packages/*/src`` and ``scripts``. Code held in a
string is not checked: ``scripts/verify_pre_migration_startup.py`` keeps such
programs, which connect with psycopg directly inside the candidate image, to a
disposable database whose URL the script builds itself. Also out of scope:
attribute access on an object of unknown type, subclasses of the driver's
classes, ``psycopg.pq``, SQLAlchemy, and other functions of an owner module
that connect.
"""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = "_connect.py"
COPIES = [ROOT / "packages" / name / "src" / name.replace("-", "_") / HELPER
          for name in ("vuoro-adapter-kit", "vuoro-budget", "vuoro-service", "vuoro-workspace")]

# File -> (number of references it may hold, why). The number is exact, so an
# entry that is no longer needed, or a new reference in the same file, fails.
EXCEPTIONS = {
    "packages/vuoro-demo/src/vuoro_demo/fixture.py": (
        3, "local socket connection strings built in the file, without a password"),
    "packages/vuoro-service/src/vuoro_service/ops/probes/compatibility.py": (
        3, "defines its own helper: the file also runs inside released images"),
    "scripts/capability_safety_probe.py": (
        1, "defines its own helper: the file is piped into an image"),
    "scripts/settlement_scenario.py": (
        1, "waits for a throwaway server, with a URL built from fixed values"),
}


def dotted(node: ast.AST, names: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Attribute):
        base = dotted(node.value, names)
        return f"{base}.{node.attr}" if base else None
    return None


OTHER_DRIVERS = {"aiopg", "asyncpg", "pg8000", "psycopg2"}
# What the synchronous helper can run; an async or pool operation would return
# before it fails, outside the helper.
HELPED = {"psycopg.connect", "psycopg.Connection.connect"}
DRIVER_OBJECTS = {"psycopg", "psycopg.Connection", "psycopg.AsyncConnection", "psycopg_pool"}


def resolved(node: ast.AST, names: dict[str, str]) -> str:
    name = dotted(node, names) or ""
    return name.replace("psycopg.connection_async.", "psycopg.").replace("psycopg.connection.", "psycopg.")


def forbidden(node: ast.AST, names: dict[str, str]) -> bool:
    if not isinstance(node, (ast.Name, ast.Attribute)) or not isinstance(node.ctx, ast.Load):
        return False
    name = resolved(node, names)
    if name in HELPED | {"psycopg.AsyncConnection.connect"}:
        return True
    if name.startswith("psycopg_pool.") and name.split(".")[-1].endswith("Pool"):
        return True
    # The receiver is often a parameter, so any get_connection counts, except
    # that of the owner's SQLite module.
    if isinstance(node, ast.Attribute):
        return node.attr == "get_connection" and dotted(node.value, names) != "sprintctl.db"
    return name.endswith(".get_connection") and name != "sprintctl.db.get_connection"


def is_driver(module: str) -> bool:
    return module.split(".")[0] in {"psycopg", "psycopg_pool", *OTHER_DRIVERS}


def forbidden_statement(node: ast.AST, names: dict[str, str]) -> bool:
    """Another driver, a star import, a driver loaded by name or bound to a new name."""
    if isinstance(node, ast.Import):
        return any(alias.name.split(".")[0] in OTHER_DRIVERS for alias in node.names)
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        star = any(alias.name == "*" for alias in node.names)
        return not node.level and (module.split(".")[0] in OTHER_DRIVERS
                                   or star and (is_driver(module) or module.startswith("sprintctl")))
    values: list[ast.AST] = []
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr, ast.Return)) and node.value is not None:
        values = [node.value]
    elif isinstance(node, ast.Call):
        called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        called = names.get(called, called).split(".")[-1]
        first = node.args[0] if node.args else None
        if called in {"import_module", "__import__"} and isinstance(first, ast.Constant):
            return is_driver(str(first.value))
        values = [*node.args, *(keyword.value for keyword in node.keywords)]
    elif isinstance(node, ast.arguments):
        values = [*node.defaults, *(value for value in node.kw_defaults if value is not None)]
    values = [item for value in values
              for item in (value.elts if isinstance(value, (ast.Tuple, ast.List)) else [value])]
    return any(resolved(value, names) in DRIVER_OBJECTS for value in values)


def references(source: str) -> list[int]:
    """Lines that reach a connect function other than through the helper."""
    tree = ast.parse(source)
    names: dict[str, str] = {}
    helpers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                names[alias.asname or root] = alias.name if alias.asname else root
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                local = alias.asname or alias.name
                if node.module.split(".")[-1] == "_connect" and alias.name == "connect":
                    helpers.add(local)
                elif not node.level:
                    names[local] = f"{node.module}.{alias.name}"
    # A synchronous driver function handed to the helper as the operation to run.
    guarded = {id(node.args[0]) for node in ast.walk(tree)
               if isinstance(node, ast.Call) and node.args
               and isinstance(node.func, ast.Name) and node.func.id in helpers
               and resolved(node.args[0], names) in HELPED}
    return sorted(node.lineno for node in ast.walk(tree) if id(node) not in guarded
                  and (forbidden(node, names) or forbidden_statement(node, names)))


def scan(root: Path) -> Counter[str]:
    found: Counter[str] = Counter()
    for path in [*root.glob("packages/*/src/**/*.py"), *root.glob("scripts/**/*.py")]:
        if path.name != HELPER:
            count = len(references(path.read_text(encoding="utf-8")))
            if count:
                found[path.relative_to(root).as_posix()] = count
    return found


def check(found: Counter[str], exceptions: dict[str, tuple[int, str]]) -> None:
    assert dict(found) == {path: count for path, (count, _) in exceptions.items()}


def test_connections_are_opened_through_the_helper():
    check(scan(ROOT), EXCEPTIONS)


def test_the_helper_copies_are_identical():
    assert sorted(ROOT.glob(f"packages/*/src/*/{HELPER}")) == COPIES
    assert len({path.read_bytes() for path in COPIES}) == 1


@pytest.mark.parametrize("source", [
    "import psycopg\npsycopg.connect(dsn)",
    "import psycopg as driver\ndriver.connect(dsn)",
    "from psycopg import connect\nconnect(dsn)",
    "from psycopg import connect as open_it\nopen_it(dsn)",
    "import psycopg\npsycopg.Connection.connect(dsn)",
    "from psycopg import Connection\nConnection.connect(dsn)",
    "from psycopg.connection import Connection as C\nC.connect(dsn)",
    "import psycopg\npsycopg.AsyncConnection.connect(dsn)",
    "from psycopg import AsyncConnection\nAsyncConnection.connect(dsn)",
    "from psycopg_pool import ConnectionPool\nConnectionPool(dsn)",
    "from psycopg_pool import AsyncConnectionPool as P\nP(dsn)",
    "import psycopg_pool\npsycopg_pool.NullConnectionPool(dsn)",
    "import psycopg\nfactory = psycopg.connect",
    "from psycopg import connect\nStore(lambda: None, connect)",
    "import psycopg\nother(psycopg.connect, dsn)",
    "from ._connect import connect\nimport psycopg\nconnect(build, psycopg.connect(dsn))",
    "from sprintctl import pg\npg.get_connection(dsn)",
    "def lease(work_pg):\n    return work_pg.get_connection(dsn)",
    "from sprintctl.pg import get_connection\nget_connection(dsn)",
    "from sprintctl import pg\nopener = pg.get_connection",
    "from ._connect import connect\nimport psycopg\nconnect(psycopg.AsyncConnection.connect, dsn)",
    "from ._connect import connect\nfrom psycopg_pool import ConnectionPool\nconnect(ConnectionPool, dsn)",
    "from ._connect import connect\nfrom sprintctl import pg\nconnect(pg.get_connection, dsn)",
    "import psycopg\npg = psycopg\npg.connect(dsn)",
    "import psycopg\nC = psycopg.Connection\nC.connect(dsn)",
    "import psycopg\ngetattr(psycopg, name)(dsn)",
    "from psycopg import *",
    "from sprintctl.pg import *",
    "import importlib\nimportlib.import_module('psycopg').connect(dsn)",
    "from importlib import import_module as load\nload('psycopg_pool')",
    "__import__('psycopg')",
    "import psycopg2",
    "from asyncpg import connect",
    "import pg8000.native",
])
def test_an_unguarded_connect_is_reported(tmp_path, source):
    target = tmp_path / "scripts" / "extra.py"
    target.parent.mkdir()
    target.write_text(source)
    with pytest.raises(AssertionError):
        check(scan(tmp_path), {})


@pytest.mark.parametrize("source", [
    "from ._connect import connect\nimport psycopg\nconnect(psycopg.connect, dsn)",
    "from vuoro_service._connect import connect as guarded\nfrom psycopg import connect\nguarded(connect, dsn)",
    "from sprintctl import db\ndb.get_connection(path)",
    "import psycopg\ndef use(conn: psycopg.Connection[object]) -> None: ...",
])
def test_a_guarded_or_unrelated_use_is_not_reported(source):
    assert references(source) == []


@pytest.mark.parametrize("found", [Counter(), Counter({"scripts/a.py": 2})])
def test_an_exception_that_no_longer_matches_is_reported(found):
    with pytest.raises(AssertionError):
        check(found, {"scripts/a.py": (1, "why")})


def test_the_usage_copies_are_identical():
    copies = sorted(ROOT.glob("packages/*/src/*/_usage.py"))
    assert [path.parent.name for path in copies] == ["vuoro_budget", "vuoro_service", "vuoro_workspace"]
    assert len({path.read_bytes() for path in copies}) == 1
