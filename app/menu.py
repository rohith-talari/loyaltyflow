"""Service menu, menu photo upload/conversion, salon updates, and reminder triggers."""
import uuid
from datetime import datetime, timezone

from flask import Blueprint, Response, current_app, jsonify, request
from sqlalchemy.exc import IntegrityError

from .db_rls import salon_exists_active, set_tenant_context
from .extensions import db
from .menu_parser import (
    MenuPhotoError,
    extract_services_from_photo,
    normalize_service_draft,
    parse_menu_text,
    sanitize_menu_image,
)
from .models import (
    SERVICE_CATEGORIES,
    AuditLog,
    LoyaltyProgram,
    Salon,
    SalonMenuPhoto,
    SalonService,
    SalonUpdate,
    Visit,
)
from .rate_limit import rate_limit
from .routes import auth_guard

menu = Blueprint("menu", __name__)

# name, category index, audience, minutes, rupees, reminder days. Sample prices for the owner to edit.
PRESET = [
    ("Haircut & Styling", 0, "unisex", 45, 350, 28), ("Kids Haircut", 0, "unisex", 30, 200, 28),
    ("Global Hair Colour", 1, "unisex", 120, 1800, 45), ("Keratin Smoothing", 1, "unisex", 180, 3500, 120),
    ("Beard Trim & Shape", 2, "men", 20, 150, 14), ("Cleanup", 3, "unisex", 40, 600, 30),
    ("Classic Facial", 3, "unisex", 60, 1200, 30), ("Face & Neck Detan", 4, "unisex", 30, 500, 21),
    ("Eyebrow Threading", 5, "unisex", 10, 60, 21), ("Full Arms Wax", 5, "unisex", 30, 350, 30),
    ("Bridal / Groom Package", 6, "unisex", 240, 8000, None), ("Head Massage", 7, "unisex", 20, 250, None),
]


def _fail(message, status=400):
    return jsonify({"error": message}), status


def _serialize(s):
    return {
        "id": str(s.id),
        "name": s.name,
        "category": s.category,
        "audience": s.audience,
        "duration_minutes": s.duration_minutes,
        "price_minor": s.price_minor,
        "currency": s.currency,
        "reminder_days": s.reminder_days,
        "sort_order": int(s.sort_order or 0),
        "is_active": s.is_active,
        "is_featured": s.is_featured,
    }


def _serialize_photo(p, *, public: bool = False):
    url = (
        f"/api/public/salons/{p.salon_id}/menu-photos/{p.id}"
        if public
        else f"/api/salons/{p.salon_id}/menu-photos/{p.id}/image"
    )
    return {
        "id": str(p.id),
        "extractor": p.extractor,
        "show_on_menu": bool(p.show_on_menu),
        "image_url": url,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


def _serialize_update(u):
    return {
        "id": str(u.id),
        "kind": getattr(u, "kind", None) or "salon_update",
        "title": u.title,
        "body": u.body,
        "send_email": False,
        "send_sms": bool(u.send_sms),
        "send_push": bool(getattr(u, "send_push", False)),
        "is_public": bool(u.is_public),
        "status": u.status or "published",
        "queued_count": int(u.queued_count or 0),
        "sent_count": int(u.sent_count or 0),
        "failed_count": int(u.failed_count or 0),
        "suppressed_count": int(u.suppressed_count or 0),
        "push_target_count": int(getattr(u, "push_target_count", 0) or 0),
        "push_queued_count": int(getattr(u, "push_queued_count", 0) or 0),
        "push_accepted_count": int(getattr(u, "push_accepted_count", 0) or 0),
        "push_failed_count": int(getattr(u, "push_failed_count", 0) or 0),
        "push_unsubscribed_count": int(getattr(u, "push_unsubscribed_count", 0) or 0),
        "created_at": u.created_at.isoformat() if u.created_at else None,
    }


def _listing(salon_id, active_only):
    query = SalonService.query.filter_by(salon_id=salon_id)
    if active_only:
        query = query.filter_by(is_active=True)
    rows = query.all()
    rows.sort(key=lambda s: (SERVICE_CATEGORIES.index(s.category), int(s.sort_order or 0), not s.is_featured, s.name))
    return {"categories": list(SERVICE_CATEGORIES), "services": [_serialize(s) for s in rows]}


def _apply(service, data):
    """Validate and copy the supplied fields; returns an error message or None."""
    rules = {
        "name": lambda v: isinstance(v, str) and 0 < len(v.strip()) <= 120,
        "category": lambda v: v in SERVICE_CATEGORIES,
        "audience": lambda v: v in ("unisex", "women", "men"),
        "duration_minutes": lambda v: type(v) is int and 5 <= v <= 720,
        "price_minor": lambda v: type(v) is int and 0 <= v <= 100_000_000,
        "reminder_days": lambda v: v is None or (type(v) is int and 1 <= v <= 365),
        "sort_order": lambda v: type(v) is int and 0 <= v <= 100000,
        "is_active": lambda v: type(v) is bool,
        "is_featured": lambda v: type(v) is bool,
    }
    for field, valid in rules.items():
        if field in data:
            if not valid(data[field]):
                return f"Invalid {field.replace('_', ' ')}"
            setattr(service, field, data[field].strip() if field == "name" else data[field])
    return None


def _commit(staff, salon_uuid, event, entity_id=None, entity_type="salon_service", metadata=None):
    db.session.add(
        AuditLog(
            salon_id=salon_uuid,
            actor_staff_id=staff.id,
            actor_type="staff",
            event_type=event,
            entity_type=entity_type,
            entity_id=entity_id,
            metadata_json=metadata or {},
        )
    )
    try:
        db.session.commit()
        return True
    except IntegrityError:
        db.session.rollback()
        return False


# ---------- Public Customer Menu & Salon Updates ----------

@menu.get("/api/public/salons/<uuid:salon_id>/menu")
def public_menu(salon_id):
    if not salon_exists_active(salon_id):
        return _fail("Salon not found", 404)
    set_tenant_context(salon_id)
    salon = db.session.get(Salon, salon_id)
    if not salon or not salon.is_active:
        return _fail("Salon not found", 404)
    program = LoyaltyProgram.query.filter_by(salon_id=salon.id, is_active=True).first()
    updates = (
        SalonUpdate.query.filter_by(salon_id=salon.id, is_public=True)
        .order_by(SalonUpdate.created_at.desc())
        .limit(5)
        .all()
    )
    photos = (
        SalonMenuPhoto.query.filter_by(salon_id=salon.id, show_on_menu=True)
        .order_by(SalonMenuPhoto.created_at.desc())
        .limit(5)
        .all()
    )
    return jsonify(
        {
            "salon_id": str(salon.id),
            "salon": salon.name,
            "reward_name": program.reward_name if program else "Free service",
            "stamps_required": program.stamps_required if program else 8,
            "reward_validity_days": program.reward_validity_days if program else 30,
            "updates": [_serialize_update(u) for u in updates],
            "photos": [_serialize_photo(p, public=True) for p in photos],
            **_listing(salon.id, True),
        }
    )


@menu.get("/api/public/salons/<uuid:salon_id>/menu-photos/<uuid:photo_id>")
def public_menu_photo(salon_id, photo_id):
    if not salon_exists_active(salon_id):
        return _fail("Photo not found", 404)
    set_tenant_context(salon_id)
    photo = SalonMenuPhoto.query.filter_by(id=photo_id, salon_id=salon_id, show_on_menu=True).first()
    if not photo:
        return _fail("Photo not found", 404)
    return Response(
        photo.image_data,
        mimetype=photo.content_type or "image/jpeg",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "public, max-age=300"},
    )


# ---------- Owner / Manager Service CRUD ----------

@menu.get("/api/salons/<salon_id>/services")
def list_services(salon_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    return jsonify(_listing(uuid.UUID(salon_id), False))


@menu.post("/api/salons/<salon_id>/services")
def create_service(salon_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    data = request.get_json(silent=True) or {}
    if not {"name", "category", "price_minor"} <= data.keys():
        return _fail("Name, category and price are required")
    service = SalonService(id=uuid.uuid4(), salon_id=sid)
    problem = _apply(service, data)
    if problem:
        return _fail(problem)
    if "sort_order" not in data:
        max_order = (
            db.session.query(db.func.max(SalonService.sort_order))
            .filter_by(salon_id=sid, category=service.category)
            .scalar()
        )
        service.sort_order = int(max_order or 0) + 10
    db.session.add(service)
    if not _commit(staff, sid, "service.created", service.id):
        return _fail("A service with that name already exists", 409)
    return jsonify(_serialize(service)), 201


@menu.post("/api/salons/<salon_id>/services/reorder")
def reorder_services(salon_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    data = request.get_json(silent=True) or {}
    raw_ids = data.get("ordered_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return _fail("Provide ordered_ids list")
    rows = {str(s.id): s for s in SalonService.query.filter_by(salon_id=sid).all()}
    updated = 0
    for idx, raw_id in enumerate(raw_ids):
        svc = rows.get(str(raw_id))
        if svc is not None:
            svc.sort_order = idx * 10
            updated += 1
    if not _commit(staff, sid, "service.reordered", metadata={"count": updated}):
        return _fail("Could not reorder services", 409)
    return jsonify(_listing(sid, False))


@menu.patch("/api/salons/<salon_id>/services/<uuid:service_id>")
def update_service(salon_id, service_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    service = SalonService.query.filter_by(id=service_id, salon_id=sid).first()
    if not service:
        return _fail("Service not found", 404)
    problem = _apply(service, request.get_json(silent=True) or {})
    if problem:
        db.session.rollback()
        return _fail(problem)
    if not _commit(staff, sid, "service.updated", service.id):
        return _fail("A service with that name already exists", 409)
    return jsonify(_serialize(service))


@menu.post("/api/salons/<salon_id>/services/preset")
def load_preset(salon_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    have = {s.name for s in SalonService.query.filter_by(salon_id=sid)}
    added = 0
    for idx, (name, category, audience, minutes, rupees, days) in enumerate(PRESET):
        if name not in have:
            db.session.add(
                SalonService(
                    salon_id=sid,
                    name=name,
                    category=SERVICE_CATEGORIES[category],
                    audience=audience,
                    duration_minutes=minutes,
                    price_minor=rupees * 100,
                    reminder_days=days,
                    sort_order=idx * 10,
                )
            )
            added += 1
    if not _commit(staff, sid, "service.preset_loaded"):
        return _fail("Menu changed while loading. Try again.", 409)
    return jsonify({"added": added})


# ---------- Menu Photo Upload -> Template Conversion ----------

@menu.get("/api/salons/<salon_id>/menu-photos")
def list_menu_photos(salon_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    sid = uuid.UUID(salon_id)
    rows = SalonMenuPhoto.query.filter_by(salon_id=sid).order_by(SalonMenuPhoto.created_at.desc()).limit(10).all()
    return jsonify({"photos": [_serialize_photo(p) for p in rows]})


@menu.get("/api/salons/<salon_id>/menu-photos/<uuid:photo_id>/image")
def staff_menu_photo_image(salon_id, photo_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    photo = SalonMenuPhoto.query.filter_by(id=photo_id, salon_id=uuid.UUID(salon_id)).first()
    if not photo:
        return _fail("Photo not found", 404)
    return Response(
        photo.image_data,
        mimetype=photo.content_type or "image/jpeg",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"},
    )


@menu.post("/api/salons/<salon_id>/services/import-photo")
@rate_limit(15, 300, prefix="menu_photo_upload")
def import_menu_photo(salon_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    upload = request.files.get("file") or request.files.get("photo")
    if not upload:
        return _fail("Choose a JPG, PNG, or WebP photo of your menu.")
    raw = upload.read(5 * 1024 * 1024 + 1)
    try:
        jpeg_bytes = sanitize_menu_image(raw)
    except MenuPhotoError as exc:
        return _fail(exc.message, exc.status)

    show_on_menu = str(request.form.get("show_on_menu", "")).lower() in {"1", "true", "yes", "on"}
    extracted = extract_services_from_photo(jpeg_bytes, current_app.config)

    photo = SalonMenuPhoto(
        id=uuid.uuid4(),
        salon_id=sid,
        content_type="image/jpeg",
        image_data=jpeg_bytes,
        extractor=extracted["extractor"],
        extracted_text=extracted["extracted_text"],
        show_on_menu=show_on_menu,
        uploaded_by_staff_id=staff.id,
        created_at=datetime.now(timezone.utc),
    )
    db.session.add(photo)
    if not _commit(
        staff,
        sid,
        "menu.photo_uploaded",
        photo.id,
        entity_type="salon_menu_photo",
        metadata={"extractor": extracted["extractor"], "services_found": len(extracted["services"])},
    ):
        return _fail("Could not save menu photo. Try again.", 409)

    return jsonify(
        {
            "photo": _serialize_photo(photo),
            "extractor": extracted["extractor"],
            "extracted_text": extracted["extracted_text"],
            "services": extracted["services"],
            "message": extracted["message"],
        }
    ), 201


@menu.patch("/api/salons/<salon_id>/menu-photos/<uuid:photo_id>")
def update_menu_photo(salon_id, photo_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    photo = SalonMenuPhoto.query.filter_by(id=photo_id, salon_id=sid).first()
    if not photo:
        return _fail("Photo not found", 404)
    data = request.get_json(silent=True) or {}
    if "show_on_menu" in data:
        if type(data["show_on_menu"]) is not bool:
            return _fail("show_on_menu must be a boolean")
        photo.show_on_menu = data["show_on_menu"]
    if not _commit(staff, sid, "menu.photo_updated", photo.id, entity_type="salon_menu_photo"):
        return _fail("Could not update photo", 409)
    return jsonify(_serialize_photo(photo))


@menu.post("/api/salons/<salon_id>/services/parse-text")
def parse_menu_text_route(salon_id):
    _, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "").strip()
    if not text:
        return _fail("Paste menu text to convert.")
    items = parse_menu_text(text[:12000])
    return jsonify({"services": items, "count": len(items)})


@menu.post("/api/salons/<salon_id>/services/bulk")
def bulk_publish_services(salon_id):
    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    data = request.get_json(silent=True) or {}
    raw_items = data.get("services")
    if not isinstance(raw_items, list) or not raw_items:
        return _fail("Provide at least one service to publish.")
    if len(raw_items) > 100:
        return _fail("Too many services in one batch (max 100).")

    existing = {s.name.lower(): s for s in SalonService.query.filter_by(salon_id=sid).all()}
    added = 0
    updated = 0
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        norm = normalize_service_draft(item)
        if not norm:
            return _fail("Each service needs a valid name, category, duration, and price.")
        key = norm["name"].lower()
        if key in existing:
            svc = existing[key]
            svc.category = norm["category"]
            svc.audience = norm["audience"]
            svc.duration_minutes = norm["duration_minutes"]
            svc.price_minor = norm["price_minor"]
            svc.reminder_days = norm["reminder_days"]
            svc.is_featured = norm["is_featured"]
            svc.is_active = True
            updated += 1
        else:
            svc = SalonService(
                id=uuid.uuid4(),
                salon_id=sid,
                name=norm["name"],
                category=norm["category"],
                audience=norm["audience"],
                duration_minutes=norm["duration_minutes"],
                price_minor=norm["price_minor"],
                reminder_days=norm["reminder_days"],
                is_featured=norm["is_featured"],
                is_active=True,
            )
            db.session.add(svc)
            existing[key] = svc
            added += 1

    if not _commit(
        staff,
        sid,
        "service.bulk_published",
        metadata={"added": added, "updated": updated},
    ):
        return _fail("Menu changed while publishing. Try again.", 409)
    return jsonify({"added": added, "updated": updated})


# ---------- Tag Service on a Check-In Visit (powers exact treatment reminders) ----------

@menu.patch("/api/salons/<salon_id>/checkins/<uuid:visit_id>/service")
def tag_visit_service(salon_id, visit_id):
    staff, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    visit = Visit.query.filter_by(id=visit_id, salon_id=sid).first()
    if not visit:
        return _fail("Check-in not found", 404)
    if visit.details_status == "saved":
        return jsonify(
            {
                "error": "These visit details are already saved and cannot be changed.",
                "code": "details_locked",
            }
        ), 409
    data = request.get_json(silent=True) or {}
    raw_service_id = data.get("service_id")
    if raw_service_id in (None, ""):
        visit.service_id = None
    else:
        try:
            svc_uuid = uuid.UUID(str(raw_service_id))
        except ValueError:
            return _fail("Invalid service_id")
        svc = SalonService.query.filter_by(id=svc_uuid, salon_id=sid).first()
        if not svc:
            return _fail("Service not found for this salon", 404)
        visit.service_id = svc.id
    if not _commit(staff, sid, "visit.service_tagged", visit.id, entity_type="visit"):
        return _fail("Could not update visit service", 409)
    return jsonify({"visit_id": str(visit.id), "service_id": str(visit.service_id) if visit.service_id else None})


# ---------- Salon Updates & Email/SMS Reminders ----------

@menu.get("/api/salons/<salon_id>/updates")
def list_salon_updates(salon_id):
    _, err = auth_guard(salon_id)
    if err:
        return err
    sid = uuid.UUID(salon_id)
    rows = SalonUpdate.query.filter_by(salon_id=sid).order_by(SalonUpdate.created_at.desc()).limit(25).all()
    return jsonify({"items": [_serialize_update(u) for u in rows]})


@menu.post("/api/salons/<salon_id>/updates/preview")
def preview_salon_update(salon_id):
    """Preview an in-app salon update / push notification (+ optional SMS) with aggregate counts ONLY.

    Email is reserved strictly for one-time sign-in codes, so send_email is always forced false.
    """
    from .models import Customer, CustomerProfile, PushSubscription
    from .security import format_salon_code
    from .sms import format_sms_body, get_sms_quota_snapshot, salon_marketing_sms_sent_today, sms_provider_status
    from .tasks import salon_push_used_month
    from .web_push import vapid_status

    _, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    salon = db.session.get(Salon, sid)
    if not salon:
        return _fail("Salon not found", 404)

    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    body = str(data.get("body") or "").strip()
    send_push = data.get("send_push", True) is True
    send_sms = data.get("send_sms", False) is True
    if not title or len(title) > 120 or not body or len(body) > 2000:
        return _fail("Enter a title (max 120 chars) and message (max 2000 chars).")

    active_members = (
        db.session.query(CustomerProfile.customer_id)
        .join(Customer, Customer.id == CustomerProfile.customer_id)
        .filter(
            CustomerProfile.salon_id == sid,
            Customer.is_active.is_(True),
        )
        .count()
    )
    push_recipients = (
        db.session.query(db.func.count(db.func.distinct(PushSubscription.customer_id)))
        .join(CustomerProfile, CustomerProfile.customer_id == PushSubscription.customer_id)
        .join(Customer, Customer.id == PushSubscription.customer_id)
        .filter(
            PushSubscription.salon_id == sid,
            PushSubscription.is_active.is_(True),
            CustomerProfile.push_ok.is_(True),
            CustomerProfile.opted_out_at.is_(None),
            Customer.is_active.is_(True),
        )
        .scalar()
        or 0
    )
    push_active_devices = (
        db.session.query(db.func.count(PushSubscription.id))
        .join(CustomerProfile, CustomerProfile.customer_id == PushSubscription.customer_id)
        .join(Customer, Customer.id == PushSubscription.customer_id)
        .filter(
            PushSubscription.salon_id == sid,
            PushSubscription.is_active.is_(True),
            CustomerProfile.push_ok.is_(True),
            CustomerProfile.opted_out_at.is_(None),
            Customer.is_active.is_(True),
        )
        .scalar()
        or 0
    )
    push_unsubscribed = max(0, active_members - int(push_recipients))

    sms_recipients = (
        db.session.query(CustomerProfile.customer_id)
        .join(Customer, Customer.id == CustomerProfile.customer_id)
        .filter(
            CustomerProfile.salon_id == sid,
            CustomerProfile.sms_ok.is_(True),
            CustomerProfile.opted_out_at.is_(None),
            CustomerProfile.phone.isnot(None),
            Customer.is_active.is_(True),
        )
        .count()
        if send_sms
        else 0
    )
    monthly_push_limit = int(
        salon.monthly_push_limit
        if salon.monthly_push_limit is not None
        else current_app.config.get("DEFAULT_MONTHLY_PUSH_LIMIT", 200)
    )
    push_used = salon_push_used_month(sid)
    sms_quota = get_sms_quota_snapshot(current_app.config)
    from .email_provider import get_quota_snapshot as get_email_quota_snapshot

    email_quota = get_email_quota_snapshot(current_app.config)
    sms_sent_today = salon_marketing_sms_sent_today(sid)
    sms_daily_limit = int(salon.daily_sms_limit if salon.daily_sms_limit is not None else 50)
    salon_code = format_salon_code(salon.id)
    sms_preview = (
        format_sms_body(
            text=f"{title} — {body}",
            salon_name=salon.name,
            salon_code=salon_code,
            include_opt_out=True,
        )
        if send_sms
        else None
    )
    return jsonify(
        {
            "salon_code": salon_code,
            "email_codes_only": True,
            "email_daily_limit": email_quota["daily_cap"],
            "email_sent_today": email_quota["transactional_sent"] + email_quota["marketing_sent"],
            "email_remaining_today": email_quota["transactional_remaining"],
            "send_email": False,
            "send_push": send_push,
            "inbox_recipients": active_members,
            "push_recipients": int(push_recipients) if send_push else 0,
            "push_active_devices": int(push_active_devices) if send_push else 0,
            "push_unsubscribed_customers": push_unsubscribed,
            "push_monthly_limit": monthly_push_limit,
            "push_used_this_month": push_used,
            "push_remaining_this_month": max(0, monthly_push_limit - push_used),
            "push_provider": vapid_status(current_app.config),
            "notification_preview": {
                "title": f"{salon.name}: {title}",
                "body": body[:300],
            },
            "sms_preview": sms_preview,
            "sms_recipients": sms_recipients,
            "salon_sms_daily_limit": sms_daily_limit,
            "salon_sms_sent_today": sms_sent_today,
            "salon_sms_remaining_today": max(0, sms_daily_limit - sms_sent_today),
            "global_sms_marketing_remaining": sms_quota["marketing_remaining"],
            "sms_otp_reserved_daily": sms_quota["otp_reserved"],
            "sms_provider": sms_provider_status(current_app.config),
        }
    )


@menu.post("/api/salons/<salon_id>/updates")
@rate_limit(10, 300, prefix="salon_update_post")
def create_salon_update(salon_id):
    from .sms import sms_provider_status
    from .tasks import dispatch_salon_update
    from .web_push import vapid_status

    staff, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(salon_id)
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    body = str(data.get("body") or "").strip()
    # Brevo / email is strictly reserved for one-time codes only.
    send_email = False
    send_push = data.get("send_push", False) is True
    send_sms = data.get("send_sms", False) is True
    is_public = data.get("is_public", True) is True

    if not title or len(title) > 120 or not body or len(body) > 2000:
        return _fail("Enter a title (max 120 chars) and message (max 2000 chars).")

    from .suspension import is_salon_suspended

    if is_salon_suspended():
        return jsonify(
            {
                "error": "This salon is temporarily paused for maintenance. Your data and customer cards are safe.",
                "code": "salon_suspended",
            }
        ), 503

    update = SalonUpdate(
        id=uuid.uuid4(),
        salon_id=sid,
        kind="salon_update",
        title=title,
        body=body,
        send_email=send_email,
        send_push=send_push,
        send_sms=send_sms,
        is_public=is_public,
        status="queued" if (send_push or send_sms) else "published",
        created_by_staff_id=staff.id,
        created_at=datetime.now(timezone.utc),
    )
    db.session.add(update)
    if not _commit(
        staff,
        sid,
        "salon.update_created",
        update.id,
        entity_type="salon_update",
        metadata={"send_push": send_push, "send_sms": send_sms, "is_public": is_public, "email_codes_only": True},
    ):
        return _fail("Could not publish update", 409)

    dispatch_stats = dispatch_salon_update(update.id, salon_id=sid)
    db.session.refresh(update)

    return jsonify(
        {
            "update": _serialize_update(update),
            "delivery": dispatch_stats,
            "email_codes_only": True,
            "push_provider": vapid_status(current_app.config),
            "sms_provider": sms_provider_status(current_app.config),
        }
    ), 201


@menu.post("/api/salons/<salon_id>/reminders/run")
@rate_limit(5, 300, prefix="run_reminders")
def run_reminders_now(salon_id):
    from .tasks import send_campaigns

    _, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    result = send_campaigns(only_salon_id=uuid.UUID(salon_id))
    return jsonify(result)
