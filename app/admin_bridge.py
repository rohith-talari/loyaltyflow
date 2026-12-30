"""Secure internal bridge API allowing the Central Admin Control Plane to manage this salon remotely.

Authentication on every route:
  - `X-Admin-Secret`: verified in constant time (`hmac.compare_digest`) against the active secret
    (DB-rotated hash in `salon_settings.admin_secret_hash`, or `ADMIN_CONTROL_SECRET` env var if
    never rotated). Supports dual-secret transition during grace period after rotation.
  - `X-Admin-Timestamp`: Unix epoch seconds; rejected if missing, malformed, or more than
    60 seconds away from current server UTC time (replay protection).
  - `X-Admin-Nonce` (optional, recommended): single-use nonce cached for 2 minutes to prevent
    replays even inside the 60-second clock window.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import func, text

from .audit import record_audit
from .extensions import db
from .models import AuditLog, Customer, Reward, Salon, SalonSettings, Staff, StampLedger, Visit, utcnow
from .suspension import get_or_create_settings, get_salon_identity, get_suspension_state, set_salon_suspended

admin_bridge = Blueprint("admin_bridge", __name__, url_prefix="/internal/admin")

MIN_SECRET_LENGTH = 32
MAX_GRACE_SECONDS = 86400  # 24h max transition window
PROFILE_AUDIT_EVENTS = (
    "salon.settings_updated",
    "program.updated",
    "salon.kiosk_link_generated",
    "salon.kiosk_link_revoked",
)


def _redact_metadata(meta: dict | None) -> dict:
    if not isinstance(meta, dict):
        return {}
    out = {}
    for k, v in meta.items():
        low = str(k).lower()
        out[str(k)] = (
            "[REDACTED]"
            if ("secret" in low or "password" in low or "token" in low or "key" in low)
            else v
        )
    return out


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _parse_timestamp(raw: str | None) -> float | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        ts = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    return ts


def _active_secret_hashes() -> tuple[str | None, str | None, bool]:
    """Return (primary_hash, previous_grace_hash, configured)."""
    now = utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    try:
        settings = db.session.get(SalonSettings, "salon")
    except Exception:
        db.session.rollback()
        settings = None

    if settings and settings.admin_secret_hash:
        prev_hash = None
        if (
            settings.admin_secret_prev_hash
            and settings.admin_secret_prev_expires_at
            and settings.admin_secret_prev_expires_at > now
        ):
            prev_hash = settings.admin_secret_prev_hash
        return settings.admin_secret_hash, prev_hash, True

    env_secret = str(current_app.config.get("ADMIN_CONTROL_SECRET") or "").strip()
    if not env_secret:
        return None, None, False
    return _sha256_hex(env_secret), None, True


def _verify_admin_secret(provided: str) -> tuple[bool, bool]:
    """Return (is_valid, used_previous_grace_secret)."""
    if not provided:
        return False, False
    primary_hash, prev_hash, configured = _active_secret_hashes()
    if not configured or not primary_hash:
        return False, False

    provided_hash = _sha256_hex(provided)
    # Also compare directly against env secret when no rotation has occurred.
    settings = None
    try:
        settings = db.session.get(SalonSettings, "salon")
    except Exception:
        db.session.rollback()

    if not (settings and settings.admin_secret_hash):
        env_secret = str(current_app.config.get("ADMIN_CONTROL_SECRET") or "").strip()
        if env_secret and hmac.compare_digest(provided.encode("utf-8"), env_secret.encode("utf-8")):
            return True, False
        return False, False

    if hmac.compare_digest(provided_hash.encode("ascii"), primary_hash.encode("ascii")):
        return True, False
    if prev_hash and hmac.compare_digest(provided_hash.encode("ascii"), prev_hash.encode("ascii")):
        return True, True
    return False, False


def require_admin_bridge(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        _, _, configured = _active_secret_hashes()
        if not configured:
            return jsonify({"error": "Admin control bridge is not configured", "code": "bridge_unconfigured"}), 503

        provided_secret = str(request.headers.get("X-Admin-Secret") or "")
        provided_ts = request.headers.get("X-Admin-Timestamp")
        req_ts = _parse_timestamp(provided_ts)
        max_skew = int(current_app.config.get("ADMIN_TIMESTAMP_SKEW_SECONDS", 60))

        if req_ts is None:
            return jsonify({"error": "Missing or invalid X-Admin-Timestamp header", "code": "invalid_timestamp"}), 401
        if abs(time.time() - req_ts) > max_skew:
            return jsonify({"error": "Request timestamp expired or skewed beyond 60 seconds", "code": "timestamp_expired"}), 401

        is_valid, used_prev = _verify_admin_secret(provided_secret)
        if not is_valid:
            return jsonify({"error": "Invalid admin control secret", "code": "unauthorized"}), 401

        nonce = str(request.headers.get("X-Admin-Nonce") or "").strip()
        if nonce:
            if len(nonce) > 128 or not nonce.isascii():
                return jsonify({"error": "Invalid X-Admin-Nonce header", "code": "invalid_nonce"}), 400
            cache = current_app.extensions["redis"]
            nonce_key = f"admin_bridge_nonce:{_sha256_hex(nonce)}"
            if not cache.set(nonce_key, "1", ex=max(120, max_skew * 2), nx=True):
                return jsonify({"error": "Replayed admin request nonce", "code": "nonce_replayed"}), 401

        request._admin_used_previous_secret = used_prev  # type: ignore[attr-defined]
        return fn(*args, **kwargs)

    return wrapper


def _primary_salon_id():
    salon = Salon.query.order_by(Salon.created_at.asc()).first()
    return salon.id if salon else None


@admin_bridge.get("/health")
@require_admin_bridge
def bridge_health():
    db_ok = True
    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        db.session.rollback()
        db_ok = False

    identity = get_salon_identity()
    susp = get_suspension_state()
    now = utcnow()
    payload = {
        "status": "ok" if db_ok else "degraded",
        "salon_name": identity["salon_name"],
        "salon_slug": identity["salon_slug"],
        "db_ok": db_ok,
        "version": str(current_app.config.get("APP_VERSION") or "2.0.0"),
        "suspended": bool(susp["suspended"]),
        "suspended_reason": susp["reason"],
        "env_suspension_override": bool(susp["env_override"]),
        "timestamp": now.isoformat(),
    }
    return jsonify(payload), (200 if db_ok else 503)


@admin_bridge.get("/stats")
@require_admin_bridge
def bridge_stats():
    identity = get_salon_identity()
    susp = get_suspension_state()

    customers_count = int(
        db.session.query(func.count(Customer.id)).filter(Customer.is_active.is_(True)).scalar() or 0
    )
    stamps_issued = int(
        db.session.query(func.coalesce(func.sum(StampLedger.delta), 0))
        .filter(StampLedger.entry_type.in_(("visit_stamp", "referral_bonus")), StampLedger.delta > 0)
        .scalar()
        or 0
    )
    stamps_net_lifetime = int(
        db.session.query(func.coalesce(func.sum(Customer.lifetime_stamps), 0))
        .filter(Customer.is_active.is_(True))
        .scalar()
        or 0
    )
    rewards_redeemed = int(
        db.session.query(func.count(Reward.id)).filter(Reward.status == "redeemed").scalar() or 0
    )
    rewards_available = int(
        db.session.query(func.count(Reward.id)).filter(Reward.status == "available").scalar() or 0
    )
    visits_count = int(
        db.session.query(func.count(Visit.id)).filter(Visit.status == "stamped").scalar() or 0
    )

    timestamps = [
        db.session.query(func.max(Visit.stamped_at)).scalar(),
        db.session.query(func.max(Reward.redeemed_at)).scalar(),
        db.session.query(func.max(Customer.created_at)).scalar(),
        db.session.query(func.max(AuditLog.created_at)).scalar(),
    ]
    valid_ts = []
    for ts in timestamps:
        if ts is not None:
            valid_ts.append(ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc))
    last_activity = max(valid_ts).isoformat() if valid_ts else None

    return jsonify(
        {
            "salon_name": identity["salon_name"],
            "salon_slug": identity["salon_slug"],
            "version": str(current_app.config.get("APP_VERSION") or "2.0.0"),
            "suspended": bool(susp["suspended"]),
            "customers_count": customers_count,
            "stamps_issued": stamps_issued,
            "stamps_net_lifetime": stamps_net_lifetime,
            "rewards_redeemed": rewards_redeemed,
            "rewards_available": rewards_available,
            "visits_count": visits_count,
            "last_activity_at": last_activity,
        }
    )


@admin_bridge.post("/suspend")
@require_admin_bridge
def bridge_suspend():
    data = request.get_json(silent=True) or {}
    current_state = get_suspension_state()

    if "suspended" in data:
        if type(data["suspended"]) is not bool:
            return jsonify({"error": "'suspended' must be a boolean"}), 400
        target = data["suspended"]
    else:
        target = not bool(current_state["db_suspended"])

    reason = str(data.get("reason") or "").strip()[:255] or None
    actor = str(data.get("actor") or "central-admin").strip()[:120]

    new_state = set_salon_suspended(suspended=target, reason=reason, actor=actor)
    record_audit(
        "admin_bridge.salon_suspended" if target else "admin_bridge.salon_unsuspended",
        salon_id=_primary_salon_id(),
        actor_type="admin_bridge",
        entity_type="salon_settings",
        metadata={
            "suspended": target,
            "reason": new_state["reason"],
            "actor": actor,
            "env_override": new_state["env_override"],
        },
    )
    db.session.commit()

    identity = get_salon_identity()
    return jsonify(
        {
            "ok": True,
            "salon_name": identity["salon_name"],
            "salon_slug": identity["salon_slug"],
            **new_state,
        }
    )


@admin_bridge.post("/rotate-secret")
@require_admin_bridge
def bridge_rotate_secret():
    """Rotate the active bridge secret with optional dual-secret grace period for zero-downtime rollover."""
    data = request.get_json(silent=True) or {}
    new_secret = str(data.get("new_secret") or "").strip()
    if len(new_secret) < MIN_SECRET_LENGTH:
        return jsonify({"error": f"new_secret must be at least {MIN_SECRET_LENGTH} characters"}), 400

    try:
        grace_seconds = int(data.get("grace_seconds", 3600))
    except (TypeError, ValueError):
        return jsonify({"error": "grace_seconds must be an integer"}), 400
    grace_seconds = max(0, min(MAX_GRACE_SECONDS, grace_seconds))

    primary_hash, _, _ = _active_secret_hashes()
    new_hash = _sha256_hex(new_secret)
    if primary_hash and hmac.compare_digest(new_hash.encode("ascii"), primary_hash.encode("ascii")):
        return jsonify({"error": "new_secret must differ from the current active secret"}), 400

    now = utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    grace_until = (now + timedelta(seconds=grace_seconds)) if (grace_seconds > 0 and primary_hash) else None

    settings = get_or_create_settings(create=True)
    settings.admin_secret_prev_hash = primary_hash if grace_until else None
    settings.admin_secret_prev_expires_at = grace_until
    settings.admin_secret_hash = new_hash
    settings.admin_secret_rotated_at = now
    settings.updated_at = now

    record_audit(
        "admin_bridge.secret_rotated",
        salon_id=_primary_salon_id(),
        actor_type="admin_bridge",
        entity_type="salon_settings",
        metadata={
            "grace_seconds": grace_seconds,
            "previous_secret_valid_until": grace_until.isoformat() if grace_until else None,
            "used_previous_secret": bool(getattr(request, "_admin_used_previous_secret", False)),
        },
    )
    db.session.commit()

    return jsonify(
        {
            "ok": True,
            "rotated_at": now.isoformat(),
            "grace_seconds": grace_seconds,
            "previous_secret_valid_until": grace_until.isoformat() if grace_until else None,
        }
    )


@admin_bridge.get("/audit-logs")
@require_admin_bridge
def bridge_audit_logs():
    """Return recent salon profile/settings/program audit events for the central Admin portal."""
    identity = get_salon_identity()
    try:
        limit = max(1, min(200, int(request.args.get("limit", "100"))))
    except (TypeError, ValueError):
        limit = 100

    since_raw = str(request.args.get("since") or "").strip()
    q = AuditLog.query.filter(AuditLog.event_type.in_(PROFILE_AUDIT_EVENTS))
    if since_raw:
        try:
            since_dt = datetime.fromisoformat(since_raw.replace("Z", "+00:00"))
            if since_dt.tzinfo is None:
                since_dt = since_dt.replace(tzinfo=timezone.utc)
            q = q.filter(AuditLog.created_at >= since_dt)
        except ValueError:
            return jsonify({"error": "Invalid 'since' timestamp"}), 400

    rows = q.order_by(AuditLog.created_at.desc()).limit(limit).all()
    staff_ids = {r.actor_staff_id for r in rows if r.actor_staff_id}
    staff_emails = (
        {s.id: s.email for s in Staff.query.filter(Staff.id.in_(staff_ids)).all()}
        if staff_ids
        else {}
    )
    items = [
        {
            "id": str(r.id),
            "event_type": r.event_type,
            "actor": staff_emails.get(r.actor_staff_id) or r.actor_type or "owner",
            "actor_type": r.actor_type,
            "entity_type": r.entity_type,
            "metadata": _redact_metadata(r.metadata_json),
            "created_at": (
                r.created_at.replace(tzinfo=timezone.utc).isoformat()
                if r.created_at.tzinfo is None
                else r.created_at.isoformat()
            ),
        }
        for r in rows
    ]
    return jsonify(
        {
            "salon_name": identity["salon_name"],
            "salon_slug": identity["salon_slug"],
            "items": items,
        }
    )
