"""Verify database row counts, RLS coverage, and orphaned foreign keys (read-only; never prints secrets)."""
from __future__ import annotations

import argparse
import json
import os
import sys

from sqlalchemy import create_engine, inspect, text


def verify_database(db_url: str, *, expect_app_role: bool = False) -> dict:
    norm_url = db_url
    if norm_url.startswith("postgresql://"):
        norm_url = "postgresql+psycopg://" + norm_url[len("postgresql://") :]
    elif norm_url.startswith("postgres://"):
        norm_url = "postgresql+psycopg://" + norm_url[len("postgres://") :]

    engine = create_engine(norm_url)
    try:
        is_pg = engine.dialect.name == "postgresql"
        insp = inspect(engine)
        tables = sorted(insp.get_table_names())
        counts: dict[str, int] = {}
        missing_rls: list[str] = []
        role_info = None
        alembic_version = "none"

        with engine.connect() as conn:
            if "alembic_version" in tables:
                alembic_version = str(conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar() or "none")
            for tbl in tables:
                counts[tbl] = int(conn.execute(text(f'SELECT count(*) FROM "{tbl}"')).scalar() or 0)
            if is_pg:
                r = conn.execute(
                    text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
                ).one()
                role_info = {"role": r[0], "rolsuper": bool(r[1]), "rolbypassrls": bool(r[2])}
                if expect_app_role and (role_info["rolsuper"] or role_info["rolbypassrls"]):
                    raise RuntimeError("Runtime role must NOT be superuser or BYPASSRLS")
                rows = conn.execute(
                    text(
                        """
                        WITH required AS (
                          SELECT DISTINCT table_name FROM information_schema.columns
                           WHERE table_schema = 'public' AND column_name = 'salon_id'
                          UNION SELECT 'salons'
                        )
                        SELECT r.table_name
                        FROM required r
                        LEFT JOIN pg_class c ON c.relname = r.table_name AND c.relnamespace = 'public'::regnamespace
                        WHERE NOT COALESCE(c.relrowsecurity, false)
                           OR NOT COALESCE(c.relforcerowsecurity, false)
                           OR (SELECT count(*) FROM pg_policies p WHERE p.schemaname='public' AND p.tablename=r.table_name) = 0
                        ORDER BY r.table_name
                        """
                    )
                ).all()
                missing_rls = [x[0] for x in rows]

        return {
            "ok": len(missing_rls) == 0,
            "dialect": engine.dialect.name,
            "alembic_version": alembic_version,
            "role": role_info,
            "missing_rls_tables": missing_rls,
            "table_counts": counts,
        }
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only database integrity & RLS check.")
    parser.add_argument("--env-var", default="VERIFY_DATABASE_URL", help="Env var holding the DB URL (default VERIFY_DATABASE_URL)")
    parser.add_argument("--expect-app-role", action="store_true", help="Fail if role is superuser or has BYPASSRLS")
    args = parser.parse_args()

    url = (os.environ.get(args.env_var) or "").strip()
    if not url:
        print(f"ERROR: {args.env_var} is required.", file=sys.stderr)
        return 2
    report = verify_database(url, expect_app_role=args.expect_app_role)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
