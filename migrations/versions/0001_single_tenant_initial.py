"""Initial single-tenant LoyaltyFlow Salon schema with immutable audit/ledger triggers.

Revision ID: 0001_single_tenant_initial
Revises:
Create Date: 2026-12-29
"""
from alembic import op
from app import models  # noqa: F401
from app.extensions import db

revision = "0001_single_tenant_initial"
down_revision = None
branch_labels = None
depends_on = None

_IMMUTABLE_TABLES = ("audit_logs", "stamp_ledger", "consent_records", "visit_services")


def upgrade():
    bind = op.get_bind()
    db.metadata.create_all(bind=bind)

    if bind.dialect.name == "postgresql":
        op.execute(
            """
            CREATE OR REPLACE FUNCTION prevent_immutable_mutation()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              RAISE EXCEPTION 'Table % is append-only and cannot be modified via %', TG_TABLE_NAME, TG_OP;
            END;
            $$;
            """
        )
        for tbl in _IMMUTABLE_TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{tbl}_immutable ON {tbl};")
            op.execute(
                f"""
                CREATE TRIGGER trg_{tbl}_immutable
                  BEFORE UPDATE OR DELETE ON {tbl}
                  FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();
                """
            )


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for tbl in _IMMUTABLE_TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS trg_{tbl}_immutable ON {tbl};")
        op.execute("DROP FUNCTION IF EXISTS prevent_immutable_mutation();")
    db.metadata.drop_all(bind=bind)
