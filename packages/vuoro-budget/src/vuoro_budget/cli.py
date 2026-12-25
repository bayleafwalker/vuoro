"""``vuoro-budget`` operator commands.

``migrate`` runs DDL and is for the migration role only. ``check`` only reads
and exits 2 when the schema cannot serve this release. ``inventory`` and
``runtime-grants`` need no database.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from ._usage import Parser

DSN_ENV = "VUORO_BUDGET_DSN"


def main(argv: Sequence[str] | None = None) -> int:
    from .inventory import InventoryError, load_inventory, render_markdown
    from .migrations import DEFAULT_SCHEMA, SchemaMigrationError, compatibility, migrate_schema, runtime_grants

    parser = Parser(prog="vuoro-budget", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (("migrate", "apply pending migrations (migration role)"),
                       ("check", "check schema compatibility (read-only)")):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("--dsn", default=os.environ.get(DSN_ENV),
                         help=f"PostgreSQL DSN (default ${DSN_ENV}). Prefer ${DSN_ENV}: other processes can read arguments")
        cmd.add_argument("--schema", default=DEFAULT_SCHEMA)
        if name == "check":
            cmd.add_argument("--runtime-role", help="expected runtime role (default: current role)")
    grants = sub.add_parser("runtime-grants", help="print the GRANT statements for the runtime role")
    grants.add_argument("--role", required=True)
    grants.add_argument("--schema", default=DEFAULT_SCHEMA)
    listing = sub.add_parser("inventory", help="validate the spend-control inventory and print it as Markdown")
    listing.add_argument("--file", type=Path, help="another inventory document (default: the packaged one)")
    args = parser.parse_args(argv)

    if args.command == "inventory":
        try:
            print(render_markdown(load_inventory(args.file.read_text(encoding="utf-8") if args.file else None)), end="")
        except (InventoryError, OSError, json.JSONDecodeError) as exc:
            print(f"vuoro-budget: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.command == "runtime-grants":
        print("\n".join(f"{statement};" for statement in runtime_grants(args.role, args.schema)))
        return 0
    if not args.dsn:
        parser.error(f"--dsn or ${DSN_ENV} is required")

    import psycopg

    from ._connect import connect

    with connect(psycopg.connect, args.dsn, autocommit=True) as conn:
        try:
            if args.command == "migrate":
                print(json.dumps(dataclasses.asdict(migrate_schema(conn, args.schema)), sort_keys=True))
                return 0
            report = compatibility(conn, args.schema, args.runtime_role)
        except SchemaMigrationError as exc:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            return 2
    print(json.dumps(report.to_dict(), sort_keys=True))
    return 0 if report.compatible else 2


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
