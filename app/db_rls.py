"""Single-tenant database context and lookup helpers.

Every salon instance runs in its own isolated PostgreSQL database (zero shared runtime DB),
so these helpers use clean direct SQLAlchemy queries while preserving the exact module interface
used across LoyaltyFlow blueprints. Optional RLS GUC hooks activate only if `ENFORCE_DB_RLS=true`.
"""
from __future__ import annotations

import contextvars
import uuid
from contextlib import contextmanager
from datetime import datetime

from sqlalchemy import event, func, text
from sqlalchemy.orm import Session

from .extensions import db
from .models import (
    AuditLog,
    Customer,
    CustomerAuthCode,
    CustomerProfile,
    CustomerRefreshToken,
    IdempotencyKey,
    LoyaltyProgram,
    RefreshToken,
    Salon,
    Staff,
    StaffCredential,
)

_current_salon_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("lf_salon_id", default=None)
_current_account_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("lf_account_id", default=None)
_events_registered = False


def _norm_uuid_str(val) -> str | None:
    if val in (None, ""):
        return None
    return str(uuid.UUID(str(val)))


def get_tenant_context() -> str | None:
    return _current_salon_id.get()


def get_account_context() -> str | None:
    return _current_account_id.get()


def _apply_guc(connection, name: str, value: str | None) -> None:
    if connection.dialect.name != "postgresql":
        return
    connection.execute(text(f"SELECT set_config('{name}', :val, true)"), {"val": value or ""})


def register_rls_hooks(app) -> None:
    """Register request boundary resets (and optional PG GUC hooks when ENFORCE_DB_RLS=true)."""
    global _events_registered
    if app.config.get("ENFORCE_DB_RLS") and not _events_registered:
        @event.listens_for(Session, "after_begin")
        def _on_after_begin(_session, _transaction, connection):
            if connection.dialect.name != "postgresql":
                return
            _apply_guc(connection, "app.salon_id", _current_salon_id.get())
            _apply_guc(connection, "app.account_id", _current_account_id.get())

        _events_registered = True

    @app.before_request
    def _clear_ctx_before_request():
        _current_salon_id.set(None)
        _current_account_id.set(None)

    @app.teardown_request
    def _clear_ctx_teardown_request(_exc):
        _current_salon_id.set(None)
        _current_account_id.set(None)


def set_tenant_context(salon_id) -> str | None:
    sid = _norm_uuid_str(salon_id)
    _current_salon_id.set(sid)
    return sid


def set_account_context(account_id) -> str | None:
    aid = _norm_uuid_str(account_id)
    _current_account_id.set(aid)
    return aid


def clear_rls_context() -> None:
    _current_salon_id.set(None)
    _current_account_id.set(None)


@contextmanager
def tenant_context(salon_id):
    sid = _norm_uuid_str(salon_id)
    tok = _current_salon_id.set(sid)
    try:
        yield sid
    finally:
        _current_salon_id.reset(tok)


@contextmanager
def account_context(account_id):
    aid = _norm_uuid_str(account_id)
    tok = _current_account_id.set(aid)
    try:
        yield aid
    finally:
        _current_account_id.reset(tok)


def verify_rls_db_role(engine=None) -> dict:
    """Optional check used only when ENFORCE_DB_RLS=true."""
    eng = engine or db.engine
    if eng.dialect.name != "postgresql":
        return {"dialect": eng.dialect.name, "checked": False}
    with eng.connect() as conn:
        row = conn.execute(
            text("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        ).one()
    role_name, is_super, has_bypass = row[0], bool(row[1]), bool(row[2])
    if is_super or has_bypass:
        raise RuntimeError(
            f"ENFORCE_DB_RLS=true requires a non-superuser NOBYPASSRLS role (got '{role_name}')."
        )
    return {"dialect": "postgresql", "checked": True, "role": role_name}


def salon_exists_active(salon_id) -> bool:
    try:
        sid = uuid.UUID(str(salon_id))
    except (ValueError, TypeError):
        return False
    salon = db.session.get(Salon, sid)
    return bool(salon and salon.is_active)


def list_active_salon_ids() -> list[uuid.UUID]:
    return [row[0] for row in db.session.query(Salon.id).filter_by(is_active=True).all()]


def lookup_staff_login(email: str) -> dict | None:
    norm = (email or "").strip().lower()
    if not norm:
        return None
    cred = StaffCredential.query.filter_by(email=norm).first()
    if not cred:
        return None
    staff = db.session.get(Staff, cred.staff_id)
    if not staff:
        return None
    return {
        "staff_id": staff.id,
        "salon_id": staff.salon_id,
        "role": staff.role,
        "is_active": staff.is_active,
        "password_hash": cred.password_hash,
    }


def lookup_staff_by_id(staff_id) -> dict | None:
    try:
        sid = uuid.UUID(str(staff_id))
    except (ValueError, TypeError):
        return None
    staff = db.session.get(Staff, sid)
    if not staff:
        return None
    return {
        "id": staff.id,
        "salon_id": staff.salon_id,
        "email": staff.email,
        "full_name": staff.full_name,
        "role": staff.role,
        "is_active": staff.is_active,
    }


def insert_staff_refresh_token(
    *,
    staff_id: uuid.UUID,
    salon_id: uuid.UUID | None,
    jti: str,
    family_id: uuid.UUID,
    token_hash_val: str,
    expires_at: datetime,
    user_agent: str | None,
    ip_hash: str | None,
    created_at: datetime,
) -> uuid.UUID:
    row = RefreshToken(
        staff_id=staff_id,
        salon_id=salon_id,
        jti=jti,
        family_id=family_id,
        token_hash=token_hash_val,
        expires_at=expires_at,
        user_agent=user_agent,
        ip_hash=ip_hash,
        created_at=created_at,
    )
    db.session.add(row)
    db.session.flush()
    return row.id


def lookup_staff_refresh(jti: str) -> dict | None:
    if not jti:
        return None
    row = RefreshToken.query.filter_by(jti=jti).first()
    if not row:
        return None
    return {
        "id": row.id,
        "staff_id": row.staff_id,
        "salon_id": row.salon_id,
        "jti": row.jti,
        "family_id": row.family_id,
        "token_hash": row.token_hash,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "replaced_by_jti": row.replaced_by_jti,
    }


def rotate_or_revoke_staff_refresh(
    *,
    token_id: uuid.UUID,
    family_id: uuid.UUID,
    now: datetime,
    replaced_by_jti: str | None = None,
    revoke_family: bool = False,
) -> bool:
    if revoke_family:
        RefreshToken.query.filter(
            RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None)
        ).update({"revoked_at": now}, synchronize_session=False)
        return True
    updated = RefreshToken.query.filter(
        RefreshToken.id == token_id, RefreshToken.revoked_at.is_(None)
    ).update({"revoked_at": now, "replaced_by_jti": replaced_by_jti}, synchronize_session=False)
    return bool(updated)


def update_staff_password(*, staff_id: uuid.UUID, password_hash_val: str, now: datetime) -> None:
    cred = db.session.get(StaffCredential, staff_id)
    if cred:
        cred.password_hash = password_hash_val
        cred.password_changed_at = now
        cred.updated_at = now


def insert_system_audit(
    *,
    actor_staff_id=None,
    actor_type: str = "system",
    event_type: str,
    entity_type: str | None = None,
    entity_id=None,
    request_id: str | None = None,
    metadata: dict | None = None,
) -> None:
    db.session.add(
        AuditLog(
            salon_id=None,
            actor_staff_id=actor_staff_id,
            actor_type=actor_type,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            request_id=request_id,
            metadata_json=metadata or {},
        )
    )


def create_salon_row(*, name: str, timezone: str, cooldown_hours: int = 20) -> uuid.UUID:
    salon = Salon(name=name, timezone=timezone, cooldown_hours=cooldown_hours, is_active=True)
    db.session.add(salon)
    db.session.flush()
    return salon.id


def admin_list_salons_rows(_admin_staff_id: uuid.UUID, *, active_only: bool = False) -> list[dict]:
    q = Salon.query
    if active_only:
        q = q.filter_by(is_active=True)
    out = []
    for s in q.order_by(Salon.created_at.asc()).all():
        members = int(db.session.query(func.count(Customer.id)).filter(Customer.salon_id == s.id).scalar() or 0)
        staff_count = int(db.session.query(func.count(Staff.id)).filter(Staff.salon_id == s.id).scalar() or 0)
        out.append(
            {
                "id": s.id,
                "name": s.name,
                "timezone": s.timezone,
                "is_active": s.is_active,
                "cooldown_hours": s.cooldown_hours,
                "members": members,
                "staff_count": staff_count,
                "created_at": s.created_at,
            }
        )
    return out


def lookup_customer_by_token_hash(tok_hash: str) -> dict | None:
    if not tok_hash:
        return None
    cust = Customer.query.filter_by(member_token_hash=tok_hash).first()
    if not cust:
        return None
    return {
        "customer_id": cust.id,
        "salon_id": cust.salon_id,
        "is_active": cust.is_active,
    }


def lookup_customer_refresh(jti: str) -> dict | None:
    if not jti:
        return None
    row = CustomerRefreshToken.query.filter_by(jti=jti).first()
    if not row:
        return None
    return {
        "id": row.id,
        "customer_id": row.customer_id,
        "account_id": row.account_id,
        "salon_id": row.salon_id,
        "jti": row.jti,
        "family_id": row.family_id,
        "token_hash": row.token_hash,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "replaced_by_jti": row.replaced_by_jti,
    }


def member_code_exists(code: str) -> bool:
    if not code:
        return False
    return bool(db.session.query(Customer.id).filter_by(member_code=code).first())


def referral_code_exists(code: str) -> bool:
    if not code:
        return False
    return bool(db.session.query(CustomerProfile.customer_id).filter_by(referral_code=code).first())


def find_salons_for_opt_out(*, email: str = "", phone: str = "") -> list[uuid.UUID]:
    sids: set[uuid.UUID] = set()
    if email:
        for (sid,) in db.session.query(CustomerProfile.salon_id).filter_by(email=email.strip().lower()).all():
            sids.add(sid)
    if phone:
        for (sid,) in db.session.query(CustomerProfile.salon_id).filter_by(phone=phone.strip()).all():
            sids.add(sid)
    return list(sids)


def lookup_salon_by_kiosk_hash(tok_hash: str) -> dict | None:
    if not tok_hash:
        return None
    salon = Salon.query.filter_by(kiosk_token_hash=tok_hash).first()
    if not salon:
        return None
    return {"id": salon.id, "is_active": salon.is_active}


def find_salons_by_customer_email(email: str) -> list[dict]:
    norm = (email or "").strip().lower()
    if not norm:
        return []
    rows = (
        db.session.query(CustomerProfile, Customer, Salon)
        .join(Customer, Customer.id == CustomerProfile.customer_id)
        .join(Salon, Salon.id == CustomerProfile.salon_id)
        .filter(CustomerProfile.email == norm, Customer.is_active.is_(True), Salon.is_active.is_(True))
        .all()
    )
    return [
        {
            "salon_id": s.id,
            "salon_name": s.name,
            "customer_id": c.id,
            "account_id": c.account_id,
            "is_active": c.is_active,
        }
        for _p, c, s in rows
    ]


def customer_belongs_to_account(account_id: uuid.UUID, salon_id: uuid.UUID) -> uuid.UUID | None:
    row = (
        db.session.query(Customer.id)
        .filter_by(account_id=account_id, salon_id=salon_id, is_active=True)
        .first()
    )
    return row[0] if row else None


def my_salons_rows(account_id: uuid.UUID) -> list[dict]:
    rows = (
        db.session.query(Customer, Salon, LoyaltyProgram)
        .join(Salon, Salon.id == Customer.salon_id)
        .outerjoin(LoyaltyProgram, LoyaltyProgram.salon_id == Salon.id)
        .filter(Customer.account_id == account_id, Customer.is_active.is_(True), Salon.is_active.is_(True))
        .all()
    )
    return [
        {
            "salon_id": s.id,
            "salon_name": s.name,
            "salon_timezone": s.timezone,
            "customer_id": c.id,
            "member_code": c.member_code,
            "stamps_balance": c.stamps_balance,
            "lifetime_stamps": c.lifetime_stamps,
            "loyalty_badge": c.loyalty_badge,
            "stamps_required": lp.stamps_required if lp else 8,
            "reward_name": lp.reward_name if lp else "Free service",
        }
        for c, s, lp in rows
    ]


def create_email_login_code(*, email: str, code_hash_val: str, expires_at: datetime, now: datetime) -> uuid.UUID:
    norm = (email or "").strip().lower()
    CustomerAuthCode.query.filter(
        CustomerAuthCode.salon_id.is_(None),
        CustomerAuthCode.email == norm,
        CustomerAuthCode.purpose == "login",
        CustomerAuthCode.consumed_at.is_(None),
    ).update({"consumed_at": now}, synchronize_session=False)
    row = CustomerAuthCode(
        salon_id=None,
        email=norm,
        purpose="login",
        code_hash=code_hash_val,
        attempts=0,
        expires_at=expires_at,
        created_at=now,
    )
    db.session.add(row)
    db.session.flush()
    return row.id


def lookup_email_login_code(email: str) -> dict | None:
    norm = (email or "").strip().lower()
    if not norm:
        return None
    row = (
        CustomerAuthCode.query.filter(
            CustomerAuthCode.salon_id.is_(None),
            CustomerAuthCode.email == norm,
            CustomerAuthCode.purpose == "login",
            CustomerAuthCode.consumed_at.is_(None),
        )
        .order_by(CustomerAuthCode.created_at.desc())
        .first()
    )
    if not row:
        return None
    return {
        "id": row.id,
        "code_hash": row.code_hash,
        "attempts": int(row.attempts or 0),
        "expires_at": row.expires_at,
        "consumed_at": row.consumed_at,
    }


def update_email_login_code(*, code_id: uuid.UUID, attempts: int, consumed_at: datetime | None) -> None:
    row = db.session.get(CustomerAuthCode, code_id)
    if row:
        row.attempts = int(attempts)
        if consumed_at is not None:
            row.consumed_at = consumed_at


def insert_customer_refresh_token(
    *,
    customer_id: uuid.UUID | None,
    account_id: uuid.UUID | None,
    salon_id: uuid.UUID | None,
    jti: str,
    family_id: uuid.UUID,
    token_hash_val: str,
    expires_at: datetime,
    user_agent: str | None,
    ip_hash: str | None,
    created_at: datetime,
) -> uuid.UUID:
    row = CustomerRefreshToken(
        customer_id=customer_id,
        account_id=account_id,
        salon_id=salon_id,
        jti=jti,
        family_id=family_id,
        token_hash=token_hash_val,
        expires_at=expires_at,
        user_agent=user_agent,
        ip_hash=ip_hash,
        created_at=created_at,
    )
    db.session.add(row)
    db.session.flush()
    return row.id


def revoke_customer_refresh_family(family_id: uuid.UUID, now: datetime) -> None:
    CustomerRefreshToken.query.filter(
        CustomerRefreshToken.family_id == family_id,
        CustomerRefreshToken.revoked_at.is_(None),
    ).update({"revoked_at": now}, synchronize_session=False)


def cleanup_null_idempotency_keys(now: datetime) -> int:
    return int(
        IdempotencyKey.query.filter(
            IdempotencyKey.salon_id.is_(None),
            IdempotencyKey.expires_at <= now,
        ).delete(synchronize_session=False)
    )
