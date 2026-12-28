"""Customer Web Push subscription routes and in-app Updates Inbox."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy import func

from .audit import record_audit
from .customer_auth import current_customer
from .extensions import db
from .models import (
    ConsentRecord,
    CustomerInboxItem,
    CustomerProfile,
    Message,
    PushSubscription,
    Salon,
    SalonUpdate,
    utcnow,
)
from .rate_limit import client_ip, rate_limit
from .routes import error
from .security import hash_ip
from .web_push import endpoint_hash, validate_push_endpoint, vapid_status

push_bp = Blueprint("push", __name__)


def _customer_guard():
    customer = current_customer()
    if not customer:
        err_msg = getattr(g, "customer_auth_error", None)
        if err_msg and "CSRF" in err_msg:
            return None, error(err_msg, 403, "csrf_failed")
        return None, error(err_msg or "Customer authentication required", 401, "unauthorized")
    return customer, None


def _count_unread_inbox(salon_id, customer_id) -> int:
    return int(
        db.session.query(func.count(CustomerInboxItem.id))
        .filter(
            CustomerInboxItem.salon_id == salon_id,
            CustomerInboxItem.customer_id == customer_id,
            CustomerInboxItem.read_at.is_(None),
        )
        .scalar()
        or 0
    )


@push_bp.get("/api/customer/push/vapid-key")
def get_vapid_public_key():
    """Return the public VAPID key so browsers can create a Web Push subscription."""
    st = vapid_status(current_app.config)
    return jsonify(st)


@push_bp.get("/api/customer/push/status")
def get_customer_push_status():
    customer, err = _customer_guard()
    if err:
        return err
    salon = db.session.get(Salon, customer.salon_id)
    profile = db.session.get(CustomerProfile, customer.id)
    active_devices = int(
        db.session.query(func.count(PushSubscription.id))
        .filter_by(salon_id=customer.salon_id, customer_id=customer.id, is_active=True)
        .scalar()
        or 0
    )
    st = vapid_status(current_app.config)
    return jsonify(
        {
            "configured": st["configured"],
            "public_key": st["public_key"],
            "salon_id": str(customer.salon_id),
            "salon_name": salon.name if salon else "",
            "push_ok": bool(profile and profile.push_ok and profile.opted_out_at is None),
            "active_devices": active_devices,
            "unread_count": _count_unread_inbox(customer.salon_id, customer.id),
        }
    )


@push_bp.post("/api/customer/push/subscribe")
@rate_limit(20, 300, prefix="push_sub")
def subscribe_customer_push():
    customer, err = _customer_guard()
    if err:
        return err
    profile = db.session.get(CustomerProfile, customer.id)
    if not profile:
        return error("Customer profile not found", 404)

    data = request.get_json(silent=True) or {}
    sub_obj = data.get("subscription") if isinstance(data.get("subscription"), dict) else data
    endpoint = str(sub_obj.get("endpoint") or "").strip()
    keys = sub_obj.get("keys") if isinstance(sub_obj.get("keys"), dict) else {}
    p256dh = str(keys.get("p256dh") or sub_obj.get("p256dh") or "").strip()
    auth = str(keys.get("auth") or sub_obj.get("auth") or "").strip()

    allow_local = bool(current_app.config.get("TESTING"))
    ok_url, url_err = validate_push_endpoint(endpoint, allow_http_local=allow_local)
    if not ok_url:
        return error(url_err or "Invalid push subscription endpoint", 400, "invalid_endpoint")
    if not p256dh or len(p256dh) > 255 or not auth or len(auth) > 128:
        return error("Push encryption keys are required.", 400, "invalid_keys")

    now = utcnow()
    ep_hash = endpoint_hash(endpoint)
    ua = (request.headers.get("User-Agent") or "")[:255] or None
    existing = PushSubscription.query.filter_by(
        salon_id=customer.salon_id,
        customer_id=customer.id,
        endpoint_hash=ep_hash,
    ).first()
    if existing:
        existing.endpoint = endpoint
        existing.p256dh = p256dh
        existing.auth = auth
        existing.user_agent = ua
        existing.is_active = True
        existing.failure_count = 0
        existing.last_error = None
        existing.deactivated_at = None
        existing.deactivated_reason = None
        existing.updated_at = now
        sub = existing
    else:
        sub = PushSubscription(
            id=uuid.uuid4(),
            salon_id=customer.salon_id,
            customer_id=customer.id,
            endpoint=endpoint,
            endpoint_hash=ep_hash,
            p256dh=p256dh,
            auth=auth,
            user_agent=ua,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        db.session.add(sub)

    profile.push_ok = True
    profile.opted_out_at = None
    profile.opt_out_reason = None
    db.session.add(
        ConsentRecord(
            salon_id=customer.salon_id,
            customer_id=customer.id,
            channel="push",
            purpose="offers_and_reminders",
            action="opt_in",
            source="customer_app",
            policy_version=profile.privacy_version,
            ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
            user_agent=ua,
            created_at=now,
        )
    )
    record_audit(
        "customer.push_opted_in",
        salon_id=customer.salon_id,
        actor_type="customer",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"subscription_id": str(sub.id)},
    )
    db.session.commit()
    active_devices = int(
        db.session.query(func.count(PushSubscription.id))
        .filter_by(salon_id=customer.salon_id, customer_id=customer.id, is_active=True)
        .scalar()
        or 0
    )
    return jsonify({"ok": True, "push_ok": True, "active_devices": active_devices})


@push_bp.post("/api/customer/push/unsubscribe")
@rate_limit(20, 300, prefix="push_unsub")
def unsubscribe_customer_push():
    customer, err = _customer_guard()
    if err:
        return err
    profile = db.session.get(CustomerProfile, customer.id)
    if not profile:
        return error("Customer profile not found", 404)

    data = request.get_json(silent=True) or {}
    endpoint = str(data.get("endpoint") or "").strip()
    all_devices = data.get("all_devices", not bool(endpoint)) is True
    now = utcnow()

    q = PushSubscription.query.filter_by(
        salon_id=customer.salon_id,
        customer_id=customer.id,
        is_active=True,
    )
    if not all_devices and endpoint:
        q = q.filter_by(endpoint_hash=endpoint_hash(endpoint))
    deactivated = q.update(
        {
            "is_active": False,
            "deactivated_at": now,
            "deactivated_reason": "customer_opt_out",
            "updated_at": now,
        },
        synchronize_session=False,
    )
    remaining_active = int(
        db.session.query(func.count(PushSubscription.id))
        .filter_by(salon_id=customer.salon_id, customer_id=customer.id, is_active=True)
        .scalar()
        or 0
    )
    if remaining_active == 0 or all_devices:
        profile.push_ok = False
        Message.query.filter(
            Message.salon_id == customer.salon_id,
            Message.customer_id == customer.id,
            Message.channel == "push",
            Message.status == "queued",
            Message.sent_at.is_(None),
        ).update(
            {"status": "suppressed", "suppressed_at": now, "suppression_reason": "customer_push_opt_out"},
            synchronize_session=False,
        )

    db.session.add(
        ConsentRecord(
            salon_id=customer.salon_id,
            customer_id=customer.id,
            channel="push",
            purpose="offers_and_reminders",
            action="opt_out",
            source="customer_app",
            policy_version=profile.privacy_version,
            ip_hash=hash_ip(client_ip(), current_app.config["SECRET_KEY"]),
            user_agent=(request.headers.get("User-Agent") or "")[:255] or None,
            created_at=now,
        )
    )
    record_audit(
        "customer.push_opted_out",
        salon_id=customer.salon_id,
        actor_type="customer",
        entity_type="customer",
        entity_id=customer.id,
        metadata={"deactivated_devices": int(deactivated), "all_devices": all_devices},
    )
    db.session.commit()
    return jsonify({"ok": True, "push_ok": bool(profile.push_ok), "active_devices": remaining_active})


@push_bp.get("/api/customer/updates")
def list_customer_inbox():
    """Updates Inbox for the customer's active salon (works with or without push notifications enabled)."""
    customer, err = _customer_guard()
    if err:
        return err
    salon = db.session.get(Salon, customer.salon_id)
    profile = db.session.get(CustomerProfile, customer.id)

    rows = (
        CustomerInboxItem.query.filter_by(salon_id=customer.salon_id, customer_id=customer.id)
        .order_by(CustomerInboxItem.created_at.desc())
        .limit(60)
        .all()
    )
    seen_update_ids = {r.update_id for r in rows if r.update_id}
    items = [
        {
            "id": str(r.id),
            "update_id": str(r.update_id) if r.update_id else None,
            "kind": r.kind,
            "title": r.title,
            "body": r.body,
            "read": r.read_at is not None,
            "read_at": r.read_at.isoformat() if r.read_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]

    # Include recent public announcements created before this customer joined/synced.
    public_rows = (
        SalonUpdate.query.filter_by(salon_id=customer.salon_id, is_public=True)
        .order_by(SalonUpdate.created_at.desc())
        .limit(15)
        .all()
    )
    for u in public_rows:
        if u.id in seen_update_ids:
            continue
        items.append(
            {
                "id": f"pub-{u.id}",
                "update_id": str(u.id),
                "kind": u.kind or "salon_update",
                "title": u.title,
                "body": u.body,
                "read": True,
                "read_at": None,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
        )
    items.sort(key=lambda x: x["created_at"] or "", reverse=True)
    active_devices = int(
        db.session.query(func.count(PushSubscription.id))
        .filter_by(salon_id=customer.salon_id, customer_id=customer.id, is_active=True)
        .scalar()
        or 0
    )
    st = vapid_status(current_app.config)
    return jsonify(
        {
            "salon_id": str(customer.salon_id),
            "salon_name": salon.name if salon else "",
            "push_configured": st["configured"],
            "push_ok": bool(profile and profile.push_ok and profile.opted_out_at is None),
            "active_devices": active_devices,
            "unread_count": _count_unread_inbox(customer.salon_id, customer.id),
            "items": items[:60],
        }
    )


@push_bp.post("/api/customer/updates/read")
def mark_customer_inbox_read():
    customer, err = _customer_guard()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    now = datetime.now(timezone.utc)
    item_id = data.get("id")
    if item_id and not str(item_id).startswith("pub-"):
        try:
            uid = uuid.UUID(str(item_id))
        except ValueError:
            return error("Invalid update id", 400)
        CustomerInboxItem.query.filter_by(
            id=uid,
            salon_id=customer.salon_id,
            customer_id=customer.id,
        ).filter(CustomerInboxItem.read_at.is_(None)).update({"read_at": now}, synchronize_session=False)
    else:
        CustomerInboxItem.query.filter_by(
            salon_id=customer.salon_id,
            customer_id=customer.id,
        ).filter(CustomerInboxItem.read_at.is_(None)).update({"read_at": now}, synchronize_session=False)
    db.session.commit()
    return jsonify({"ok": True, "unread_count": _count_unread_inbox(customer.salon_id, customer.id)})
