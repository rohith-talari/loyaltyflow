"""Core 60-min rotating QR display, direct geofenced scan-to-stamp, live owner check-in feed, stamp void & audit."""
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import urlparse
from uuid import UUID
from zoneinfo import ZoneInfo
from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import select
from .audit import record_audit
from .auth import current_staff, require_staff
from .db_rls import (
    lookup_salon_by_kiosk_hash,
    salon_exists_active,
    set_tenant_context,
)
from .extensions import db
from .idempotency import InvalidIdempotencyKeyError, read_idempotency_key
from .loyalty_service import LoyaltyError, scan_to_stamp_atomic, void_stamp_atomic
from .models import AuditLog, Customer, LoyaltyProgram, ReferralAward, Reward, Salon, Visit, utcnow
from .qr_service import (
    ensure_daily_qr,
    qr_png_data_uri,
    qr_rotation_minutes,
    salon_today,
)
from .rate_limit import rate_limit
from .security import constant_time_equal, format_salon_code, generate_kiosk_token, token_hash, verify_kiosk_token

api = Blueprint("api", __name__, url_prefix="/api")


def error(message: str, status: int = 400, code: str | None = None, extra: dict | None = None):
    payload = {"error": message}
    if code:
        payload["code"] = code
    if extra:
        payload.update(extra)
    return jsonify(payload), status


def auth_guard(salon_id, *roles):
    """Return (staff, None) or (None, (response, status)) with proper 401 vs 403 semantics."""
    actor = current_staff()
    if not actor:
        err_msg = getattr(g, "auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return None, error(err_msg, 403, "csrf_failed")
        return None, error(err_msg or "Authentication required", 401, "unauthorized")
    authorized = require_staff(salon_id, *roles)
    if not authorized:
        return None, error("Forbidden for this salon or role", 403, "forbidden")
    return authorized, None


def get_salon(salon_id) -> Salon | None:
    try:
        salon = db.session.get(Salon, UUID(str(salon_id)))
    except (ValueError, TypeError):
        return None
    return salon if salon and salon.is_active else None


# Public default-salon discovery endpoint removed in Step 4 (no public salon listing or default salon leak).


def _customer_base_url() -> str:
    return str(
        current_app.config.get("PUBLIC_CUSTOMER_BASE_URL")
        or current_app.config.get("PUBLIC_FRONTEND_BASE_URL")
        or ""
    ).strip().rstrip("/")


@api.get("/salons/<salon_id>/public")
def salon_public(salon_id):
    if not salon_exists_active(salon_id):
        return error("Salon not found", 404)
    set_tenant_context(salon_id)
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    program = LoyaltyProgram.query.filter_by(salon_id=salon.id, is_active=True).first()
    ttl_min = qr_rotation_minutes()
    cust_base = _customer_base_url()
    join_url = f"{cust_base}/join?salon={salon.id}" if cust_base else None
    include_qr = str(request.args.get("include_qr") or "").strip() in {"1", "true", "yes"}
    return jsonify(
        {
            "salon_id": str(salon.id),
            "salon_code": format_salon_code(salon.id),
            "name": salon.name,
            "timezone": salon.timezone,
            "cooldown_hours": salon.cooldown_hours,
            "geofence_radius_meters": salon.geofence_radius_meters,
            "location_configured": salon.latitude is not None and salon.longitude is not None,
            "qr_rotation_minutes": ttl_min,
            "privacy_policy_version": salon.privacy_policy_version,
            "stamps_required": program.stamps_required if program else 8,
            "reward_name": program.reward_name if program else "Free service",
            "reward_validity_days": program.reward_validity_days if program else 30,
            "referral_bonus_stamps": program.referral_bonus_stamps if program else 1,
            "join_url": join_url,
            "join_qr_data_url": (qr_png_data_uri(join_url) if (include_qr and join_url) else None),
        }
    )


def _owner_base_url() -> str:
    return str(
        current_app.config.get("PUBLIC_OWNER_BASE_URL")
        or current_app.config.get("PUBLIC_FRONTEND_BASE_URL")
        or ""
    ).strip().rstrip("/")


def _read_kiosk_token() -> str:
    return str(request.args.get("kiosk") or request.headers.get("X-Kiosk-Token") or "").strip()


def _resolve_kiosk_salon(raw_kiosk: str) -> Salon | None:
    payload = verify_kiosk_token(current_app.config["SECRET_KEY"], raw_kiosk)
    if not payload:
        return None
    cand_hash = token_hash(raw_kiosk)
    hit = lookup_salon_by_kiosk_hash(cand_hash)
    if not hit or not hit["is_active"] or str(hit["id"]) != str(payload["sid"]):
        return None
    set_tenant_context(hit["id"])
    salon = db.session.get(Salon, hit["id"])
    if not salon or not salon.is_active or not salon.kiosk_token_hash:
        set_tenant_context(None)
        return None
    if not constant_time_equal(salon.kiosk_token_hash, cand_hash):
        set_tenant_context(None)
        return None
    return salon


def _build_display_qr_response(salon: Salon):
    cust_base = _customer_base_url()
    if not cust_base:
        return error(
            "Customer website URL is not configured (set PUBLIC_CUSTOMER_BASE_URL).",
            503,
            "customer_url_not_configured",
        )
    if current_app.config.get("ENV") == "production":
        cust_host = (urlparse(cust_base).hostname or "").lower()
        if not cust_base.startswith("https://") or cust_host in {"localhost", "127.0.0.1", "::1"}:
            return error(
                "PUBLIC_CUSTOMER_BASE_URL must be a public https:// URL in production.",
                503,
                "customer_url_invalid",
            )
    row, raw = ensure_daily_qr(salon)
    if not raw:
        raw = current_app.extensions["redis"].get(f"salon-qr:{salon.id}:{int(row.window_start.timestamp())}")
    if not raw:
        return error("Salon QR token is temporarily unavailable", 503)

    now = datetime.now(timezone.utc)
    ttl_min = qr_rotation_minutes()
    expires_at = row.expires_at or (now + timedelta(minutes=ttl_min))
    window_start = row.window_start or row.created_at
    total_secs = max(60, int((expires_at - window_start).total_seconds()))
    scan_url = f"{cust_base}/scan?salon={salon.id}&token={raw}"
    return jsonify(
        {
            "salon_id": str(salon.id),
            "salon_code": format_salon_code(salon.id),
            "salon_name": salon.name,
            "local_date": row.local_date.isoformat(),
            "status": row.status,
            "qr_data_url": qr_png_data_uri(scan_url),
            "scan_url": scan_url,
            "timezone": salon.timezone,
            "location_configured": salon.latitude is not None and salon.longitude is not None,
            "geofence_radius_meters": salon.geofence_radius_meters,
            "server_time": now.isoformat(),
            "window_start": window_start.isoformat(),
            "expires_at": expires_at.isoformat(),
            "rotation_minutes": ttl_min,
            "total_rotation_seconds": total_secs,
            "next_rotation_at": expires_at.isoformat(),
            "seconds_until_rotation": max(0, int((expires_at - now).total_seconds())),
        }
    )


def _session_owner_guard(*roles):
    actor = current_staff()
    if not actor:
        err_msg = getattr(g, "auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return None, None, error(err_msg, 403, "csrf_failed")
        return None, None, error(err_msg or "Authentication required", 401, "unauthorized")
    if not actor.salon_id:
        return None, None, error("Use a salon staff account for this endpoint", 400, "salon_required")
    if roles and actor.role not in roles:
        return None, None, error("Owner or manager access required", 403, "forbidden")
    salon = db.session.get(Salon, actor.salon_id)
    if not salon or not salon.is_active:
        return None, None, error("Salon not found", 404)
    return actor, salon, None


@api.get("/kiosk/display-qr")
def kiosk_display_qr():
    """Reception tablet display QR endpoint authenticated solely by a signed, revocable hashed kiosk link."""
    raw_kiosk = _read_kiosk_token()
    if not raw_kiosk:
        return error("Kiosk link token required", 401, "kiosk_token_required")
    salon = _resolve_kiosk_salon(raw_kiosk)
    if not salon:
        return error("This kiosk link is invalid or has been revoked.", 401, "kiosk_token_invalid")
    return _build_display_qr_response(salon)


@api.get("/owner/display-qr")
def owner_display_qr():
    """Session-only display QR endpoint (ignores any browser-supplied salon_id)."""
    _, salon, err = _session_owner_guard()
    if err:
        return err
    return _build_display_qr_response(salon)


@api.get("/salons/<salon_id>/display-qr")
def display_qr(salon_id):
    """Display QR accessible via authenticated staff session for this salon OR a valid hashed kiosk link."""
    raw_kiosk = _read_kiosk_token()
    if raw_kiosk:
        salon = _resolve_kiosk_salon(raw_kiosk)
        if not salon:
            return error("This kiosk link is invalid or has been revoked.", 401, "kiosk_token_invalid")
        if str(salon.id) != str(salon_id):
            return error("Kiosk link does not belong to this salon.", 403, "forbidden")
        return _build_display_qr_response(salon)

    _, err = auth_guard(salon_id)
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    return _build_display_qr_response(salon)


def _kiosk_status_payload(salon: Salon) -> dict:
    return {
        "enabled": bool(salon.kiosk_token_hash),
        "created_at": salon.kiosk_token_created_at.isoformat() if salon.kiosk_token_created_at else None,
    }


def _generate_kiosk_payload(staff, salon: Salon):
    raw_token = generate_kiosk_token(current_app.config["SECRET_KEY"], str(salon.id))
    now = utcnow()
    salon.kiosk_token_hash = token_hash(raw_token)
    salon.kiosk_token_created_at = now
    record_audit(
        "salon.kiosk_link_generated",
        salon_id=salon.id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
    )
    db.session.commit()
    owner_base = _owner_base_url()
    kiosk_path = f"/display?kiosk={raw_token}"
    kiosk_url = f"{owner_base}{kiosk_path}" if owner_base else kiosk_path
    return jsonify(
        {
            "enabled": True,
            "kiosk_url": kiosk_url,
            "kiosk_path": kiosk_path,
            "created_at": now.isoformat(),
        }
    ), 201


def _revoke_kiosk_payload(staff, salon: Salon):
    salon.kiosk_token_hash = None
    salon.kiosk_token_created_at = None
    record_audit(
        "salon.kiosk_link_revoked",
        salon_id=salon.id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
    )
    db.session.commit()
    return jsonify({"enabled": False, "created_at": None})


@api.get("/owner/kiosk-link")
def owner_get_kiosk_link():
    _, salon, err = _session_owner_guard("owner", "manager")
    if err:
        return err
    return jsonify(_kiosk_status_payload(salon))


@api.post("/owner/kiosk-link")
def owner_generate_kiosk_link():
    staff, salon, err = _session_owner_guard("owner", "manager")
    if err:
        return err
    return _generate_kiosk_payload(staff, salon)


@api.delete("/owner/kiosk-link")
def owner_revoke_kiosk_link():
    staff, salon, err = _session_owner_guard("owner", "manager")
    if err:
        return err
    return _revoke_kiosk_payload(staff, salon)


@api.get("/salons/<salon_id>/kiosk-link")
def salon_get_kiosk_link(salon_id):
    _, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    return jsonify(_kiosk_status_payload(salon))


@api.post("/salons/<salon_id>/kiosk-link")
def salon_generate_kiosk_link(salon_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    return _generate_kiosk_payload(staff, salon)


@api.delete("/salons/<salon_id>/kiosk-link")
def salon_revoke_kiosk_link(salon_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    return _revoke_kiosk_payload(staff, salon)


@api.post("/customer/scan")
@rate_limit(30, 60, prefix="customer_scan")
def customer_scan():
    """Authenticated customer scans the active 60-min salon QR with browser geolocation to receive a stamp immediately."""
    from .customer_auth import current_account, current_customer
    from .db_rls import customer_belongs_to_account

    customer = current_customer()
    account = getattr(g, "current_account", None) or (None if customer else current_account())
    if not customer and not account:
        err_msg = getattr(g, "customer_auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return error(err_msg, 403, "csrf_failed")
        return error(err_msg or "Please sign in to collect your stamp.", 401, "unauthorized")

    data = request.get_json(silent=True) or {}
    raw_salon_id = data.get("salon_id")
    switched_salon = False
    salon = None
    if raw_salon_id not in (None, ""):
        try:
            target_sid = UUID(str(raw_salon_id))
        except (ValueError, TypeError):
            return error("salon_id and qr_token are required", 400, "missing_qr")
        if not customer or target_sid != customer.salon_id:
            # Resolve unified account ownership across salons before rejecting.
            acct = account or current_account(enforce_csrf=False)
            if not acct:
                return error("Your account belongs to a different salon", 403, "salon_mismatch")
            other_cid = customer_belongs_to_account(acct.id, target_sid)
            if not other_cid:
                return error(
                    "Join this salon to start your card here.",
                    409,
                    "not_joined_salon",
                    {"salon_id": str(target_sid)},
                )
            set_tenant_context(target_sid)
            customer = db.session.get(Customer, other_cid)
            if not customer or not customer.is_active:
                return error("Join this salon to start your card here.", 409, "not_joined_salon", {"salon_id": str(target_sid)})
            salon = get_salon(target_sid)
            account = acct
            switched_salon = True
        else:
            salon = getattr(g, "current_salon", None) or get_salon(customer.salon_id)
    elif customer:
        salon = getattr(g, "current_salon", None) or get_salon(customer.salon_id)
    else:
        return error("salon_id and qr_token are required", 400, "missing_qr")

    qr_token = str(data.get("qr_token") or data.get("token") or data.get("daily_token") or "").strip()
    if not salon or not qr_token:
        return error("salon_id and qr_token are required", 400, "missing_qr")
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")

    try:
        body, status = scan_to_stamp_atomic(
            salon=salon,
            customer=customer,
            qr_token=qr_token,
            latitude=data.get("latitude"),
            longitude=data.get("longitude"),
            accuracy_meters=data.get("accuracy_meters"),
            idempotency_key=idem_key,
        )
        if switched_salon:
            from .customer_auth import _issue_customer_access_jwt, _issue_customer_refresh_jwt, _set_customer_cookies
            from .security import new_token

            body["switched_salon"] = True
            resp = jsonify(body)
            resp.status_code = status
            access_jwt = _issue_customer_access_jwt(customer=customer, account=account)
            refresh_jwt, _ = _issue_customer_refresh_jwt(customer=customer, account=account)
            csrf_token = new_token(18)
            db.session.commit()
            _set_customer_cookies(resp, access_jwt, refresh_jwt, csrf_token)
            return resp
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code, exc.extra)


@api.get("/salons/<salon_id>/checkins")
def list_checkins(salon_id):
    """Live owner check-in feed of stamped and voided QR scans."""
    _, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)

    status_filter = request.args.get("status", "").strip().lower()
    date_param = request.args.get("date", "").strip()
    q = (
        db.session.execute(
            select(Visit, Customer)
            .join(Customer, Customer.id == Visit.customer_id)
            .where(Visit.salon_id == salon.id)
            .order_by(Visit.stamped_at.desc())
            .limit(100)
        ).all()
    )
    if date_param:
        try:
            target = date.fromisoformat(date_param)
        except ValueError:
            return error("date must be YYYY-MM-DD")
        tz = ZoneInfo(salon.timezone)
        start_utc = datetime.combine(target, time(0, 0), tzinfo=tz).astimezone(timezone.utc)
        end_utc = datetime.combine(target + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(timezone.utc)
        q = [(v, c) for v, c in q if start_utc <= v.stamped_at < end_utc]
    if status_filter in ("stamped", "voided"):
        q = [(v, c) for v, c in q if v.status == status_filter]

    visit_ids = [v.id for v, _ in q]
    rewards_by_visit: dict = {}
    refs_by_visit: set = set()
    if visit_ids:
        for r in Reward.query.filter(Reward.source_visit_id.in_(visit_ids)).all():
            rewards_by_visit.setdefault(r.source_visit_id, []).append(
                {
                    "id": str(r.id),
                    "reward_name": r.reward_name,
                    "redemption_code": r.redemption_code,
                    "status": r.status,
                    "source_type": r.source_type,
                }
            )
        for ra in ReferralAward.query.filter(ReferralAward.source_visit_id.in_(visit_ids)).all():
            refs_by_visit.add(ra.source_visit_id)

    from .models import SalonService
    from .tracking import _load_visit_services_map, visit_details_metadata

    now = datetime.now(timezone.utc)
    service_ids = {v.service_id for v, _ in q if v.service_id}
    service_names = (
        {s.id: s.name for s in SalonService.query.filter(SalonService.id.in_(service_ids)).all()}
        if service_ids
        else {}
    )
    vs_map = _load_visit_services_map(salon.id, visit_ids)
    items = []
    for v, c in q:
        items.append(
            {
                "visit_id": str(v.id),
                "customer_id": str(c.id),
                "customer_name": c.display_name,
                "member_code": c.member_code,
                "loyalty_badge": c.loyalty_badge,
                "stamps_balance": c.stamps_balance,
                "lifetime_stamps": c.lifetime_stamps,
                "status": v.status,
                "service_id": str(v.service_id) if v.service_id else None,
                "service_name": service_names.get(v.service_id) if v.service_id else None,
                "distance_meters": round(v.distance_meters, 1) if v.distance_meters is not None else None,
                "accuracy_meters": round(v.accuracy_meters, 1) if v.accuracy_meters is not None else None,
                "stamped_at": v.stamped_at.isoformat(),
                "voided_at": v.voided_at.isoformat() if v.voided_at else None,
                "void_reason": v.void_reason,
                "rewards_unlocked": rewards_by_visit.get(v.id, []),
                "triggered_referral": v.id in refs_by_visit,
                **visit_details_metadata(v, vs_map.get(v.id, []), now),
            }
        )
    return jsonify(
        {
            "timezone": salon.timezone,
            "server_time": now.isoformat(),
            "track_staff_services": bool(salon.track_staff_services),
            "items": items,
        }
    )


@api.post("/salons/<salon_id>/checkins/<visit_id>/void")
def void_checkin(salon_id, visit_id):
    """Owner/platform_admin voids a stamp, reversing dependent rewards, badges, and referral bonus."""
    staff, err = auth_guard(salon_id, "owner")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    try:
        visit_uuid = UUID(str(visit_id))
    except ValueError:
        return error("Invalid check-in ID")
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason", "")).strip()
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    try:
        body, status = void_stamp_atomic(
            salon=salon,
            staff=staff,
            visit_id=visit_uuid,
            reason=reason,
            idempotency_key=idem_key,
        )
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code, exc.extra)


@api.get("/salons/<salon_id>/qr-status")
def qr_status(salon_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    row, _ = ensure_daily_qr(salon)
    now = datetime.now(timezone.utc)
    ttl_min = qr_rotation_minutes()
    expires_at = row.expires_at or (now + timedelta(minutes=ttl_min))
    window_start = row.window_start or row.created_at
    total_secs = max(60, int((expires_at - window_start).total_seconds()))
    return jsonify(
        {
            "local_date": row.local_date.isoformat(),
            "status": row.status,
            "timezone": salon.timezone,
            "window_start": window_start.isoformat(),
            "expires_at": expires_at.isoformat(),
            "rotation_minutes": ttl_min,
            "total_rotation_seconds": total_secs,
            "next_rotation_at": expires_at.isoformat(),
            "seconds_until_rotation": max(0, int((expires_at - now).total_seconds())),
        }
    )


@api.get("/salons/<salon_id>/audit-logs")
def audit_logs(salon_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)

    date_param = request.args.get("date", "").strip()
    event_filter = request.args.get("event_type", "").strip()
    tz = ZoneInfo(salon.timezone)
    if date_param:
        try:
            target_date = date.fromisoformat(date_param)
        except ValueError:
            return error("date must be YYYY-MM-DD")
    else:
        target_date = salon_today(salon)

    start_utc = datetime.combine(target_date, time(0, 0), tzinfo=tz).astimezone(timezone.utc)
    end_utc = datetime.combine(target_date + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(timezone.utc)

    q = AuditLog.query.filter(
        AuditLog.salon_id == salon.id,
        AuditLog.created_at >= start_utc,
        AuditLog.created_at < end_utc,
    )
    if event_filter:
        q = q.filter(AuditLog.event_type == event_filter)
    rows = q.order_by(AuditLog.created_at.desc()).limit(200).all()
    return jsonify(
        {
            "date": target_date.isoformat(),
            "timezone": salon.timezone,
            "items": [
                {
                    "id": str(r.id),
                    "event_type": r.event_type,
                    "actor_type": r.actor_type,
                    "actor_staff_id": str(r.actor_staff_id) if r.actor_staff_id else None,
                    "entity_type": r.entity_type,
                    "entity_id": str(r.entity_id) if r.entity_id else None,
                    "metadata": r.metadata_json,
                    "created_at": r.created_at.isoformat(),
                }
                for r in rows
            ],
        }
    )
