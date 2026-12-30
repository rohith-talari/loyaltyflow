"""JWT access + refresh authentication (HttpOnly cookies + Bearer header), RBAC, admin provisioning & settings."""
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import jwt
from flask import Blueprint, current_app, g, jsonify, make_response, request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from .audit import record_audit
from .db_rls import (
    admin_list_salons_rows,
    clear_rls_context,
    create_salon_row,
    insert_staff_refresh_token,
    lookup_staff_by_id,
    lookup_staff_login,
    lookup_staff_refresh,
    rotate_or_revoke_staff_refresh,
    salon_exists_active,
    set_tenant_context,
    update_staff_password,
)
from .extensions import db
from .geo import parse_coordinates
from .models import (
    Customer,
    CustomerProfile,
    LoyaltyProgram,
    OwnerEmailCode,
    RefreshToken,
    Reward,
    Salon,
    Staff,
    StaffCredential,
    Visit,
    utcnow,
)
from .qr_service import ensure_daily_qr
from .rate_limit import check_rate_limit, client_ip, rate_limit
from .security import (
    constant_time_equal,
    hash_ip,
    hash_password,
    new_otp_code,
    new_token,
    otp_hash,
    token_hash,
    verify_password,
)
from .tasks import send_otp_email

auth = Blueprint("auth", __name__, cli_group=None)

TENANT_ROLES = ("owner", "manager", "receptionist", "staff")
ALL_ROLES = ("platform_admin",) + TENANT_ROLES
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def fail(message: str, status: int = 400):
    return jsonify({"error": message}), status


def validate_timezone(tz_name: str) -> bool:
    try:
        ZoneInfo(tz_name)
        return True
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return False


def _issue_access_jwt(
    staff: Staff,
    *,
    remember_me: bool = False,
    last_verified_at: datetime | None = None,
) -> str:
    now = datetime.now(timezone.utc)
    lv = int((last_verified_at or now).timestamp())
    ttl = current_app.config["JWT_ACCESS_TTL_SECONDS"]
    payload = {
        "iss": current_app.config["JWT_ISSUER"],
        "aud": current_app.config["JWT_AUDIENCE"],
        "sub": str(staff.id),
        "salon_id": str(staff.salon_id) if staff.salon_id else None,
        "role": staff.role,
        "typ": "access",
        "rm": bool(remember_me),
        "lv": lv,
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")


def _issue_refresh_jwt(
    staff: Staff,
    family_id: uuid.UUID | None = None,
    *,
    remember_me: bool = False,
    last_verified_at: datetime | None = None,
) -> tuple[str, str]:
    now = utcnow()
    lv = last_verified_at or now
    ttl = (
        current_app.config["OWNER_REMEMBER_TTL_SECONDS"]
        if remember_me
        else current_app.config["JWT_REFRESH_TTL_SECONDS"]
    )
    jti = uuid.uuid4().hex
    fam = family_id or uuid.uuid4()
    exp = now + timedelta(seconds=ttl)
    payload = {
        "iss": current_app.config["JWT_ISSUER"],
        "aud": current_app.config["JWT_AUDIENCE"],
        "sub": str(staff.id),
        "salon_id": str(staff.salon_id) if staff.salon_id else None,
        "role": staff.role,
        "typ": "refresh",
        "rm": bool(remember_me),
        "lv": int(lv.timestamp()),
        "jti": jti,
        "fam": str(fam),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    raw = jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")
    insert_staff_refresh_token(
        staff_id=staff.id,
        salon_id=staff.salon_id,
        jti=jti,
        family_id=fam,
        token_hash_val=token_hash(raw),
        expires_at=exp,
        user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
        ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
        created_at=now,
    )
    return raw, jti


def _reverify_meta(remember_me: bool, last_verified_at: datetime) -> dict:
    lv_utc = last_verified_at if last_verified_at.tzinfo else last_verified_at.replace(tzinfo=timezone.utc)
    lv_utc = lv_utc.replace(microsecond=0)
    due = lv_utc + timedelta(seconds=current_app.config["OWNER_REVERIFY_SECONDS"])
    return {
        "remember_me": bool(remember_me),
        "last_verified_at": lv_utc.isoformat(),
        "reverify_due_at": due.isoformat(),
    }


def _decode_jwt(raw: str, expected_type: str) -> dict | None:
    try:
        payload = jwt.decode(
            raw,
            current_app.config["JWT_SECRET_KEY"],
            algorithms=["HS256"],
            audience=current_app.config["JWT_AUDIENCE"],
            issuer=current_app.config["JWT_ISSUER"],
        )
        if payload.get("typ") != expected_type:
            return None
        return payload
    except jwt.PyJWTError:
        return None


def _session_slot(salon_id) -> str:
    if salon_id in (None, ""):
        return "admin"
    return uuid.UUID(str(salon_id)).hex


def _normalize_slot(raw: str | None) -> str | None:
    if not raw:
        return None
    val = str(raw).strip().lower()
    if val == "admin":
        return "admin"
    if len(val) == 32 and all(ch in "0123456789abcdef" for ch in val):
        return val
    try:
        return uuid.UUID(val).hex
    except (ValueError, TypeError):
        return None


def _cookie_names_for_slot(slot: str | None) -> tuple[str, str, str]:
    cfg = current_app.config
    a, r, c = cfg["JWT_ACCESS_COOKIE_NAME"], cfg["JWT_REFRESH_COOKIE_NAME"], cfg["CSRF_COOKIE_NAME"]
    if not slot:
        return a, r, c
    return f"{a}_{slot}", f"{r}_{slot}", f"{c}_{slot}"


def _present_slot_cookies(base_name: str) -> list[tuple[str, str]]:
    prefix = f"{base_name}_"
    found: list[tuple[str, str]] = []
    for key, val in request.cookies.items():
        if key.startswith(prefix) and val:
            slot = _normalize_slot(key[len(prefix):])
            if slot:
                found.append((slot, val))
    return found


def _requested_slot_from_request(data: dict | None = None, *, allow_query: bool = True) -> tuple[str | None, bool]:
    """Return (normalized_slot, header_or_explicit_present). Never grants authority — selects cookie slot only."""
    hdr = request.headers.get("X-Salon-Session")
    if hdr is not None and str(hdr).strip() != "":
        return _normalize_slot(hdr), True
    if data:
        for field in ("session_slot", "salon_id"):
            if data.get(field) not in (None, ""):
                return _normalize_slot(str(data.get(field))), True
    if allow_query:
        q_val = request.args.get("session") or request.args.get("salonId")
        if q_val:
            return _normalize_slot(q_val), True
    return None, False


def _resolve_cookie_for_request(
    base_name: str,
    *,
    data: dict | None = None,
    allow_view_salon: bool = True,
    allow_query: bool = False,
) -> tuple[str | None, str | None, bool]:
    """Resolve (slot, cookie_value, explicit_slot_requested) for reading access or refresh cookies."""
    req_slot, explicit = _requested_slot_from_request(data, allow_query=allow_query)
    if explicit:
        if not req_slot:
            return None, None, True
        return req_slot, request.cookies.get(f"{base_name}_{req_slot}", "") or None, True

    if allow_view_salon and request.view_args and request.view_args.get("salon_id"):
        view_slot = _normalize_slot(str(request.view_args.get("salon_id")))
        if view_slot:
            val = request.cookies.get(f"{base_name}_{view_slot}", "")
            if val:
                return view_slot, val, False

    legacy = request.cookies.get(base_name, "")
    if legacy:
        return None, legacy, False

    slots = _present_slot_cookies(base_name)
    if len(slots) == 1:
        return slots[0][0], slots[0][1], False

    return None, None, False


def _set_auth_cookies(
    response,
    access_jwt: str,
    refresh_jwt: str,
    csrf_token: str,
    *,
    remember_me: bool = False,
    slot: str | None = None,
) -> None:
    cfg = current_app.config
    access_name, refresh_name, csrf_name = _cookie_names_for_slot(slot)
    common = {
        "secure": cfg["COOKIE_SECURE"],
        "samesite": cfg["COOKIE_SAMESITE"],
        "domain": cfg["COOKIE_DOMAIN"],
    }
    persistent_max_age = cfg["OWNER_REMEMBER_TTL_SECONDS"] if remember_me else None
    response.set_cookie(
        access_name,
        access_jwt,
        max_age=cfg["JWT_ACCESS_TTL_SECONDS"],
        httponly=True,
        path="/",
        **common,
    )
    response.set_cookie(
        refresh_name,
        refresh_jwt,
        max_age=persistent_max_age,
        httponly=True,
        path="/api/auth",
        **common,
    )
    response.set_cookie(
        csrf_name,
        csrf_token,
        max_age=persistent_max_age,
        httponly=False,
        path="/",
        **common,
    )


def _clear_auth_cookies(response, *, slot: str | None = None, clear_all: bool = False) -> None:
    cfg = current_app.config
    if clear_all:
        seen_slots: set[str | None] = {None}
        for base in (cfg["JWT_ACCESS_COOKIE_NAME"], cfg["JWT_REFRESH_COOKIE_NAME"], cfg["CSRF_COOKIE_NAME"]):
            for s, _ in _present_slot_cookies(base):
                seen_slots.add(s)
        for s in seen_slots:
            a_name, r_name, c_name = _cookie_names_for_slot(s)
            response.delete_cookie(a_name, path="/", domain=cfg["COOKIE_DOMAIN"])
            response.delete_cookie(r_name, path="/api/auth", domain=cfg["COOKIE_DOMAIN"])
            response.delete_cookie(c_name, path="/", domain=cfg["COOKIE_DOMAIN"])
        return

    a_name, r_name, c_name = _cookie_names_for_slot(slot)
    response.delete_cookie(a_name, path="/", domain=cfg["COOKIE_DOMAIN"])
    response.delete_cookie(r_name, path="/api/auth", domain=cfg["COOKIE_DOMAIN"])
    response.delete_cookie(c_name, path="/", domain=cfg["COOKIE_DOMAIN"])


def _mask_email(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    if not domain:
        return "***"
    keep = local[:1] if len(local) <= 2 else local[:2]
    return f"{keep}***@{domain}"


def _create_and_send_owner_email_code(*, salon: Salon, staff: Staff, email: str) -> tuple[bool, int]:
    """Invalidate earlier codes, store a hashed 6-digit code in owner_email_codes, and email it."""
    now = utcnow()
    ttl = current_app.config["CUSTOMER_OTP_TTL_SECONDS"]
    norm = email.strip().lower()
    OwnerEmailCode.query.filter(
        OwnerEmailCode.salon_id == salon.id,
        OwnerEmailCode.consumed_at.is_(None),
    ).update({"consumed_at": now}, synchronize_session=False)

    code = new_otp_code(6)
    db.session.add(
        OwnerEmailCode(
            salon_id=salon.id,
            staff_id=staff.id,
            email=norm,
            code_hash=otp_hash(code, current_app.config["SECRET_KEY"]),
            attempts=0,
            expires_at=now + timedelta(seconds=ttl),
            created_at=now,
        )
    )
    record_audit(
        "salon.email_code_requested",
        salon_id=salon.id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata={"email_masked": _mask_email(norm)},
    )
    db.session.commit()
    delivered = send_otp_email(
        to=norm,
        code=code,
        salon_name=salon.name,
        purpose="verify_salon",
        ttl_minutes=max(1, ttl // 60),
        reply_to=salon.reply_to_email or norm,
        salon_code=__import__("app.security", fromlist=["format_salon_code"]).format_salon_code(salon.id),
    )
    return delivered, ttl


def _user_summary(staff: Staff) -> dict:
    salon = db.session.get(Salon, staff.salon_id) if staff.salon_id else None
    email_verified = bool(salon and salon.email_verified_at)
    return {
        "id": str(staff.id),
        "email": staff.email,
        "full_name": staff.full_name,
        "role": staff.role,
        "salon_id": str(staff.salon_id) if staff.salon_id else None,
        "salon_name": salon.name if salon else None,
        "salon_timezone": salon.timezone if salon else None,
        "salon_email": salon.email if salon else None,
        "salon_address": salon.address if salon else None,
        "email_verified": email_verified if salon else True,
        "needs_email_verification": bool(salon and not salon.email_verified_at),
    }


def _session_response(
    staff: Staff,
    *,
    family_id: uuid.UUID | None = None,
    status: int = 200,
    extra: dict | None = None,
    remember_me: bool = False,
    last_verified_at: datetime | None = None,
):
    lv = last_verified_at or utcnow()
    slot = _session_slot(staff.salon_id)
    access_jwt = _issue_access_jwt(staff, remember_me=remember_me, last_verified_at=lv)
    refresh_jwt, _ = _issue_refresh_jwt(staff, family_id=family_id, remember_me=remember_me, last_verified_at=lv)
    csrf_token = new_token(18)
    db.session.commit()
    user = _user_summary(staff)
    body = {
        "access_token": access_jwt,
        "refresh_token": refresh_jwt,
        "csrf_token": csrf_token,
        "expires_in": current_app.config["JWT_ACCESS_TTL_SECONDS"],
        "salon_id": str(staff.salon_id) if staff.salon_id else None,
        "session_slot": slot,
        "role": staff.role,
        "email_verified": user["email_verified"],
        "needs_email_verification": user["needs_email_verification"],
        "user": user,
        **_reverify_meta(remember_me, lv),
    }
    if extra:
        body.update(extra)
    resp = make_response(jsonify(body), status)
    _set_auth_cookies(resp, access_jwt, refresh_jwt, csrf_token, remember_me=remember_me, slot=slot)
    return resp


def _verify_csrf_if_cookie_auth(slot: str | None = None) -> bool:
    if request.method in SAFE_METHODS:
        return True
    _, _, csrf_name = _cookie_names_for_slot(slot)
    csrf_cookie = request.cookies.get(csrf_name, "")
    csrf_header = request.headers.get("X-CSRF-Token", "")
    if not csrf_cookie or not csrf_header:
        return False
    return constant_time_equal(csrf_cookie, csrf_header)


def _detached_staff(info: dict) -> Staff:
    return Staff(
        id=info["id"] if isinstance(info["id"], uuid.UUID) else uuid.UUID(str(info["id"])),
        salon_id=(
            None
            if info.get("salon_id") is None
            else (info["salon_id"] if isinstance(info["salon_id"], uuid.UUID) else uuid.UUID(str(info["salon_id"])))
        ),
        email=info["email"],
        full_name=info.get("full_name") or "",
        role=info["role"],
        is_active=bool(info["is_active"]),
    )


def current_staff(*, enforce_csrf: bool = True) -> Staff | None:
    """Resolve authenticated staff from Bearer header (preferred) or per-salon HttpOnly access cookie."""
    header = request.headers.get("Authorization", "")
    used_cookie = False
    cookie_slot: str | None = None
    explicit_slot = False
    raw = ""
    if header.startswith("Bearer "):
        raw = header[7:].strip()
    else:
        cookie_slot, found, explicit_slot = _resolve_cookie_for_request(
            current_app.config["JWT_ACCESS_COOKIE_NAME"],
            allow_view_salon=True,
            allow_query=False,
        )
        raw = found or ""
        used_cookie = bool(raw)

    if not raw:
        return None
    if used_cookie and enforce_csrf and not _verify_csrf_if_cookie_auth(cookie_slot):
        g.auth_error = "Invalid or missing CSRF token"
        return None

    payload = _decode_jwt(raw, "access")
    if not payload or payload.get("role") == "customer":
        return None
    if used_cookie and cookie_slot is not None:
        # Ensure the JWT inside lf_access_<slot> genuinely belongs to that exact slot.
        if _session_slot(payload.get("salon_id")) != cookie_slot:
            return None
    if payload.get("rm") and payload.get("lv") is not None:
        try:
            lv_ts = int(payload["lv"])
            if int(utcnow().timestamp()) - lv_ts >= current_app.config["OWNER_REVERIFY_SECONDS"]:
                g.auth_error = "For security, please sign in again to verify your account (every 10 days)."
                g.auth_error_code = "reverify_required"
                return None
        except (ValueError, TypeError):
            return None
    try:
        staff_uuid = uuid.UUID(payload["sub"])
    except (KeyError, ValueError, TypeError):
        return None

    info = lookup_staff_by_id(staff_uuid)
    if not info or not info["is_active"]:
        return None
    if used_cookie and cookie_slot is not None and _session_slot(info["salon_id"]) != cookie_slot:
        return None
    if info["salon_id"] is not None:
        set_tenant_context(info["salon_id"])
        staff = db.session.get(Staff, staff_uuid)
        if not staff or not staff.is_active:
            set_tenant_context(None)
            return None
        salon = db.session.get(Salon, staff.salon_id)
        if not salon or not salon.is_active:
            set_tenant_context(None)
            return None
    else:
        staff = _detached_staff(info)
    g.current_staff = staff
    g.current_auth_slot = cookie_slot if used_cookie else _session_slot(staff.salon_id)
    g.current_auth_explicit_slot = explicit_slot
    return staff


def require_staff(salon_id, *roles) -> Staff | None:
    """Enforce authentication, salon-scoped multi-tenancy, and RBAC roles."""
    staff = current_staff()
    if not staff:
        return None
    try:
        target_salon = uuid.UUID(str(salon_id))
    except (ValueError, TypeError):
        return None

    if staff.role == "platform_admin":
        if not salon_exists_active(target_salon):
            return None
        set_tenant_context(target_salon)
        return staff

    if staff.salon_id != target_salon:
        return None
    if roles and staff.role not in roles:
        return None
    set_tenant_context(target_salon)
    return staff


def require_platform_admin() -> Staff | None:
    staff = current_staff()
    if not staff or staff.role != "platform_admin":
        return None
    return staff


def _validate_credentials(data: dict) -> tuple[str, str] | None:
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 255 or not 10 <= len(password) <= 128:
        return None
    return email, password


@auth.get("/api/auth/config")
def auth_config():
    cfg = current_app.config
    return jsonify(
        {
            "public_signup_enabled": bool(cfg["ALLOW_PUBLIC_SALON_SIGNUP"]),
            "oidc_enabled": bool(cfg["OIDC_ENABLED"]),
            "oidc_issuer": cfg["OIDC_ISSUER"] if cfg["OIDC_ENABLED"] else None,
            "oidc_client_id": cfg["OIDC_CLIENT_ID"] if cfg["OIDC_ENABLED"] else None,
        }
    )


@auth.get("/api/public/reverse-geocode")
@rate_limit(20, 60, "revgeo", fail_open=True)
def public_reverse_geocode():
    """Convert GPS coordinates into a human-readable street address via OpenStreetMap Nominatim."""
    import json as _json
    import urllib.request as _urllib_request

    try:
        lat = float(request.args.get("lat", ""))
        lng = float(request.args.get("lng", ""))
    except (TypeError, ValueError):
        return fail("Invalid coordinates", 400)
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return fail("Coordinates out of range", 400)

    url = (
        f"https://nominatim.openstreetmap.org/reverse?format=jsonv2"
        f"&lat={lat:.6f}&lon={lng:.6f}&zoom=18&addressdetails=1"
    )
    req = _urllib_request.Request(
        url,
        headers={
            "User-Agent": "LoyaltyFlow/1.0 (+https://github.com/rohith-talari/Loyalityflow)",
            "Accept": "application/json",
        },
    )
    try:
        with _urllib_request.urlopen(req, timeout=6) as resp:
            payload = _json.loads(resp.read().decode("utf-8"))
        display = str(payload.get("display_name") or "").strip()[:300]
        if not display:
            return fail("Could not resolve a street address for this location.", 404)
        return jsonify({"address": display})
    except Exception:
        return fail("Address lookup is unavailable right now. Enter your address manually.", 502)


@auth.get("/api/auth/oidc/config")
def oidc_config():
    cfg = current_app.config
    return jsonify(
        {
            "enabled": bool(cfg["OIDC_ENABLED"]),
            "issuer": cfg["OIDC_ISSUER"] if cfg["OIDC_ENABLED"] else None,
            "client_id": cfg["OIDC_CLIENT_ID"] if cfg["OIDC_ENABLED"] else None,
            "redirect_uri": cfg["OIDC_REDIRECT_URI"] if cfg["OIDC_ENABLED"] else None,
        }
    )


@auth.post("/api/auth/oidc/exchange")
def oidc_exchange():
    if not current_app.config.get("OIDC_ENABLED"):
        return fail("Single sign-on is not available. Please sign in with your email and password.", 501)
    return fail("OIDC authorization-code exchange adapter is a configuration stub; wire JWKS verification before enabling.", 501)


@auth.post("/api/auth/register")
@rate_limit(10, 3600, prefix="auth_register")
def register():
    if not current_app.config.get("ALLOW_PUBLIC_SALON_SIGNUP", False):
        return fail("New salon signups are paused right now. Please contact support to open your account.", 403)
    data = request.get_json(silent=True) or {}
    login_data = _validate_credentials(data)
    salon_name = str(data.get("salon_name", "")).strip()
    address = str(data.get("address", "")).strip()
    tz_name = str(data.get("timezone", "Asia/Kolkata")).strip() or "Asia/Kolkata"
    if not login_data or not 0 < len(salon_name) <= 160:
        return fail("Enter a salon name, valid email, and password of 10 or more characters")
    if not 0 < len(address) <= 300:
        return fail("Enter your salon's full address (max 300 characters)")
    raw_lat = data.get("latitude")
    raw_lng = data.get("longitude")
    coords = None
    location_precision = None
    if raw_lat not in (None, "") or raw_lng not in (None, ""):
        coords = parse_coordinates(raw_lat, raw_lng)
        if not coords:
            return fail("Enter valid GPS coordinates (latitude and longitude)")
        location_precision = "manual"
    else:
        from .geocoding import geocode_address

        geo = geocode_address(address)
        if geo:
            coords = (geo["latitude"], geo["longitude"])
            location_precision = geo["precision"]
    if not validate_timezone(tz_name):
        return fail("Choose a valid timezone from the list.")

    # Pre-check existing email before creating the salon row to avoid leaving an orphan salon.
    if lookup_staff_login(login_data[0]):
        return fail("That email already has an account", 409)

    new_salon_id = create_salon_row(name=salon_name, timezone=tz_name)
    set_tenant_context(new_salon_id)
    salon = db.session.get(Salon, new_salon_id)
    salon.address = address
    salon.email = login_data[0]
    salon.email_verified_at = None
    if coords:
        salon.latitude, salon.longitude = coords
    salon.email_from_name = salon_name[:120]
    salon.reply_to_email = login_data[0]
    staff = Staff(
        salon_id=salon.id,
        email=login_data[0],
        full_name=str(data.get("full_name", "Owner")).strip()[:160],
        role="owner",
    )
    db.session.add_all(
        [
            staff,
            LoyaltyProgram(
                salon_id=salon.id,
                stamps_required=current_app.config["DEFAULT_STAMPS_REQUIRED"],
                reward_validity_days=current_app.config["DEFAULT_REWARD_VALIDITY_DAYS"],
                referral_bonus_stamps=current_app.config["DEFAULT_REFERRAL_BONUS_STAMPS"],
            ),
        ]
    )
    db.session.flush()
    db.session.add(
        StaffCredential(
            staff_id=staff.id,
            salon_id=salon.id,
            email=staff.email,
            password_hash=hash_password(login_data[1]),
        )
    )
    record_audit(
        "admin.salon.created",
        salon_id=salon.id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata={"name": salon.name, "timezone": salon.timezone, "source": "self_signup"},
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return fail("That email already has an account", 409)
    try:
        ensure_daily_qr(salon)
    except Exception:
        current_app.logger.warning("daily_qr_warmup_failed", extra={"fields": {"salon_id": str(salon.id)}})
    delivered, ttl = _create_and_send_owner_email_code(salon=salon, staff=staff, email=login_data[0])
    return _session_response(
        staff,
        status=201,
        extra={
            "salon_name": salon.name,
            "location_detected": bool(coords),
            "location_precision": location_precision,
            "verification_sent": delivered,
            "email_masked": _mask_email(login_data[0]),
            "expires_in_seconds": ttl,
            "resend_after_seconds": current_app.config["CUSTOMER_OTP_RESEND_SECONDS"],
        },
    )


@auth.post("/api/auth/email/request-code")
@rate_limit(10, 900, prefix="owner_email_req_ip")
def owner_email_request_code():
    """Send a 6-digit verification code for the logged-in owner's salon (ignores any browser salon_id)."""
    staff = current_staff()
    if not staff:
        return fail(getattr(g, "auth_error", "Authentication required"), 401)
    if not staff.salon_id or staff.role not in ("owner", "manager"):
        return fail("Only a salon owner or manager can verify the salon email", 403)
    salon = db.session.get(Salon, staff.salon_id)
    if not salon or not salon.is_active:
        return fail("Salon not found", 404)

    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or salon.email or staff.email).strip().lower()
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 255:
        return fail("Enter a valid email address")

    resend_secs = current_app.config["CUSTOMER_OTP_RESEND_SECONDS"]
    redis_client = current_app.extensions["redis"]
    resend_key = f"owner_otp_resend:{salon.id}:{email}"
    if redis_client.get(resend_key):
        return fail(f"Please wait {resend_secs} seconds before requesting another code.", 429)
    ok, _, _ = check_rate_limit(f"owner_otp_req:{salon.id}", limit=5, window_seconds=900)
    if not ok:
        return fail("Too many verification code requests. Try again in 15 minutes.", 429)
    redis_client.set(resend_key, "1", ex=resend_secs)

    delivered, ttl = _create_and_send_owner_email_code(salon=salon, staff=staff, email=email)
    if not delivered:
        return fail("Verification emails can't be sent right now. Please try again shortly or contact support.", 503)
    return jsonify(
        {
            "status": "code_sent",
            "email_masked": _mask_email(email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": resend_secs,
        }
    )


@auth.post("/api/auth/email/verify-code")
@rate_limit(20, 900, prefix="owner_email_verify_ip")
def owner_email_verify_code():
    """Verify the 6-digit code for the logged-in owner's salon (ignores any browser salon_id)."""
    staff = current_staff()
    if not staff:
        return fail(getattr(g, "auth_error", "Authentication required"), 401)
    if not staff.salon_id or staff.role not in ("owner", "manager"):
        return fail("Only a salon owner or manager can verify the salon email", 403)
    salon = db.session.get(Salon, staff.salon_id)
    if not salon or not salon.is_active:
        return fail("Salon not found", 404)

    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip()
    if not code.isdigit() or len(code) != 6:
        return fail("Enter the 6-digit verification code")

    row = (
        OwnerEmailCode.query.filter(
            OwnerEmailCode.salon_id == salon.id,
            OwnerEmailCode.consumed_at.is_(None),
        )
        .order_by(OwnerEmailCode.created_at.desc())
        .with_for_update()
        .first()
    )
    now = utcnow()
    if not row or row.expires_at <= now:
        db.session.rollback()
        return fail("Verification code expired or not found. Request a new code.", 401)

    max_attempts = current_app.config["CUSTOMER_OTP_MAX_ATTEMPTS"]
    if row.attempts >= max_attempts:
        row.consumed_at = now
        db.session.commit()
        return fail("Too many incorrect attempts. Request a new code.", 429)

    expected = otp_hash(code, current_app.config["SECRET_KEY"])
    if not constant_time_equal(row.code_hash, expected):
        row.attempts += 1
        if row.attempts >= max_attempts:
            row.consumed_at = now
        db.session.commit()
        if row.attempts >= max_attempts:
            return fail("Too many incorrect attempts. Request a new code.", 429)
        remaining = max_attempts - row.attempts
        return fail(f"Incorrect code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.", 401)

    old_email = salon.email
    row.consumed_at = now
    salon.email = row.email
    salon.email_verified_at = now
    if not salon.reply_to_email or salon.reply_to_email == old_email:
        salon.reply_to_email = row.email
    record_audit(
        "salon.email_verified",
        salon_id=salon.id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata={"email_masked": _mask_email(row.email)},
    )
    db.session.commit()
    try:
        ensure_daily_qr(salon)
    except Exception:
        current_app.logger.warning("daily_qr_warmup_after_verify_failed", extra={"fields": {"salon_id": str(salon.id)}})
    return jsonify(
        {
            "ok": True,
            "email": salon.email,
            "email_verified": True,
            "email_verified_at": now.isoformat(),
        }
    )


@auth.post("/api/auth/password/forgot/request-code")
@rate_limit(10, 900, prefix="owner_pw_forgot_ip")
def owner_password_forgot_request_code():
    """Send a 6-digit password reset code to an active salon owner/staff email (anti-enumeration)."""
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 255:
        return fail("Enter a valid email address")

    ttl = current_app.config["CUSTOMER_OTP_TTL_SECONDS"]
    resend_secs = current_app.config["CUSTOMER_OTP_RESEND_SECONDS"]
    redis_client = current_app.extensions["redis"]
    resend_key = f"owner_pw_reset_resend:{email}"
    if redis_client.get(resend_key):
        return fail(f"Please wait {resend_secs} seconds before requesting another code.", 429)
    ok, _, _ = check_rate_limit(f"owner_pw_reset_req:{email}", limit=5, window_seconds=900)
    if not ok:
        return fail("Too many reset requests. Try again in 15 minutes.", 429)

    login_info = lookup_staff_login(email)
    if not login_info or not login_info["is_active"] or login_info["salon_id"] is None:
        return fail("This email is not registered with any salon account.", 404)

    salon_id = login_info["salon_id"]
    staff_id = login_info["staff_id"]
    set_tenant_context(salon_id)
    salon = db.session.get(Salon, salon_id)
    if not salon or not salon.is_active:
        return fail("This email is not registered with any active salon account.", 404)

    redis_client.set(resend_key, "1", ex=resend_secs)
    now = utcnow()
    OwnerEmailCode.query.filter(
        OwnerEmailCode.salon_id == salon.id,
        OwnerEmailCode.staff_id == staff_id,
        OwnerEmailCode.consumed_at.is_(None),
    ).update({"consumed_at": now}, synchronize_session=False)
    code = new_otp_code(6)
    db.session.add(
        OwnerEmailCode(
            salon_id=salon.id,
            staff_id=staff_id,
            email=email,
            # Domain-separated hash prevents cross-purpose replay with salon email verification codes.
            code_hash=otp_hash(f"reset:{code}", current_app.config["SECRET_KEY"]),
            attempts=0,
            expires_at=now + timedelta(seconds=ttl),
            created_at=now,
        )
    )
    record_audit(
        "auth.password_reset.requested",
        salon_id=salon.id,
        actor_staff_id=staff_id,
        actor_type="staff",
        entity_type="staff",
        entity_id=staff_id,
        metadata={"email_masked": _mask_email(email)},
    )
    db.session.commit()
    delivered = send_otp_email(
        to=email,
        code=code,
        salon_name=salon.name,
        purpose="reset_password",
        ttl_minutes=max(1, ttl // 60),
        reply_to=salon.reply_to_email or salon.email,
        salon_code=__import__("app.security", fromlist=["format_salon_code"]).format_salon_code(salon.id),
    )
    if not delivered:
        from .tasks import get_last_otp_error

        err_code, err_detail = get_last_otp_error()
        if err_code == "quota_exhausted":
            return fail("Daily email limit reached. Please wait and try again later.", 429)
        if err_code == "email_send_failed":
            return fail(
                f"Could not send reset email right now ({err_detail}). Please try again shortly.",
                502,
            )
        return fail("Verification emails can't be sent right now. Please try again shortly or contact support.", 503)

    return jsonify(
        {
            "status": "code_sent",
            "email_masked": _mask_email(email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": resend_secs,
        }
    )


@auth.post("/api/auth/password/forgot/reset")
@rate_limit(20, 900, prefix="owner_pw_reset_ip")
def owner_password_forgot_reset():
    """Verify the 6-digit password reset code, update password, and revoke all existing sessions."""
    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    code = str(data.get("code") or "").strip()
    new_password = str(data.get("new_password") or "")

    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 255:
        return fail("Enter a valid email address")
    if not code.isdigit() or len(code) != 6:
        return fail("Enter the 6-digit verification code")
    if not 10 <= len(new_password) <= 128:
        return fail("New password must be 10-128 characters")

    login_info = lookup_staff_login(email)
    if not login_info or not login_info["is_active"] or login_info["salon_id"] is None:
        return fail("Verification code expired or incorrect.", 401)

    salon_id = login_info["salon_id"]
    staff_id = login_info["staff_id"]
    set_tenant_context(salon_id)

    row = (
        OwnerEmailCode.query.filter(
            OwnerEmailCode.salon_id == salon_id,
            OwnerEmailCode.staff_id == staff_id,
            OwnerEmailCode.email == email,
            OwnerEmailCode.consumed_at.is_(None),
        )
        .order_by(OwnerEmailCode.created_at.desc())
        .with_for_update()
        .first()
    )
    now = utcnow()
    if not row or row.expires_at <= now:
        db.session.rollback()
        return fail("Verification code expired or not found. Request a new code.", 401)

    max_attempts = current_app.config["CUSTOMER_OTP_MAX_ATTEMPTS"]
    if row.attempts >= max_attempts:
        row.consumed_at = now
        db.session.commit()
        return fail("Too many incorrect attempts. Request a new code.", 429)

    expected = otp_hash(f"reset:{code}", current_app.config["SECRET_KEY"])
    if not constant_time_equal(row.code_hash, expected):
        row.attempts += 1
        if row.attempts >= max_attempts:
            row.consumed_at = now
        db.session.commit()
        if row.attempts >= max_attempts:
            return fail("Too many incorrect attempts. Request a new code.", 429)
        remaining = max_attempts - row.attempts
        return fail(f"Incorrect code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.", 401)

    row.consumed_at = now
    update_staff_password(staff_id=staff_id, password_hash_val=hash_password(new_password), now=now)
    current_app.extensions["redis"].delete(f"login_fail:{email}")
    record_audit(
        "auth.password_reset.completed",
        salon_id=salon_id,
        actor_staff_id=staff_id,
        actor_type="staff",
        entity_type="staff",
        entity_id=staff_id,
        metadata={"email_masked": _mask_email(email)},
    )
    db.session.commit()
    return jsonify({"ok": True, "status": "password_reset"})


@auth.post("/api/auth/login")
@rate_limit(20, 900, prefix="auth_login_ip")
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    redis_client = current_app.extensions["redis"]
    lock_key = f"login_fail:{email}"
    if email:
        attempts = int(redis_client.get(lock_key) or 0)
        if attempts >= 5:
            record_audit(
                "auth.login.failed",
                actor_type="staff",
                metadata={"email": email, "reason": "rate_limited"},
            )
            db.session.commit()
            return fail("Too many failed attempts. Try again in 15 minutes.", 429)

    login_info = lookup_staff_login(email) if email else None
    if not login_info:
        if email:
            pipe = redis_client.pipeline()
            pipe.incr(lock_key)
            pipe.expire(lock_key, 900)
            pipe.execute()
        record_audit(
            "auth.login.failed",
            actor_type="staff",
            metadata={"email": email, "reason": "email_not_found"},
        )
        db.session.commit()
        return fail("No account found with this email address.", 401)

    if not login_info["is_active"]:
        fail_salon_id = login_info["salon_id"]
        if fail_salon_id is not None:
            set_tenant_context(fail_salon_id)
        record_audit(
            "auth.login.failed",
            salon_id=fail_salon_id,
            actor_staff_id=login_info["staff_id"],
            actor_type="staff",
            metadata={"email": email, "reason": "account_inactive"},
        )
        db.session.commit()
        return fail("This account has been deactivated.", 401)

    valid, needs_rehash = verify_password(login_info["password_hash"], password)

    if not valid:
        if email:
            pipe = redis_client.pipeline()
            pipe.incr(lock_key)
            pipe.expire(lock_key, 900)
            pipe.execute()
        fail_salon_id = login_info["salon_id"]
        if fail_salon_id is not None:
            set_tenant_context(fail_salon_id)
        record_audit(
            "auth.login.failed",
            salon_id=fail_salon_id,
            actor_staff_id=login_info["staff_id"],
            actor_type="staff",
            metadata={"email": email, "reason": "invalid_password"},
        )
        db.session.commit()
        return fail("Incorrect password. Please try again.", 401)

    staff_id = login_info["staff_id"]
    if login_info["salon_id"] is not None:
        set_tenant_context(login_info["salon_id"])
        staff = db.session.get(Staff, staff_id)
        if not staff or not staff.is_active:
            return fail("Email or password is incorrect", 401)
    else:
        staff = _detached_staff(lookup_staff_by_id(staff_id))

    if needs_rehash:
        update_staff_password(staff_id=staff.id, password_hash_val=hash_password(password), now=utcnow())
    redis_client.delete(lock_key)
    remember_me = data.get("remember_me") is True
    record_audit(
        "auth.login.succeeded",
        salon_id=staff.salon_id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="staff",
        entity_id=staff.id,
        metadata={"role": staff.role, "remember_me": remember_me},
    )
    return _session_response(staff, remember_me=remember_me, last_verified_at=utcnow())


@auth.post("/api/auth/refresh")
def refresh():
    data = request.get_json(silent=True) or {}
    raw = str(data.get("refresh_token") or "").strip()
    cookie_slot: str | None = None
    if not raw:
        cookie_slot, found, _ = _resolve_cookie_for_request(
            current_app.config["JWT_REFRESH_COOKIE_NAME"],
            data=data,
            allow_view_salon=False,
            allow_query=True,
        )
        raw = found or ""
    if not raw:
        return fail("Refresh token required", 401)

    payload = _decode_jwt(raw, "refresh")
    if not payload or "jti" not in payload:
        resp = make_response(fail("Invalid or expired refresh token", 401))
        _clear_auth_cookies(resp, slot=cookie_slot)
        return resp
    if cookie_slot is not None and _session_slot(payload.get("salon_id")) != cookie_slot:
        resp = make_response(fail("Session does not match requested salon", 401))
        _clear_auth_cookies(resp, slot=cookie_slot)
        return resp

    now = utcnow()
    row = lookup_staff_refresh(payload["jti"])
    if not row or not constant_time_equal(row["token_hash"], token_hash(raw)):
        resp = make_response(fail("Refresh token not recognized", 401))
        _clear_auth_cookies(resp, slot=cookie_slot)
        return resp

    target_slot = _session_slot(row["salon_id"])
    if cookie_slot is not None and target_slot != cookie_slot:
        resp = make_response(fail("Session does not match requested salon", 401))
        _clear_auth_cookies(resp, slot=cookie_slot)
        return resp

    if row["salon_id"] is not None:
        set_tenant_context(row["salon_id"])
    staff_info = lookup_staff_by_id(row["staff_id"])
    staff = (
        (db.session.get(Staff, row["staff_id"]) if row["salon_id"] is not None else _detached_staff(staff_info))
        if (staff_info and staff_info["is_active"])
        else None
    )
    if row["revoked_at"] is not None or row["expires_at"] <= now or not staff or not staff.is_active:
        # Token family reuse detection: revoke every token in this login family immediately.
        if row["replaced_by_jti"] is not None:
            rotate_or_revoke_staff_refresh(
                token_id=row["id"],
                family_id=row["family_id"],
                now=now,
                revoke_family=True,
            )
            record_audit(
                "auth.refresh.reused",
                salon_id=staff.salon_id if staff else None,
                actor_staff_id=staff.id if staff else None,
                actor_type="staff",
                entity_type="refresh_token",
                entity_id=row["id"],
                metadata={"family_id": str(row["family_id"])},
            )
            db.session.commit()
        resp = make_response(fail("Session expired. Please sign in again.", 401))
        _clear_auth_cookies(resp, slot=target_slot)
        return resp

    remember_me = bool(payload.get("rm", False))
    raw_lv = payload.get("lv")
    if raw_lv is not None:
        try:
            lv_dt = datetime.fromtimestamp(int(raw_lv), tz=timezone.utc)
        except (ValueError, TypeError, OSError):
            lv_dt = now
    else:
        lv_dt = now

    if remember_me and (int(now.timestamp()) - int(lv_dt.timestamp())) >= current_app.config["OWNER_REVERIFY_SECONDS"]:
        rotate_or_revoke_staff_refresh(
            token_id=row["id"],
            family_id=row["family_id"],
            now=now,
            revoke_family=True,
        )
        record_audit(
            "auth.reverify.required",
            salon_id=staff.salon_id,
            actor_staff_id=staff.id,
            actor_type="staff",
            entity_type="staff",
            entity_id=staff.id,
        )
        db.session.commit()
        resp = make_response(
            jsonify(
                {
                    "error": "For security, please sign in again to verify your account (required every 10 days).",
                    "code": "reverify_required",
                }
            ),
            401,
        )
        _clear_auth_cookies(resp, slot=target_slot)
        return resp

    new_access = _issue_access_jwt(staff, remember_me=remember_me, last_verified_at=lv_dt)
    new_refresh, new_jti = _issue_refresh_jwt(
        staff, family_id=row["family_id"], remember_me=remember_me, last_verified_at=lv_dt
    )
    csrf_token = new_token(18)
    rotate_or_revoke_staff_refresh(
        token_id=row["id"],
        family_id=row["family_id"],
        now=now,
        replaced_by_jti=new_jti,
        revoke_family=False,
    )
    record_audit(
        "auth.token.refreshed",
        salon_id=staff.salon_id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="staff",
        entity_id=staff.id,
    )
    db.session.commit()
    resp = make_response(
        jsonify(
            {
                "access_token": new_access,
                "refresh_token": new_refresh,
                "csrf_token": csrf_token,
                "expires_in": current_app.config["JWT_ACCESS_TTL_SECONDS"],
                "salon_id": str(staff.salon_id) if staff.salon_id else None,
                "session_slot": target_slot,
                "role": staff.role,
                "user": _user_summary(staff),
                **_reverify_meta(remember_me, lv_dt),
            }
        )
    )
    _set_auth_cookies(resp, new_access, new_refresh, csrf_token, remember_me=remember_me, slot=target_slot)
    return resp


@auth.post("/api/auth/logout")
def logout():
    data = request.get_json(silent=True) or {}
    now = utcnow()
    if data.get("all") is True:
        raws: list[str] = []
        body_rt = str(data.get("refresh_token") or "").strip()
        if body_rt:
            raws.append(body_rt)
        legacy_rt = request.cookies.get(current_app.config["JWT_REFRESH_COOKIE_NAME"], "")
        if legacy_rt:
            raws.append(legacy_rt)
        for _s, rt_val in _present_slot_cookies(current_app.config["JWT_REFRESH_COOKIE_NAME"]):
            raws.append(rt_val)
        revoked = 0
        seen_families: set[str] = set()
        for rt in raws:
            payload = _decode_jwt(rt, "refresh")
            if not payload or "jti" not in payload:
                continue
            row = lookup_staff_refresh(payload["jti"])
            if row and str(row["family_id"]) not in seen_families:
                seen_families.add(str(row["family_id"]))
                rotate_or_revoke_staff_refresh(
                    token_id=row["id"],
                    family_id=row["family_id"],
                    now=now,
                    revoke_family=True,
                )
                if row["salon_id"] is not None:
                    set_tenant_context(row["salon_id"])
                else:
                    clear_rls_context()
                record_audit(
                    "auth.logout",
                    salon_id=row["salon_id"],
                    actor_staff_id=row["staff_id"],
                    actor_type="staff",
                    metadata={"scope": "all"},
                )
                revoked += 1
        db.session.commit()
        clear_rls_context()
        resp = make_response(jsonify({"status": "logged_out_all", "revoked_sessions": revoked}))
        _clear_auth_cookies(resp, clear_all=True)
        return resp

    cookie_slot: str | None = None
    raw = str(data.get("refresh_token") or "").strip()
    if not raw:
        cookie_slot, found, _ = _resolve_cookie_for_request(
            current_app.config["JWT_REFRESH_COOKIE_NAME"],
            data=data,
            allow_view_salon=False,
            allow_query=True,
        )
        raw = found or ""
    staff = current_staff(enforce_csrf=False)
    target_slot = cookie_slot
    if raw:
        payload = _decode_jwt(raw, "refresh")
        if payload and "jti" in payload:
            row = lookup_staff_refresh(payload["jti"])
            if row:
                if cookie_slot is None:
                    target_slot = _session_slot(row["salon_id"])
                rotate_or_revoke_staff_refresh(
                    token_id=row["id"],
                    family_id=row["family_id"],
                    now=now,
                    revoke_family=True,
                )
                if not staff:
                    info = lookup_staff_by_id(row["staff_id"])
                    if info:
                        if info["salon_id"] is not None:
                            set_tenant_context(info["salon_id"])
                        staff = _detached_staff(info)
    if target_slot is None and staff is not None:
        target_slot = _session_slot(staff.salon_id)
    record_audit(
        "auth.logout",
        salon_id=staff.salon_id if staff else None,
        actor_staff_id=staff.id if staff else None,
        actor_type="staff",
    )
    db.session.commit()
    resp = make_response(jsonify({"status": "logged_out", "session_slot": target_slot}))
    _clear_auth_cookies(resp, slot=target_slot)
    return resp


@auth.get("/api/auth/sessions")
def list_sessions():
    """Validate and summarize all active owner/staff salon sessions in this browser (no tokens returned)."""
    from .security import format_salon_code

    access_base = current_app.config["JWT_ACCESS_COOKIE_NAME"]
    refresh_base = current_app.config["JWT_REFRESH_COOKIE_NAME"]
    candidate_slots: list[str | None] = []
    for s, _ in _present_slot_cookies(access_base):
        if s not in candidate_slots:
            candidate_slots.append(s)
    for s, _ in _present_slot_cookies(refresh_base):
        if s not in candidate_slots:
            candidate_slots.append(s)
    if request.cookies.get(access_base) or request.cookies.get(refresh_base):
        candidate_slots.append(None)

    now = utcnow()
    sessions = []
    seen_out: set[str] = set()
    try:
        for slot in candidate_slots:
            a_name, r_name, _ = _cookie_names_for_slot(slot)
            raw_a = request.cookies.get(a_name, "")
            raw_r = request.cookies.get(r_name, "")
            staff_id = None
            salon_id = None

            if raw_a:
                payload = _decode_jwt(raw_a, "access")
                if payload and payload.get("role") != "customer":
                    if slot is None or _session_slot(payload.get("salon_id")) == slot:
                        expired_reverify = False
                        if payload.get("rm") and payload.get("lv") is not None:
                            try:
                                if int(now.timestamp()) - int(payload["lv"]) >= current_app.config["OWNER_REVERIFY_SECONDS"]:
                                    expired_reverify = True
                            except (ValueError, TypeError):
                                expired_reverify = True
                        if not expired_reverify:
                            try:
                                staff_id = uuid.UUID(payload["sub"])
                                salon_id = uuid.UUID(payload["salon_id"]) if payload.get("salon_id") else None
                            except (KeyError, ValueError, TypeError):
                                staff_id = None

            if not staff_id and raw_r:
                payload = _decode_jwt(raw_r, "refresh")
                if payload and "jti" in payload:
                    if slot is None or _session_slot(payload.get("salon_id")) == slot:
                        row = lookup_staff_refresh(payload["jti"])
                        if (
                            row
                            and constant_time_equal(row["token_hash"], token_hash(raw_r))
                            and row["revoked_at"] is None
                            and row["expires_at"] > now
                        ):
                            expired_reverify = False
                            if payload.get("rm") and payload.get("lv") is not None:
                                try:
                                    if int(now.timestamp()) - int(payload["lv"]) >= current_app.config["OWNER_REVERIFY_SECONDS"]:
                                        expired_reverify = True
                                except (ValueError, TypeError):
                                    expired_reverify = True
                            if not expired_reverify:
                                staff_id = row["staff_id"]
                                salon_id = row["salon_id"]

            if not staff_id:
                continue
            info = lookup_staff_by_id(staff_id)
            if not info or not info["is_active"]:
                continue
            resolved_slot = _session_slot(info["salon_id"])
            if slot is not None and resolved_slot != slot:
                continue
            if resolved_slot in seen_out:
                continue

            if info["salon_id"] is not None:
                set_tenant_context(info["salon_id"])
                salon = db.session.get(Salon, info["salon_id"])
                if not salon or not salon.is_active:
                    continue
                sessions.append(
                    {
                        "slot": resolved_slot,
                        "salon_id": str(salon.id),
                        "salon_code": format_salon_code(salon.id),
                        "salon_name": salon.name,
                        "salon_timezone": salon.timezone,
                        "email": info["email"],
                        "full_name": info.get("full_name") or "",
                        "role": info["role"],
                        "email_verified": bool(salon.email_verified_at),
                        "needs_email_verification": not bool(salon.email_verified_at),
                    }
                )
            else:
                clear_rls_context()
                sessions.append(
                    {
                        "slot": "admin",
                        "salon_id": None,
                        "salon_code": None,
                        "salon_name": "All Salons (Admin)",
                        "salon_timezone": None,
                        "email": info["email"],
                        "full_name": info.get("full_name") or "",
                        "role": info["role"],
                        "email_verified": True,
                        "needs_email_verification": False,
                    }
                )
            seen_out.add(resolved_slot)
    finally:
        clear_rls_context()
    return jsonify({"sessions": sessions})


@auth.get("/api/auth/me")
def me():
    staff = current_staff(enforce_csrf=False)
    if not staff:
        return fail("Authentication required", 401)
    slot = getattr(g, "current_auth_slot", None)
    _, _, csrf_name = _cookie_names_for_slot(slot)
    csrf_token = request.cookies.get(csrf_name) or new_token(18)
    salons = []
    if staff.role == "platform_admin":
        salons = [
            {"id": str(s["id"]), "name": s["name"], "timezone": s["timezone"]}
            for s in admin_list_salons_rows(staff.id, active_only=True)
        ]
    elif staff.salon_id:
        salon = db.session.get(Salon, staff.salon_id)
        if salon:
            salons = [{"id": str(salon.id), "name": salon.name, "timezone": salon.timezone}]
    resp = make_response(
        jsonify(
            {
                "user": _user_summary(staff),
                "salons": salons,
                "csrf_token": csrf_token,
                "session_slot": slot or _session_slot(staff.salon_id),
            }
        )
    )
    if not request.cookies.get(csrf_name):
        resp.set_cookie(
            csrf_name,
            csrf_token,
            max_age=current_app.config["JWT_REFRESH_TTL_SECONDS"],
            httponly=False,
            secure=current_app.config["COOKIE_SECURE"],
            samesite=current_app.config["COOKIE_SAMESITE"],
            domain=current_app.config["COOKIE_DOMAIN"],
            path="/",
        )
    return resp


@auth.post("/api/auth/change-password")
def change_password():
    staff = current_staff()
    if not staff:
        return fail(getattr(g, "auth_error", "Authentication required"), 401)
    data = request.get_json(silent=True) or {}
    current_pw = str(data.get("current_password", ""))
    new_pw = str(data.get("new_password", ""))
    if not 10 <= len(new_pw) <= 128:
        return fail("New password must be 10-128 characters")
    login_info = lookup_staff_login(staff.email)
    ok, _ = verify_password(login_info["password_hash"], current_pw) if login_info else (False, False)
    if not ok:
        return fail("Current password is incorrect", 403)
    now = utcnow()
    update_staff_password(staff_id=staff.id, password_hash_val=hash_password(new_pw), now=now)
    record_audit(
        "auth.password.changed",
        salon_id=staff.salon_id,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="staff",
        entity_id=staff.id,
    )
    return _session_response(staff)


# ---------- Platform Admin Provisioning ----------

@auth.get("/api/admin/salons")
def admin_list_salons():
    from .security import format_salon_code

    admin = require_platform_admin()
    if not admin:
        return fail("Platform admin access required", 403)
    items = [
        {
            "id": str(s["id"]),
            "salon_code": format_salon_code(s["id"]),
            "name": s["name"],
            "timezone": s["timezone"],
            "is_active": s["is_active"],
            "cooldown_hours": s["cooldown_hours"],
            "members": int(s["members"]),
            "staff_count": int(s["staff_count"]),
            "created_at": s["created_at"].isoformat(),
        }
        for s in admin_list_salons_rows(admin.id, active_only=False)
    ]
    return jsonify({"items": items})


@auth.patch("/api/admin/salons/<salon_id>")
def admin_update_salon(salon_id):
    from .security import format_salon_code

    admin = require_platform_admin()
    if not admin:
        return fail("Platform admin access required", 403)
    try:
        sid = uuid.UUID(str(salon_id))
    except ValueError:
        return fail("Invalid salon_id", 400)
    set_tenant_context(sid)
    salon = db.session.get(Salon, sid)
    if not salon:
        return fail("Salon not found", 404)
    data = request.get_json(silent=True) or {}
    changes = {}
    if "is_active" in data:
        if type(data["is_active"]) is not bool:
            return fail("is_active must be true or false")
        salon.is_active = data["is_active"]
        changes["is_active"] = salon.is_active
    if "name" in data:
        name = str(data["name"]).strip()
        if not 0 < len(name) <= 160:
            return fail("Salon name must be 1-160 characters")
        salon.name = name
        changes["name"] = name
    if not changes:
        return fail("No supported fields provided")
    record_audit(
        "admin.salon.updated",
        salon_id=salon.id,
        actor_staff_id=admin.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata=changes,
    )
    db.session.commit()
    return jsonify(
        {
            "id": str(salon.id),
            "salon_code": format_salon_code(salon.id),
            "name": salon.name,
            "is_active": salon.is_active,
            "updated": changes,
        }
    )


@auth.post("/api/admin/salons")
def admin_create_salon():
    from .security import format_salon_code

    admin = require_platform_admin()
    if not admin:
        return fail("Platform admin access required", 403)
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    tz_name = str(data.get("timezone", "Asia/Kolkata")).strip() or "Asia/Kolkata"
    address = str(data.get("address", "")).strip()
    salon_email = str(data.get("email", "")).strip().lower()
    if not 0 < len(name) <= 160:
        return fail("Salon name is required (1-160 characters)")
    if len(address) > 300:
        return fail("Salon address must be at most 300 characters")
    if salon_email and ("@" not in salon_email or "." not in salon_email.split("@")[-1] or len(salon_email) > 255):
        return fail("Invalid salon email")
    if not validate_timezone(tz_name):
        return fail("Choose a valid timezone from the list.")

    raw_lat = data.get("latitude")
    raw_lng = data.get("longitude")
    coords = None
    location_precision = None
    if raw_lat not in (None, "") or raw_lng not in (None, ""):
        coords = parse_coordinates(raw_lat, raw_lng)
        if not coords:
            return fail("Provide valid latitude and longitude coordinates")
        location_precision = "manual"
    elif address:
        from .geocoding import geocode_address

        geo = geocode_address(address)
        if geo:
            coords = (geo["latitude"], geo["longitude"])
            location_precision = geo["precision"]

    cooldown = data.get("cooldown_hours", current_app.config["VISIT_COOLDOWN_HOURS"])
    if type(cooldown) is not int or not 0 <= cooldown <= 168:
        return fail("cooldown_hours must be an integer between 0 and 168")

    new_salon_id = create_salon_row(name=name, timezone=tz_name, cooldown_hours=cooldown)
    set_tenant_context(new_salon_id)
    salon = db.session.get(Salon, new_salon_id)
    if address:
        salon.address = address
    if coords:
        salon.latitude, salon.longitude = coords
    salon.email_from_name = name[:120]
    if salon_email:
        salon.email = salon_email
        salon.reply_to_email = salon_email
    program = LoyaltyProgram(
        salon_id=salon.id,
        stamps_required=int(data.get("stamps_required", current_app.config["DEFAULT_STAMPS_REQUIRED"])),
        reward_name=str(data.get("reward_name", "Free service")).strip()[:160] or "Free service",
        reward_validity_days=int(data.get("reward_validity_days", current_app.config["DEFAULT_REWARD_VALIDITY_DAYS"])),
        referral_bonus_stamps=int(data.get("referral_bonus_stamps", current_app.config["DEFAULT_REFERRAL_BONUS_STAMPS"])),
    )
    db.session.add(program)

    owner_email = str(data.get("owner_email", "")).strip().lower()
    owner_password = str(data.get("owner_password", ""))
    owner = None
    if owner_email or owner_password:
        creds = _validate_credentials({"email": owner_email, "password": owner_password})
        if not creds:
            db.session.rollback()
            return fail("Provide a valid owner_email and owner_password (10+ characters)")
        if not salon.email:
            salon.email = creds[0]
        if not salon.reply_to_email:
            salon.reply_to_email = creds[0]
        owner = Staff(salon_id=salon.id, email=creds[0], full_name=str(data.get("owner_name", "Owner")).strip()[:160] or "Owner", role="owner")
        db.session.add(owner)
        db.session.flush()
        db.session.add(
            StaffCredential(
                staff_id=owner.id,
                salon_id=salon.id,
                email=owner.email,
                password_hash=hash_password(creds[1]),
            )
        )

    record_audit(
        "admin.salon.created",
        salon_id=salon.id,
        actor_staff_id=admin.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata={"name": salon.name, "timezone": salon.timezone, "owner_email": owner_email or None},
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return fail("Owner email already exists", 409)
    try:
        ensure_daily_qr(salon)
    except Exception:
        current_app.logger.warning("daily_qr_warmup_failed", extra={"fields": {"salon_id": str(salon.id)}})
    return (
        jsonify(
            {
                "id": str(salon.id),
                "salon_code": format_salon_code(salon.id),
                "name": salon.name,
                "timezone": salon.timezone,
                "owner_id": str(owner.id) if owner else None,
                "location_detected": bool(coords),
                "location_precision": location_precision,
            }
        ),
        201,
    )


@auth.post("/api/admin/salons/<salon_id>/staff")
def admin_create_staff(salon_id):
    admin = require_platform_admin()
    if not admin:
        return fail("Platform admin access required", 403)
    return _create_staff_member(salon_id, actor=admin, allow_owner=True)


# ---------- Salon Settings & Team Management ----------

def _create_staff_member(salon_id, *, actor: Staff, allow_owner: bool):
    try:
        target_salon = uuid.UUID(str(salon_id))
    except (ValueError, TypeError):
        return fail("Invalid salon ID", 404)
    salon = db.session.get(Salon, target_salon)
    if not salon or not salon.is_active:
        return fail("Salon not found", 404)

    data = request.get_json(silent=True) or {}
    creds = _validate_credentials(data)
    allowed_roles = TENANT_ROLES if allow_owner else ("manager", "receptionist", "staff")
    role = str(data.get("role", "staff")).strip().lower()
    if not creds or role not in allowed_roles:
        return fail(f"Provide valid email, password (10+ chars), and role in {allowed_roles}")

    member = Staff(
        salon_id=salon.id,
        email=creds[0],
        full_name=str(data.get("full_name", "")).strip()[:160],
        role=role,
    )
    try:
        db.session.add(member)
        db.session.flush()
        db.session.add(
            StaffCredential(
                staff_id=member.id,
                salon_id=salon.id,
                email=member.email,
                password_hash=hash_password(creds[1]),
            )
        )
        record_audit(
            "auth.staff.created",
            salon_id=salon.id,
            actor_staff_id=actor.id,
            actor_type="staff",
            entity_type="staff",
            entity_id=member.id,
            metadata={"email": member.email, "role": role},
        )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return fail("That email already has an account", 409)
    return jsonify({"id": str(member.id), "email": member.email, "role": member.role, "active": member.is_active}), 201


@auth.get("/api/salons/<salon_id>/settings")
def get_salon_settings(salon_id):
    actor = require_staff(salon_id, "owner", "manager")
    if not actor:
        return fail("Owner or manager access required", 403)
    salon = db.session.get(Salon, uuid.UUID(str(salon_id)))
    program = LoyaltyProgram.query.filter_by(salon_id=salon.id).first()
    staff_rows = Staff.query.filter_by(salon_id=salon.id).order_by(Staff.created_at.asc()).all()
    opted_out_count = CustomerProfile.query.filter(
        CustomerProfile.salon_id == salon.id, CustomerProfile.opted_out_at.isnot(None)
    ).count()
    opted_in_count = CustomerProfile.query.filter(
        CustomerProfile.salon_id == salon.id,
        CustomerProfile.marketing_ok.is_(True),
        CustomerProfile.opted_out_at.is_(None),
    ).count()
    return jsonify(
        {
            "salon": {
                "id": str(salon.id),
                "salon_code": __import__("app.security", fromlist=["format_salon_code"]).format_salon_code(salon.id),
                "name": salon.name,
                "address": salon.address or "",
                "email": salon.email or "",
                "email_verified": bool(salon.email_verified_at),
                "email_verified_at": salon.email_verified_at.isoformat() if salon.email_verified_at else None,
                "kiosk_link_enabled": bool(salon.kiosk_token_hash),
                "kiosk_token_created_at": salon.kiosk_token_created_at.isoformat() if salon.kiosk_token_created_at else None,
                "timezone": salon.timezone,
                "cooldown_hours": salon.cooldown_hours,
                "birthday_emails_enabled": salon.birthday_emails_enabled,
                "winback_emails_enabled": salon.winback_emails_enabled,
                "service_reminders_enabled": salon.service_reminders_enabled,
                "sms_reminders_enabled": salon.sms_reminders_enabled,
                "push_reminders_enabled": bool(getattr(salon, "push_reminders_enabled", True)),
                "monthly_push_limit": int(getattr(salon, "monthly_push_limit", 200) if getattr(salon, "monthly_push_limit", None) is not None else 200),
                "track_staff_services": bool(salon.track_staff_services),
                "winback_days": salon.winback_days,
                "email_from_name": salon.email_from_name or "",
                "reply_to_email": salon.reply_to_email or "",
                "google_review_url": __import__("app.google_review", fromlist=["get_salon_google_review_url"]).get_salon_google_review_url(salon.id) or "",
                "google_review_supported": __import__("app.google_review", fromlist=["has_google_review_column"]).has_google_review_column(),
                "daily_email_limit": int(salon.daily_email_limit if salon.daily_email_limit is not None else 100),
                "daily_sms_limit": int(salon.daily_sms_limit if salon.daily_sms_limit is not None else 50),
                "privacy_policy_version": salon.privacy_policy_version,
            },
            "program": {
                "stamps_required": program.stamps_required,
                "reward_name": program.reward_name,
                "reward_validity_days": program.reward_validity_days,
                "referral_bonus_stamps": program.referral_bonus_stamps,
                "is_active": program.is_active,
            },
            "email_stats": {
                "codes_only": True,
                "opted_in": opted_in_count,
                "opted_out": opted_out_count,
                "smtp_configured": bool(current_app.config.get("SMTP_HOST")),
                "provider": __import__("app.email_provider", fromlist=["email_provider_status"]).email_provider_status(current_app.config)["provider"],
                "provider_configured": __import__("app.email_provider", fromlist=["email_provider_status"]).email_provider_status(current_app.config)["configured"],
                "from_email": __import__("app.email_provider", fromlist=["email_provider_status"]).email_provider_status(current_app.config)["from_email"],
                "daily_limit": int(salon.daily_email_limit or 100),
                "sent_today": 0,
                "global_marketing_remaining": 0,
                "otp_reserved_daily": __import__("app.email_provider", fromlist=["get_quota_snapshot"]).get_quota_snapshot(current_app.config)["daily_cap"],
            },
            "push_stats": {
                "provider_configured": __import__("app.web_push", fromlist=["vapid_status"]).vapid_status(current_app.config)["configured"],
                "monthly_limit": int(getattr(salon, "monthly_push_limit", 200) if getattr(salon, "monthly_push_limit", None) is not None else 200),
                "used_this_month": __import__("app.tasks", fromlist=["salon_push_used_month"]).salon_push_used_month(salon.id),
                "opted_in": CustomerProfile.query.filter(
                    CustomerProfile.salon_id == salon.id,
                    CustomerProfile.push_ok.is_(True),
                    CustomerProfile.opted_out_at.is_(None),
                ).count(),
            },
            "sms_stats": {
                "opted_in": CustomerProfile.query.filter(
                    CustomerProfile.salon_id == salon.id,
                    CustomerProfile.sms_ok.is_(True),
                    CustomerProfile.opted_out_at.is_(None),
                    CustomerProfile.phone.isnot(None),
                ).count(),
                "provider_configured": __import__("app.sms", fromlist=["sms_provider_status"]).sms_provider_status(current_app.config)["configured"],
                "provider": __import__("app.sms", fromlist=["sms_provider_status"]).sms_provider_status(current_app.config)["provider"],
                "daily_limit": int(salon.daily_sms_limit if salon.daily_sms_limit is not None else 50),
                "sent_today": __import__("app.sms", fromlist=["salon_marketing_sms_sent_today"]).salon_marketing_sms_sent_today(salon.id),
                "global_marketing_remaining": __import__("app.sms", fromlist=["get_sms_quota_snapshot"]).get_sms_quota_snapshot(current_app.config)["marketing_remaining"],
                "otp_reserved_daily": __import__("app.sms", fromlist=["get_sms_quota_snapshot"]).get_sms_quota_snapshot(current_app.config)["otp_reserved"],
            },
            "staff": [
                {
                    "id": str(s.id),
                    "email": s.email,
                    "full_name": s.full_name,
                    "role": s.role,
                    "active": s.is_active,
                }
                for s in staff_rows
            ],
        }
    )


@auth.patch("/api/salons/<salon_id>/settings")
def update_salon_settings(salon_id):
    actor = require_staff(salon_id, "owner")
    if not actor:
        return fail(getattr(g, "auth_error", "Only the salon owner or platform admin can change settings"), 403)
    salon = db.session.get(Salon, uuid.UUID(str(salon_id)))
    program = LoyaltyProgram.query.filter_by(salon_id=salon.id).first()
    data = request.get_json(silent=True) or {}
    changes = {}

    if "name" in data:
        name = str(data["name"]).strip()
        if not 0 < len(name) <= 160:
            return fail("Salon name must be 1-160 characters")
        salon.name = name
        changes["name"] = name
    address_changed = False
    if "address" in data:
        addr = str(data["address"] or "").strip()
        if len(addr) > 300:
            return fail("Address must be 300 characters or fewer")
        new_addr = addr or None
        address_changed = new_addr != salon.address
        salon.address = new_addr
        changes["address"] = salon.address
    if "timezone" in data:
        tz_name = str(data["timezone"]).strip()
        if not validate_timezone(tz_name):
            return fail("Choose a valid timezone from the list.")
        salon.timezone = tz_name
        changes["timezone"] = tz_name
    if "cooldown_hours" in data:
        val = data["cooldown_hours"]
        if type(val) is not int or not 0 <= val <= 168:
            return fail("cooldown_hours must be an integer between 0 and 168")
        salon.cooldown_hours = val
        changes["cooldown_hours"] = val
    location_precision = None
    explicit_coords = "latitude" in data or "longitude" in data
    if explicit_coords:
        raw_lat = data.get("latitude", salon.latitude)
        raw_lng = data.get("longitude", salon.longitude)
        if raw_lat in (None, "") and raw_lng in (None, ""):
            salon.latitude = None
            salon.longitude = None
            changes["latitude"] = None
            changes["longitude"] = None
        else:
            coords = parse_coordinates(raw_lat, raw_lng)
            if not coords:
                return fail("Provide valid latitude (-90 to 90) and longitude (-180 to 180)")
            salon.latitude, salon.longitude = coords
            changes["latitude"] = salon.latitude
            changes["longitude"] = salon.longitude
            location_precision = "manual"
    elif address_changed and salon.address:
        from .geocoding import geocode_address

        geo = geocode_address(salon.address)
        if geo:
            salon.latitude = geo["latitude"]
            salon.longitude = geo["longitude"]
            changes["latitude"] = salon.latitude
            changes["longitude"] = salon.longitude
            location_precision = geo["precision"]
    if "birthday_emails_enabled" in data:
        salon.birthday_emails_enabled = bool(data["birthday_emails_enabled"])
        changes["birthday_emails_enabled"] = salon.birthday_emails_enabled
    if "winback_emails_enabled" in data:
        salon.winback_emails_enabled = bool(data["winback_emails_enabled"])
        changes["winback_emails_enabled"] = salon.winback_emails_enabled
    if "service_reminders_enabled" in data:
        salon.service_reminders_enabled = bool(data["service_reminders_enabled"])
        changes["service_reminders_enabled"] = salon.service_reminders_enabled
    if "sms_reminders_enabled" in data:
        salon.sms_reminders_enabled = bool(data["sms_reminders_enabled"])
        changes["sms_reminders_enabled"] = salon.sms_reminders_enabled
    if "push_reminders_enabled" in data:
        salon.push_reminders_enabled = bool(data["push_reminders_enabled"])
        changes["push_reminders_enabled"] = salon.push_reminders_enabled
    if "monthly_push_limit" in data:
        return jsonify({"error": "Monthly notification limits are managed by the platform host.", "code": "quota_host_only"}), 403
    if "track_staff_services" in data:
        if type(data["track_staff_services"]) is not bool:
            return fail("track_staff_services must be true or false")
        salon.track_staff_services = data["track_staff_services"]
        changes["track_staff_services"] = salon.track_staff_services
    if "winback_days" in data:
        val = data["winback_days"]
        if type(val) is not int or not 1 <= val <= 365:
            return fail("winback_days must be an integer between 1 and 365")
        salon.winback_days = val
        changes["winback_days"] = val
    if "email_from_name" in data:
        salon.email_from_name = str(data["email_from_name"]).strip()[:120] or None
        changes["email_from_name"] = salon.email_from_name
    if "reply_to_email" in data:
        reply = str(data["reply_to_email"]).strip()[:255] or None
        if reply and "@" not in reply:
            return fail("Invalid reply_to_email")
        salon.reply_to_email = reply
        changes["reply_to_email"] = reply
    if "google_review_url" in data:
        from .google_review import set_salon_google_review_url, validate_google_review_url

        cleaned_url, url_err = validate_google_review_url(data.get("google_review_url"))
        if url_err:
            return fail(url_err)
        if not set_salon_google_review_url(salon.id, cleaned_url):
            return fail("Database migration 0011 is required before saving Google review links.", 409)
        changes["google_review_url"] = cleaned_url
    if "daily_email_limit" in data or "daily_sms_limit" in data:
        return fail("Daily email and SMS quotas are managed by the platform host and cannot be changed here.", 403)

    # Optional program fields in the same PATCH request
    if "stamps_required" in data:
        val = data["stamps_required"]
        if type(val) is not int or not 2 <= val <= 50:
            return fail("stamps_required must be an integer between 2 and 50")
        program.stamps_required = val
        changes["stamps_required"] = val
    if "reward_name" in data:
        val = str(data["reward_name"]).strip()
        if not 0 < len(val) <= 160:
            return fail("reward_name must be 1-160 characters")
        program.reward_name = val
        changes["reward_name"] = val
    if "reward_validity_days" in data:
        val = data["reward_validity_days"]
        if type(val) is not int or not 1 <= val <= 365:
            return fail("reward_validity_days must be an integer between 1 and 365")
        program.reward_validity_days = val
        changes["reward_validity_days"] = val
    if "referral_bonus_stamps" in data:
        val = data["referral_bonus_stamps"]
        if type(val) is not int or not 0 <= val <= 10:
            return fail("referral_bonus_stamps must be an integer between 0 and 10")
        program.referral_bonus_stamps = val
        changes["referral_bonus_stamps"] = val

    record_audit(
        "salon.settings_updated",
        salon_id=salon.id,
        actor_staff_id=actor.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata=changes,
    )
    db.session.commit()
    if "timezone" in changes:
        try:
            ensure_daily_qr(salon)
        except Exception:
            current_app.logger.warning("daily_qr_rotation_after_tz_change_failed")
    return jsonify(
        {
            "ok": True,
            "updated": changes,
            "location_detected": salon.latitude is not None and salon.longitude is not None,
            "location_precision": location_precision,
        }
    )


@auth.post("/api/salons/<salon_id>/staff")
def add_staff(salon_id):
    owner = require_staff(salon_id, "owner")
    if not owner:
        return fail("Only the owner can add team members", 403)
    return _create_staff_member(salon_id, actor=owner, allow_owner=(owner.role == "platform_admin"))


@auth.get("/api/salons/<salon_id>/team")
def team(salon_id):
    owner = require_staff(salon_id, "owner", "manager")
    if not owner:
        return fail("Owner or manager access required", 403)
    sid = uuid.UUID(str(salon_id))
    program = LoyaltyProgram.query.filter_by(salon_id=sid).first()
    return jsonify(
        {
            "stamps_required": program.stamps_required,
            "reward_name": program.reward_name,
            "reward_validity_days": program.reward_validity_days,
            "referral_bonus_stamps": program.referral_bonus_stamps,
            "staff": [
                {"id": str(s.id), "email": s.email, "full_name": s.full_name, "role": s.role, "active": s.is_active}
                for s in Staff.query.filter_by(salon_id=sid).order_by(Staff.created_at.asc()).all()
            ],
        }
    )


@auth.post("/api/salons/<salon_id>/staff/<uuid:staff_id>/deactivate")
def deactivate(salon_id, staff_id):
    owner = require_staff(salon_id, "owner")
    if not owner:
        return fail("Only the owner can remove team members", 403)
    member = db.session.get(Staff, staff_id)
    if not member or str(member.salon_id) != str(salon_id) or member.id == owner.id:
        return fail("Not allowed", 403)
    if member.role == "owner" and owner.role != "platform_admin":
        return fail("Cannot deactivate another owner", 403)
    now = utcnow()
    member.is_active = False
    RefreshToken.query.filter(RefreshToken.staff_id == member.id, RefreshToken.revoked_at.is_(None)).update(
        {"revoked_at": now}, synchronize_session=False
    )
    record_audit(
        "auth.staff.deactivated",
        salon_id=member.salon_id,
        actor_staff_id=owner.id,
        actor_type="staff",
        entity_type="staff",
        entity_id=member.id,
        metadata={"email": member.email, "role": member.role},
    )
    db.session.commit()
    return jsonify({"ok": True})


@auth.post("/api/salons/<salon_id>/program")
def program_settings(salon_id):
    owner = require_staff(salon_id, "owner")
    if not owner:
        return fail("Only the owner can change rewards", 403)
    sid = uuid.UUID(str(salon_id))
    data = request.get_json(silent=True) or {}
    count = data.get("stamps_required")
    reward = str(data.get("reward_name", "")).strip()
    if type(count) is not int or not 2 <= count <= 50 or not 0 < len(reward) <= 160:
        return fail("Use 2 to 50 stamps and name the reward")
    program = LoyaltyProgram.query.filter_by(salon_id=sid).first()
    program.stamps_required = count
    program.reward_name = reward
    if "reward_validity_days" in data:
        days = data["reward_validity_days"]
        if type(days) is not int or not 1 <= days <= 365:
            return fail("reward_validity_days must be between 1 and 365")
        program.reward_validity_days = days
    if "referral_bonus_stamps" in data:
        bonus = data["referral_bonus_stamps"]
        if type(bonus) is not int or not 0 <= bonus <= 10:
            return fail("referral_bonus_stamps must be between 0 and 10")
        program.referral_bonus_stamps = bonus
    record_audit(
        "program.updated",
        salon_id=sid,
        actor_staff_id=owner.id,
        actor_type="staff",
        entity_type="loyalty_program",
        entity_id=program.id,
        metadata={
            "stamps_required": program.stamps_required,
            "reward_name": program.reward_name,
            "reward_validity_days": program.reward_validity_days,
            "referral_bonus_stamps": program.referral_bonus_stamps,
        },
    )
    db.session.commit()
    return jsonify({"ok": True})
