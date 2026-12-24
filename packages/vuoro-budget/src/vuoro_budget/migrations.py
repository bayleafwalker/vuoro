"""Owner-held migrations for the PostgreSQL ``commitment`` schema.

Same pattern as ``vuoro_workspace.migrations``: an advisory transaction lock,
a one-row ``schema_version`` table, a digest ledger checked through
``vuoro_schema_runtime`` and a MIN == MAX == CURRENT gate. Runtime code calls
:func:`require_compatible_schema`, which only reads. There is no startup mode
that migrates: DDL runs only through ``vuoro-budget migrate``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from vuoro_schema_runtime import (
    CompatibilityReport,
    MigrationResult,
    SchemaCompatibilityError,
    compatibility_report,
    identifier,
    migration_asset,
    render_schema_sql,
    validate_contiguous_migrations,
)

DOMAIN_API_VERSION = "vuoro-budget/v1"
DEFAULT_SCHEMA = "commitment"
CURRENT_SCHEMA_VERSION = 1
MINIMUM_SCHEMA_VERSION = 1
MAXIMUM_SCHEMA_VERSION = CURRENT_SCHEMA_VERSION
MIGRATION_LOCK_TIMEOUT_ENV = "VUORO_BUDGET_MIGRATION_LOCK_TIMEOUT"
# "CMIT", "BUDG": stable across releases; taken before inspecting state.
SCHEMA_MIGRATION_LOCK_KEYS = (0x434D4954, 0x42554447)


class SchemaMigrationError(RuntimeError):
    """The migration ledger is malformed or newer than this migrator."""


# ``amount < 1e18`` also refuses NaN and Infinity, which PostgreSQL sorts above every number.
_V1 = r"""
CREATE TABLE __SCHEMA__.schema_version (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  version integer NOT NULL CHECK (version >= 1)
);
CREATE TABLE __SCHEMA__.schema_migration (
  version integer PRIMARY KEY,
  name text NOT NULL,
  sha256 text NOT NULL,
  applied_at timestamptz NOT NULL DEFAULT now()
);

-- One budget per commitment and currency: a second attempt cannot open its own.
CREATE TABLE __SCHEMA__.budget (
  budget_id text PRIMARY KEY,
  workspace_id text NOT NULL CHECK (length(workspace_id) > 0),
  repo_id text NOT NULL CHECK (repo_id ~ '^[a-z0-9][a-z0-9._:/-]*$'),
  work_item_id bigint NOT NULL CHECK (work_item_id > 0),
  currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
  limit_amount numeric NOT NULL CHECK (limit_amount >= 0 AND limit_amount < 1e18),
  revision bigint NOT NULL DEFAULT 1,
  created_by text NOT NULL,
  created_at timestamptz NOT NULL,
  CONSTRAINT budget_commitment_unique UNIQUE (workspace_id, repo_id, work_item_id, currency)
);

-- run_id and attempt_id are sprintctl identifiers. ``phase`` is the state of
-- the money hold, not of the attempt, which sprintctl owns.
CREATE TABLE __SCHEMA__.reservation (
  reservation_id text PRIMARY KEY,
  budget_id text NOT NULL REFERENCES __SCHEMA__.budget,
  attempt_id text NOT NULL CHECK (attempt_id ~ '^(att|attempt)_[0-9A-HJKMNP-TV-Z]{26}$'),
  run_id text CHECK (run_id ~ '^run_[0-9A-HJKMNP-TV-Z]{26}$'),
  provider text NOT NULL,
  route text NOT NULL,
  amount numeric NOT NULL CHECK (amount > 0 AND amount < 1e18),
  phase text NOT NULL CHECK (phase IN ('held','released','expired','dispatched','finished')),
  control_type text NOT NULL CHECK (control_type IN ('enforced_cap','quota','alert','none','unknown')),
  control_scope text NOT NULL,
  enforced_limit numeric CHECK (enforced_limit > 0 AND enforced_limit <= amount),
  enforcement_ref text,
  cap_overshoot text CHECK (cap_overshoot IN ('time','requests','undocumented')),
  enforcement_delay_seconds bigint CHECK (enforcement_delay_seconds > 0),
  reporting_delay_seconds bigint CHECK (reporting_delay_seconds >= 0),
  max_spend_per_hour numeric CHECK (max_spend_per_hour > 0 AND max_spend_per_hour < 1e18),
  inventory_digest text NOT NULL CHECK (inventory_digest ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL,
  expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
  dispatched_at timestamptz,
  finished_at timestamptz,
  provider_end text CHECK (provider_end IN ('completed','failed','cancelled')),
  cancel_requested_at timestamptz,
  cancel_state text CHECK (cancel_state IN ('before_dispatch','in_flight','after_completion')),
  UNIQUE (budget_id, reservation_id),
  CHECK ((phase IN ('dispatched','finished')) = (dispatched_at IS NOT NULL)),
  CHECK ((phase = 'finished') = (finished_at IS NOT NULL)),
  CHECK ((finished_at IS NULL) = (provider_end IS NULL)),
  CHECK ((cancel_state IS NULL) = (cancel_requested_at IS NULL)),
  CHECK ((enforced_limit IS NULL) = (enforcement_ref IS NULL)),
  CHECK ((enforced_limit IS NULL) = (cap_overshoot IS NULL)),
  CHECK (enforced_limit IS NULL OR control_type = 'enforced_cap')
);

-- Append-only. A null amount is a report whose cost is unknown.
CREATE TABLE __SCHEMA__.cost_report (
  workspace_id text NOT NULL,
  provider text NOT NULL,
  report_ref text NOT NULL,
  revision integer NOT NULL CHECK (revision >= 1),
  budget_id text NOT NULL REFERENCES __SCHEMA__.budget,
  reservation_id text,
  amount numeric CHECK (amount >= 0 AND amount < 1e18),
  currency text CHECK (currency ~ '^[A-Z]{3}$'),
  basis text NOT NULL CHECK (basis IN ('billed','estimated')),
  final boolean NOT NULL,
  evidence_ref text NOT NULL CHECK (length(evidence_ref) > 0),
  recorded_by text NOT NULL,
  recorded_at timestamptz NOT NULL,
  PRIMARY KEY (workspace_id, provider, report_ref, revision),
  FOREIGN KEY (budget_id, reservation_id) REFERENCES __SCHEMA__.reservation (budget_id, reservation_id),
  CHECK ((amount IS NULL) = (currency IS NULL)),
  CHECK (NOT final OR (basis = 'billed' AND amount IS NOT NULL))
);
CREATE INDEX cost_report_budget ON __SCHEMA__.cost_report (budget_id);

-- Append-only: who asked for what, and the answer a replay gets back.
CREATE TABLE __SCHEMA__.operation (
  workspace_id text NOT NULL,
  principal_id text NOT NULL,
  idempotency_key text NOT NULL CHECK (idempotency_key ~ '^[A-Za-z0-9._:-]{8,128}$'),
  operation text NOT NULL,
  request_digest text NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
  result jsonb NOT NULL,
  created_at timestamptz NOT NULL,
  PRIMARY KEY (workspace_id, principal_id, idempotency_key)
);
"""

MIGRATIONS = validate_contiguous_migrations((migration_asset(1, "initial-commitment-budget", _V1),))


def _schema_exists(cur: Any, schema: str) -> bool:
    cur.execute("SELECT to_regclass(%s) AS rel", (f'"{schema}".schema_version',))
    return _first(cur.fetchone()) is not None


def _first(row: Any) -> Any:
    if row is None:
        return None
    if isinstance(row, Mapping):
        return next(iter(row.values()))
    return row[0]


def read_schema_state(cur: Any, schema: str) -> tuple[int | None, list[tuple[int, str, str]]]:
    """Return (version, ledger) using SELECT only. Raises on an ambiguous version table."""
    identifier(schema, "schema")
    if not _schema_exists(cur, schema):
        return None, []
    cur.execute(f'SELECT count(*), min(version), max(version) FROM "{schema}".schema_version')
    row = cur.fetchone()
    values = list(row.values()) if isinstance(row, Mapping) else list(row)
    count, minimum, maximum = values
    if count != 1 or minimum != maximum:
        raise SchemaMigrationError("schema_version must contain exactly one unambiguous version row")
    cur.execute(f'SELECT version, name, sha256 FROM "{schema}".schema_migration ORDER BY version')
    ledger = [tuple(r.values()) if isinstance(r, Mapping) else tuple(r) for r in cur.fetchall()]
    return int(minimum), ledger  # type: ignore[return-value]


def compatibility(conn: Any, schema: str = DEFAULT_SCHEMA, runtime_role: str | None = None) -> CompatibilityReport:
    """Check the installed schema against this release (SELECT only).

    ``runtime_role`` is the configured runtime role; when omitted the role
    check is satisfied by the current role (single-role development use).
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT current_user, role.rolsuper, role.rolcreatedb, role.rolcreaterole, "
            "CASE WHEN to_regnamespace(%s) IS NOT NULL "
            "THEN (has_schema_privilege(current_user, %s, 'CREATE') OR EXISTS ("
            "SELECT 1 FROM pg_class AS relation JOIN pg_namespace AS namespace "
            "ON namespace.oid = relation.relnamespace "
            "WHERE namespace.nspname = %s AND relation.relowner = ("
            "SELECT oid FROM pg_roles WHERE rolname = current_user))) ELSE false END "
            "FROM pg_roles AS role WHERE role.rolname = current_user",
            (schema, schema, schema),
        )
        role_row = cur.fetchone()
        values = list(role_row.values()) if isinstance(role_row, Mapping) else list(role_row)
        current_role, is_superuser, can_create_database, can_create_role, can_create_schema = values
        extra: list[str] = []
        if runtime_role is not None and any(
            (is_superuser, can_create_database, can_create_role, can_create_schema)
        ):
            extra.append("runtime_role_has_ddl_capability")
        try:
            version, ledger = read_schema_state(cur, schema)
        except SchemaMigrationError:
            version, ledger = None, []
            extra.append("schema_version_ambiguous")
    if not conn.autocommit:
        conn.rollback()
    if version is not None and (not ledger or max(r[0] for r in ledger) != version):
        extra.append("schema_version_ledger_mismatch")
    report = compatibility_report(
        MIGRATIONS,
        ledger or None,
        schema=schema,
        domain_api_version=DOMAIN_API_VERSION,
        minimum_schema_version=MINIMUM_SCHEMA_VERSION,
        maximum_schema_version=MAXIMUM_SCHEMA_VERSION,
        current_role=current_role,
        configured_role=runtime_role if runtime_role is not None else current_role,
    )
    if extra:
        report = replace(report, compatible=False, reasons=tuple(dict.fromkeys(extra + list(report.reasons))))
    return report


def require_compatible_schema(conn: Any, schema: str = DEFAULT_SCHEMA, runtime_role: str | None = None) -> CompatibilityReport:
    """Fail closed unless the installed schema is exactly supported; never runs DDL."""
    report = compatibility(conn, schema, runtime_role)
    if not report.compatible:
        raise SchemaCompatibilityError(
            f"commitment budget schema {schema!r} is incompatible "
            f"(installed={report.installed_schema_version}, supported="
            f"{MINIMUM_SCHEMA_VERSION}..{MAXIMUM_SCHEMA_VERSION}, reasons={list(report.reasons)}); "
            "run `vuoro-budget migrate` as the migration role first"
        )
    return report


def migrate_schema(conn: Any, schema: str = DEFAULT_SCHEMA) -> MigrationResult:
    """Apply pending migrations under the global advisory transaction lock."""
    identifier(schema, "schema")
    applied: list[int] = []
    with conn.transaction():
        with conn.cursor() as cur:
            # lock_timeout first, so neither the advisory lock nor a DDL lock
            # can queue indefinitely; the operator or Job retries.
            cur.execute(
                "SELECT set_config('lock_timeout', %s, true)",
                (os.environ.get(MIGRATION_LOCK_TIMEOUT_ENV, "5s"),),
            )
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s)", SCHEMA_MIGRATION_LOCK_KEYS)
            version, ledger = read_schema_state(cur, schema)
            if version is not None and version > CURRENT_SCHEMA_VERSION:
                raise SchemaMigrationError(
                    f"schema is newer than this migrator (installed={version}, current={CURRENT_SCHEMA_VERSION})"
                )
            by_version = {a.version: a for a in MIGRATIONS}
            for row_version, name, digest in ledger:
                asset = by_version.get(row_version)
                if asset is None or asset.name != name or asset.sha256 != digest:
                    raise SchemaMigrationError(f"migration ledger drift at version {row_version}")
            cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            for asset in MIGRATIONS:
                if version is not None and asset.version <= version:
                    continue
                cur.execute(render_schema_sql(asset.sql, schema))
                cur.execute(
                    f'INSERT INTO "{schema}".schema_migration (version, name, sha256) VALUES (%s, %s, %s)',
                    (asset.version, asset.name, asset.sha256),
                )
                cur.execute(
                    f'INSERT INTO "{schema}".schema_version (singleton, version) VALUES (true, %s) '
                    "ON CONFLICT (singleton) DO UPDATE SET version = EXCLUDED.version",
                    (asset.version,),
                )
                applied.append(asset.version)
            cur.execute("SELECT current_user")
            role = _first(cur.fetchone())
    return MigrationResult(
        schema=schema,
        installed_version=CURRENT_SCHEMA_VERSION,
        applied_versions=tuple(applied),
        migration_role=role,
    )


def runtime_grants(role: str, schema: str = DEFAULT_SCHEMA) -> tuple[str, ...]:
    """Statements the migration role runs once for the runtime role. Reports and operations stay append-only."""
    role, schema = f'"{identifier(role, "role")}"', f'"{identifier(schema, "schema")}"'
    return (
        f"GRANT USAGE ON SCHEMA {schema} TO {role}",
        f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {role}",
        f"GRANT INSERT ON {schema}.budget, {schema}.reservation, {schema}.cost_report, {schema}.operation TO {role}",
        f"GRANT UPDATE ON {schema}.budget, {schema}.reservation TO {role}",
    )
