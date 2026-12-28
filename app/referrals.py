"""Owner referral management API: settings toggle, search, disable/regenerate codes, and bonus reversal."""
import uuid
from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from .audit import record_audit
from .auth import require_staff
from .db_rls import referral_code_exists
from .extensions import db
from .loyalty_service import LoyaltyError, reverse_referral_award_atomic
from .models import Customer, CustomerProfile, LoyaltyProgram, ReferralAward, Staff, utcnow
from .security import new_referral_code

referrals = Blueprint("referrals", __name__)


def _fail(message: str, status: int = 400, code: str | None = None):
    payload = {"error": message}
    if code:
        payload["code"] = code
    return jsonify(payload), status


@referrals.get("/api/salons/<salon_id>/referrals")
def list_referrals(salon_id):
    staff = require_staff(salon_id, "owner", "manager")
    if not staff:
        return _fail("Only owners and managers can manage referrals", 403)
    sid = uuid.UUID(str(salon_id))
    program = LoyaltyProgram.query.filter_by(salon_id=sid).first()
    q = str(request.args.get("q") or "").strip().lower()

    # Load all customer profiles + customer names for this salon (RLS-scoped).
    cust_rows = (
        db.session.query(Customer, CustomerProfile)
        .join(CustomerProfile, CustomerProfile.customer_id == Customer.id)
        .filter(Customer.salon_id == sid)
        .order_by(Customer.created_at.desc())
        .all()
    )
    by_id = {c.id: (c, p) for c, p in cust_rows}

    award_rows = (
        ReferralAward.query.filter_by(salon_id=sid)
        .order_by(ReferralAward.awarded_at.desc())
        .all()
    )
    awards_by_referred = {a.referred_customer_id: a for a in award_rows}

    def _matches(*values) -> bool:
        if not q:
            return True
        return any(q in str(v or "").lower() for v in values)

    codes_out = []
    awarded_count_by_referrer: dict = {}
    for a in award_rows:
        if a.status == "awarded":
            awarded_count_by_referrer[a.referrer_customer_id] = (
                awarded_count_by_referrer.get(a.referrer_customer_id, 0) + 1
            )

    disabled_codes = 0
    for c, p in cust_rows:
        if p.referral_code_disabled:
            disabled_codes += 1
        if _matches(p.referral_code, c.display_name, c.member_code, p.email):
            cust_base = (current_app.config.get("PUBLIC_CUSTOMER_BASE_URL") or "").rstrip("/")
            share_url = (
                f"{cust_base}/join?salon={sid}&ref={p.referral_code}"
                if (cust_base and not p.referral_code_disabled and (program is None or program.referrals_enabled))
                else None
            )
            codes_out.append(
                {
                    "customer_id": str(c.id),
                    "customer_name": c.display_name,
                    "member_code": c.member_code,
                    "email": p.email,
                    "referral_code": p.referral_code,
                    "disabled": bool(p.referral_code_disabled),
                    "share_url": share_url,
                    "completed_referrals": awarded_count_by_referrer.get(c.id, 0),
                }
            )

    history_out = []
    pending_cnt = 0
    awarded_cnt = 0
    reversed_cnt = 0
    total_bonus_active = 0

    for c, p in cust_rows:
        if not p.referred_by or p.referred_by not in by_id:
            continue
        ref_c, ref_p = by_id[p.referred_by]
        aw = awards_by_referred.get(c.id)
        if aw:
            status = aw.status
            bonus = int(aw.bonus_stamps)
            if status == "awarded":
                awarded_cnt += 1
                total_bonus_active += bonus
            else:
                reversed_cnt += 1
        else:
            status = "pending"
            bonus = int(program.referral_bonus_stamps if program else 0)
            pending_cnt += 1

        if _matches(
            ref_p.referral_code,
            ref_c.display_name,
            ref_c.member_code,
            ref_p.email,
            c.display_name,
            c.member_code,
            p.email,
            status,
        ):
            history_out.append(
                {
                    "award_id": str(aw.id) if aw else None,
                    "referral_code": ref_p.referral_code,
                    "referrer_id": str(ref_c.id),
                    "referrer_name": ref_c.display_name,
                    "referrer_member_code": ref_c.member_code,
                    "referred_id": str(c.id),
                    "referred_name": c.display_name,
                    "referred_member_code": c.member_code,
                    "status": status,
                    "bonus_stamps": bonus,
                    "awarded_at": aw.awarded_at.isoformat() if aw else None,
                    "reversed_at": aw.reversed_at.isoformat() if (aw and aw.reversed_at) else None,
                    "reversal_reason": aw.reversal_reason if aw else None,
                }
            )

    return jsonify(
        {
            "referrals_enabled": bool(program.referrals_enabled) if program else True,
            "referral_bonus_stamps": int(program.referral_bonus_stamps) if program else 1,
            "summary": {
                "total_codes": len(cust_rows),
                "disabled_codes": disabled_codes,
                "pending": pending_cnt,
                "awarded": awarded_cnt,
                "reversed": reversed_cnt,
                "total_bonus_stamps": total_bonus_active,
            },
            "codes": codes_out,
            "history": history_out,
        }
    )


@referrals.patch("/api/salons/<salon_id>/referrals/settings")
def update_referral_settings(salon_id):
    staff = require_staff(salon_id, "owner", "manager")
    if not staff:
        return _fail("Only owners and managers can manage referrals", 403)
    sid = uuid.UUID(str(salon_id))
    program = LoyaltyProgram.query.filter_by(salon_id=sid).first()
    if not program:
        return _fail("Loyalty program not found", 404)
    data = request.get_json(silent=True) or {}
    changes = {}
    if "referrals_enabled" in data:
        if type(data["referrals_enabled"]) is not bool:
            return _fail("referrals_enabled must be true or false")
        program.referrals_enabled = data["referrals_enabled"]
        changes["referrals_enabled"] = program.referrals_enabled
    if "referral_bonus_stamps" in data:
        val = data["referral_bonus_stamps"]
        if type(val) is not int or not 0 <= val <= 10:
            return _fail("referral_bonus_stamps must be an integer between 0 and 10")
        program.referral_bonus_stamps = val
        changes["referral_bonus_stamps"] = val
    if not changes:
        return _fail("No referral setting provided")
    record_audit(
        "referral.settings_updated",
        salon_id=sid,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="loyalty_program",
        entity_id=program.id,
        metadata=changes,
    )
    db.session.commit()
    return jsonify(
        {
            "referrals_enabled": bool(program.referrals_enabled),
            "referral_bonus_stamps": int(program.referral_bonus_stamps),
        }
    )


@referrals.post("/api/salons/<salon_id>/referrals/codes/<uuid:customer_id>/toggle")
def toggle_referral_code(salon_id, customer_id):
    staff = require_staff(salon_id, "owner", "manager")
    if not staff:
        return _fail("Only owners and managers can manage referrals", 403)
    sid = uuid.UUID(str(salon_id))
    prof = CustomerProfile.query.filter_by(salon_id=sid, customer_id=customer_id).first()
    if not prof:
        return _fail("Customer referral code not found", 404)
    data = request.get_json(silent=True) or {}
    disabled = data.get("disabled")
    if type(disabled) is not bool:
        disabled = not bool(prof.referral_code_disabled)
    prof.referral_code_disabled = disabled
    record_audit(
        "referral.code_disabled" if disabled else "referral.code_enabled",
        salon_id=sid,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="customer",
        entity_id=customer_id,
        metadata={"referral_code": prof.referral_code, "disabled": disabled},
    )
    db.session.commit()
    return jsonify({"customer_id": str(customer_id), "referral_code": prof.referral_code, "disabled": disabled})


@referrals.post("/api/salons/<salon_id>/referrals/codes/<uuid:customer_id>/regenerate")
def regenerate_referral_code(salon_id, customer_id):
    staff = require_staff(salon_id, "owner", "manager")
    if not staff:
        return _fail("Only owners and managers can manage referrals", 403)
    sid = uuid.UUID(str(salon_id))
    prof = CustomerProfile.query.filter_by(salon_id=sid, customer_id=customer_id).first()
    if not prof:
        return _fail("Customer referral code not found", 404)
    old_code = prof.referral_code
    new_code = new_referral_code(8)
    while new_code == old_code or referral_code_exists(new_code):
        new_code = new_referral_code(8)
    prof.referral_code = new_code
    prof.referral_code_disabled = False
    record_audit(
        "referral.code_regenerated",
        salon_id=sid,
        actor_staff_id=staff.id,
        actor_type="staff",
        entity_type="customer",
        entity_id=customer_id,
        metadata={"old_code": old_code, "new_code": new_code},
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return _fail("Could not regenerate referral code. Try again.", 409)
    return jsonify(
        {
            "customer_id": str(customer_id),
            "old_code": old_code,
            "referral_code": new_code,
            "disabled": False,
        }
    )


@referrals.post("/api/salons/<salon_id>/referrals/awards/<uuid:award_id>/reverse")
def reverse_referral_bonus(salon_id, award_id):
    from .models import Salon

    staff = require_staff(salon_id, "owner", "manager")
    if not staff:
        return _fail("Only owners and managers can reverse referral bonuses", 403)
    sid = uuid.UUID(str(salon_id))
    salon = db.session.get(Salon, sid)
    if not salon:
        return _fail("Salon not found", 404)
    data = request.get_json(silent=True) or {}
    reason = str(data.get("reason") or "").strip()
    if len(reason) < 3:
        return _fail("Provide a short reason (at least 3 characters) for reversing this bonus.")
    staff_row = db.session.get(Staff, staff.id) or staff
    try:
        body, status = reverse_referral_award_atomic(
            salon=salon,
            staff=staff_row,
            award_id=award_id,
            reason=reason,
            now_utc=utcnow(),
        )
        return jsonify(body), status
    except LoyaltyError as exc:
        return _fail(exc.message, exc.status, exc.code)
