"""Single-tenant salon CLI commands (seed, password rotation, QR rotation, reminders, key generation)."""
import os
import secrets
import click
from flask import Blueprint, current_app

from .audit import record_audit
from .db_rls import list_active_salon_ids, tenant_context
from .extensions import db
from .models import LoyaltyProgram, RefreshToken, Salon, SalonService, SalonSettings, Staff, StaffCredential, utcnow
from .qr_service import ensure_daily_qr
from .security import hash_password

cli_bp = Blueprint("cli", __name__, cli_group=None)


def _upsert_account(*, email: str, password: str, role: str, full_name: str, salon_id=None) -> tuple[Staff, bool]:
    norm = email.strip().lower()
    staff = Staff.query.filter_by(email=norm).first()
    created = False
    if not staff:
        staff = Staff(email=norm, full_name=full_name, role=role, salon_id=salon_id, is_active=True)
        db.session.add(staff)
        db.session.flush()
        created = True
    cred = db.session.get(StaffCredential, staff.id)
    if not cred:
        db.session.add(
            StaffCredential(staff_id=staff.id, salon_id=salon_id, email=norm, password_hash=hash_password(password))
        )
    return staff, created


@cli_bp.cli.command("seed")
def seed():
    """Idempotently seed this salon instance's primary salon, loyalty program, service menu, owner & staff."""
    from .menu import PRESET
    from .models import SERVICE_CATEGORIES

    is_prod = current_app.config.get("ENV") == "production"
    salon_name = (os.environ.get("SEED_SALON_NAME") or current_app.config.get("SALON_NAME") or "LoyaltyFlow Salon").strip()
    salon_slug = (current_app.config.get("SALON_SLUG") or "salon").strip().lower()
    salon_tz = os.environ.get("SEED_SALON_TIMEZONE", "Asia/Kolkata").strip()
    owner_email = os.environ.get("SEED_OWNER_EMAIL", f"owner@{salon_slug}.local").strip().lower()
    staff_email = os.environ.get("SEED_STAFF_EMAIL", f"staff@{salon_slug}.local").strip().lower()

    owner_password = os.environ.get("SEED_OWNER_PASSWORD") or (None if is_prod else "OwnerPass123!")
    staff_password = os.environ.get("SEED_STAFF_PASSWORD") or (None if is_prod else "StaffPass123!")
    if is_prod and not owner_password:
        raise click.ClickException("Set SEED_OWNER_PASSWORD in production before running seed.")

    settings = db.session.get(SalonSettings, "salon")
    if not settings:
        settings = SalonSettings(
            id="salon",
            salon_name=salon_name,
            salon_slug=salon_slug,
            is_suspended=False,
        )
        db.session.add(settings)

    salon = Salon.query.order_by(Salon.created_at.asc()).first()
    if not salon:
        seed_lat = float(os.environ["SEED_SALON_LAT"]) if os.environ.get("SEED_SALON_LAT") else None
        seed_lng = float(os.environ["SEED_SALON_LNG"]) if os.environ.get("SEED_SALON_LNG") else None
        seed_radius = int(os.environ.get("SEED_GEOFENCE_RADIUS_METERS", "100"))
        salon = Salon(
            name=salon_name,
            timezone=salon_tz,
            email=owner_email,
            reply_to_email=owner_email,
            email_from_name=salon_name[:120],
            cooldown_hours=current_app.config["VISIT_COOLDOWN_HOURS"],
            latitude=seed_lat,
            longitude=seed_lng,
            geofence_radius_meters=seed_radius,
            winback_days=current_app.config["WINBACK_DAYS"],
        )
        db.session.add(salon)
        db.session.flush()
        record_audit(
            "salon.seeded",
            salon_id=salon.id,
            actor_type="system",
            entity_type="salon",
            entity_id=salon.id,
            metadata={"name": salon.name, "slug": salon_slug, "timezone": salon.timezone},
        )

    program = LoyaltyProgram.query.filter_by(salon_id=salon.id).first()
    if not program:
        program = LoyaltyProgram(
            salon_id=salon.id,
            stamps_required=current_app.config["DEFAULT_STAMPS_REQUIRED"],
            reward_name="Free signature service",
            reward_validity_days=current_app.config["DEFAULT_REWARD_VALIDITY_DAYS"],
            referral_bonus_stamps=current_app.config["DEFAULT_REFERRAL_BONUS_STAMPS"],
        )
        db.session.add(program)

    if SalonService.query.filter_by(salon_id=salon.id).count() == 0:
        for idx, (svc_name, cat_idx, audience, mins, rupees, rem_days) in enumerate(PRESET):
            db.session.add(
                SalonService(
                    salon_id=salon.id,
                    name=svc_name,
                    category=SERVICE_CATEGORIES[cat_idx],
                    audience=audience,
                    duration_minutes=mins,
                    price_minor=rupees * 100,
                    currency="INR",
                    reminder_days=rem_days,
                    sort_order=idx,
                    is_active=True,
                )
            )

    owner, owner_created = _upsert_account(
        email=owner_email,
        password=owner_password,
        role="owner",
        full_name="Salon Owner",
        salon_id=salon.id,
    )
    staff_member = None
    staff_created = False
    if staff_password:
        staff_member, staff_created = _upsert_account(
            email=staff_email,
            password=staff_password,
            role="staff",
            full_name="Front Desk Staff",
            salon_id=salon.id,
        )

    db.session.commit()

    try:
        ensure_daily_qr(salon)
    except Exception as exc:
        click.echo(f"Note: QR warm-up skipped ({exc})", err=True)

    click.echo(f"SALON_ID={salon.id}")
    click.echo(f"SALON_NAME={salon.name}")
    click.echo(f"SALON_SLUG={salon_slug}")
    click.echo(f"OWNER_EMAIL={owner.email} (created={owner_created})")
    if staff_member:
        click.echo(f"STAFF_EMAIL={staff_member.email} (created={staff_created})")


@cli_bp.cli.command("set-password")
@click.argument("email")
@click.password_option()
def set_password(email: str, password: str):
    """Rotate password for an existing owner/staff account and revoke all active sessions."""
    norm = email.strip().lower()
    if len(password) < 10:
        raise click.ClickException("Password must be at least 10 characters")
    staff = Staff.query.filter_by(email=norm).first()
    if not staff:
        raise click.ClickException(f"Unknown email: {norm}")
    now = utcnow()
    cred = db.session.get(StaffCredential, staff.id)
    new_hash = hash_password(password)
    if cred:
        cred.password_hash = new_hash
        cred.password_changed_at = now
    else:
        db.session.add(
            StaffCredential(staff_id=staff.id, salon_id=staff.salon_id, email=norm, password_hash=new_hash, password_changed_at=now)
        )
    RefreshToken.query.filter(RefreshToken.staff_id == staff.id, RefreshToken.revoked_at.is_(None)).update(
        {"revoked_at": now}, synchronize_session=False
    )
    record_audit(
        "auth.password.changed",
        salon_id=staff.salon_id,
        actor_staff_id=staff.id,
        actor_type="system",
        entity_type="staff",
        entity_id=staff.id,
        metadata={"source": "cli"},
    )
    db.session.commit()
    click.echo(f"Password updated and active sessions revoked for {norm}")


@cli_bp.cli.command("rotate-qrs")
def rotate_qrs():
    """Ensure active 60-minute rotating shop QR code exists."""
    count = 0
    for sid in list_active_salon_ids():
        with tenant_context(sid):
            salon = db.session.get(Salon, sid)
            if not salon:
                continue
            row, _ = ensure_daily_qr(salon)
            click.echo(f"{salon.id} ({salon.timezone}) -> {row.local_date} [{row.status}]")
            count += 1
    click.echo(f"Ensured rotating QR for {count} salon(s).")


@cli_bp.cli.command("run-reminders")
def run_reminders():
    """Run birthday, haircut/service, and win-back reminder jobs immediately (for Render Cron Jobs)."""
    from .tasks import send_campaigns

    result = send_campaigns()
    click.echo(f"Reminders completed: {result}")


@cli_bp.cli.command("run-monthly-digest")
def run_monthly_digest():
    """Run the monthly customer loyalty summary email/inbox job (for Render Cron Jobs)."""
    from .tasks import send_monthly_digest

    result = send_monthly_digest()
    click.echo(f"Monthly digest completed: {result}")


@cli_bp.cli.command("clear-rotated-admin-secret")
def clear_rotated_admin_secret():
    """Emergency recovery: clear DB-rotated admin bridge secret hash so ADMIN_CONTROL_SECRET env takes over."""
    settings = db.session.get(SalonSettings, "salon")
    if settings:
        settings.admin_secret_hash = None
        settings.admin_secret_prev_hash = None
        settings.admin_secret_prev_expires_at = None
        settings.admin_secret_rotated_at = None
        record_audit(
            "admin_bridge.secret_override_cleared",
            actor_type="system",
            entity_type="salon_settings",
        )
        db.session.commit()
    click.echo("Cleared rotated admin secret hash; ADMIN_CONTROL_SECRET env var is now active.")


@cli_bp.cli.command("generate-vapid-keys")
def generate_vapid_keys():
    """Generate a unique P-256 VAPID keypair for this salon."""
    from .web_push import generate_vapid_keypair

    pub, priv = generate_vapid_keypair()
    click.echo(f"VAPID_PUBLIC_KEY={pub}")
    click.echo(f"VAPID_PRIVATE_KEY={priv}")
    click.echo("VAPID_SUBJECT=mailto:hello@yourdomain.com")


@cli_bp.cli.command("generate-admin-secret")
def generate_admin_secret():
    """Generate a fresh 32-byte URL-safe ADMIN_CONTROL_SECRET."""
    click.echo(secrets.token_urlsafe(32))


@cli_bp.cli.command("generate-backup-key")
def generate_backup_key():
    """Generate a fresh Fernet BACKUP_ENCRYPTION_KEY for this salon."""
    from cryptography.fernet import Fernet

    click.echo(Fernet.generate_key().decode("ascii"))
