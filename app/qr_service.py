"""Salon-local 60-minute rotating dynamic QR generation and validation (DST-safe IANA timezones)."""
import base64
from datetime import datetime, time, timedelta, timezone
from io import BytesIO
from zoneinfo import ZoneInfo
import qrcode
from flask import current_app
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from .audit import record_audit
from .extensions import db
from .models import DailyQr, Salon, utcnow
from .security import constant_time_equal, new_token, token_hash


def salon_now(salon: Salon, now_utc: datetime | None = None) -> datetime:
    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return ref.astimezone(ZoneInfo(salon.timezone))


def salon_today(salon: Salon, now_utc: datetime | None = None):
    return salon_now(salon, now_utc).date()


def qr_rotation_minutes() -> int:
    minutes = int(
        current_app.config.get(
            "SALON_QR_TTL_MINUTES",
            current_app.config.get("DAILY_QR_ROTATION_MINUTES", 60),
        )
    )
    return max(1, min(1440, minutes))


def current_qr_window(
    salon: Salon,
    now_utc: datetime | None = None,
    *,
    ttl_minutes: int | None = None,
) -> tuple[object, datetime, datetime, int]:
    """Return (local_date, window_start_utc, expires_at_utc, ttl_minutes) aligned in the salon's IANA timezone."""
    ttl = max(1, min(1440, int(ttl_minutes if ttl_minutes is not None else qr_rotation_minutes())))
    local_now = salon_now(salon, now_utc)
    total_minutes = local_now.hour * 60 + local_now.minute
    slot_start_minute = (total_minutes // ttl) * ttl
    tz = ZoneInfo(salon.timezone)
    local_start = datetime.combine(
        local_now.date(),
        time(slot_start_minute // 60, slot_start_minute % 60),
        tzinfo=tz,
    )
    window_start_utc = local_start.astimezone(timezone.utc)
    expires_at_utc = window_start_utc + timedelta(minutes=ttl)
    return local_now.date(), window_start_utc, expires_at_utc, ttl


def next_local_midnight(salon: Salon, now_utc: datetime | None = None) -> datetime:
    """Return the exact next local midnight for the salon's IANA timezone, converted to UTC."""
    local_now = salon_now(salon, now_utc)
    tomorrow = local_now.date() + timedelta(days=1)
    tz = ZoneInfo(salon.timezone)
    return datetime.combine(tomorrow, time(0, 0), tzinfo=tz).astimezone(timezone.utc)


def _qr_cache_key(salon_id, window_start_utc: datetime) -> str:
    slot = int(window_start_utc.timestamp())
    return f"salon-qr:{salon_id}:{slot}"


def _unique_qr_token() -> tuple[str, str]:
    """Generate a CSPRNG QR token whose SHA-256 hash does not collide with any existing DailyQr row."""
    for _ in range(10):
        raw = new_token(32)
        h = token_hash(raw)
        exists = db.session.execute(select(DailyQr.id).where(DailyQr.token_hash == h).limit(1)).first()
        if not exists:
            return raw, h
    raise RuntimeError("Could not generate a unique salon QR token")


def ensure_daily_qr(
    salon: Salon,
    *,
    now_utc: datetime | None = None,
    ttl_minutes: int | None = None,
) -> tuple[DailyQr, str]:
    """Idempotently ensure one active QR exists for the salon's current 60-minute rotation window."""
    now = now_utc or utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today, window_start, expires_at, ttl = current_qr_window(salon, now, ttl_minutes=ttl_minutes)
    redis_client = current_app.extensions["redis"]
    cache_ttl = max(current_app.config.get("DAILY_QR_CACHE_TTL_SECONDS", 7200), ttl * 60 * 2)
    cache_key = _qr_cache_key(salon.id, window_start)

    # Retire any active codes from earlier/expired windows.
    expired_count = DailyQr.query.filter(
        DailyQr.salon_id == salon.id,
        DailyQr.status == "active",
        (DailyQr.window_start != window_start) | (DailyQr.window_start.is_(None)) | (DailyQr.expires_at <= now),
    ).update({"status": "expired", "rotated_at": now}, synchronize_session=False)

    row = db.session.execute(
        select(DailyQr)
        .where(DailyQr.salon_id == salon.id, DailyQr.window_start == window_start)
        .with_for_update()
    ).scalar_one_or_none()

    if row:
        if row.status != "active":
            row.status = "active"
            row.expires_at = expires_at
            row.rotated_at = now
        cached = redis_client.get(cache_key)
        if cached:
            if expired_count:
                db.session.commit()
            return row, cached
        # Redis cache loss: rotate current window secret rather than storing plaintext in SQL.
        replacement, replacement_hash = _unique_qr_token()
        row.token_hash = replacement_hash
        row.expires_at = expires_at
        row.rotated_at = now
        record_audit(
            "qr.rotated",
            salon_id=salon.id,
            actor_type="system",
            entity_type="daily_qr",
            entity_id=row.id,
            metadata={
                "local_date": today.isoformat(),
                "window_start": window_start.isoformat(),
                "expires_at": expires_at.isoformat(),
                "rotation_minutes": ttl,
                "reason": "cache_recovery",
                "timezone": salon.timezone,
            },
        )
        db.session.commit()
        redis_client.set(cache_key, replacement, ex=cache_ttl)
        return row, replacement

    raw, raw_hash = _unique_qr_token()
    row = DailyQr(
        salon_id=salon.id,
        local_date=today,
        window_start=window_start,
        expires_at=expires_at,
        token_hash=raw_hash,
        status="active",
        created_at=now,
    )
    db.session.add(row)
    try:
        db.session.flush()
        record_audit(
            "qr.rotated",
            salon_id=salon.id,
            actor_type="system",
            entity_type="daily_qr",
            entity_id=row.id,
            metadata={
                "local_date": today.isoformat(),
                "window_start": window_start.isoformat(),
                "expires_at": expires_at.isoformat(),
                "rotation_minutes": ttl,
                "timezone": salon.timezone,
                "expired_previous": expired_count,
            },
        )
        db.session.commit()
        redis_client.set(cache_key, raw, ex=cache_ttl)
        return row, raw
    except IntegrityError:
        db.session.rollback()
        existing = db.session.execute(
            select(DailyQr).where(DailyQr.salon_id == salon.id, DailyQr.window_start == window_start)
        ).scalar_one()
        cached = redis_client.get(cache_key)
        return existing, cached or ""


ensure_salon_qr = ensure_daily_qr


def validate_daily_token(
    salon: Salon,
    daily_token: str,
    *,
    now_utc: datetime | None = None,
    ttl_minutes: int | None = None,
) -> DailyQr | None:
    """Validate that daily_token matches the salon's active, unexpired 60-minute rotation window."""
    if not daily_token:
        return None
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    _, window_start, _, _ = current_qr_window(salon, now, ttl_minutes=ttl_minutes)
    candidate_hash = token_hash(daily_token)
    row = db.session.execute(
        select(DailyQr).where(
            DailyQr.salon_id == salon.id,
            DailyQr.window_start == window_start,
            DailyQr.status == "active",
        )
    ).scalar_one_or_none()
    if not row:
        return None
    if row.expires_at is None or row.expires_at <= now:
        return None
    if not constant_time_equal(row.token_hash, candidate_hash):
        return None
    return row


def qr_png_data_uri(payload: str) -> str:
    qr = qrcode.QRCode(border=2, box_size=8)
    qr.add_data(payload)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#080808", back_color="#ffffff")
    buf = BytesIO()
    image.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
