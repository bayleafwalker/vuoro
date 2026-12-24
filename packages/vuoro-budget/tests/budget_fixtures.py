"""Disposable PostgreSQL and a small test bench for the budget store.

Set ``VUORO_BUDGET_TEST_PG_BIN`` to a PostgreSQL bin directory: a throwaway
cluster is created on a private Unix socket and removed afterwards. Without it
database tests skip, or fail when ``VUORO_BUDGET_REQUIRE_PG=1`` (CI).
"""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from vuoro_budget import BudgetStore, Caller, migrate_schema

PG_BIN_ENV = "VUORO_BUDGET_TEST_PG_BIN"
REQUIRE_ENV = "VUORO_BUDGET_REQUIRE_PG"
CALLER = Caller("ws-1", "agent-1")
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def attempt(n: int) -> str:
    return "att_" + "0" * 24 + _ALPHABET[n // 32] + _ALPHABET[n % 32]


@pytest.fixture(scope="session")
def pg_dsn() -> Iterator[str]:
    pg_bin = os.environ.get(PG_BIN_ENV)
    if not pg_bin:
        reason = f"set {PG_BIN_ENV} to a PostgreSQL bin directory"
        if os.environ.get(REQUIRE_ENV) == "1":
            pytest.fail(f"{REQUIRE_ENV}=1 but no PostgreSQL: {reason}")
        pytest.skip(reason)
    bin_dir = Path(pg_bin)
    base = Path(tempfile.mkdtemp(prefix="vbpg-", dir="/tmp"))
    data, sock = base / "data", base / "s"
    sock.mkdir()
    try:
        subprocess.run([str(bin_dir / "initdb"), "-D", str(data), "-U", "postgres", "-A", "trust", "--no-sync",
                        "-E", "UTF8", "--locale=C"], check=True, capture_output=True)
        subprocess.run([str(bin_dir / "pg_ctl"), "-D", str(data), "-l", str(base / "log"), "-w", "-o",
                        f"-k {sock} -c listen_addresses='' -c fsync=off -c max_connections=60", "start"],
                       check=True, capture_output=True)
        yield f"host={sock} user=postgres dbname=postgres"
    finally:
        subprocess.run([str(bin_dir / "pg_ctl"), "-D", str(data), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(base, ignore_errors=True)


@pytest.fixture
def pg_conn(pg_dsn: str) -> Iterator[Any]:
    import psycopg

    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        yield conn


@pytest.fixture
def schema(pg_conn: Any) -> Iterator[str]:
    name = f"cb_{uuid.uuid4().hex[:12]}"
    yield name
    pg_conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class Bench:
    """Keyword defaults for the operations, so a test states only what matters to it."""

    def __init__(self, dsn: str, schema: str) -> None:
        self.dsn, self.schema, self.clock = dsn, schema, Clock()
        self._stores: list[Any] = []
        self._keys = itertools.count()
        self.store = self.new_store(clock=self.clock)

    def new_store(self, **kwargs: Any) -> BudgetStore:
        import psycopg

        conn = psycopg.connect(self.dsn, autocommit=True)
        self._stores.append(conn)
        return BudgetStore(conn, schema=self.schema, **kwargs)

    def close(self) -> None:
        for conn in self._stores:
            conn.close()

    def key(self) -> str:
        return f"test-key-{next(self._keys)}"

    def budget(self, limit: str = "100", work_item_id: int = 1, currency: str = "USD") -> str:
        return self.store.create_budget(CALLER, repo_id="repo-1", work_item_id=work_item_id, currency=currency,
                                        limit=Decimal(limit), idempotency_key=self.key())["budget_id"]

    def reserve(self, budget: str, amount: Any = "10", n: int = 1, **kwargs: Any) -> str:
        args = {"attempt_id": attempt(n), "provider": "anthropic", "route": "messages-api",
                "amount": Decimal(amount) if isinstance(amount, str) else amount,
                "idempotency_key": self.key(), **kwargs}
        return self.store.reserve(CALLER, budget, **args)["reservation_id"]

    def dispatched(self, budget: str, amount: str = "10", n: int = 1, **kwargs: Any) -> str:
        reservation = self.reserve(budget, amount, n, **kwargs)
        self.store.mark_dispatched(CALLER, reservation, idempotency_key=self.key())
        return reservation

    def finished(self, budget: str, amount: str = "10", n: int = 1, end: str = "completed", **kwargs: Any) -> str:
        reservation = self.dispatched(budget, amount, n, **kwargs)
        self.store.mark_finished(CALLER, reservation, provider_end=end, idempotency_key=self.key())
        return reservation

    def cancel(self, reservation: str) -> dict[str, Any]:
        return self.store.cancel(CALLER, reservation, idempotency_key=self.key())

    def bill(self, budget: str, reservation: str | None, amount: str | None, ref: str = "bill-1",
             **kwargs: Any) -> dict[str, Any]:
        args = {"provider": "anthropic", "report_ref": ref, "basis": "billed", "final": amount is not None,
                "amount": None if amount is None else Decimal(amount), "currency": None if amount is None else "USD",
                "evidence_ref": "synthetic", "idempotency_key": self.key(), "reservation_id": reservation, **kwargs}
        return self.store.record_cost(CALLER, budget, **args)

    def status(self, budget: str) -> dict[str, Any]:
        return self.store.status(CALLER, budget)

    def row(self, budget: str, reservation: str) -> dict[str, Any]:
        return next(r for r in self.status(budget)["reservations"] if r["reservation_id"] == reservation)


@pytest.fixture
def bench(pg_dsn: str, pg_conn: Any, schema: str) -> Iterator[Bench]:
    migrate_schema(pg_conn, schema)
    b = Bench(pg_dsn, schema)
    yield b
    b.close()
