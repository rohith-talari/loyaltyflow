-- Canonical PostgreSQL schema overview for LoyaltyFlow Salon Template (single-tenant).
-- Deploy migrations with: flask --app migrate.py db upgrade
-- (0001_single_tenant_initial.py creates every table from app/models.py and installs the triggers below.)

CREATE TABLE IF NOT EXISTS salon_settings (
  id varchar(16) PRIMARY KEY DEFAULT 'salon' CHECK (id = 'salon'),
  salon_name varchar(160),
  salon_slug varchar(80),
  is_suspended boolean NOT NULL DEFAULT false,
  suspended_reason varchar(255),
  suspended_at timestamptz,
  suspended_by varchar(120),
  admin_secret_hash varchar(64),
  admin_secret_rotated_at timestamptz,
  admin_secret_prev_hash varchar(64),
  admin_secret_prev_expires_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Core salon tables created by SQLAlchemy metadata in migration 0001:
-- salons, staff, staff_credentials, owner_email_codes, refresh_tokens,
-- customer_accounts, customers, member_token_history, customer_profiles,
-- customer_badges, customer_auth_codes, customer_refresh_tokens, consent_records,
-- loyalty_programs, daily_qrs, visits, stamp_ledger, referral_awards, rewards,
-- messages, email_quota_usage, sms_quota_usage, idempotency_keys, audit_logs,
-- salon_services, service_staff, visit_services, salon_menu_photos, salon_updates,
-- push_subscriptions, customer_inbox_items, salon_push_usage, salon_google_review_clicks.

-- Database-level immutability enforcement for append-only tables:
CREATE OR REPLACE FUNCTION prevent_immutable_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Table % is append-only and cannot be modified via %', TG_TABLE_NAME, TG_OP;
END;
$$;

CREATE TRIGGER trg_audit_logs_immutable
  BEFORE UPDATE OR DELETE ON audit_logs
  FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();

CREATE TRIGGER trg_stamp_ledger_immutable
  BEFORE UPDATE OR DELETE ON stamp_ledger
  FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();

CREATE TRIGGER trg_consent_records_immutable
  BEFORE UPDATE OR DELETE ON consent_records
  FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();

CREATE TRIGGER trg_visit_services_immutable
  BEFORE UPDATE OR DELETE ON visit_services
  FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();
