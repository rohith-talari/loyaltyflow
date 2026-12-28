"""Onboarding, digital member card (JSON QR + badge), staff scan, rewards, reissue, consent & opt-out."""
import uuid
from datetime import date, timedelta
from flask import Blueprint, Response, current_app, jsonify, request
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.exc import IntegrityError
from .audit import record_audit
from .db_rls import (
    find_salons_for_opt_out,
    lookup_customer_by_token_hash,
    member_code_exists,
    referral_code_exists,
    salon_exists_active,
    set_tenant_context,
    tenant_context,
)
from .extensions import db
from .idempotency import InvalidIdempotencyKeyError, read_idempotency_key
from .loyalty_service import (
    LoyaltyError,
    count_visited_referrals,
    redeem_reward_atomic,
    reissue_card_atomic,
    void_or_reverse_reward_atomic,
)
from .member_qr import (
    build_member_qr_payload,
    compute_loyalty_badge,
    generate_member_code,
    parse_member_qr_input,
    serialize_badge_shelf,
)
from .models import (
    ConsentRecord,
    Customer,
    CustomerBadge,
    CustomerProfile,
    LoyaltyProgram,
    Message,
    ReferralAward,
    Reward,
    Salon,
    StampLedger,
    Visit,
    utcnow,
)
from .qr_service import ensure_daily_qr, qr_png_data_uri
from .rate_limit import client_ip, rate_limit
from .routes import auth_guard, error, get_salon
from .security import (
    format_salon_code,
    hash_ip,
    new_referral_code,
    new_token,
    token_hash,
    verify_unsubscribe_token,
    verify_webhook_signature,
)
from .wallet import WalletConfigurationError, build_apple_pkpass, get_wallet_links

growth = Blueprint("growth", __name__, cli_group=None)

OPT_OUT_KEYWORDS = frozenset({"STOP", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "STOPALL"})


def _body() -> dict:
    return request.get_json(silent=True) or {}


def _base_url() -> str:
    return str(
        current_app.config.get("PUBLIC_CUSTOMER_BASE_URL")
        or current_app.config.get("PUBLIC_FRONTEND_BASE_URL")
        or ""
    ).strip().rstrip("/")


def _program_for(salon_id) -> LoyaltyProgram | None:
    return LoyaltyProgram.query.filter_by(salon_id=salon_id, is_active=True).first()


def _suppress_queued_messages(customer_id, reason: str, now) -> int:
    return Message.query.filter(
        Message.customer_id == customer_id,
        Message.status == "queued",
        Message.sent_at.is_(None),
    ).update(
        {"status": "suppressed", "suppressed_at": now, "suppression_reason": reason[:120]},
        synchronize_session=False,
    )


def _apply_opt_out(profile: CustomerProfile, *, source: str, reason: str, actor_staff=None, note: str | None = None) -> int:
    from .models import PushSubscription

    now = utcnow()
    profile.marketing_ok = False
    profile.sms_ok = False
    profile.push_ok = False
    profile.opted_out_at = now
    profile.opt_out_reason = reason[:160]
    PushSubscription.query.filter_by(
        salon_id=profile.salon_id,
        customer_id=profile.customer_id,
        is_active=True,
    ).update(
        {"is_active": False, "deactivated_at": now, "deactivated_reason": reason[:64]},
        synchronize_session=False,
    )
    suppressed = _suppress_queued_messages(profile.customer_id, reason, now)
    db.session.add(
        ConsentRecord(
            salon_id=profile.salon_id,
            customer_id=profile.customer_id,
            channel="email",
            purpose="marketing",
            action="opt_out",
            source=source,
            policy_version=profile.privacy_version,
            note=note or reason,
            ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
            user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
            created_at=now,
        )
    )
    record_audit(
        "customer.opted_out",
        salon_id=profile.salon_id,
        actor_staff_id=actor_staff.id if actor_staff else None,
        actor_type="staff" if actor_staff else ("webhook" if source == "webhook_stop" else "customer"),
        entity_type="customer",
        entity_id=profile.customer_id,
        metadata={"source": source, "reason": reason, "suppressed_messages": suppressed},
    )
    return suppressed


def _lookup_customer_by_token(raw_token: str) -> Customer | None:
    parsed = parse_member_qr_input(raw_token)
    if not parsed.token:
        return None
    hit = lookup_customer_by_token_hash(token_hash(parsed.token))
    if not hit:
        return None
    set_tenant_context(hit["salon_id"])
    customer = db.session.get(Customer, hit["customer_id"])
    if not customer or not customer.is_active:
        return None
    if parsed.salon_id and parsed.salon_id != str(customer.salon_id):
        return None
    if parsed.customer_id and parsed.customer_id != str(customer.id):
        return None
    if parsed.member_code and parsed.member_code != customer.member_code:
        return None
    return customer


def _unique_member_code(salon_name: str) -> str:
    code = generate_member_code(salon_name)
    while member_code_exists(code):
        code = generate_member_code(salon_name)
    return code


@growth.post("/api/salons/<salon_id>/join")
@rate_limit(20, 300, prefix="join")
def join(salon_id):
    return error(
        "Direct unverified join is disabled. Please sign up with your email verification code.",
        410,
        "legacy_join_disabled",
    )


@growth.post("/api/card")
def card():
    raw_input = str(_body().get("token", "")).strip()
    parsed = parse_member_qr_input(raw_input)
    raw_token = parsed.token or ""
    customer = _lookup_customer_by_token(raw_input)
    if not customer:
        return error("Card not found or has been reissued", 404)
    salon = db.session.get(Salon, customer.salon_id)
    program = _program_for(customer.salon_id)
    profile = db.session.get(CustomerProfile, customer.id)
    now = utcnow()

    active_rewards = (
        Reward.query.filter(
            Reward.customer_id == customer.id,
            Reward.status == "available",
            Reward.expires_at > now,
        )
        .order_by(Reward.expires_at.asc())
        .all()
    )
    last_stamped_visit = (
        Visit.query.filter(Visit.customer_id == customer.id, Visit.status == "stamped")
        .order_by(Visit.stamped_at.desc())
        .first()
    )
    latest_visit = (
        Visit.query.filter(Visit.customer_id == customer.id)
        .order_by(Visit.stamped_at.desc())
        .first()
    )
    next_eligible_at = None
    if last_stamped_visit and last_stamped_visit.stamped_at and salon.cooldown_hours > 0:
        candidate = last_stamped_visit.stamped_at + timedelta(hours=salon.cooldown_hours)
        if candidate > now:
            next_eligible_at = candidate.isoformat()

    history_rows = (
        StampLedger.query.filter_by(customer_id=customer.id)
        .order_by(StampLedger.created_at.desc())
        .limit(25)
        .all()
    )
    referral_count = count_visited_referrals(salon.id, customer.id)
    wallet = get_wallet_links(salon, customer, program, raw_token)
    earned_badges = (
        CustomerBadge.query.filter_by(customer_id=customer.id)
        .order_by(CustomerBadge.unlocked_at.asc())
        .all()
    )
    badge_shelf = serialize_badge_shelf(
        earned_rows=earned_badges,
        lifetime_stamps=customer.lifetime_stamps,
        referral_count=referral_count,
    )
    badge_info = compute_loyalty_badge(
        lifetime_stamps=customer.lifetime_stamps,
        stamps_balance=customer.stamps_balance,
        stamps_required=program.stamps_required,
        available_rewards_count=len(active_rewards),
        earned_badges=[b.badge for b in earned_badges],
    )
    qr_payload = build_member_qr_payload(
        salon_id=salon.id,
        customer_id=customer.id,
        member_code=customer.member_code,
        token=raw_token,
    )
    from .google_review import resolve_customer_review_info

    review_info = resolve_customer_review_info(salon, customer_id=customer.id)

    return jsonify(
        {
            "customer_id": str(customer.id),
            "member_code": customer.member_code,
            "salon_id": str(salon.id),
            "salon_code": format_salon_code(salon.id),
            "salon": salon.name,
            "google_review_url": review_info["google_review_url"],
            "google_review_direct": review_info["google_review_direct"],
            "google_review_status": review_info["google_review_status"],
            "google_review_supported": review_info["google_review_supported"],
            "google_review_stamps_awarded": review_info["google_review_stamps_awarded"],
            "timezone": salon.timezone,
            "name": customer.display_name,
            "stamps": customer.stamps_balance,
            "lifetime_stamps": customer.lifetime_stamps,
            "required": program.stamps_required,
            "reward": program.reward_name,
            "reward_validity_days": program.reward_validity_days,
            "referral_bonus_stamps": program.referral_bonus_stamps,
            "loyalty_badge": badge_info["tier"],
            "loyalty_badge_tier": badge_info["tier"],
            "badge_display": badge_info["display"],
            "reward_ready": badge_info["reward_ready"],
            "next_badge": badge_info["next_badge"],
            "stamps_to_next_badge": badge_info["stamps_to_next_badge"],
            "badge_progress_pct": badge_shelf["progress_pct"],
            "badges": badge_shelf["badges"],
            "latest_visit_status": latest_visit.status if latest_visit else None,
            "cooldown_hours": salon.cooldown_hours,
            "next_eligible_at": next_eligible_at,
            "token_version": customer.token_version,
            "qr_payload": qr_payload,
            "qr": qr_png_data_uri(qr_payload),
            "rewards": [
                {
                    "id": str(r.id),
                    "reward_name": r.reward_name,
                    "redemption_code": r.redemption_code,
                    "qr": qr_png_data_uri(r.redemption_code),
                    "expires_at": r.expires_at.isoformat(),
                    "source_type": r.source_type,
                }
                for r in active_rewards
            ],
            "history": [
                {
                    "id": str(h.id),
                    "entry_type": h.entry_type,
                    "delta": h.delta,
                    "balance_after": h.balance_after,
                    "created_at": h.created_at.isoformat(),
                }
                for h in history_rows
            ],
            "referral_code": profile.referral_code if profile else None,
            "referral_url": f"{_base_url()}/join?salon={salon.id}&ref={profile.referral_code}" if (profile and profile.referral_code) else None,
            "referral_count": referral_count,
            "referrals_per_badge": badge_shelf["referrals_per_badge"],
            "referrals_to_next_badge": badge_shelf["referrals_to_next_badge"],
            "marketing_ok": bool(profile.marketing_ok and profile.opted_out_at is None) if profile else False,
            "opted_out_at": profile.opted_out_at.isoformat() if (profile and profile.opted_out_at) else None,
            "google_wallet_url": wallet["google_wallet_url"],
            "apple_wallet_url": wallet["apple_wallet_url"],
            "wallet": wallet,
        }
    )


@growth.post("/api/card/preferences")
@rate_limit(20, 300, prefix="card_prefs")
def card_preferences():
    data = _body()
    customer = _lookup_customer_by_token(data.get("token", ""))
    if not customer:
        return error("Card not found or has been reissued", 404)
    profile = db.session.get(CustomerProfile, customer.id)
    if not profile:
        return error("Customer profile not found", 404)
    if "marketing_ok" not in data or type(data["marketing_ok"]) is not bool:
        return error("marketing_ok boolean is required")

    if data["marketing_ok"]:
        now = utcnow()
        profile.marketing_ok = True
        profile.opted_out_at = None
        profile.opt_out_reason = None
        db.session.add(
            ConsentRecord(
                salon_id=profile.salon_id,
                customer_id=customer.id,
                channel="email",
                purpose="marketing",
                action="opt_in",
                source="card_self_service",
                policy_version=profile.privacy_version,
                ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
                user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
                created_at=now,
            )
        )
        record_audit(
            "customer.opted_in",
            salon_id=profile.salon_id,
            actor_type="customer",
            entity_type="customer",
            entity_id=customer.id,
            metadata={"source": "card_self_service", "member_code": customer.member_code},
        )
        suppressed = 0
    else:
        suppressed = _apply_opt_out(profile, source="card_self_service", reason="customer_self_opt_out")

    db.session.commit()
    return jsonify(
        {
            "marketing_ok": profile.marketing_ok,
            "opted_out_at": profile.opted_out_at.isoformat() if profile.opted_out_at else None,
            "suppressed_messages": suppressed,
        }
    )


@growth.post("/api/card/reissue")
@rate_limit(10, 300, prefix="card_reissue")
def card_reissue_self():
    data = _body()
    customer = _lookup_customer_by_token(data.get("token", ""))
    if not customer:
        return error("Card not found or already revoked", 404)
    reason = str(data.get("reason", "customer_requested_reissue")).strip()[:160]
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    try:
        body, status = reissue_card_atomic(
            customer_id=customer.id,
            salon_id=customer.salon_id,
            reason=reason,
            actor_type="customer",
            idempotency_key=idem_key,
        )
        body["card_url"] = f"{_base_url()}/card#{body['token']}"
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code)


@growth.post("/api/card/apple-pass")
def card_apple_pass():
    raw_input = str(_body().get("token", "")).strip()
    parsed = parse_member_qr_input(raw_input)
    customer = _lookup_customer_by_token(raw_input)
    if not customer or not parsed.token:
        return error("Card not found", 404)
    salon = db.session.get(Salon, customer.salon_id)
    program = _program_for(customer.salon_id)
    try:
        pkpass = build_apple_pkpass(salon, customer, program, parsed.token)
    except WalletConfigurationError as exc:
        return error(str(exc), 503, "wallet_not_configured")
    if not pkpass:
        return error("Apple Wallet passes are disabled on this server", 404, "wallet_disabled")
    return Response(
        pkpass,
        mimetype="application/vnd.apple.pkpass",
        headers={"Content-Disposition": 'attachment; filename="loyaltyflow.pkpass"'},
    )


@growth.post("/api/salons/<salon_id>/rewards/<uuid:reward_id>/redeem")
def redeem(salon_id, reward_id):
    staff, err = auth_guard(salon_id)
    if err:
        return err
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    try:
        body, status = redeem_reward_atomic(
            salon_id=uuid.UUID(str(salon_id)),
            staff=staff,
            reward_id=reward_id,
            idempotency_key=idem_key,
        )
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code)


@growth.post("/api/salons/<salon_id>/rewards/redeem-by-code")
def redeem_by_code(salon_id):
    staff, err = auth_guard(salon_id)
    if err:
        return err
    code = str(_body().get("redemption_code", "")).strip().upper()
    if not code:
        return error("redemption_code is required")
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    try:
        body, status = redeem_reward_atomic(
            salon_id=uuid.UUID(str(salon_id)),
            staff=staff,
            redemption_code=code,
            idempotency_key=idem_key,
        )
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code)


@growth.post("/api/salons/<salon_id>/rewards/<uuid:reward_id>/void")
def void_reward(salon_id, reward_id):
    staff, err = auth_guard(salon_id)
    if err:
        return err
    data = _body()
    reason = str(data.get("reason", "")).strip()
    restore = data.get("restore") is True
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    try:
        body, status = void_or_reverse_reward_atomic(
            salon_id=uuid.UUID(str(salon_id)),
            staff=staff,
            reward_id=reward_id,
            reason=reason,
            restore=restore,
            idempotency_key=idem_key,
        )
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code)


@growth.get("/api/salons/<salon_id>/customers/verify")
def verify_customer_by_member_code(salon_id):
    """Verify a customer at this salon using their unique numeric member ID (digits 0-9) or legacy CUST- code."""
    import re

    _, err = auth_guard(salon_id)
    if err:
        return err
    raw_code = str(request.args.get("code") or request.args.get("member_code") or "").strip().upper()
    cleaned = re.sub(r"\s+", "", raw_code)
    if not re.match(r"^(?:\d{6,12}|CUST-[A-Z0-9]{2,8}-[A-Z0-9]{4,10})$", cleaned):
        return error("Enter a valid numeric customer ID (digits 0-9).", 400, "invalid_member_code")

    sid = uuid.UUID(str(salon_id))
    row = (
        db.session.query(Customer, CustomerProfile)
        .outerjoin(CustomerProfile, CustomerProfile.customer_id == Customer.id)
        .filter(Customer.salon_id == sid, Customer.member_code == cleaned, Customer.is_active.is_(True))
        .first()
    )
    if not row:
        return error("No active member found with that ID in your salon.", 404, "member_not_found")

    c, p = row
    now = utcnow()
    program = _program_for(sid)
    stamps_req = program.stamps_required if program else 8
    avail = int(
        db.session.execute(
            select(func.count(Reward.id)).where(
                Reward.customer_id == c.id,
                Reward.salon_id == sid,
                Reward.status == "available",
                Reward.expires_at > now,
            )
        ).scalar_one()
        or 0
    )
    earned_badges = {
        b.badge
        for b in CustomerBadge.query.filter_by(customer_id=c.id, salon_id=sid).all()
    }
    badge_info = compute_loyalty_badge(
        lifetime_stamps=c.lifetime_stamps,
        stamps_balance=c.stamps_balance,
        stamps_required=stamps_req,
        available_rewards_count=avail,
        earned_badges=earned_badges,
    )
    lv = (
        Visit.query.filter_by(customer_id=c.id, salon_id=sid)
        .order_by(Visit.stamped_at.desc())
        .first()
    )
    return jsonify(
        {
            "verified": True,
            "customer": {
                "id": str(c.id),
                "member_code": c.member_code,
                "name": c.display_name,
                "email": p.email if p else None,
                "email_verified": bool(p and p.email_verified_at),
                "phone": p.phone if p else None,
                "stamps": c.stamps_balance,
                "stamps_required": stamps_req,
                "lifetime_stamps": c.lifetime_stamps,
                "loyalty_badge": badge_info["tier"],
                "badge_display": badge_info["display"],
                "reward_ready": badge_info["reward_ready"],
                "available_rewards": avail,
                "latest_visit_status": lv.status if lv else "new",
                "latest_visit_at": lv.stamped_at.isoformat() if (lv and lv.stamped_at) else None,
                "created_at": c.created_at.isoformat(),
            },
        }
    )


@growth.get("/api/salons/<salon_id>/customers")
def list_customers(salon_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    sid = uuid.UUID(str(salon_id))
    now = utcnow()
    program = _program_for(sid)
    stamps_req = program.stamps_required if program else 8
    q_text = request.args.get("q", "").strip().lower()
    query = (
        db.session.query(Customer, CustomerProfile)
        .outerjoin(CustomerProfile, CustomerProfile.customer_id == Customer.id)
        .filter(Customer.salon_id == sid)
    )
    if q_text:
        pattern = f"%{q_text}%"
        query = query.filter(
            or_(
                func.lower(Customer.display_name).like(pattern),
                func.lower(Customer.member_code).like(pattern),
                func.lower(cast(Customer.id, String)).like(pattern),
                func.lower(CustomerProfile.email).like(pattern),
                CustomerProfile.phone.like(pattern),
            )
        )
    rows = query.order_by(Customer.created_at.desc()).limit(50).all()
    cids = [c.id for c, _ in rows]
    avail_map: dict = {}
    latest_visit_map: dict = {}
    if cids:
        avail_rows = db.session.execute(
            select(Reward.customer_id, func.count(Reward.id))
            .where(Reward.customer_id.in_(cids), Reward.status == "available", Reward.expires_at > now)
            .group_by(Reward.customer_id)
        ).all()
        avail_map = {cid: int(cnt) for cid, cnt in avail_rows}

        for v in (
            Visit.query.filter(Visit.customer_id.in_(cids), Visit.salon_id == sid)
            .order_by(Visit.stamped_at.desc())
            .all()
        ):
            if v.customer_id not in latest_visit_map:
                latest_visit_map[v.customer_id] = (v.status, v.stamped_at.isoformat())

    earned_badge_map: dict = {}
    if cids:
        for cb in CustomerBadge.query.filter(CustomerBadge.customer_id.in_(cids), CustomerBadge.salon_id == sid).all():
            earned_badge_map.setdefault(cb.customer_id, set()).add(cb.badge)

    items = []
    for c, p in rows:
        avail = avail_map.get(c.id, 0)
        badge_info = compute_loyalty_badge(
            lifetime_stamps=c.lifetime_stamps,
            stamps_balance=c.stamps_balance,
            stamps_required=stamps_req,
            available_rewards_count=avail,
            earned_badges=earned_badge_map.get(c.id),
        )
        lv = latest_visit_map.get(c.id)
        items.append(
            {
                "id": str(c.id),
                "member_code": c.member_code,
                "name": c.display_name,
                "email": p.email if p else None,
                "phone": p.phone if p else None,
                "stamps": c.stamps_balance,
                "stamps_required": stamps_req,
                "lifetime_stamps": c.lifetime_stamps,
                "loyalty_badge": badge_info["tier"],
                "badge_display": badge_info["display"],
                "reward_ready": badge_info["reward_ready"],
                "available_rewards": avail,
                "latest_visit_status": lv[0] if lv else "new",
                "latest_visit_at": lv[1] if lv else None,
                "token_version": c.token_version,
                "marketing_ok": bool(p.marketing_ok and p.opted_out_at is None) if p else False,
                "opted_out_at": p.opted_out_at.isoformat() if (p and p.opted_out_at) else None,
                "created_at": c.created_at.isoformat(),
            }
        )
    return jsonify({"items": items})


@growth.post("/api/salons/<salon_id>/customers/<uuid:customer_id>/reissue")
def reissue_customer_card(salon_id, customer_id):
    staff, err = auth_guard(salon_id)
    if err:
        return err
    reason = str(_body().get("reason", "staff_reissue")).strip()[:160]
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    try:
        body, status = reissue_card_atomic(
            customer_id=customer_id,
            salon_id=uuid.UUID(str(salon_id)),
            reason=reason,
            actor_staff=staff,
            actor_type="staff",
            idempotency_key=idem_key,
        )
        body["card_url"] = f"{_base_url()}/card#{body['token']}"
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code)


@growth.post("/api/salons/<salon_id>/customers/<uuid:customer_id>/opt-out")
def manual_opt_out(salon_id, customer_id):
    staff, err = auth_guard(salon_id)
    if err:
        return err
    sid = uuid.UUID(str(salon_id))
    profile = CustomerProfile.query.filter_by(customer_id=customer_id, salon_id=sid).first()
    if not profile:
        return error("Customer not found", 404)
    reason = str(_body().get("reason", "manual_stop_request")).strip()[:160] or "manual_stop_request"
    suppressed = _apply_opt_out(profile, source="staff_dashboard", reason=reason, actor_staff=staff)
    db.session.commit()
    return jsonify({"status": "opted_out", "suppressed_messages": suppressed})


@growth.get("/api/salons/<salon_id>/overview")
def overview(salon_id):
    staff, err = auth_guard(salon_id)
    if err:
        return err
    sid = uuid.UUID(str(salon_id))
    salon = db.session.get(Salon, sid)
    program = _program_for(sid)
    now = utcnow()
    month = now - timedelta(days=30)
    visits = Visit.query.filter(Visit.salon_id == sid, Visit.status == "stamped", Visit.stamped_at >= month)
    repeat = visits.with_entities(Visit.customer_id).group_by(Visit.customer_id).having(func.count() > 1).count()

    available_rewards = (
        db.session.query(Reward, Customer)
        .join(Customer, Customer.id == Reward.customer_id)
        .filter(Reward.salon_id == sid, Reward.status == "available", Reward.expires_at > now)
        .order_by(Reward.expires_at.asc())
        .limit(50)
        .all()
    )
    recent_redeemed = (
        db.session.query(Reward, Customer)
        .join(Customer, Customer.id == Reward.customer_id)
        .filter(Reward.salon_id == sid, Reward.status == "redeemed")
        .order_by(Reward.redeemed_at.desc())
        .limit(20)
        .all()
    )
    boss = staff.role in ("owner", "manager", "platform_admin")
    messages = (
        Message.query.filter_by(salon_id=sid).order_by(Message.created_at.desc()).limit(20).all() if boss else []
    )
    return jsonify(
        {
            "salon": {
                "id": str(salon.id),
                "name": salon.name,
                "timezone": salon.timezone,
                "cooldown_hours": salon.cooldown_hours,
                "geofence_radius_meters": salon.geofence_radius_meters,
                "location_configured": salon.latitude is not None and salon.longitude is not None,
                "stamps_required": program.stamps_required if program else 8,
                "reward_name": program.reward_name if program else "Free service",
            },
            "members": Customer.query.filter_by(salon_id=sid).count() if boss else None,
            "visits": visits.count() if boss else None,
            "repeat": repeat if boss else None,
            "rewards": [
                {
                    "id": str(r.id),
                    "customer_id": str(c.id),
                    "member_code": c.member_code,
                    "loyalty_badge": c.loyalty_badge,
                    "name": c.display_name,
                    "reward": r.reward_name,
                    "redemption_code": r.redemption_code,
                    "expires_at": r.expires_at.isoformat(),
                }
                for r, c in available_rewards
            ],
            "recent_redeemed": [
                {
                    "id": str(r.id),
                    "customer_id": str(c.id),
                    "member_code": c.member_code,
                    "loyalty_badge": c.loyalty_badge,
                    "name": c.display_name,
                    "reward": r.reward_name,
                    "redemption_code": r.redemption_code,
                    "redeemed_at": r.redeemed_at.isoformat() if r.redeemed_at else None,
                    "expires_at": r.expires_at.isoformat(),
                }
                for r, c in recent_redeemed
            ],
            "messages": [
                {
                    "id": str(m.id),
                    "kind": m.kind,
                    "status": m.status,
                    "text": m.text,
                    "sent": bool(m.sent_at),
                    "suppressed": m.status == "suppressed",
                }
                for m in messages
            ],
        }
    )


@growth.route("/api/unsubscribe", methods=["GET", "POST"])
def unsubscribe():
    token = request.args.get("token", "") or str(_body().get("token", "")).strip()
    data = verify_unsubscribe_token(current_app.config["SECRET_KEY"], token)
    if not data:
        return error("Invalid or expired unsubscribe link", 400)
    try:
        customer_id = uuid.UUID(data["cid"])
        salon_id = uuid.UUID(data["sid"])
    except ValueError:
        return error("Invalid unsubscribe token payload", 400)

    set_tenant_context(salon_id)
    profile = CustomerProfile.query.filter_by(customer_id=customer_id, salon_id=salon_id).first()
    if not profile:
        return error("Subscription record not found", 404)
    suppressed = _apply_opt_out(profile, source="unsubscribe_link", reason="email_unsubscribe_link")
    db.session.commit()
    if request.method == "GET":
        return Response(
            "<html><body style='font-family:Inter,system-ui,sans-serif;background:#080808;color:#ffffff;padding:48px;text-align:center'>"
            "<h1 style='letter-spacing:0.04em;text-transform:uppercase'>You are unsubscribed</h1>"
            "<p style='color:#a3a3a3'>You will no longer receive promotional emails from this salon.</p>"
            "</body></html>",
            mimetype="text/html",
        )
    return jsonify({"status": "unsubscribed", "suppressed_messages": suppressed})


@growth.post("/api/webhooks/opt-out")
def opt_out_webhook():
    """HMAC-SHA256 verified inbound STOP / UNSUBSCRIBE webhook (supports email or phone)."""
    secret = current_app.config.get("OPT_OUT_WEBHOOK_SECRET", "")
    if not secret:
        return error("Opt-out webhook secret is not configured", 503, "webhook_unconfigured")
    raw_body = request.get_data(cache=True)
    sig_header = request.headers.get("X-LoyaltyFlow-Signature") or request.headers.get("X-Signature-256")
    if not verify_webhook_signature(secret, raw_body, sig_header):
        return error("Invalid webhook signature", 401, "invalid_signature")

    data = _body()
    keyword = str(data.get("body") or data.get("keyword") or data.get("message") or "").strip().upper()
    first_word = keyword.split()[0] if keyword else ""
    if first_word not in OPT_OUT_KEYWORDS:
        return jsonify({"status": "ignored", "reason": "not_opt_out_keyword"}), 200

    email = str(data.get("email") or "").strip().lower()
    phone = str(data.get("phone") or "").strip()
    salon_id_raw = data.get("salon_id")
    if not email and not phone:
        return error("email or phone is required", 400)

    target_salons: list[uuid.UUID]
    if salon_id_raw:
        try:
            target_salons = [uuid.UUID(str(salon_id_raw))]
        except ValueError:
            return error("Invalid salon_id", 400)
    else:
        target_salons = find_salons_for_opt_out(email=email, phone=phone)

    matched_profiles = 0
    total_suppressed = 0
    for sid in target_salons:
        with tenant_context(sid):
            query = CustomerProfile.query.filter(CustomerProfile.salon_id == sid)
            if email:
                query = query.filter(CustomerProfile.email == email)
            else:
                query = query.filter(CustomerProfile.phone == phone)
            profiles = query.all()
            matched_profiles += len(profiles)
            for profile in profiles:
                total_suppressed += _apply_opt_out(
                    profile,
                    source="webhook_stop",
                    reason=f"webhook:{first_word}",
                    note=keyword[:200],
                )
            if profiles:
                db.session.commit()
    return jsonify({"status": "processed", "matched_profiles": matched_profiles, "suppressed_messages": total_suppressed})


# ---------- Authenticated Customer Self-Service Routes (lfc_* cookies / customer JWT) ----------

def _customer_guard():
    from flask import g
    from .customer_auth import current_customer

    customer = current_customer()
    if not customer:
        err_msg = getattr(g, "customer_auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return None, error(err_msg, 403, "csrf_failed")
        return None, error(err_msg or "Customer authentication required", 401, "unauthorized")
    return customer, None


@growth.get("/api/customer/my-salons")
def customer_my_salons():
    """List ONLY salons the authenticated email account has joined (backed by RLS lf_my_salons())."""
    from flask import g
    from .customer_auth import current_account
    from .db_rls import my_salons_rows

    account = current_account()
    if not account:
        err_msg = getattr(g, "customer_auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return error(err_msg, 403, "csrf_failed")
        return error(err_msg or "Customer authentication required", 401, "unauthorized")
    active_sid = getattr(g, "current_salon_id_claim", None)
    rows = my_salons_rows(account.id)
    return jsonify(
        {
            "account_id": str(account.id),
            "email": account.email,
            "active_salon_id": active_sid,
            "salons": [
                {
                    "salon_id": str(r["salon_id"]),
                    "salon_code": format_salon_code(r["salon_id"]),
                    "salon_name": r["salon_name"],
                    "salon_timezone": r["salon_timezone"],
                    "customer_id": str(r["customer_id"]),
                    "member_code": r["member_code"],
                    "stamps_balance": int(r["stamps_balance"]),
                    "lifetime_stamps": int(r["lifetime_stamps"]),
                    "loyalty_badge": r["loyalty_badge"],
                }
                for r in rows
            ],
        }
    )


@growth.get("/api/customer/card")
def customer_card_me():
    customer, err = _customer_guard()
    if err:
        return err
    salon = db.session.get(Salon, customer.salon_id)
    program = _program_for(customer.salon_id)
    profile = db.session.get(CustomerProfile, customer.id)
    now = utcnow()
    active_rewards = (
        Reward.query.filter(
            Reward.customer_id == customer.id,
            Reward.status == "available",
            Reward.expires_at > now,
        )
        .order_by(Reward.expires_at.asc())
        .all()
    )
    earned_badges = (
        CustomerBadge.query.filter_by(customer_id=customer.id)
        .order_by(CustomerBadge.unlocked_at.asc())
        .all()
    )
    referral_count = count_visited_referrals(salon.id, customer.id)
    badge_shelf = serialize_badge_shelf(
        earned_rows=earned_badges,
        lifetime_stamps=customer.lifetime_stamps,
        referral_count=referral_count,
    )
    badge_info = compute_loyalty_badge(
        lifetime_stamps=customer.lifetime_stamps,
        stamps_balance=customer.stamps_balance,
        stamps_required=program.stamps_required if program else 8,
        available_rewards_count=len(active_rewards),
        earned_badges=[b.badge for b in earned_badges],
    )
    last_visit = (
        Visit.query.filter(Visit.customer_id == customer.id, Visit.status == "stamped")
        .order_by(Visit.stamped_at.desc())
        .first()
    )
    next_eligible_at = None
    if last_visit and salon.cooldown_hours > 0:
        cand = last_visit.stamped_at + timedelta(hours=salon.cooldown_hours)
        if cand > now:
            next_eligible_at = cand.isoformat()

    history_rows = (
        StampLedger.query.filter_by(customer_id=customer.id)
        .order_by(StampLedger.created_at.desc())
        .limit(25)
        .all()
    )
    from .customer_auth import is_phone_verified_for_customer
    from .google_review import resolve_customer_review_info
    from .models import CustomerInboxItem, SalonService, SalonUpdate
    from .sms import sms_provider_status
    from .web_push import vapid_status

    review_info = resolve_customer_review_info(salon, customer_id=customer.id)
    unread_updates_count = int(
        db.session.query(func.count(CustomerInboxItem.id))
        .filter(
            CustomerInboxItem.salon_id == salon.id,
            CustomerInboxItem.customer_id == customer.id,
            CustomerInboxItem.read_at.is_(None),
        )
        .scalar()
        or 0
    )
    push_cfg = vapid_status(current_app.config)

    public_updates = (
        SalonUpdate.query.filter_by(salon_id=salon.id, is_public=True)
        .order_by(SalonUpdate.created_at.desc())
        .limit(3)
        .all()
    )
    service_options = (
        SalonService.query.filter_by(salon_id=salon.id, is_active=True)
        .order_by(SalonService.category.asc(), SalonService.sort_order.asc(), SalonService.name.asc())
        .all()
    )
    return jsonify(
        {
            "customer_id": str(customer.id),
            "member_code": customer.member_code,
            "salon_id": str(salon.id),
            "salon_code": format_salon_code(salon.id),
            "salon": salon.name,
            "google_review_url": review_info["google_review_url"],
            "google_review_direct": review_info["google_review_direct"],
            "google_review_status": review_info["google_review_status"],
            "google_review_supported": review_info["google_review_supported"],
            "google_review_stamps_awarded": review_info["google_review_stamps_awarded"],
            "timezone": salon.timezone,
            "name": customer.display_name,
            "email": profile.email if profile else None,
            "email_verified": bool(profile and profile.email_verified_at),
            "phone": profile.phone if profile else None,
            "phone_verified": is_phone_verified_for_customer(
                customer.salon_id,
                customer.id,
                profile.phone if profile else None,
            ),
            "sms_verification_available": bool(sms_provider_status()["configured"]),
            "birthday": profile.birthday.isoformat() if (profile and profile.birthday) else None,
            "stamps": customer.stamps_balance,
            "lifetime_stamps": customer.lifetime_stamps,
            "required": program.stamps_required if program else 8,
            "reward": program.reward_name if program else "Free service",
            "reward_validity_days": program.reward_validity_days if program else 30,
            "referral_bonus_stamps": program.referral_bonus_stamps if program else 1,
            "loyalty_badge": badge_info["tier"],
            "badge_display": badge_info["display"],
            "reward_ready": badge_info["reward_ready"],
            "badges": badge_shelf["badges"],
            "next_badge": badge_shelf["next_badge"],
            "next_badge_threshold": badge_shelf["next_badge_threshold"],
            "stamps_to_next_badge": badge_shelf["stamps_to_next_badge"],
            "badge_progress_pct": badge_shelf["progress_pct"],
            "cooldown_hours": salon.cooldown_hours,
            "next_eligible_at": next_eligible_at,
            "rewards": [
                {
                    "id": str(r.id),
                    "reward_name": r.reward_name,
                    "redemption_code": r.redemption_code,
                    "qr": qr_png_data_uri(r.redemption_code),
                    "expires_at": r.expires_at.isoformat(),
                    "source_type": r.source_type,
                    "status": r.status,
                }
                for r in active_rewards
            ],
            "history": [
                {
                    "id": str(h.id),
                    "entry_type": h.entry_type,
                    "delta": h.delta,
                    "balance_after": h.balance_after,
                    "created_at": h.created_at.isoformat(),
                }
                for h in history_rows
            ],
            "referral_code": profile.referral_code if profile else None,
            "referral_code_disabled": bool(profile.referral_code_disabled) if profile else False,
            "referrals_enabled": bool(program.referrals_enabled) if program else True,
            "referral_url": f"{_base_url()}/join?salon={salon.id}&ref={profile.referral_code}"
            if (
                profile
                and profile.referral_code
                and not profile.referral_code_disabled
                and (program is None or program.referrals_enabled)
            )
            else None,
            "referral_count": referral_count,
            "referrals_per_badge": badge_shelf["referrals_per_badge"],
            "referrals_to_next_badge": badge_shelf["referrals_to_next_badge"],
            "marketing_ok": bool(profile.marketing_ok and profile.opted_out_at is None) if profile else False,
            "sms_ok": bool(profile.sms_ok and profile.opted_out_at is None) if profile else False,
            "push_ok": bool(profile and profile.push_ok and profile.opted_out_at is None),
            "push_configured": bool(push_cfg["configured"]),
            "unread_updates_count": unread_updates_count,
            "preferred_service_id": str(profile.preferred_service_id) if (profile and profile.preferred_service_id) else None,
            "services": [
                {"id": str(s.id), "name": s.name, "reminder_days": s.reminder_days}
                for s in service_options
            ],
            "public_updates": [
                {"id": str(u.id), "title": u.title, "body": u.body, "created_at": u.created_at.isoformat()}
                for u in public_updates
            ],
            "opted_out_at": profile.opted_out_at.isoformat() if (profile and profile.opted_out_at) else None,
        }
    )


@growth.get("/api/customer/badges")
def customer_badges_me():
    customer, err = _customer_guard()
    if err:
        return err
    from .google_review import resolve_customer_review_info

    salon = db.session.get(Salon, customer.salon_id)
    review_info = resolve_customer_review_info(salon, customer_id=customer.id)
    earned = (
        CustomerBadge.query.filter_by(customer_id=customer.id)
        .order_by(CustomerBadge.unlocked_at.asc())
        .all()
    )
    ref_count = count_visited_referrals(customer.salon_id, customer.id)
    payload = serialize_badge_shelf(
        earned_rows=earned,
        lifetime_stamps=customer.lifetime_stamps,
        referral_count=ref_count,
    )
    payload["salon_id"] = str(salon.id) if salon else str(customer.salon_id)
    payload["salon"] = salon.name if salon else None
    payload["google_review_url"] = review_info["google_review_url"]
    payload["google_review_direct"] = review_info["google_review_direct"]
    payload["google_review_status"] = review_info["google_review_status"]
    payload["google_review_supported"] = review_info["google_review_supported"]
    payload["google_review_stamps_awarded"] = review_info["google_review_stamps_awarded"]
    return jsonify(payload)


@growth.post("/api/customer/reviews/click")
def customer_click_google_review():
    """Record that a customer tapped 'Review us on Google' (click only; never claims a review was posted)."""
    customer, err = _customer_guard()
    if err:
        return err
    from .google_review import record_google_review_click

    data = request.get_json(silent=True) or {}
    rec, err_msg, status = record_google_review_click(
        salon_id=customer.salon_id,
        customer_id=customer.id,
        visit_id=data.get("visit_id"),
    )
    if err_msg:
        return error(err_msg, status)
    return jsonify(rec), status


@growth.post("/api/customer/reviews/claim")
def customer_claim_google_review():
    customer, err = _customer_guard()
    if err:
        return err
    from .google_review import submit_google_review_claim

    data = request.get_json(silent=True) or {}
    rec, err_msg, status = submit_google_review_claim(
        salon_id=customer.salon_id,
        customer_id=customer.id,
        reviewer_name=data.get("reviewer_name", ""),
    )
    if err_msg:
        return error(err_msg, status, "review_rewards_disabled")
    return jsonify(rec), status


@growth.get("/api/salons/<salon_id>/reviews")
def owner_list_google_reviews(salon_id):
    from .auth import require_staff
    from .google_review import count_salon_review_clicks, has_google_review_clicks_table

    staff = require_staff(salon_id)
    if not staff:
        return error("Not authorised", 401)
    sid = uuid.UUID(salon_id)
    return jsonify(
        {
            "supported": has_google_review_clicks_table(),
            "incentives_enabled": False,
            "click_count": count_salon_review_clicks(sid),
            "items": [],
        }
    )


@growth.post("/api/salons/<salon_id>/reviews/<uuid:review_id>/approve")
def owner_approve_google_review(salon_id, review_id):
    from .auth import require_staff
    from .google_review import decide_google_review_claim

    staff = require_staff(salon_id, "owner", "manager")
    if not staff:
        return error("Only owners and managers can manage review settings", 403)
    res, err_msg, status = decide_google_review_claim(
        salon_id=uuid.UUID(salon_id),
        review_id=review_id,
        staff_id=staff.id,
        approve=True,
    )
    if err_msg:
        return error(err_msg, status, "review_rewards_disabled")
    return jsonify(res), status


@growth.post("/api/salons/<salon_id>/reviews/<uuid:review_id>/reject")
def owner_reject_google_review(salon_id, review_id):
    from .auth import require_staff
    from .google_review import decide_google_review_claim

    staff = require_staff(salon_id, "owner", "manager")
    if not staff:
        return error("Only owners and managers can manage review settings", 403)
    res, err_msg, status = decide_google_review_claim(
        salon_id=uuid.UUID(salon_id),
        review_id=review_id,
        staff_id=staff.id,
        approve=False,
    )
    if err_msg:
        return error(err_msg, status, "review_rewards_disabled")
    return jsonify(res), status


@growth.get("/api/customer/rewards")
def customer_rewards_me():
    customer, err = _customer_guard()
    if err:
        return err
    rows = Reward.query.filter_by(customer_id=customer.id).order_by(Reward.created_at.desc()).limit(50).all()
    now = utcnow()
    items = []
    for r in rows:
        effective = "expired" if (r.status == "available" and r.expires_at <= now) else r.status
        items.append(
            {
                "id": str(r.id),
                "reward_name": r.reward_name,
                "redemption_code": r.redemption_code,
                "qr": qr_png_data_uri(r.redemption_code) if effective == "available" else None,
                "status": effective,
                "source_type": r.source_type,
                "expires_at": r.expires_at.isoformat(),
                "redeemed_at": r.redeemed_at.isoformat() if r.redeemed_at else None,
                "void_reason": r.void_reason,
                "created_at": r.created_at.isoformat(),
            }
        )
    return jsonify({"items": items})


@growth.get("/api/customer/history")
def customer_history_me():
    customer, err = _customer_guard()
    if err:
        return err
    rows = (
        StampLedger.query.filter_by(customer_id=customer.id)
        .order_by(StampLedger.created_at.desc())
        .limit(100)
        .all()
    )
    return jsonify(
        {
            "items": [
                {
                    "id": str(h.id),
                    "entry_type": h.entry_type,
                    "delta": h.delta,
                    "balance_after": h.balance_after,
                    "metadata": h.metadata_json,
                    "created_at": h.created_at.isoformat(),
                }
                for h in rows
            ]
        }
    )


@growth.patch("/api/customer/profile")
def customer_profile_update():
    customer, err = _customer_guard()
    if err:
        return err
    profile = db.session.get(CustomerProfile, customer.id)
    if not profile:
        return error("Customer profile not found", 404)
    data = _body()
    if "name" in data:
        name = str(data["name"]).strip()
        if not 0 < len(name) <= 160:
            return error("Name must be 1-160 characters")
        customer.display_name = name
    if "phone" in data:
        raw_phone = str(data["phone"] or "").strip()[:32]
        if not raw_phone:
            profile.phone = None
        else:
            from .customer_auth import validate_signup_phone

            norm_phone, phone_err = validate_signup_phone(raw_phone)
            if phone_err:
                return error(phone_err)
            profile.phone = norm_phone
    if "birthday" in data:
        raw_b = data["birthday"]
        if raw_b in (None, ""):
            profile.birthday = None
        else:
            from .customer_auth import validate_birthday

            dob, bday_err = validate_birthday(raw_b)
            if bday_err:
                return error(bday_err)
            profile.birthday = dob
    if "preferred_service_id" in data:
        raw_sid = data["preferred_service_id"]
        if raw_sid in (None, ""):
            profile.preferred_service_id = None
        else:
            from .models import SalonService

            try:
                svc_uuid = uuid.UUID(str(raw_sid))
            except ValueError:
                return error("Invalid preferred_service_id")
            svc = SalonService.query.filter_by(id=svc_uuid, salon_id=customer.salon_id, is_active=True).first()
            if not svc:
                return error("Selected service not found", 404)
            profile.preferred_service_id = svc.id
    db.session.commit()
    from .customer_auth import is_phone_verified_for_customer

    return jsonify(
        {
            "name": customer.display_name,
            "phone": profile.phone,
            "phone_verified": is_phone_verified_for_customer(customer.salon_id, customer.id, profile.phone),
            "birthday": profile.birthday.isoformat() if profile.birthday else None,
            "preferred_service_id": str(profile.preferred_service_id) if profile.preferred_service_id else None,
        }
    )


@growth.post("/api/customer/preferences")
@rate_limit(20, 300, prefix="cust_prefs")
def customer_preferences_me():
    customer, err = _customer_guard()
    if err:
        return err
    profile = db.session.get(CustomerProfile, customer.id)
    if not profile:
        return error("Customer profile not found", 404)
    data = _body()
    has_email = "marketing_ok" in data
    has_sms = "sms_ok" in data
    if not has_email and not has_sms:
        return error("marketing_ok or sms_ok boolean is required")
    if has_email and type(data["marketing_ok"]) is not bool:
        return error("marketing_ok boolean is required")
    if has_sms and type(data["sms_ok"]) is not bool:
        return error("sms_ok boolean is required")
    if has_sms and data["sms_ok"] and not profile.phone:
        return error("Add a phone number to your profile before turning on SMS reminders.")

    now = utcnow()
    suppressed = 0
    if has_email:
        if data["marketing_ok"]:
            profile.marketing_ok = True
            profile.opted_out_at = None
            profile.opt_out_reason = None
            db.session.add(
                ConsentRecord(
                    salon_id=profile.salon_id,
                    customer_id=customer.id,
                    channel="email",
                    purpose="marketing",
                    action="opt_in",
                    source="customer_profile",
                    policy_version=profile.privacy_version,
                    ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
                    user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
                    created_at=now,
                )
            )
        else:
            if has_sms and data["sms_ok"] is True:
                profile.marketing_ok = False
                db.session.add(
                    ConsentRecord(
                        salon_id=profile.salon_id,
                        customer_id=customer.id,
                        channel="email",
                        purpose="marketing",
                        action="opt_out",
                        source="customer_profile",
                        policy_version=profile.privacy_version,
                        ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
                        user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
                        created_at=now,
                    )
                )
            else:
                suppressed = _apply_opt_out(profile, source="customer_profile", reason="customer_self_opt_out")

    if has_sms:
        profile.sms_ok = data["sms_ok"]
        if data["sms_ok"]:
            profile.opted_out_at = None
            profile.opt_out_reason = None
        db.session.add(
            ConsentRecord(
                salon_id=profile.salon_id,
                customer_id=customer.id,
                channel="sms",
                purpose="reminders_and_updates",
                action="opt_in" if data["sms_ok"] else "opt_out",
                source="customer_profile",
                policy_version=profile.privacy_version,
                ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
                user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
                created_at=now,
            )
        )
    db.session.commit()
    return jsonify(
        {
            "marketing_ok": profile.marketing_ok,
            "sms_ok": profile.sms_ok,
            "opted_out_at": profile.opted_out_at.isoformat() if profile.opted_out_at else None,
            "suppressed_messages": suppressed,
        }
    )


@growth.post("/api/customer/reissue")
@rate_limit(10, 300, prefix="cust_reissue")
def customer_reissue_me():
    customer, err = _customer_guard()
    if err:
        return err
    reason = str(_body().get("reason", "customer_requested_reissue")).strip()[:160]
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    try:
        body, status = reissue_card_atomic(
            customer_id=customer.id,
            salon_id=customer.salon_id,
            reason=reason,
            actor_type="customer",
            idempotency_key=idem_key,
        )
        body["card_url"] = f"{current_app.config['PUBLIC_CUSTOMER_BASE_URL']}/card#{body['token']}"
        return jsonify(body), status
    except LoyaltyError as exc:
        return error(exc.message, exc.status, exc.code)
