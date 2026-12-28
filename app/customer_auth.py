"""Passwordless email-OTP authentication for unified customer accounts (one login per email,
separate card/stamps/badges per salon, strictly isolated from staff/owner cookies).

Legacy customer rows are linked to a CustomerAccount ONLY after that email is verified by OTP code.
"""
import json
import uuid
from datetime import date, datetime, timedelta, timezone
import jwt
from flask import Blueprint, current_app, g, jsonify, make_response, request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from .audit import record_audit
from .db_rls import (
    create_email_login_code,
    customer_belongs_to_account,
    find_salons_by_customer_email,
    insert_customer_refresh_token,
    lookup_customer_by_token_hash,
    lookup_customer_refresh,
    lookup_email_login_code,
    member_code_exists,
    my_salons_rows,
    referral_code_exists,
    revoke_customer_refresh_family,
    salon_exists_active,
    set_account_context,
    set_tenant_context,
    tenant_context,
    update_email_login_code,
)
from .extensions import db
from .loyalty_service import sync_customer_badges
from .member_qr import generate_member_code, parse_member_qr_input
from .models import (
    AuditLog,
    ConsentRecord,
    Customer,
    CustomerAccount,
    CustomerAuthCode,
    CustomerBadge,
    CustomerProfile,
    CustomerRefreshToken,
    Salon,
    utcnow,
)
from .rate_limit import check_rate_limit, client_ip, rate_limit
from .security import (
    constant_time_equal,
    format_salon_code,
    generate_onboarding_token,
    hash_ip,
    new_otp_code,
    new_referral_code,
    new_token,
    otp_hash,
    token_hash,
    verify_onboarding_token,
)
from .sms import deliver_sms, get_last_sms_error, normalize_phone, sms_provider_status
from .tasks import get_last_otp_error, send_otp_email

customer_auth = Blueprint("customer_auth", __name__, url_prefix="/api/customer/auth")

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _fail(message: str, status: int = 400, code: str | None = None):
    payload = {"error": message}
    if code:
        payload["code"] = code
    return jsonify(payload), status


def _mask_email(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    if not domain:
        return "***"
    keep = local[:1] if len(local) <= 2 else local[:2]
    return f"{keep}***@{domain}"


def _mask_phone(phone: str | None) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) < 4:
        return "***"
    return f"***{digits[-4:]}"


def _otp_delivery_failure():
    err_code, err_detail = get_last_otp_error()
    if err_code == "quota_exhausted":
        return _fail("Daily email limit reached. Please wait and try again later.", 429, "quota_exhausted")
    if err_code == "email_send_failed":
        return _fail(
            f"Could not send verification email right now ({err_detail}). Please try again or ask the salon staff.",
            502,
            "email_send_failed",
        )
    return _fail("Verification emails can't be sent right now. Please try again shortly or contact support.", 503, "email_unconfigured")


def validate_signup_phone(raw_phone: str | None) -> tuple[str | None, str | None]:
    norm = normalize_phone(raw_phone)
    if not norm:
        return None, "Enter a valid phone number (10 to 15 digits, include country code if outside India)."
    digits = "".join(ch for ch in norm if ch.isdigit())
    if not (10 <= len(digits) <= 15):
        return None, "Phone number must have 10 to 15 digits."
    return norm, None


def validate_birthday(raw_birthday) -> tuple[date | None, str | None]:
    if raw_birthday in (None, ""):
        return None, "Enter your date of birth so you can receive birthday rewards."
    try:
        dob = date.fromisoformat(str(raw_birthday).strip())
    except (ValueError, TypeError):
        return None, "Date of birth must be a valid date (YYYY-MM-DD)."
    today = date.today()
    if dob > today:
        return None, "Date of birth cannot be in the future."
    age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    if age < 10 or age > 120:
        return None, "Please enter a valid date of birth (age 10 to 120)."
    return dob, None


def is_phone_verified_for_customer(salon_id, customer_id, phone: str | None) -> bool:
    norm = normalize_phone(phone)
    if not norm:
        return False
    row = (
        AuditLog.query.filter_by(
            salon_id=salon_id,
            entity_type="customer",
            entity_id=customer_id,
            event_type="customer.phone_verified",
        )
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    if not row or not isinstance(row.metadata_json, dict):
        return False
    return normalize_phone(row.metadata_json.get("phone")) == norm


def _get_active_salon(salon_id) -> Salon | None:
    try:
        sid = uuid.UUID(str(salon_id))
    except (ValueError, TypeError):
        return None
    if not salon_exists_active(sid):
        return None
    set_tenant_context(sid)
    salon = db.session.get(Salon, sid)
    return salon if salon and salon.is_active else None


def _unique_member_code(salon_name: str) -> str:
    code = generate_member_code(salon_name)
    while member_code_exists(code):
        code = generate_member_code(salon_name)
    return code


def _get_or_create_verified_account(email: str, display_name: str, now: datetime) -> CustomerAccount:
    norm = email.strip().lower()
    acct = CustomerAccount.query.filter_by(email=norm).first()
    if not acct:
        acct = CustomerAccount(
            id=uuid.uuid4(),
            email=norm,
            display_name=(display_name or norm.split("@")[0])[:160],
            email_verified_at=now,
            created_at=now,
            updated_at=now,
        )
        db.session.add(acct)
        db.session.flush()
    else:
        if not acct.email_verified_at:
            acct.email_verified_at = now
        if display_name and not acct.display_name:
            acct.display_name = display_name[:160]
    return acct


def _link_legacy_customers_for_verified_email(account: CustomerAccount, now: datetime) -> int:
    """Link unlinked legacy customer rows matching a verified email to this CustomerAccount.

    MUST only be called after the emailed 6-digit verification code has been verified.
    """
    matches = find_salons_by_customer_email(account.email)
    linked = 0
    for m in matches:
        sid = m["salon_id"]
        cid = m["customer_id"]
        with tenant_context(sid):
            cust = db.session.get(Customer, cid)
            prof = db.session.get(CustomerProfile, cid)
            if not cust:
                continue
            changed = False
            if cust.account_id is None:
                cust.account_id = account.id
                changed = True
            if prof:
                if prof.account_id is None:
                    prof.account_id = account.id
                    changed = True
                if prof.email_verified_at is None:
                    prof.email_verified_at = now
                    changed = True
            if changed:
                db.session.commit()
                linked += 1
    return linked


def _issue_customer_access_jwt(*, customer: Customer | None, account: CustomerAccount | None) -> str:
    now = datetime.now(timezone.utc)
    ttl = current_app.config["JWT_ACCESS_TTL_SECONDS"]
    payload = {
        "iss": current_app.config["JWT_ISSUER"],
        "aud": current_app.config["CUSTOMER_JWT_AUDIENCE"],
        "sub": str(customer.id) if customer else str(account.id),
        "salon_id": str(customer.salon_id) if customer else None,
        "account_id": str(account.id) if account else (str(customer.account_id) if (customer and customer.account_id) else None),
        "role": "customer",
        "typ": "customer_access",
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    return jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")


def _issue_customer_refresh_jwt(
    *,
    customer: Customer | None,
    account: CustomerAccount | None,
    family_id: uuid.UUID | None = None,
) -> tuple[str, str]:
    now = utcnow()
    ttl = current_app.config["JWT_REFRESH_TTL_SECONDS"]
    jti = uuid.uuid4().hex
    fam = family_id or uuid.uuid4()
    exp = now + timedelta(seconds=ttl)
    account_id = account.id if account else (customer.account_id if customer else None)
    payload = {
        "iss": current_app.config["JWT_ISSUER"],
        "aud": current_app.config["CUSTOMER_JWT_AUDIENCE"],
        "sub": str(customer.id) if customer else str(account_id),
        "salon_id": str(customer.salon_id) if customer else None,
        "account_id": str(account_id) if account_id else None,
        "role": "customer",
        "typ": "customer_refresh",
        "jti": jti,
        "fam": str(fam),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    raw = jwt.encode(payload, current_app.config["JWT_SECRET_KEY"], algorithm="HS256")
    insert_customer_refresh_token(
        customer_id=customer.id if customer else None,
        account_id=account_id,
        salon_id=customer.salon_id if customer else None,
        jti=jti,
        family_id=fam,
        token_hash_val=token_hash(raw),
        expires_at=exp,
        user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
        ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
        created_at=now,
    )
    return raw, jti


def _decode_customer_jwt(raw: str, expected_type: str) -> dict | None:
    try:
        payload = jwt.decode(
            raw,
            current_app.config["JWT_SECRET_KEY"],
            algorithms=["HS256"],
            audience=current_app.config["CUSTOMER_JWT_AUDIENCE"],
            issuer=current_app.config["JWT_ISSUER"],
        )
        if payload.get("typ") != expected_type or payload.get("role") != "customer":
            return None
        return payload
    except jwt.PyJWTError:
        return None


def _set_customer_cookies(response, access_jwt: str, refresh_jwt: str, csrf_token: str) -> None:
    cfg = current_app.config
    common = {
        "secure": cfg["COOKIE_SECURE"],
        "samesite": cfg["COOKIE_SAMESITE"],
        "domain": cfg["COOKIE_DOMAIN"],
    }
    response.set_cookie(
        cfg["CUSTOMER_ACCESS_COOKIE_NAME"],
        access_jwt,
        max_age=cfg["JWT_ACCESS_TTL_SECONDS"],
        httponly=True,
        path="/",
        **common,
    )
    response.set_cookie(
        cfg["CUSTOMER_REFRESH_COOKIE_NAME"],
        refresh_jwt,
        max_age=cfg["JWT_REFRESH_TTL_SECONDS"],
        httponly=True,
        path="/api/customer/auth",
        **common,
    )
    response.set_cookie(
        cfg["CUSTOMER_CSRF_COOKIE_NAME"],
        csrf_token,
        max_age=cfg["JWT_REFRESH_TTL_SECONDS"],
        httponly=False,
        path="/",
        **common,
    )


def _clear_customer_cookies(response) -> None:
    cfg = current_app.config
    response.delete_cookie(cfg["CUSTOMER_ACCESS_COOKIE_NAME"], path="/", domain=cfg["COOKIE_DOMAIN"])
    response.delete_cookie(cfg["CUSTOMER_REFRESH_COOKIE_NAME"], path="/api/customer/auth", domain=cfg["COOKIE_DOMAIN"])
    response.delete_cookie(cfg["CUSTOMER_CSRF_COOKIE_NAME"], path="/", domain=cfg["COOKIE_DOMAIN"])


def _verify_customer_csrf() -> bool:
    if request.method in SAFE_METHODS:
        return True
    csrf_cookie = request.cookies.get(current_app.config["CUSTOMER_CSRF_COOKIE_NAME"], "")
    csrf_header = request.headers.get("X-CSRF-Token", "")
    if not csrf_cookie or not csrf_header:
        return False
    return constant_time_equal(csrf_cookie, csrf_header)


def _extract_customer_jwt_payload(*, enforce_csrf: bool = True) -> dict | None:
    header = request.headers.get("Authorization", "")
    used_cookie = False
    raw = ""
    if header.startswith("Bearer "):
        raw = header[7:].strip()
    else:
        raw = request.cookies.get(current_app.config["CUSTOMER_ACCESS_COOKIE_NAME"], "")
        used_cookie = bool(raw)

    if not raw:
        return None
    if used_cookie and enforce_csrf and not _verify_customer_csrf():
        g.customer_auth_error = "Invalid or missing CSRF token"
        return None
    return _decode_customer_jwt(raw, "customer_access")


def current_account(*, enforce_csrf: bool = True) -> CustomerAccount | None:
    """Resolve authenticated unified CustomerAccount (works even when 0 salons are joined)."""
    payload = _extract_customer_jwt_payload(enforce_csrf=enforce_csrf)
    if not payload:
        return None
    acct_raw = payload.get("account_id")
    acct = None
    if acct_raw:
        try:
            acct = db.session.get(CustomerAccount, uuid.UUID(str(acct_raw)))
        except (ValueError, TypeError):
            acct = None
    if not acct and payload.get("salon_id") and payload.get("sub"):
        try:
            cust_uuid = uuid.UUID(payload["sub"])
            salon_uuid = uuid.UUID(payload["salon_id"])
            set_tenant_context(salon_uuid)
            cust = db.session.get(Customer, cust_uuid)
            if cust and cust.account_id:
                acct = db.session.get(CustomerAccount, cust.account_id)
        except (ValueError, TypeError):
            return None
    if not acct:
        return None
    set_account_context(acct.id)
    g.current_account = acct
    g.current_salon_id_claim = payload.get("salon_id")
    return acct


def current_customer(*, enforce_csrf: bool = True) -> Customer | None:
    """Resolve authenticated active-salon customer. Strictly rejects staff JWTs and account-only tokens."""
    payload = _extract_customer_jwt_payload(enforce_csrf=enforce_csrf)
    if not payload or not payload.get("salon_id"):
        return None
    try:
        cust_uuid = uuid.UUID(payload["sub"])
        salon_uuid = uuid.UUID(payload["salon_id"])
    except (KeyError, ValueError, TypeError):
        return None

    set_tenant_context(salon_uuid)
    customer = db.session.get(Customer, cust_uuid)
    if not customer or not customer.is_active or customer.salon_id != salon_uuid:
        set_tenant_context(None)
        return None
    salon = db.session.get(Salon, salon_uuid)
    if not salon or not salon.is_active:
        set_tenant_context(None)
        return None
    if customer.account_id:
        set_account_context(customer.account_id)
    g.current_customer = customer
    g.current_salon = salon
    return customer


def _customer_summary(customer: Customer) -> dict:
    profile = db.session.get(CustomerProfile, customer.id)
    salon = db.session.get(Salon, customer.salon_id)
    phone = profile.phone if profile else None
    return {
        "id": str(customer.id),
        "account_id": str(customer.account_id) if customer.account_id else None,
        "member_code": customer.member_code,
        "name": customer.display_name,
        "email": profile.email if profile else None,
        "email_verified": bool(profile and profile.email_verified_at),
        "phone": phone,
        "phone_verified": is_phone_verified_for_customer(customer.salon_id, customer.id, phone),
        "sms_verification_available": bool(sms_provider_status()["configured"]),
        "birthday": profile.birthday.isoformat() if (profile and profile.birthday) else None,
        "stamps": customer.stamps_balance,
        "lifetime_stamps": customer.lifetime_stamps,
        "loyalty_badge": customer.loyalty_badge,
        "salon_id": str(customer.salon_id),
        "salon_name": salon.name if salon else None,
        "salon_timezone": salon.timezone if salon else None,
        "marketing_ok": bool(profile and profile.marketing_ok and profile.opted_out_at is None),
        "sms_ok": bool(profile and profile.sms_ok and profile.opted_out_at is None),
        "preferred_service_id": str(profile.preferred_service_id) if (profile and profile.preferred_service_id) else None,
    }


def _customer_session_response(
    customer: Customer | None,
    *,
    account: CustomerAccount | None = None,
    family_id: uuid.UUID | None = None,
    status: int = 200,
):
    acct = account or (db.session.get(CustomerAccount, customer.account_id) if (customer and customer.account_id) else None)
    access_jwt = _issue_customer_access_jwt(customer=customer, account=acct)
    refresh_jwt, _ = _issue_customer_refresh_jwt(customer=customer, account=acct, family_id=family_id)
    csrf_token = new_token(18)
    salon = db.session.get(Salon, customer.salon_id) if customer else None
    db.session.commit()
    joined = (
        [
            {
                "salon_id": str(r["salon_id"]),
                "salon_name": r["salon_name"],
                "salon_timezone": r["salon_timezone"],
                "member_code": r["member_code"],
                "stamps_balance": r["stamps_balance"],
                "lifetime_stamps": r["lifetime_stamps"],
                "loyalty_badge": r["loyalty_badge"],
            }
            for r in my_salons_rows(acct.id)
        ]
        if acct
        else []
    )
    body = {
        "access_token": access_jwt,
        "refresh_token": refresh_jwt,
        "csrf_token": csrf_token,
        "expires_in": current_app.config["JWT_ACCESS_TTL_SECONDS"],
        "role": "customer",
        "account_id": str(acct.id) if acct else None,
        "salon_id": str(customer.salon_id) if customer else None,
        "customer": _customer_summary(customer) if customer else None,
        "salon": {"id": str(salon.id), "name": salon.name, "timezone": salon.timezone} if salon else None,
        "salons": joined,
    }
    resp = make_response(jsonify(body), status)
    _set_customer_cookies(resp, access_jwt, refresh_jwt, csrf_token)
    return resp


def _enforce_otp_request_limits(scope_key: str, email: str) -> tuple[bool, str | None, int | None]:
    resend_secs = current_app.config["CUSTOMER_OTP_RESEND_SECONDS"]
    redis_client = current_app.extensions["redis"]
    resend_key = f"otp_resend:{scope_key}:{email}"
    if redis_client.get(resend_key):
        return False, f"Please wait {resend_secs} seconds before requesting another code.", 429

    ok, _, _ = check_rate_limit(f"otp_req_email:{scope_key}:{email}", limit=5, window_seconds=900)
    if not ok:
        return False, "Too many verification code requests for this email. Try again in 15 minutes.", 429

    redis_client.set(resend_key, "1", ex=resend_secs)
    return True, None, None


def _create_and_send_otp(
    *,
    salon: Salon,
    email: str,
    purpose: str,
    pending_name: str | None = None,
    pending_phone: str | None = None,
    pending_birthday: date | None = None,
    pending_ref_code: str | None = None,
    pending_marketing_ok: bool = False,
    pending_sms_ok: bool = False,
    pending_terms_accepted: bool = False,
    claim_customer_id=None,
) -> tuple[bool, int]:
    now = utcnow()
    ttl = current_app.config["CUSTOMER_OTP_TTL_SECONDS"]
    CustomerAuthCode.query.filter(
        CustomerAuthCode.salon_id == salon.id,
        CustomerAuthCode.email == email,
        CustomerAuthCode.purpose == purpose,
        CustomerAuthCode.consumed_at.is_(None),
    ).update({"consumed_at": now}, synchronize_session=False)

    code = new_otp_code(6)
    db.session.add(
        CustomerAuthCode(
            salon_id=salon.id,
            email=email,
            purpose=purpose,
            code_hash=otp_hash(code, current_app.config["SECRET_KEY"]),
            pending_name=pending_name,
            pending_phone=pending_phone,
            pending_birthday=pending_birthday,
            pending_ref_code=pending_ref_code,
            pending_marketing_ok=pending_marketing_ok,
            pending_sms_ok=pending_sms_ok,
            pending_terms_accepted=pending_terms_accepted,
            claim_customer_id=claim_customer_id,
            attempts=0,
            expires_at=now + timedelta(seconds=ttl),
            created_at=now,
        )
    )
    record_audit(
        "customer.auth.code_requested",
        salon_id=salon.id,
        actor_type="customer",
        entity_type="customer" if claim_customer_id else None,
        entity_id=claim_customer_id,
        metadata={"purpose": purpose, "email_masked": _mask_email(email)},
    )
    db.session.commit()

    delivered = send_otp_email(
        to=email,
        code=code,
        salon_name=salon.name,
        purpose=purpose,
        ttl_minutes=max(1, ttl // 60),
        reply_to=salon.reply_to_email or salon.email,
        salon_code=format_salon_code(salon.id),
    )
    return delivered, ttl


def _create_customer_card_at_salon(
    *,
    salon: Salon,
    email: str,
    display_name: str,
    now: datetime,
    account_id=None,
    phone: str | None = None,
    birthday: date | None = None,
    ref_code_input: str | None = None,
    marketing_ok: bool = False,
    sms_ok: bool = False,
    source: str = "email_otp_signup",
) -> Customer:
    ip_hashed = hash_ip(client_ip(), current_app.config["SECRET_KEY"])
    ua = (request.headers.get("User-Agent") or "")[:255] or None
    referrer = None
    if ref_code_input:
        from .models import LoyaltyProgram

        prog = LoyaltyProgram.query.filter_by(salon_id=salon.id).first()
        if prog is None or prog.referrals_enabled:
            cand = CustomerProfile.query.filter_by(
                salon_id=salon.id,
                referral_code=ref_code_input,
                referral_code_disabled=False,
            ).first()
            if cand and cand.email != email:
                referrer = cand

    member_token = new_token(32)
    member_code = _unique_member_code(salon.name)
    customer = Customer(
        salon_id=salon.id,
        account_id=account_id,
        member_code=member_code,
        display_name=(display_name or email.split("@")[0])[:160],
        member_token_hash=token_hash(member_token),
        stamps_balance=0,
        lifetime_stamps=0,
        loyalty_badge="Bronze",
    )
    db.session.add(customer)
    db.session.flush()

    ref_code = new_referral_code(8)
    while referral_code_exists(ref_code):
        ref_code = new_referral_code(8)

    db.session.add(
        CustomerProfile(
            customer_id=customer.id,
            salon_id=salon.id,
            account_id=account_id,
            email=email,
            phone=phone,
            birthday=birthday,
            marketing_ok=bool(marketing_ok),
            sms_ok=bool(sms_ok and phone),
            terms_accepted_at=now,
            email_verified_at=now,
            privacy_version=salon.privacy_policy_version,
            referral_code=ref_code,
            referred_by=referrer.customer_id if referrer else None,
        )
    )
    db.session.add(CustomerBadge(customer_id=customer.id, salon_id=salon.id, badge="Bronze", unlocked_at=now))
    db.session.add(
        ConsentRecord(
            salon_id=salon.id,
            customer_id=customer.id,
            channel="terms",
            purpose="loyalty_terms",
            action="accepted",
            source=source,
            policy_version=salon.privacy_policy_version,
            ip_hash=ip_hashed,
            user_agent=ua,
            created_at=now,
        )
    )
    db.session.add(
        ConsentRecord(
            salon_id=salon.id,
            customer_id=customer.id,
            channel="email",
            purpose="marketing",
            action="opt_in" if marketing_ok else "opt_out",
            source=source,
            policy_version=salon.privacy_policy_version,
            note="Signed up via emailed one-time code",
            ip_hash=ip_hashed,
            user_agent=ua,
            created_at=now,
        )
    )
    if sms_ok and phone:
        db.session.add(
            ConsentRecord(
                salon_id=salon.id,
                customer_id=customer.id,
                channel="sms",
                purpose="reminders_and_updates",
                action="opt_in",
                source=source,
                policy_version=salon.privacy_policy_version,
                note="Opted into SMS reminders & salon updates at signup",
                ip_hash=ip_hashed,
                user_agent=ua,
                created_at=now,
            )
        )
    record_audit(
        "customer.joined",
        salon_id=salon.id,
        actor_type="customer",
        entity_type="customer",
        entity_id=customer.id,
        metadata={
            "member_code": customer.member_code,
            "loyalty_badge": "Bronze",
            "marketing_ok": bool(marketing_ok),
            "referred": bool(referrer),
            "source": source,
        },
    )
    record_audit(
        "badge.unlocked",
        salon_id=salon.id,
        actor_type="system",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"member_code": customer.member_code, "badge": "Bronze", "lifetime_stamps": 0},
    )
    return customer


@customer_auth.post("/signup/request-code")
@rate_limit(20, 900, prefix="cust_otp_signup_ip")
def signup_request_code():
    data = request.get_json(silent=True) or {}
    salon = _get_active_salon(data.get("salon_id"))
    if not salon:
        return _fail("Valid salon_id is required", 404)

    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    raw_phone = str(data.get("phone") or "").strip()[:32]
    ref_code = str(data.get("ref") or "").strip().upper()[:16] or None
    marketing_ok = data.get("marketing_ok") is True
    terms_accepted = data.get("terms_accepted") is True

    if not name or len(name) > 160 or "@" not in email or "." not in email.split("@")[-1] or len(email) > 255:
        return _fail("Enter your name and a valid email address")
    if not raw_phone:
        return _fail("Enter your phone number to create your loyalty card.")
    phone, phone_err = validate_signup_phone(raw_phone)
    if phone_err:
        return _fail(phone_err)
    birthday, bday_err = validate_birthday(data.get("birthday"))
    if bday_err:
        return _fail(bday_err)
    if not terms_accepted:
        return _fail("Please accept the loyalty terms and privacy policy to continue")

    sms_ok = data.get("sms_ok") is True and bool(phone)

    existing_profile = CustomerProfile.query.filter_by(salon_id=salon.id, email=email).first()
    allowed, msg, status = _enforce_otp_request_limits(str(salon.id), email)
    if not allowed:
        return _fail(msg, status, "rate_limited")

    # Never reveal whether an email already exists before OTP verification.
    if existing_profile:
        delivered, ttl = _create_and_send_otp(
            salon=salon,
            email=email,
            purpose="login",
            claim_customer_id=existing_profile.customer_id,
        )
    else:
        delivered, ttl = _create_and_send_otp(
            salon=salon,
            email=email,
            purpose="signup",
            pending_name=name,
            pending_phone=phone,
            pending_birthday=birthday,
            pending_ref_code=ref_code,
            pending_marketing_ok=marketing_ok,
            pending_sms_ok=sms_ok,
            pending_terms_accepted=True,
        )
    if not delivered:
        return _otp_delivery_failure()
    return jsonify(
        {
            "status": "code_sent",
            "purpose": "signup",
            "email_masked": _mask_email(email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": current_app.config["CUSTOMER_OTP_RESEND_SECONDS"],
        }
    )


@customer_auth.post("/login/request-code")
@rate_limit(20, 900, prefix="cust_otp_login_ip")
def login_request_code():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 255:
        return _fail("Enter a valid email address")

    raw_salon_id = data.get("salon_id")
    ttl = current_app.config["CUSTOMER_OTP_TTL_SECONDS"]

    if raw_salon_id:
        salon = _get_active_salon(raw_salon_id)
        if not salon:
            return _fail("Valid salon_id is required", 404)
        allowed, msg, status = _enforce_otp_request_limits(str(salon.id), email)
        if not allowed:
            return _fail(msg, status, "rate_limited")

        profile = CustomerProfile.query.filter_by(salon_id=salon.id, email=email).first()
        acct = CustomerAccount.query.filter_by(email=email).first()
        has_any_legacy = bool(profile or acct or find_salons_by_customer_email(email))
        if has_any_legacy:
            cust_id = profile.customer_id if profile else None
            delivered, ttl = _create_and_send_otp(
                salon=salon,
                email=email,
                purpose="login",
                claim_customer_id=cust_id,
            )
            if not delivered:
                return _otp_delivery_failure()
    else:
        allowed, msg, status = _enforce_otp_request_limits("global", email)
        if not allowed:
            return _fail(msg, status, "rate_limited")
        has_account_or_card = bool(CustomerAccount.query.filter_by(email=email).first() or find_salons_by_customer_email(email))
        if has_account_or_card:
            now = utcnow()
            code = new_otp_code(6)
            create_email_login_code(
                email=email,
                code_hash_val=otp_hash(code, current_app.config["SECRET_KEY"]),
                expires_at=now + timedelta(seconds=ttl),
                now=now,
            )
            record_audit(
                "customer.auth.code_requested",
                salon_id=None,
                actor_type="customer",
                metadata={"purpose": "login", "email_masked": _mask_email(email), "scope": "account"},
            )
            db.session.commit()
            delivered = send_otp_email(
                to=email,
                code=code,
                salon_name="LoyaltyFlow",
                purpose="login",
                ttl_minutes=max(1, ttl // 60),
            )
            if not delivered:
                return _otp_delivery_failure()

    # Always return generic success to prevent email enumeration.
    return jsonify(
        {
            "status": "code_sent",
            "purpose": "login",
            "email_masked": _mask_email(email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": current_app.config["CUSTOMER_OTP_RESEND_SECONDS"],
        }
    )


@customer_auth.post("/claim/request-code")
@rate_limit(20, 900, prefix="cust_otp_claim_ip")
def claim_request_code():
    """Allow legacy card holders (with a /card#<token> URL or member token) to claim via emailed OTP."""
    data = request.get_json(silent=True) or {}
    raw_token = str(data.get("token") or "").strip()
    parsed = parse_member_qr_input(raw_token)
    if not parsed.token:
        return _fail("Paste your existing /card#<token> link or opaque member token")

    hit = lookup_customer_by_token_hash(token_hash(parsed.token))
    if not hit:
        return _fail("Card token not found or has been revoked", 404, "card_not_found")
    set_tenant_context(hit["salon_id"])
    customer = db.session.get(Customer, hit["customer_id"])
    if not customer or not customer.is_active:
        return _fail("Card token not found or has been revoked", 404, "card_not_found")
    if parsed.salon_id and parsed.salon_id != str(customer.salon_id):
        return _fail("Card token does not match salon", 403, "salon_mismatch")
    if parsed.member_code and parsed.member_code != customer.member_code:
        return _fail("Card token does not match member code", 403, "member_mismatch")

    salon = db.session.get(Salon, customer.salon_id)
    profile = db.session.get(CustomerProfile, customer.id)
    if not salon or not salon.is_active or not profile or not profile.email:
        return _fail("No email address is registered for this card", 404)

    allowed, msg, status = _enforce_otp_request_limits(str(salon.id), profile.email)
    if not allowed:
        return _fail(msg, status, "rate_limited")

    delivered, ttl = _create_and_send_otp(
        salon=salon,
        email=profile.email,
        purpose="claim",
        claim_customer_id=customer.id,
    )
    if not delivered:
        return _otp_delivery_failure()
    return jsonify(
        {
            "status": "code_sent",
            "purpose": "claim",
            "salon_id": str(salon.id),
            "salon_name": salon.name,
            "member_code": customer.member_code,
            "email_masked": _mask_email(profile.email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": current_app.config["CUSTOMER_OTP_RESEND_SECONDS"],
        }
    )


@customer_auth.post("/verify-code")
@rate_limit(30, 900, prefix="cust_otp_verify_ip")
def verify_code():
    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip()
    purpose = str(data.get("purpose") or "").strip().lower() or None
    if not code.isdigit() or len(code) != 6:
        return _fail("Enter the 6-digit verification code from your email")

    email = str(data.get("email", "")).strip().lower()
    raw_token = str(data.get("token") or "").strip()
    raw_salon_id = data.get("salon_id")
    now = utcnow()
    max_attempts = current_app.config["CUSTOMER_OTP_MAX_ATTEMPTS"]

    # Email-first login (no salon_id, no legacy claim token) -> unified My Salons login!
    if not raw_token and not raw_salon_id and "@" in email:
        allowed, _, _ = check_rate_limit(f"otp_verify_email:global:{email}", limit=10, window_seconds=900)
        if not allowed:
            return _fail("Too many verification attempts. Please wait 15 minutes.", 429, "rate_limited")
        auth_info = lookup_email_login_code(email)
        if not auth_info or auth_info["expires_at"] <= now:
            db.session.rollback()
            return _fail("Code expired or not found. Please request a new code.", 401, "code_expired")
        if auth_info["attempts"] >= max_attempts:
            update_email_login_code(code_id=auth_info["id"], attempts=auth_info["attempts"], consumed_at=now)
            db.session.commit()
            return _fail("Too many incorrect attempts. Please request a new code.", 429, "code_locked")
        expected = otp_hash(code, current_app.config["SECRET_KEY"])
        if not constant_time_equal(auth_info["code_hash"], expected):
            new_att = auth_info["attempts"] + 1
            lock_now = now if new_att >= max_attempts else None
            update_email_login_code(code_id=auth_info["id"], attempts=new_att, consumed_at=lock_now)
            db.session.commit()
            if lock_now:
                return _fail("Too many incorrect attempts. Please request a new code.", 429, "code_locked")
            remaining = max_attempts - new_att
            return _fail(f"Incorrect code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.", 401, "invalid_code")

        update_email_login_code(code_id=auth_info["id"], attempts=auth_info["attempts"], consumed_at=now)
        account = _get_or_create_verified_account(email, "", now)
        db.session.commit()
        _link_legacy_customers_for_verified_email(account, now)
        joined = my_salons_rows(account.id)
        if joined:
            pick = joined[0]
            set_tenant_context(pick["salon_id"])
            customer = db.session.get(Customer, pick["customer_id"])
            sync_customer_badges(customer=customer, salon_id=pick["salon_id"], now=now)
            record_audit(
                "customer.login.succeeded",
                salon_id=pick["salon_id"],
                actor_type="customer",
                entity_type="customer",
                entity_id=customer.id,
                metadata={"member_code": customer.member_code, "scope": "account"},
            )
            return _customer_session_response(customer, account=account, status=200)
        return _customer_session_response(None, account=account, status=200)

    salon = None
    if raw_token and not email:
        parsed = parse_member_qr_input(raw_token)
        if not parsed.token:
            return _fail("Invalid card token")
        hit = lookup_customer_by_token_hash(token_hash(parsed.token))
        if not hit:
            return _fail("Card not found", 404)
        set_tenant_context(hit["salon_id"])
        cust = db.session.get(Customer, hit["customer_id"])
        prof = db.session.get(CustomerProfile, cust.id) if cust else None
        if not cust or not prof:
            return _fail("Card not found", 404)
        salon = db.session.get(Salon, cust.salon_id)
        email = prof.email
        purpose = purpose or "claim"
    else:
        salon = _get_active_salon(raw_salon_id)
        if not salon or "@" not in email:
            return _fail("Valid salon_id and email are required")

    allowed, _, _ = check_rate_limit(f"otp_verify_email:{salon.id}:{email}", limit=10, window_seconds=900)
    if not allowed:
        return _fail("Too many verification attempts. Please wait 15 minutes.", 429, "rate_limited")

    q = CustomerAuthCode.query.filter(
        CustomerAuthCode.salon_id == salon.id,
        CustomerAuthCode.email == email,
        CustomerAuthCode.consumed_at.is_(None),
    )
    if purpose in ("signup", "login", "claim"):
        q = q.filter(CustomerAuthCode.purpose == purpose)
    auth_row = q.order_by(CustomerAuthCode.created_at.desc()).with_for_update().first()

    if not auth_row or auth_row.expires_at <= now:
        db.session.rollback()
        return _fail("Code expired or not found. Please request a new code.", 401, "code_expired")

    if auth_row.attempts >= max_attempts:
        auth_row.consumed_at = now
        db.session.commit()
        return _fail("Too many incorrect attempts. Please request a new code.", 429, "code_locked")

    expected = otp_hash(code, current_app.config["SECRET_KEY"])
    if not constant_time_equal(auth_row.code_hash, expected):
        auth_row.attempts += 1
        if auth_row.attempts >= max_attempts:
            auth_row.consumed_at = now
            record_audit(
                "customer.auth.code_locked",
                salon_id=salon.id,
                actor_type="customer",
                metadata={"purpose": auth_row.purpose, "email_masked": _mask_email(email)},
            )
            db.session.commit()
            return _fail("Too many incorrect attempts. Please request a new code.", 429, "code_locked")
        db.session.commit()
        remaining = max_attempts - auth_row.attempts
        return _fail(f"Incorrect code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.", 401, "invalid_code")

    auth_row.consumed_at = now
    account = _get_or_create_verified_account(email, auth_row.pending_name or "", now)

    if auth_row.purpose == "signup":
        existing_prof = CustomerProfile.query.filter_by(salon_id=salon.id, email=email).first()
        if existing_prof:
            customer = db.session.get(Customer, existing_prof.customer_id)
            customer.account_id = account.id
            existing_prof.account_id = account.id
            existing_prof.email_verified_at = existing_prof.email_verified_at or now
            sync_customer_badges(customer=customer, salon_id=salon.id, now=now)
            db.session.commit()
            _link_legacy_customers_for_verified_email(account, now)
            set_tenant_context(salon.id)
            return _customer_session_response(db.session.get(Customer, customer.id), account=account)

        customer = _create_customer_card_at_salon(
            salon=salon,
            email=email,
            display_name=auth_row.pending_name or email.split("@")[0],
            now=now,
            account_id=account.id,
            phone=auth_row.pending_phone,
            birthday=auth_row.pending_birthday,
            ref_code_input=auth_row.pending_ref_code,
            marketing_ok=bool(auth_row.pending_marketing_ok),
            sms_ok=bool(auth_row.pending_sms_ok),
            source="email_otp_signup",
        )
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return _fail("This email already has an account at this salon.", 409)
        _link_legacy_customers_for_verified_email(account, now)
        set_tenant_context(salon.id)
        return _customer_session_response(db.session.get(Customer, customer.id), account=account, status=201)

    # Login or claim existing card (and if logging in at a NEW salon with an existing unified email, join it cleanly!)
    customer = db.session.get(Customer, auth_row.claim_customer_id) if auth_row.claim_customer_id else None
    if not customer and auth_row.purpose == "login":
        existing_prof = CustomerProfile.query.filter_by(salon_id=salon.id, email=email).first()
        if existing_prof:
            customer = db.session.get(Customer, existing_prof.customer_id)
        else:
            customer = _create_customer_card_at_salon(
                salon=salon,
                email=email,
                display_name=account.display_name or email.split("@")[0],
                now=now,
                account_id=account.id,
                source="account_joined_new_salon",
            )
    if not customer or not customer.is_active:
        db.session.rollback()
        return _fail("Account not found", 404)

    customer.account_id = account.id
    profile = db.session.get(CustomerProfile, customer.id)
    if profile:
        profile.account_id = account.id
        if not profile.email_verified_at:
            profile.email_verified_at = now
    sync_customer_badges(customer=customer, salon_id=salon.id, now=now)
    record_audit(
        "customer.claimed" if auth_row.purpose == "claim" else "customer.login.succeeded",
        salon_id=salon.id,
        actor_type="customer",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"member_code": customer.member_code, "stamps_preserved": customer.stamps_balance},
    )
    db.session.commit()
    _link_legacy_customers_for_verified_email(account, now)
    set_tenant_context(salon.id)
    return _customer_session_response(db.session.get(Customer, customer.id), account=account, status=200)


@customer_auth.post("/switch-salon")
def switch_salon():
    """Switch the logged-in customer account to another salon they have already joined."""
    account = current_account()
    if not account:
        return _fail(getattr(g, "customer_auth_error", "Authentication required"), 401, "unauthorized")
    data = request.get_json(silent=True) or {}
    try:
        target_salon = uuid.UUID(str(data.get("salon_id") or ""))
    except (ValueError, TypeError):
        return _fail("Valid salon_id is required", 400)

    customer_id = customer_belongs_to_account(account.id, target_salon)
    if not customer_id:
        return _fail("You have not joined this salon yet.", 403, "not_joined")
    set_tenant_context(target_salon)
    customer = db.session.get(Customer, customer_id)
    if not customer or not customer.is_active:
        return _fail("Card not found", 404)
    return _customer_session_response(customer, account=account, status=200)


@customer_auth.post("/refresh")
def refresh():
    data = request.get_json(silent=True) or {}
    raw = str(data.get("refresh_token") or "").strip() or request.cookies.get(
        current_app.config["CUSTOMER_REFRESH_COOKIE_NAME"], ""
    )
    if not raw:
        return _fail("Refresh token required", 401)

    payload = _decode_customer_jwt(raw, "customer_refresh")
    if not payload or "jti" not in payload:
        resp = make_response(_fail("Invalid or expired refresh token", 401))
        _clear_customer_cookies(resp)
        return resp

    now = utcnow()
    info = lookup_customer_refresh(payload["jti"])
    if not info or not constant_time_equal(info["token_hash"], token_hash(raw)):
        resp = make_response(_fail("Refresh token not recognized", 401))
        _clear_customer_cookies(resp)
        return resp

    acct = db.session.get(CustomerAccount, info["account_id"]) if info.get("account_id") else None
    customer = None
    if info["salon_id"] is not None:
        set_tenant_context(info["salon_id"])
        customer = db.session.get(Customer, info["customer_id"]) if info["customer_id"] else None
        if not acct and customer and customer.account_id:
            acct = db.session.get(CustomerAccount, customer.account_id)

    expired_or_revoked = info["revoked_at"] is not None or info["expires_at"] <= now
    missing_entity = (info["salon_id"] is not None and (not customer or not customer.is_active)) or (
        info["salon_id"] is None and not acct
    )
    if expired_or_revoked or missing_entity:
        if info["replaced_by_jti"] is not None:
            revoke_customer_refresh_family(info["family_id"], now)
            record_audit(
                "customer.auth.refresh_reused",
                salon_id=customer.salon_id if customer else None,
                actor_type="customer",
                entity_type="customer_refresh_token",
                entity_id=info["id"],
                metadata={"family_id": str(info["family_id"])},
            )
            db.session.commit()
        resp = make_response(_fail("Session expired. Please sign in again.", 401))
        _clear_customer_cookies(resp)
        return resp

    new_access = _issue_customer_access_jwt(customer=customer, account=acct)
    new_refresh, new_jti = _issue_customer_refresh_jwt(customer=customer, account=acct, family_id=info["family_id"])
    csrf_token = new_token(18)
    if info["salon_id"] is not None:
        row = db.session.get(CustomerRefreshToken, info["id"])
        if row:
            row.revoked_at = now
            row.replaced_by_jti = new_jti
    else:
        revoke_customer_refresh_family(info["family_id"], now)
    db.session.commit()

    salon = db.session.get(Salon, customer.salon_id) if customer else None
    resp = make_response(
        jsonify(
            {
                "access_token": new_access,
                "refresh_token": new_refresh,
                "csrf_token": csrf_token,
                "expires_in": current_app.config["JWT_ACCESS_TTL_SECONDS"],
                "role": "customer",
                "account_id": str(acct.id) if acct else None,
                "salon_id": str(customer.salon_id) if customer else None,
                "customer": _customer_summary(customer) if customer else None,
                "salon": {"id": str(salon.id), "name": salon.name, "timezone": salon.timezone} if salon else None,
            }
        )
    )
    _set_customer_cookies(resp, new_access, new_refresh, csrf_token)
    return resp


@customer_auth.post("/logout")
def logout():
    data = request.get_json(silent=True) or {}
    raw = str(data.get("refresh_token") or "").strip() or request.cookies.get(
        current_app.config["CUSTOMER_REFRESH_COOKIE_NAME"], ""
    )
    customer = current_customer(enforce_csrf=False)
    now = utcnow()
    if raw:
        payload = _decode_customer_jwt(raw, "customer_refresh")
        if payload and "jti" in payload:
            info = lookup_customer_refresh(payload["jti"])
            if info:
                revoke_customer_refresh_family(info["family_id"], now)
                if not customer and info["salon_id"] is not None and info["customer_id"] is not None:
                    set_tenant_context(info["salon_id"])
                    customer = db.session.get(Customer, info["customer_id"])
    if customer:
        record_audit(
            "customer.logout",
            salon_id=customer.salon_id,
            actor_type="customer",
            entity_type="customer",
            entity_id=customer.id,
        )
    db.session.commit()
    resp = make_response(jsonify({"status": "logged_out"}))
    _clear_customer_cookies(resp)
    return resp


@customer_auth.get("/me")
def me():
    customer = current_customer(enforce_csrf=False)
    account = current_account(enforce_csrf=False)
    if not customer and not account:
        return _fail("Authentication required", 401, "unauthorized")
    csrf_token = request.cookies.get(current_app.config["CUSTOMER_CSRF_COOKIE_NAME"]) or new_token(18)
    salon = getattr(g, "current_salon", None) or (db.session.get(Salon, customer.salon_id) if customer else None)
    compact = str(request.args.get("compact") or "").strip() in {"1", "true", "yes"}
    target_salon_raw = str(request.args.get("salon") or "").strip()
    has_salon_card = None
    if target_salon_raw:
        try:
            target_sid = uuid.UUID(target_salon_raw)
            if customer and customer.salon_id == target_sid:
                has_salon_card = True
            elif account:
                has_salon_card = bool(customer_belongs_to_account(account.id, target_sid))
            else:
                has_salon_card = False
        except (ValueError, TypeError):
            has_salon_card = None

    joined = (
        []
        if compact
        else (
            [
                {
                    "salon_id": str(r["salon_id"]),
                    "salon_name": r["salon_name"],
                    "salon_timezone": r["salon_timezone"],
                    "member_code": r["member_code"],
                    "stamps_balance": r["stamps_balance"],
                    "lifetime_stamps": r["lifetime_stamps"],
                    "loyalty_badge": r["loyalty_badge"],
                }
                for r in my_salons_rows(account.id)
            ]
            if account
            else []
        )
    )
    customer_payload = None
    if customer:
        if compact:
            customer_payload = {
                "id": str(customer.id),
                "account_id": str(customer.account_id) if customer.account_id else None,
                "salon_id": str(customer.salon_id),
                "name": customer.display_name,
                "member_code": customer.member_code,
                "loyalty_badge": customer.loyalty_badge,
            }
        else:
            customer_payload = _customer_summary(customer)
    resp = make_response(
        jsonify(
            {
                "account": {
                    "id": str(account.id),
                    "email": account.email,
                    "display_name": account.display_name,
                    "email_verified": bool(account.email_verified_at),
                }
                if account
                else None,
                "customer": customer_payload,
                "salon": {"id": str(salon.id), "name": salon.name, "timezone": salon.timezone} if salon else None,
                "salons": joined,
                "has_salon_card": has_salon_card,
                "csrf_token": csrf_token,
            }
        )
    )
    if not request.cookies.get(current_app.config["CUSTOMER_CSRF_COOKIE_NAME"]):
        resp.set_cookie(
            current_app.config["CUSTOMER_CSRF_COOKIE_NAME"],
            csrf_token,
            max_age=current_app.config["JWT_REFRESH_TTL_SECONDS"],
            httponly=False,
            secure=current_app.config["COOKIE_SECURE"],
            samesite=current_app.config["COOKIE_SAMESITE"],
            domain=current_app.config["COOKIE_DOMAIN"],
            path="/",
        )
    return resp


ONBOARDING_COOKIE_NAME = "lfc_onboarding"


@customer_auth.post("/start/request-code")
@rate_limit(20, 900, prefix="cust_otp_start_ip")
def start_request_code():
    """Email-first OTP entry: NEVER reveals whether an email is already registered before code verification."""
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 255:
        return _fail("Enter a valid email address.")

    raw_salon_id = data.get("salon_id")
    salon_name = "LoyaltyFlow"
    salon_reply_to = None
    salon_code = None
    if raw_salon_id:
        salon = _get_active_salon(raw_salon_id)
        if not salon:
            return _fail("Valid salon_id is required", 404)
        salon_name = salon.name
        salon_reply_to = salon.reply_to_email or salon.email
        salon_code = format_salon_code(salon.id)

    allowed, msg, status = _enforce_otp_request_limits("start", email)
    if not allowed:
        return _fail(msg, status, "rate_limited")

    ttl = current_app.config["CUSTOMER_OTP_TTL_SECONDS"]
    now = utcnow()
    code = new_otp_code(6)
    create_email_login_code(
        email=email,
        code_hash_val=otp_hash(code, current_app.config["SECRET_KEY"]),
        expires_at=now + timedelta(seconds=ttl),
        now=now,
    )
    record_audit(
        "customer.auth.code_requested",
        salon_id=None,
        actor_type="customer",
        metadata={"purpose": "start", "email_masked": _mask_email(email)},
    )
    db.session.commit()

    delivered = send_otp_email(
        to=email,
        code=code,
        salon_name=salon_name,
        purpose="login",
        ttl_minutes=max(1, ttl // 60),
        reply_to=salon_reply_to,
        salon_code=salon_code,
    )
    if not delivered:
        return _otp_delivery_failure()

    return jsonify(
        {
            "status": "code_sent",
            "email_masked": _mask_email(email),
            "expires_in_seconds": ttl,
            "resend_after_seconds": current_app.config["CUSTOMER_OTP_RESEND_SECONDS"],
        }
    )


@customer_auth.post("/start/verify-code")
@rate_limit(30, 900, prefix="cust_otp_start_ver_ip")
def start_verify_code():
    """Verify email-first OTP; log in returning users ("Welcome back") or issue short-lived onboarding token for new users."""
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    code = str(data.get("code", "")).strip()
    raw_salon_id = data.get("salon_id")
    if "@" not in email or not code.isdigit() or len(code) != 6:
        return _fail("Enter the 6-digit verification code from your email.")

    target_salon = _get_active_salon(raw_salon_id) if raw_salon_id else None
    if raw_salon_id and not target_salon:
        return _fail("Valid salon_id is required", 404)

    allowed, _, _ = check_rate_limit(f"otp_verify_email:start:{email}", limit=10, window_seconds=900)
    if not allowed:
        return _fail("Too many verification attempts. Please wait 15 minutes.", 429, "rate_limited")

    now = utcnow()
    max_attempts = current_app.config["CUSTOMER_OTP_MAX_ATTEMPTS"]
    auth_info = lookup_email_login_code(email)
    if not auth_info or auth_info["expires_at"] <= now:
        db.session.rollback()
        return _fail("Code expired or not found. Please request a new code.", 401, "code_expired")
    if auth_info["attempts"] >= max_attempts:
        update_email_login_code(code_id=auth_info["id"], attempts=auth_info["attempts"], consumed_at=now)
        db.session.commit()
        return _fail("Too many incorrect attempts. Please request a new code.", 429, "code_locked")

    expected = otp_hash(code, current_app.config["SECRET_KEY"])
    if not constant_time_equal(auth_info["code_hash"], expected):
        new_att = auth_info["attempts"] + 1
        lock_now = now if new_att >= max_attempts else None
        update_email_login_code(code_id=auth_info["id"], attempts=new_att, consumed_at=lock_now)
        db.session.commit()
        if lock_now:
            return _fail("Too many incorrect attempts. Please request a new code.", 429, "code_locked")
        remaining = max_attempts - new_att
        return _fail(f"Incorrect code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.", 401, "invalid_code")

    update_email_login_code(code_id=auth_info["id"], attempts=auth_info["attempts"], consumed_at=now)
    existing_acct = CustomerAccount.query.filter_by(email=email).first()
    existing_legacy = find_salons_by_customer_email(email)

    if not existing_acct and not existing_legacy:
        db.session.commit()
        ob_tok = generate_onboarding_token(
            current_app.config["SECRET_KEY"],
            email,
            str(target_salon.id) if target_salon else None,
        )
        resp = make_response(
            jsonify(
                {
                    "status": "new",
                    "welcome_back": False,
                    "email_masked": _mask_email(email),
                    "email_verified": True,
                    "onboarding_token": ob_tok,
                    "salon_id": str(target_salon.id) if target_salon else None,
                }
            )
        )
        resp.set_cookie(
            ONBOARDING_COOKIE_NAME,
            ob_tok,
            max_age=900,
            httponly=True,
            secure=current_app.config["COOKIE_SECURE"],
            samesite=current_app.config["COOKIE_SAMESITE"],
            domain=current_app.config["COOKIE_DOMAIN"],
            path="/api/customer/auth",
        )
        return resp

    account = _get_or_create_verified_account(email, "", now)
    db.session.commit()
    _link_legacy_customers_for_verified_email(account, now)

    selected_customer = None
    has_salon_card = None
    if target_salon:
        existing_cid = customer_belongs_to_account(account.id, target_salon.id)
        if existing_cid:
            set_tenant_context(target_salon.id)
            selected_customer = db.session.get(Customer, existing_cid)
            has_salon_card = True
        else:
            has_salon_card = False

    if not selected_customer:
        joined = my_salons_rows(account.id)
        if joined:
            pick = joined[0]
            set_tenant_context(pick["salon_id"])
            selected_customer = db.session.get(Customer, pick["customer_id"])

    if selected_customer:
        sync_customer_badges(customer=selected_customer, salon_id=selected_customer.salon_id, now=now)
        record_audit(
            "customer.login.succeeded",
            salon_id=selected_customer.salon_id,
            actor_type="customer",
            entity_type="customer",
            entity_id=selected_customer.id,
            metadata={"member_code": selected_customer.member_code, "scope": "start_email_first"},
        )
    resp = _customer_session_response(selected_customer, account=account, status=200)
    data_out = resp.get_json() or {}
    data_out["status"] = "existing"
    data_out["welcome_back"] = True
    data_out["has_salon_card"] = has_salon_card
    resp.set_data(json.dumps(data_out))
    return resp


@customer_auth.post("/start/complete")
@rate_limit(20, 900, prefix="cust_otp_start_cmp_ip")
def start_complete():
    """Complete first-time signup after email OTP verification using signed onboarding token."""
    data = request.get_json(silent=True) or {}
    raw_tok = str(data.get("onboarding_token") or request.cookies.get(ONBOARDING_COOKIE_NAME) or "").strip()
    verified = verify_onboarding_token(current_app.config["SECRET_KEY"], raw_tok, max_age_seconds=900)
    if not verified:
        return _fail("Your verification expired. Please request a new email code.", 401, "code_expired")

    email = verified["email"].strip().lower()
    raw_salon_id = data.get("salon_id") or verified.get("sid")
    salon = None
    if raw_salon_id:
        salon = _get_active_salon(raw_salon_id)
        if not salon:
            return _fail("Valid salon_id is required.", 404)

    name = str(data.get("name", "")).strip()
    raw_phone = str(data.get("phone") or "").strip()[:32]
    ref_code = str(data.get("ref") or "").strip().upper()[:16] or None
    marketing_ok = data.get("marketing_ok") is True
    terms_accepted = data.get("terms_accepted") is True

    if not name or len(name) > 160:
        return _fail("Enter your name (1 to 160 characters).")
    if not raw_phone:
        return _fail("Enter your phone number to create your account.")
    phone, phone_err = validate_signup_phone(raw_phone)
    if phone_err:
        return _fail(phone_err)
    birthday, bday_err = validate_birthday(data.get("birthday"))
    if bday_err:
        return _fail(bday_err)
    if not terms_accepted:
        return _fail("Please accept the loyalty terms and privacy policy to continue.")

    sms_ok = data.get("sms_ok") is True and bool(phone)
    now = utcnow()
    account = _get_or_create_verified_account(email, name, now)
    if name and not account.display_name:
        account.display_name = name[:160]

    if not salon:
        record_audit(
            "customer.account.created",
            salon_id=None,
            actor_type="customer",
            metadata={"email_masked": _mask_email(email), "source": "email_first_no_salon"},
        )
        db.session.commit()
        resp = _customer_session_response(None, account=account, status=201)
        resp.delete_cookie(ONBOARDING_COOKIE_NAME, path="/api/customer/auth", domain=current_app.config["COOKIE_DOMAIN"])
        return resp

    existing_prof = CustomerProfile.query.filter_by(salon_id=salon.id, email=email).first()
    if existing_prof:
        customer = db.session.get(Customer, existing_prof.customer_id)
        customer.account_id = account.id
        existing_prof.account_id = account.id
        existing_prof.email_verified_at = existing_prof.email_verified_at or now
        sync_customer_badges(customer=customer, salon_id=salon.id, now=now)
        db.session.commit()
        resp = _customer_session_response(customer, account=account, status=200)
        resp.delete_cookie(ONBOARDING_COOKIE_NAME, path="/api/customer/auth", domain=current_app.config["COOKIE_DOMAIN"])
        return resp

    customer = _create_customer_card_at_salon(
        salon=salon,
        email=email,
        display_name=name,
        now=now,
        account_id=account.id,
        phone=phone,
        birthday=birthday,
        ref_code_input=ref_code,
        marketing_ok=marketing_ok,
        sms_ok=sms_ok,
        source="email_first_signup",
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        cid = customer_belongs_to_account(account.id, salon.id)
        if cid:
            set_tenant_context(salon.id)
            customer = db.session.get(Customer, cid)
            resp = _customer_session_response(customer, account=account, status=200)
            resp.delete_cookie(ONBOARDING_COOKIE_NAME, path="/api/customer/auth", domain=current_app.config["COOKIE_DOMAIN"])
            return resp
        return _fail("This account already has a card at this salon.", 409)

    resp = _customer_session_response(db.session.get(Customer, customer.id), account=account, status=201)
    resp.delete_cookie(ONBOARDING_COOKIE_NAME, path="/api/customer/auth", domain=current_app.config["COOKIE_DOMAIN"])
    return resp


@customer_auth.post("/join-salon")
@rate_limit(20, 300, prefix="cust_join_salon")
def join_salon_one_tap():
    """One-tap join for an already verified/logged-in account scanning a new salon QR (no second signup/OTP)."""
    account = current_account()
    if not account:
        err_msg = getattr(g, "customer_auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return _fail(err_msg, 403, "csrf_failed")
        return _fail(err_msg or "Authentication required", 401, "unauthorized")

    data = request.get_json(silent=True) or {}
    salon = _get_active_salon(data.get("salon_id"))
    if not salon:
        return _fail("Valid salon_id is required.", 404)

    existing_cid = customer_belongs_to_account(account.id, salon.id)
    if existing_cid:
        set_tenant_context(salon.id)
        customer = db.session.get(Customer, existing_cid)
        resp = _customer_session_response(customer, account=account, status=200)
        payload = resp.get_json() or {}
        payload["status"] = "already_member"
        resp.set_data(json.dumps(payload))
        return resp

    # Carry forward saved phone/DOB from an existing card on this account so customers
    # don't re-enter details when joining a new salon. Marketing & SMS consent stay separate per salon.
    carry_phone = None
    carry_birthday = None
    for prev in my_salons_rows(account.id):
        if str(prev["salon_id"]) == str(salon.id):
            continue
        with tenant_context(prev["salon_id"]):
            prev_prof = db.session.get(CustomerProfile, prev["customer_id"])
            if prev_prof:
                if not carry_phone and prev_prof.phone:
                    carry_phone = prev_prof.phone
                if not carry_birthday and prev_prof.birthday:
                    carry_birthday = prev_prof.birthday
        if carry_phone and carry_birthday:
            break

    now = utcnow()
    ref_code = str(data.get("ref") or "").strip().upper()[:16] or None
    set_tenant_context(salon.id)
    customer = _create_customer_card_at_salon(
        salon=salon,
        email=account.email,
        display_name=account.display_name or account.email.split("@")[0],
        now=now,
        account_id=account.id,
        phone=carry_phone,
        birthday=carry_birthday,
        ref_code_input=ref_code,
        marketing_ok=False,
        sms_ok=False,
        source="one_tap_join_salon",
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        cid = customer_belongs_to_account(account.id, salon.id)
        if cid:
            set_tenant_context(salon.id)
            customer = db.session.get(Customer, cid)
            resp = _customer_session_response(customer, account=account, status=200)
            payload = resp.get_json() or {}
            payload["status"] = "already_member"
            resp.set_data(json.dumps(payload))
            return resp
        return _fail("Could not join this salon right now. Please try again.", 409)

    resp = _customer_session_response(db.session.get(Customer, customer.id), account=account, status=201)
    payload = resp.get_json() or {}
    payload["status"] = "joined"
    resp.set_data(json.dumps(payload))
    return resp


@customer_auth.post("/phone/request-code")
@rate_limit(15, 900, prefix="cust_phone_otp_req_ip")
def phone_request_code():
    """Send a 6-digit SMS verification code to the logged-in customer's phone number."""
    customer = current_customer()
    if not customer:
        err_msg = getattr(g, "customer_auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return _fail(err_msg, 403, "csrf_failed")
        return _fail(err_msg or "Authentication required", 401, "unauthorized")

    profile = db.session.get(CustomerProfile, customer.id)
    salon = db.session.get(Salon, customer.salon_id)
    if not profile or not salon:
        return _fail("Customer profile not found", 404)

    if not sms_provider_status()["configured"]:
        return _fail(
            "Text verification isn't available yet. Your card still works with your verified email.",
            503,
            "sms_unconfigured",
        )

    data = request.get_json(silent=True) or {}
    raw_phone = str(data.get("phone") or profile.phone or "").strip()[:32]
    if not raw_phone:
        return _fail("Save a phone number first before verifying it.")
    phone, phone_err = validate_signup_phone(raw_phone)
    if phone_err:
        return _fail(phone_err)

    if profile.phone != phone:
        profile.phone = phone
        db.session.commit()

    redis_client = current_app.extensions["redis"]
    resend_secs = current_app.config["CUSTOMER_OTP_RESEND_SECONDS"]
    resend_key = f"phone_otp_resend:{customer.id}"
    if redis_client.get(resend_key):
        return _fail(f"Please wait {resend_secs} seconds before requesting another SMS code.", 429, "rate_limited")
    ok, _, _ = check_rate_limit(f"phone_otp_req:{customer.id}", limit=5, window_seconds=900)
    if not ok:
        return _fail("Too many SMS code requests. Try again in 15 minutes.", 429, "rate_limited")

    ttl = current_app.config["CUSTOMER_OTP_TTL_SECONDS"]
    code = new_otp_code(6)
    otp_key = f"phone_otp:{customer.id}"
    redis_client.set(
        otp_key,
        json.dumps({"hash": otp_hash(code, current_app.config["SECRET_KEY"]), "phone": phone, "attempts": 0}),
        ex=ttl,
    )
    redis_client.set(resend_key, "1", ex=resend_secs)

    s_code = format_salon_code(salon.id)
    try:
        sent = deliver_sms(
            to=phone,
            text=f"Your verification code is {code}. Expires in {max(1, ttl // 60)} minutes.",
            salon_name=salon.name,
            salon_code=s_code,
            include_opt_out=False,
            sms_type="transactional",
        )
    except Exception as exc:
        current_app.logger.warning("phone_otp_sms_failed", extra={"fields": {"error": str(exc)[:160]}})
        sent = False

    if not sent:
        redis_client.delete(otp_key)
        redis_client.delete(resend_key)
        _sms_code, sms_detail = get_last_sms_error()
        return _fail(
            f"Could not send the SMS verification code right now ({sms_detail or 'provider error'}).",
            502,
            "sms_send_failed",
        )

    record_audit(
        "customer.phone_otp_requested",
        salon_id=customer.salon_id,
        actor_type="customer",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"phone_masked": _mask_phone(phone)},
    )
    db.session.commit()
    return jsonify(
        {
            "status": "code_sent",
            "phone_masked": _mask_phone(phone),
            "expires_in_seconds": ttl,
            "resend_after_seconds": resend_secs,
        }
    )


@customer_auth.post("/phone/verify-code")
@rate_limit(30, 900, prefix="cust_phone_otp_ver_ip")
def phone_verify_code():
    """Verify the 6-digit SMS OTP code and record immutable customer.phone_verified audit event."""
    customer = current_customer()
    if not customer:
        err_msg = getattr(g, "customer_auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return _fail(err_msg, 403, "csrf_failed")
        return _fail(err_msg or "Authentication required", 401, "unauthorized")

    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip()
    if not code.isdigit() or len(code) != 6:
        return _fail("Enter the 6-digit verification code sent to your phone.")

    redis_client = current_app.extensions["redis"]
    otp_key = f"phone_otp:{customer.id}"
    raw_state = redis_client.get(otp_key)
    if not raw_state:
        return _fail("Code expired or not found. Please request a new SMS code.", 401, "code_expired")

    try:
        state = json.loads(raw_state)
    except (TypeError, ValueError):
        redis_client.delete(otp_key)
        return _fail("Code expired or not found. Please request a new SMS code.", 401, "code_expired")

    max_attempts = current_app.config["CUSTOMER_OTP_MAX_ATTEMPTS"]
    attempts = int(state.get("attempts", 0))
    if attempts >= max_attempts:
        redis_client.delete(otp_key)
        return _fail("Too many incorrect attempts. Please request a new SMS code.", 429, "code_locked")

    expected = otp_hash(code, current_app.config["SECRET_KEY"])
    if not constant_time_equal(str(state.get("hash", "")), expected):
        attempts += 1
        if attempts >= max_attempts:
            redis_client.delete(otp_key)
            return _fail("Too many incorrect attempts. Please request a new SMS code.", 429, "code_locked")
        state["attempts"] = attempts
        ttl_rem = redis_client.ttl(otp_key)
        redis_client.set(otp_key, json.dumps(state), ex=ttl_rem if ttl_rem and ttl_rem > 0 else 300)
        remaining = max_attempts - attempts
        return _fail(f"Incorrect code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.", 401, "invalid_code")

    profile = db.session.get(CustomerProfile, customer.id)
    verified_phone = normalize_phone(state.get("phone"))
    if not profile or not verified_phone or normalize_phone(profile.phone) != verified_phone:
        redis_client.delete(otp_key)
        return _fail("Your phone number changed. Request a new verification code.", 409, "phone_changed")

    redis_client.delete(otp_key)
    record_audit(
        "customer.phone_verified",
        salon_id=customer.salon_id,
        actor_type="customer",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"phone": verified_phone, "phone_masked": _mask_phone(verified_phone)},
    )
    db.session.commit()
    return jsonify({"status": "verified", "phone": verified_phone, "phone_verified": True})
