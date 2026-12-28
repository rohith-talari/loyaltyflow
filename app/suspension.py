"""Single-tenant salon identity, suspension state, and rotated admin-secret helpers."""
from __future__ import annotations

from datetime import datetime, timezone
from flask import current_app
from .extensions import db
from .models import Salon, SalonSettings, utcnow


def get_or_create_settings(*, create: bool = True) -> SalonSettings | None:
    row = db.session.get(SalonSettings, "salon")
    if row is None and create:
        row = SalonSettings(
            id="salon",
            salon_name=(current_app.config.get("SALON_NAME") or "").strip()[:160] or None,
            salon_slug=(current_app.config.get("SALON_SLUG") or "").strip()[:80] or None,
            is_suspended=False,
        )
        db.session.add(row)
        db.session.flush()
    return row


def get_salon_identity() -> dict[str, str]:
    """Return effective (salon_name, salon_slug) preferring DB salon row / settings, falling back to env."""
    cfg = current_app.config
    env_name = str(cfg.get("SALON_NAME") or "LoyaltyFlow Salon").strip()
    env_slug = str(cfg.get("SALON_SLUG") or "salon").strip().lower()
    try:
        settings = db.session.get(SalonSettings, "salon")
        salon = Salon.query.order_by(Salon.created_at.asc()).first()
        name = (salon.name if salon and salon.name else None) or (
            settings.salon_name if settings and settings.salon_name else None
        ) or env_name
        slug = (settings.salon_slug if settings and settings.salon_slug else None) or env_slug
        return {"salon_name": name, "salon_slug": slug}
    except Exception:
        return {"salon_name": env_name, "salon_slug": env_slug}


def get_suspension_state() -> dict:
    """Resolve effective suspension state.

    `SALON_SUSPENDED=true` env acts as a hard emergency kill switch; otherwise the DB flag
    in `salon_settings.is_suspended` (toggled remotely via `/internal/admin/suspend`) controls state.
    """
    env_forced = bool(current_app.config.get("SALON_SUSPENDED", False))
    db_suspended = False
    reason = None
    suspended_at = None
    suspended_by = None
    try:
        settings = db.session.get(SalonSettings, "salon")
        if settings:
            db_suspended = bool(settings.is_suspended)
            reason = settings.suspended_reason
            suspended_at = settings.suspended_at.isoformat() if settings.suspended_at else None
            suspended_by = settings.suspended_by
    except Exception:
        # Fail safe to env flag if DB isn't reachable (e.g. during initial migration).
        db.session.rollback()

    effective = env_forced or db_suspended
    if env_forced and not reason:
        reason = "Temporarily paused for scheduled maintenance."
    return {
        "suspended": effective,
        "db_suspended": db_suspended,
        "env_override": env_forced,
        "reason": reason if effective else None,
        "suspended_at": suspended_at if db_suspended else None,
        "suspended_by": suspended_by if db_suspended else ("env" if env_forced else None),
    }


def is_salon_suspended() -> bool:
    return bool(get_suspension_state()["suspended"])


def set_salon_suspended(*, suspended: bool, reason: str | None = None, actor: str = "central-admin") -> dict:
    """Persist suspension toggle in this salon's own `salon_settings` table."""
    now: datetime = utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    settings = get_or_create_settings(create=True)
    settings.is_suspended = bool(suspended)
    if suspended:
        clean_reason = str(reason or "Suspended by platform administrator.").strip()[:255]
        settings.suspended_reason = clean_reason or "Suspended by platform administrator."
        settings.suspended_at = now
        settings.suspended_by = str(actor or "central-admin").strip()[:120]
    else:
        settings.suspended_reason = None
        settings.suspended_at = None
        settings.suspended_by = str(actor or "central-admin").strip()[:120]
    settings.updated_at = now
    db.session.flush()
    return get_suspension_state()
