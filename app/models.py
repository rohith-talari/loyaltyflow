"""Single-tenant SQLAlchemy models for an isolated LoyaltyFlow salon instance.

Contains zero multi-tenant host-admin or SaaS billing tables; every salon runs its own
PostgreSQL database plus a singleton `salon_settings` table for remote admin suspension
and dual-secret rotation state.
"""
import uuid
from datetime import datetime, timezone
from sqlalchemy import CheckConstraint, event, text
from sqlalchemy.orm.base import NO_VALUE
from .db_types import GUID, JSONType, UTCDateTime
from .extensions import db


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ImmutableRecordError(RuntimeError):
    """Raised when attempting to update or delete an append-only ledger/audit record."""


class SalonSettings(db.Model):
    """Singleton per-instance settings row storing suspension flag & rotated admin secret hashes."""

    __tablename__ = "salon_settings"
    id = db.Column(db.String(16), primary_key=True, default="salon")
    salon_name = db.Column(db.String(160), nullable=True)
    salon_slug = db.Column(db.String(80), nullable=True)
    is_suspended = db.Column(db.Boolean, nullable=False, default=False, server_default=text("false"))
    suspended_reason = db.Column(db.String(255), nullable=True)
    suspended_at = db.Column(UTCDateTime(), nullable=True)
    suspended_by = db.Column(db.String(120), nullable=True)
    # Only SHA-256 hashes of rotated admin bridge secrets are persisted (never plaintext).
    admin_secret_hash = db.Column(db.String(64), nullable=True)
    admin_secret_rotated_at = db.Column(UTCDateTime(), nullable=True)
    admin_secret_prev_hash = db.Column(db.String(64), nullable=True)
    admin_secret_prev_expires_at = db.Column(UTCDateTime(), nullable=True)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("id = 'salon'", name="ck_salon_settings_singleton"),
    )


class Salon(db.Model):
    __tablename__ = "salons"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    name = db.Column(db.String(160), nullable=False)
    address = db.Column(db.Text, nullable=True)
    email = db.Column(db.String(255), nullable=True)
    email_verified_at = db.Column(UTCDateTime(), nullable=True)
    daily_email_limit = db.Column(db.Integer, nullable=False, default=100)
    daily_sms_limit = db.Column(db.Integer, nullable=False, default=50)
    kiosk_token_hash = db.Column(db.String(64), nullable=True, unique=True)
    kiosk_token_created_at = db.Column(UTCDateTime(), nullable=True)
    timezone = db.Column(db.String(64), nullable=False, default="Asia/Kolkata")
    cooldown_hours = db.Column(db.Integer, nullable=False, default=20)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    geofence_radius_meters = db.Column(db.Integer, nullable=False, default=100)
    google_review_url = db.Column(db.String(500), nullable=True)
    birthday_emails_enabled = db.Column(db.Boolean, nullable=False, default=True)
    winback_emails_enabled = db.Column(db.Boolean, nullable=False, default=True)
    service_reminders_enabled = db.Column(db.Boolean, nullable=False, default=True)
    sms_reminders_enabled = db.Column(db.Boolean, nullable=False, default=False)
    push_reminders_enabled = db.Column(db.Boolean, nullable=False, default=True)
    monthly_push_limit = db.Column(db.Integer, nullable=False, default=500)
    track_staff_services = db.Column(db.Boolean, nullable=False, default=False)
    winback_days = db.Column(db.Integer, nullable=False, default=45)
    email_from_name = db.Column(db.String(120), nullable=True)
    reply_to_email = db.Column(db.String(255), nullable=True)
    privacy_policy_version = db.Column(db.String(32), nullable=False, default="2026-01")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("cooldown_hours >= 0 AND cooldown_hours <= 168", name="ck_salons_cooldown_range"),
        CheckConstraint("geofence_radius_meters >= 10 AND geofence_radius_meters <= 5000", name="ck_salons_geofence_radius"),
        CheckConstraint("winback_days >= 1 AND winback_days <= 365", name="ck_salons_winback_days"),
        CheckConstraint("daily_email_limit >= 0 AND daily_email_limit <= 50000", name="ck_salons_daily_email_limit"),
        CheckConstraint("daily_sms_limit >= 0 AND daily_sms_limit <= 50000", name="ck_salons_daily_sms_limit"),
        CheckConstraint("monthly_push_limit >= 0 AND monthly_push_limit <= 50000", name="ck_salons_monthly_push_limit"),
    )


class Staff(db.Model):
    __tablename__ = "staff"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    email = db.Column(db.String(255), nullable=False, unique=True)
    full_name = db.Column(db.String(160), nullable=False, default="")
    role = db.Column(db.String(24), nullable=False, default="staff")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint(
            "role IN ('platform_admin','owner','manager','receptionist','staff')",
            name="ck_staff_role",
        ),
        CheckConstraint(
            "(role = 'platform_admin' AND salon_id IS NULL) OR (role <> 'platform_admin' AND salon_id IS NOT NULL)",
            name="ck_staff_salon_scope",
        ),
    )


class StaffCredential(db.Model):
    __tablename__ = "staff_credentials"
    staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="CASCADE"), primary_key=True)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    email = db.Column(db.String(255), nullable=False, unique=True)
    password_hash = db.Column(db.String(255), nullable=False)
    password_changed_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)


class OwnerEmailCode(db.Model):
    """Hashed 6-digit verification codes for salon/owner email verification & password resets."""

    __tablename__ = "owner_email_codes"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="CASCADE"), nullable=False, index=True)
    email = db.Column(db.String(255), nullable=False, index=True)
    code_hash = db.Column(db.String(64), nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    expires_at = db.Column(UTCDateTime(), nullable=False, index=True)
    consumed_at = db.Column(UTCDateTime(), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_owner_email_codes_attempts"),
    )


class RefreshToken(db.Model):
    __tablename__ = "refresh_tokens"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    jti = db.Column(db.String(64), nullable=False, unique=True, index=True)
    family_id = db.Column(GUID(), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    expires_at = db.Column(UTCDateTime(), nullable=False, index=True)
    revoked_at = db.Column(UTCDateTime(), nullable=True)
    replaced_by_jti = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    ip_hash = db.Column(db.String(64), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)


class CustomerAccount(db.Model):
    """Passwordless customer login identity scoped strictly to this salon database."""

    __tablename__ = "customer_accounts"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    email = db.Column(db.String(255), nullable=False, unique=True)
    display_name = db.Column(db.String(160), nullable=False, default="")
    email_verified_at = db.Column(UTCDateTime(), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)


class Customer(db.Model):
    __tablename__ = "customers"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    account_id = db.Column(GUID(), db.ForeignKey("customer_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    member_code = db.Column(db.String(40), nullable=False, unique=True)
    display_name = db.Column(db.String(160), nullable=False)
    member_token_hash = db.Column(db.String(64), nullable=False, unique=True)
    token_version = db.Column(db.Integer, nullable=False, default=1)
    stamps_balance = db.Column(db.Integer, nullable=False, default=0)
    lifetime_stamps = db.Column(db.Integer, nullable=False, default=0)
    loyalty_badge = db.Column(db.String(32), nullable=False, default="Bronze")
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.UniqueConstraint("salon_id", "id", name="uq_customers_salon_id_id"),
        db.Index(
            "uq_customers_salon_account",
            "salon_id",
            "account_id",
            unique=True,
            postgresql_where=text("account_id IS NOT NULL"),
            sqlite_where=text("account_id IS NOT NULL"),
        ),
        CheckConstraint("stamps_balance >= 0", name="ck_customers_stamps_nonneg"),
        CheckConstraint("lifetime_stamps >= 0", name="ck_customers_lifetime_nonneg"),
        CheckConstraint("token_version >= 1", name="ck_customers_token_version"),
    )


class MemberTokenHistory(db.Model):
    __tablename__ = "member_token_history"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    token_version = db.Column(db.Integer, nullable=False)
    revoked_reason = db.Column(db.String(160), nullable=False, default="reissued")
    reissued_by_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    revoked_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)


class CustomerProfile(db.Model):
    __tablename__ = "customer_profiles"
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), primary_key=True)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    account_id = db.Column(GUID(), db.ForeignKey("customer_accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    email = db.Column(db.String(255), nullable=False)
    phone = db.Column(db.String(32), nullable=True, index=True)
    birthday = db.Column(db.Date, nullable=True)
    marketing_ok = db.Column(db.Boolean, nullable=False, default=False)
    sms_ok = db.Column(db.Boolean, nullable=False, default=False)
    push_ok = db.Column(db.Boolean, nullable=False, default=False)
    preferred_service_id = db.Column(GUID(), db.ForeignKey("salon_services.id", ondelete="SET NULL"), nullable=True)
    opted_out_at = db.Column(UTCDateTime(), nullable=True)
    opt_out_reason = db.Column(db.String(160), nullable=True)
    terms_accepted_at = db.Column(UTCDateTime(), nullable=True)
    email_verified_at = db.Column(UTCDateTime(), nullable=True)
    privacy_version = db.Column(db.String(32), nullable=False, default="2026-01")
    referral_code = db.Column(db.String(16), nullable=False, unique=True)
    referral_code_disabled = db.Column(db.Boolean, nullable=False, default=False)
    referred_by = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.UniqueConstraint("salon_id", "email", name="uq_customer_profile_salon_email"),
        db.Index(
            "uq_customer_profiles_salon_account",
            "salon_id",
            "account_id",
            unique=True,
            postgresql_where=text("account_id IS NOT NULL"),
            sqlite_where=text("account_id IS NOT NULL"),
        ),
        CheckConstraint("referred_by IS NULL OR referred_by <> customer_id", name="ck_no_self_referral"),
    )


class CustomerBadge(db.Model):
    """Permanent earned loyalty badges per customer (Bronze at signup, Silver 4, Gold 8, VIP 16)."""

    __tablename__ = "customer_badges"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    badge = db.Column(db.String(16), nullable=False)
    source_visit_id = db.Column(GUID(), db.ForeignKey("visits.id", ondelete="SET NULL"), nullable=True)
    unlocked_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        db.UniqueConstraint("customer_id", "badge", name="uq_customer_badges_customer_badge"),
        db.Index("ix_customer_badges_salon_badge", "salon_id", "badge"),
        CheckConstraint("badge IN ('Bronze','Silver','Gold','VIP')", name="ck_customer_badges_name"),
    )


class CustomerAuthCode(db.Model):
    """Hashed one-time email codes for customer signup, login, and existing-card claiming."""

    __tablename__ = "customer_auth_codes"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    email = db.Column(db.String(255), nullable=False, index=True)
    purpose = db.Column(db.String(16), nullable=False)
    code_hash = db.Column(db.String(64), nullable=False)
    pending_name = db.Column(db.String(160), nullable=True)
    pending_phone = db.Column(db.String(32), nullable=True)
    pending_birthday = db.Column(db.Date, nullable=True)
    pending_ref_code = db.Column(db.String(16), nullable=True)
    pending_marketing_ok = db.Column(db.Boolean, nullable=False, default=False)
    pending_sms_ok = db.Column(db.Boolean, nullable=False, default=False)
    pending_terms_accepted = db.Column(db.Boolean, nullable=False, default=False)
    claim_customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=True)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    expires_at = db.Column(UTCDateTime(), nullable=False, index=True)
    consumed_at = db.Column(UTCDateTime(), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        db.Index("ix_customer_auth_codes_lookup", "salon_id", "email", "purpose", "created_at"),
        CheckConstraint("purpose IN ('signup','login','claim')", name="ck_customer_auth_codes_purpose"),
        CheckConstraint("attempts >= 0", name="ck_customer_auth_codes_attempts"),
    )


class CustomerRefreshToken(db.Model):
    __tablename__ = "customer_refresh_tokens"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=True, index=True)
    account_id = db.Column(GUID(), db.ForeignKey("customer_accounts.id", ondelete="CASCADE"), nullable=True, index=True)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    jti = db.Column(db.String(64), nullable=False, unique=True, index=True)
    family_id = db.Column(GUID(), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    expires_at = db.Column(UTCDateTime(), nullable=False, index=True)
    revoked_at = db.Column(UTCDateTime(), nullable=True)
    replaced_by_jti = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    ip_hash = db.Column(db.String(64), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)


class ConsentRecord(db.Model):
    """Append-only privacy & consent ledger."""

    __tablename__ = "consent_records"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    channel = db.Column(db.String(16), nullable=False)
    purpose = db.Column(db.String(32), nullable=False)
    action = db.Column(db.String(16), nullable=False)
    source = db.Column(db.String(32), nullable=False)
    policy_version = db.Column(db.String(32), nullable=False, default="2026-01")
    note = db.Column(db.String(255), nullable=True)
    ip_hash = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        CheckConstraint("channel IN ('email','sms','terms','push')", name="ck_consent_channel"),
        CheckConstraint("action IN ('opt_in','opt_out','accepted')", name="ck_consent_action"),
    )


class LoyaltyProgram(db.Model):
    __tablename__ = "loyalty_programs"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, unique=True)
    stamps_required = db.Column(db.Integer, nullable=False, default=8)
    reward_name = db.Column(db.String(160), nullable=False, default="Free service")
    reward_validity_days = db.Column(db.Integer, nullable=False, default=30)
    referrals_enabled = db.Column(db.Boolean, nullable=False, default=True)
    referral_bonus_stamps = db.Column(db.Integer, nullable=False, default=1)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("stamps_required >= 2 AND stamps_required <= 50", name="ck_program_stamps_required"),
        CheckConstraint("reward_validity_days >= 1 AND reward_validity_days <= 365", name="ck_program_validity_days"),
        CheckConstraint("referral_bonus_stamps >= 0 AND referral_bonus_stamps <= 10", name="ck_program_ref_bonus"),
    )


class DailyQr(db.Model):
    __tablename__ = "daily_qrs"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    local_date = db.Column(db.Date, nullable=False)
    window_start = db.Column(UTCDateTime(), nullable=True)
    expires_at = db.Column(UTCDateTime(), nullable=True, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    status = db.Column(db.String(16), nullable=False, default="active")
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    rotated_at = db.Column(UTCDateTime(), nullable=True)

    __table_args__ = (
        db.UniqueConstraint("salon_id", "window_start", name="uq_daily_qr_salon_window"),
        db.Index("ix_daily_qrs_salon_status_expires", "salon_id", "status", "expires_at"),
        CheckConstraint("status IN ('active','expired')", name="ck_daily_qr_status"),
    )


class Visit(db.Model):
    __tablename__ = "visits"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    daily_qr_id = db.Column(GUID(), db.ForeignKey("daily_qrs.id"), nullable=False)
    source = db.Column(db.String(16), nullable=False, default="qr_scan")
    status = db.Column(db.String(16), nullable=False, default="stamped")
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    accuracy_meters = db.Column(db.Float, nullable=True)
    distance_meters = db.Column(db.Float, nullable=True)
    stamped_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    service_id = db.Column(GUID(), db.ForeignKey("salon_services.id", ondelete="SET NULL"), nullable=True)
    tracking_enabled_at_visit = db.Column(db.Boolean, nullable=False, default=False)
    details_status = db.Column(db.String(16), nullable=False, default="not_tracked")
    details_saved_at = db.Column(UTCDateTime(), nullable=True)
    details_skipped_at = db.Column(UTCDateTime(), nullable=True)
    details_saved_by_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    voided_at = db.Column(UTCDateTime(), nullable=True)
    voided_by_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    void_reason = db.Column(db.String(255), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        db.Index("ix_visit_customer_salon_status_stamped", "customer_id", "salon_id", "status", "stamped_at"),
        db.Index("ix_visit_customer_salon_created", "customer_id", "salon_id", "created_at"),
        db.Index(
            "ix_visits_salon_pending_details",
            "salon_id",
            "details_status",
            "stamped_at",
            postgresql_where=text("status = 'stamped' AND details_status = 'pending'"),
            sqlite_where=text("status = 'stamped' AND details_status = 'pending'"),
        ),
        db.Index(
            "uq_visits_customer_qr_stamped",
            "customer_id",
            "daily_qr_id",
            unique=True,
            postgresql_where=text("status = 'stamped'"),
            sqlite_where=text("status = 'stamped'"),
        ),
        CheckConstraint("source IN ('qr_scan')", name="ck_visit_source"),
        CheckConstraint("status IN ('stamped','voided')", name="ck_visit_status"),
        CheckConstraint(
            "details_status IN ('not_tracked','pending','saved','skipped')",
            name="ck_visit_details_status",
        ),
    )


class StampLedger(db.Model):
    """Append-only stamp ledger recording every stamp credit and debit."""

    __tablename__ = "stamp_ledger"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    visit_id = db.Column(GUID(), db.ForeignKey("visits.id"), nullable=True, index=True)
    entry_type = db.Column(db.String(24), nullable=False, default="visit_stamp")
    delta = db.Column(db.Integer, nullable=False)
    balance_after = db.Column(db.Integer, nullable=False)
    metadata_json = db.Column(JSONType(), nullable=False, default=dict)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        db.UniqueConstraint("customer_id", "visit_id", "entry_type", name="uq_ledger_customer_visit_type"),
        CheckConstraint("balance_after >= 0", name="ck_stamp_ledger_balance_nonneg"),
        CheckConstraint(
            "entry_type IN ('visit_stamp','referral_bonus','reward_unlock','adjustment')",
            name="ck_stamp_ledger_entry_type",
        ),
    )


class ReferralAward(db.Model):
    __tablename__ = "referral_awards"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    referrer_customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    referred_customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, unique=True)
    source_visit_id = db.Column(GUID(), db.ForeignKey("visits.id"), nullable=False, unique=True)
    bonus_stamps = db.Column(db.Integer, nullable=False, default=1)
    status = db.Column(db.String(16), nullable=False, default="awarded")
    awarded_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    reversed_at = db.Column(UTCDateTime(), nullable=True)
    reversed_by_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    reversal_reason = db.Column(db.String(255), nullable=True)

    __table_args__ = (
        CheckConstraint("referrer_customer_id <> referred_customer_id", name="ck_referral_not_self"),
        CheckConstraint("bonus_stamps >= 1", name="ck_referral_bonus_pos"),
        CheckConstraint("status IN ('awarded','reversed')", name="ck_referral_award_status"),
    )


class Reward(db.Model):
    __tablename__ = "rewards"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    source_visit_id = db.Column(GUID(), db.ForeignKey("visits.id"), nullable=True, index=True)
    source_type = db.Column(db.String(24), nullable=False, default="visit")
    reward_name = db.Column(db.String(160), nullable=False)
    redemption_code = db.Column(db.String(24), nullable=False, unique=True)
    redemption_token_hash = db.Column(db.String(64), nullable=False, unique=True)
    status = db.Column(db.String(16), nullable=False, default="available")
    expires_at = db.Column(UTCDateTime(), nullable=False)
    redeemed_at = db.Column(UTCDateTime(), nullable=True)
    redeemed_by_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    voided_at = db.Column(UTCDateTime(), nullable=True)
    voided_by_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    void_reason = db.Column(db.String(255), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        db.Index("ix_rewards_salon_status_expires", "salon_id", "status", "expires_at"),
        CheckConstraint("status IN ('available','redeemed','voided','expired')", name="ck_rewards_status"),
        CheckConstraint("source_type IN ('visit','referral_bonus','manual')", name="ck_rewards_source_type"),
    )


class Message(db.Model):
    __tablename__ = "messages"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = db.Column(db.String(24), nullable=False)
    channel = db.Column(db.String(8), nullable=False, default="email")
    priority = db.Column(db.String(16), nullable=False, default="marketing")
    update_id = db.Column(GUID(), db.ForeignKey("salon_updates.id", ondelete="SET NULL"), nullable=True, index=True)
    subscription_id = db.Column(GUID(), db.ForeignKey("push_subscriptions.id", ondelete="SET NULL"), nullable=True)
    provider_message_id = db.Column(db.String(128), nullable=True)
    key = db.Column(db.String(96), nullable=False)
    subject = db.Column(db.String(200), nullable=False, default="A note from your salon")
    text = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="queued")
    attempts = db.Column(db.Integer, nullable=False, default=0)
    last_error = db.Column(db.String(255), nullable=True)
    sent_at = db.Column(UTCDateTime(), nullable=True)
    claimed_at = db.Column(UTCDateTime(), nullable=True)
    suppressed_at = db.Column(UTCDateTime(), nullable=True)
    suppression_reason = db.Column(db.String(120), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        db.UniqueConstraint("customer_id", "key", name="uq_messages_customer_key"),
        db.Index("ix_messages_salon_chan_status_sent", "salon_id", "channel", "status", "sent_at"),
        CheckConstraint(
            "kind IN ('birthday','winback','service_reminder','salon_update','monthly_digest')",
            name="ck_messages_kind",
        ),
        CheckConstraint("channel IN ('email','sms','push')", name="ck_messages_channel"),
        CheckConstraint("priority IN ('transactional','marketing')", name="ck_messages_priority"),
        CheckConstraint("status IN ('queued','sending','sent','suppressed','failed')", name="ck_messages_status"),
    )


class EmailQuotaUsage(db.Model):
    __tablename__ = "email_quota_usage"
    usage_date = db.Column(db.Date, primary_key=True)
    transactional_sent = db.Column(db.Integer, nullable=False, default=0)
    marketing_sent = db.Column(db.Integer, nullable=False, default=0)
    daily_cap = db.Column(db.Integer, nullable=False, default=300)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("transactional_sent >= 0", name="ck_email_quota_tx_nonneg"),
        CheckConstraint("marketing_sent >= 0", name="ck_email_quota_mkt_nonneg"),
        CheckConstraint("daily_cap >= 1", name="ck_email_quota_cap_pos"),
    )


class SmsQuotaUsage(db.Model):
    __tablename__ = "sms_quota_usage"
    usage_date = db.Column(db.Date, primary_key=True)
    transactional_sent = db.Column(db.Integer, nullable=False, default=0)
    marketing_sent = db.Column(db.Integer, nullable=False, default=0)
    daily_cap = db.Column(db.Integer, nullable=False, default=200)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("transactional_sent >= 0", name="ck_sms_quota_tx_nonneg"),
        CheckConstraint("marketing_sent >= 0", name="ck_sms_quota_mkt_nonneg"),
        CheckConstraint("daily_cap >= 1", name="ck_sms_quota_cap_pos"),
    )


class IdempotencyKey(db.Model):
    __tablename__ = "idempotency_keys"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=True, index=True)
    scope = db.Column(db.String(64), nullable=False)
    key = db.Column(db.String(128), nullable=False)
    request_hash = db.Column(db.String(64), nullable=False)
    response_status = db.Column(db.Integer, nullable=False)
    response_body = db.Column(JSONType(), nullable=False, default=dict)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    expires_at = db.Column(UTCDateTime(), nullable=False, index=True)

    __table_args__ = (
        db.UniqueConstraint("salon_id", "scope", "key", name="uq_idempotency_salon_scope_key"),
    )


class AuditLog(db.Model):
    """Append-only immutable audit log for security, loyalty, auth, and remote admin actions."""

    __tablename__ = "audit_logs"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="SET NULL"), nullable=True, index=True)
    actor_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    actor_type = db.Column(db.String(16), nullable=False, default="system")
    event_type = db.Column(db.String(64), nullable=False, index=True)
    entity_type = db.Column(db.String(48), nullable=True)
    entity_id = db.Column(GUID(), nullable=True)
    request_id = db.Column(db.String(64), nullable=True)
    metadata_json = db.Column(JSONType(), nullable=False, default=dict)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, index=True)

    __table_args__ = (
        db.Index("ix_audit_logs_salon_created_event", "salon_id", "created_at", "event_type"),
        db.Index(
            "ix_audit_logs_phone_verify_lookup",
            "salon_id",
            "entity_type",
            "entity_id",
            "event_type",
            "created_at",
        ),
        CheckConstraint("actor_type IN ('staff','customer','system','webhook','admin_bridge')", name="ck_audit_actor_type"),
    )


# Application-level immutability guards (paired with PostgreSQL triggers in migrations & schema.sql).
for _immutable_model in (AuditLog, StampLedger, ConsentRecord):
    @event.listens_for(_immutable_model, "before_update")
    def _block_update(mapper, connection, target, _name=_immutable_model.__tablename__):
        raise ImmutableRecordError(f"{_name} is append-only and cannot be updated")

    @event.listens_for(_immutable_model, "before_delete")
    def _block_delete(mapper, connection, target, _name=_immutable_model.__tablename__):
        raise ImmutableRecordError(f"{_name} is append-only and cannot be deleted")


@event.listens_for(Customer.member_code, "set")
def _immutable_member_code(target, value, oldvalue, initiator):
    if oldvalue not in (None, NO_VALUE) and oldvalue != value:
        raise ImmutableRecordError("customers.member_code is immutable once assigned")


SERVICE_CATEGORIES = (
    "Haircuts & Styling", "Color & Texture", "Beard/Grooming", "Facials & Cleanup",
    "Detan/Peels", "Waxing/Threading", "Bridal/Event Packages", "Add-ons",
)


class SalonService(db.Model):
    __tablename__ = "salon_services"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(40), nullable=False)
    audience = db.Column(db.String(8), nullable=False, default="unisex")
    duration_minutes = db.Column(db.Integer, nullable=False, default=30)
    price_minor = db.Column(db.Integer, nullable=False)  # paise
    currency = db.Column(db.String(3), nullable=False, default="INR")
    reminder_days = db.Column(db.Integer, nullable=True)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    is_featured = db.Column(db.Boolean, nullable=False, default=False)

    __table_args__ = (
        db.UniqueConstraint("salon_id", "name", name="uq_salon_service_name"),
        CheckConstraint("audience IN ('unisex','women','men')", name="ck_service_audience"),
        CheckConstraint("price_minor >= 0", name="ck_service_price"),
        CheckConstraint("duration_minutes BETWEEN 5 AND 720", name="ck_service_duration"),
    )


class ServiceStaff(db.Model):
    __tablename__ = "service_staff"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(32), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.Index("ix_service_staff_salon_active_name", "salon_id", "is_active", "name"),
        CheckConstraint("length(trim(name)) > 0", name="ck_service_staff_name_nonempty"),
    )


class VisitService(db.Model):
    __tablename__ = "visit_services"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    visit_id = db.Column(GUID(), db.ForeignKey("visits.id", ondelete="CASCADE"), nullable=False, index=True)
    service_id = db.Column(GUID(), db.ForeignKey("salon_services.id", ondelete="SET NULL"), nullable=True)
    service_staff_id = db.Column(GUID(), db.ForeignKey("service_staff.id", ondelete="SET NULL"), nullable=True)
    service_name_snapshot = db.Column(db.String(120), nullable=False)
    price_minor_snapshot = db.Column(db.Integer, nullable=False)
    currency_snapshot = db.Column(db.String(3), nullable=False, default="INR")
    staff_name_snapshot = db.Column(db.String(120), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)

    __table_args__ = (
        db.Index("ix_visit_services_salon_visit", "salon_id", "visit_id"),
        db.Index("ix_visit_services_salon_staff", "salon_id", "service_staff_id"),
        db.Index("ix_visit_services_salon_service", "salon_id", "service_id"),
        CheckConstraint("price_minor_snapshot >= 0", name="ck_visit_services_price_nonneg"),
    )


for _vs_ev in ("before_update", "before_delete"):
    @event.listens_for(VisitService, _vs_ev)
    def _block_visit_service_mutation(mapper, connection, target, _ev=_vs_ev):
        raise ImmutableRecordError(f"visit_services is locked once saved and cannot be modified ({_ev})")


class SalonMenuPhoto(db.Model):
    __tablename__ = "salon_menu_photos"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    content_type = db.Column(db.String(32), nullable=False, default="image/jpeg")
    image_data = db.Column(db.LargeBinary, nullable=False)
    extractor = db.Column(db.String(24), nullable=False, default="none")
    extracted_text = db.Column(db.Text, nullable=True)
    show_on_menu = db.Column(db.Boolean, nullable=False, default=False)
    uploaded_by_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)


class SalonUpdate(db.Model):
    __tablename__ = "salon_updates"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = db.Column(db.String(24), nullable=False, default="salon_update")
    title = db.Column(db.String(120), nullable=False)
    body = db.Column(db.Text, nullable=False)
    send_email = db.Column(db.Boolean, nullable=False, default=False)
    send_sms = db.Column(db.Boolean, nullable=False, default=False)
    send_push = db.Column(db.Boolean, nullable=False, default=False)
    is_public = db.Column(db.Boolean, nullable=False, default=True)
    status = db.Column(db.String(16), nullable=False, default="published")
    queued_count = db.Column(db.Integer, nullable=False, default=0)
    sent_count = db.Column(db.Integer, nullable=False, default=0)
    failed_count = db.Column(db.Integer, nullable=False, default=0)
    suppressed_count = db.Column(db.Integer, nullable=False, default=0)
    push_target_count = db.Column(db.Integer, nullable=False, default=0)
    push_queued_count = db.Column(db.Integer, nullable=False, default=0)
    push_accepted_count = db.Column(db.Integer, nullable=False, default=0)
    push_failed_count = db.Column(db.Integer, nullable=False, default=0)
    push_unsubscribed_count = db.Column(db.Integer, nullable=False, default=0)
    created_by_staff_id = db.Column(GUID(), db.ForeignKey("staff.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, index=True)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('salon_update','birthday','winback','service_reminder','monthly_digest')",
            name="ck_salon_updates_kind",
        ),
        CheckConstraint(
            "status IN ('draft','published','queued','sending','sent','partial')",
            name="ck_salon_updates_status",
        ),
    )


class PushSubscription(db.Model):
    __tablename__ = "push_subscriptions"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    endpoint = db.Column(db.Text, nullable=False)
    endpoint_hash = db.Column(db.String(64), nullable=False)
    p256dh = db.Column(db.String(255), nullable=False)
    auth = db.Column(db.String(128), nullable=False)
    user_agent = db.Column(db.String(255), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    failure_count = db.Column(db.Integer, nullable=False, default=0)
    last_error = db.Column(db.String(255), nullable=True)
    last_accepted_at = db.Column(UTCDateTime(), nullable=True)
    deactivated_at = db.Column(UTCDateTime(), nullable=True)
    deactivated_reason = db.Column(db.String(64), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        db.UniqueConstraint("salon_id", "customer_id", "endpoint_hash", name="uq_push_sub_salon_cust_ep"),
        db.Index("ix_push_sub_salon_cust_active", "salon_id", "customer_id", "is_active"),
    )


class CustomerInboxItem(db.Model):
    __tablename__ = "customer_inbox_items"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    update_id = db.Column(GUID(), db.ForeignKey("salon_updates.id", ondelete="SET NULL"), nullable=True, index=True)
    kind = db.Column(db.String(24), nullable=False, default="salon_update")
    key = db.Column(db.String(96), nullable=False)
    title = db.Column(db.String(120), nullable=False)
    body = db.Column(db.Text, nullable=False)
    read_at = db.Column(UTCDateTime(), nullable=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, index=True)

    __table_args__ = (
        db.UniqueConstraint("customer_id", "key", name="uq_inbox_customer_key"),
        db.Index("ix_inbox_salon_cust_created", "salon_id", "customer_id", "created_at"),
        CheckConstraint(
            "kind IN ('salon_update','birthday','winback','service_reminder','monthly_digest')",
            name="ck_inbox_kind",
        ),
    )


class SalonPushUsage(db.Model):
    __tablename__ = "salon_push_usage"
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), primary_key=True)
    usage_month = db.Column(db.String(7), primary_key=True)
    accepted_count = db.Column(db.Integer, nullable=False, default=0)
    failed_count = db.Column(db.Integer, nullable=False, default=0)
    updated_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("accepted_count >= 0", name="ck_push_usage_accepted_nonneg"),
        CheckConstraint("failed_count >= 0", name="ck_push_usage_failed_nonneg"),
    )


class SalonGoogleReviewClick(db.Model):
    __tablename__ = "salon_google_review_clicks"
    id = db.Column(GUID(), primary_key=True, default=uuid.uuid4)
    salon_id = db.Column(GUID(), db.ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_id = db.Column(GUID(), db.ForeignKey("customers.id", ondelete="CASCADE"), nullable=False, index=True)
    visit_id = db.Column(GUID(), db.ForeignKey("visits.id", ondelete="SET NULL"), nullable=True)
    clicked_at = db.Column(UTCDateTime(), nullable=False, default=utcnow, index=True)
