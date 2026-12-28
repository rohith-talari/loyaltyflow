"""Optional staff & service tracking: non-login service staff, 5-minute popup queue, locked snapshots & reports."""
from __future__ import annotations

import csv
import io
import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, jsonify, request
from sqlalchemy import and_, or_, select

from .audit import record_audit
from .extensions import db
from .idempotency import (
    IdempotencyConflictError,
    InvalidIdempotencyKeyError,
    canonical_request_hash,
    lookup_idempotent_response,
    read_idempotency_key,
    save_idempotent_response,
)
from .models import (
    SERVICE_CATEGORIES,
    Customer,
    Salon,
    SalonService,
    ServiceStaff,
    Visit,
    VisitService,
    utcnow,
)
from .routes import auth_guard, error, get_salon

tracking = Blueprint("tracking", __name__)

DETAILS_POPUP_WINDOW_SECONDS = 300
MAX_SERVICES_PER_VISIT = 20


def _serialize_service_staff(row: ServiceStaff) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "phone": row.phone or "",
        "is_active": bool(row.is_active),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _serialize_service_option(row: SalonService) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "category": row.category,
        "duration_minutes": int(row.duration_minutes or 30),
        "price_minor": int(row.price_minor or 0),
        "currency": row.currency or "INR",
        "is_active": bool(row.is_active),
        "is_featured": bool(row.is_featured),
    }


def _sort_services(rows: list[SalonService]) -> list[SalonService]:
    cat_index = {c: i for i, c in enumerate(SERVICE_CATEGORIES)}
    return sorted(
        rows,
        key=lambda s: (
            not s.is_featured,
            cat_index.get(s.category, 99),
            int(s.sort_order or 0),
            s.name.lower(),
        ),
    )


def serialize_visit_service(row: VisitService) -> dict:
    return {
        "id": str(row.id),
        "service_id": str(row.service_id) if row.service_id else None,
        "service_staff_id": str(row.service_staff_id) if row.service_staff_id else None,
        "service_name": row.service_name_snapshot,
        "price_minor": int(row.price_minor_snapshot or 0),
        "currency": row.currency_snapshot or "INR",
        "staff_name": row.staff_name_snapshot,
        "sort_order": int(row.sort_order or 0),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def visit_details_metadata(visit: Visit, service_rows: list[VisitService], server_now: datetime) -> dict:
    expires_at = (
        visit.stamped_at + timedelta(seconds=DETAILS_POPUP_WINDOW_SECONDS)
        if visit.tracking_enabled_at_visit and visit.stamped_at
        else None
    )
    active_pending = bool(
        visit.status == "stamped"
        and visit.tracking_enabled_at_visit
        and visit.details_status == "pending"
    )
    remaining = max(0, int((expires_at - server_now).total_seconds())) if (active_pending and expires_at) else 0
    timed_out = bool(active_pending and expires_at and server_now >= expires_at)
    sorted_rows = sorted(service_rows, key=lambda r: (int(r.sort_order or 0), r.created_at or server_now))
    return {
        "tracking_enabled_at_visit": bool(visit.tracking_enabled_at_visit),
        "details_status": visit.details_status or "not_tracked",
        "details_locked": (visit.details_status == "saved"),
        "details_expires_at": expires_at.isoformat() if expires_at else None,
        "seconds_remaining": remaining,
        "is_timed_out": timed_out,
        "details_saved_at": visit.details_saved_at.isoformat() if visit.details_saved_at else None,
        "details_skipped_at": visit.details_skipped_at.isoformat() if visit.details_skipped_at else None,
        "services": [serialize_visit_service(r) for r in sorted_rows],
        "listed_value_minor": sum(int(r.price_minor_snapshot or 0) for r in sorted_rows),
    }


def _date_bounds_utc(salon: Salon, raw_from: str | None, raw_to: str | None, *, default_days: int | None = None):
    tz = ZoneInfo(salon.timezone)
    today_local = datetime.now(tz).date()
    if raw_from:
        start_date = date.fromisoformat(raw_from)
    elif default_days is not None:
        start_date = today_local - timedelta(days=default_days - 1)
    else:
        start_date = None
    if raw_to:
        end_date = date.fromisoformat(raw_to)
    elif default_days is not None:
        end_date = today_local
    else:
        end_date = None
    if start_date and end_date and start_date > end_date:
        raise ValueError("Start date cannot be after end date")
    start_utc = (
        datetime.combine(start_date, time(0, 0), tzinfo=tz).astimezone(timezone.utc) if start_date else None
    )
    end_utc = (
        datetime.combine(end_date + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(timezone.utc)
        if end_date
        else None
    )
    return start_date, end_date, start_utc, end_utc, tz


def _load_visit_services_map(salon_id: uuid.UUID, visit_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[VisitService]]:
    if not visit_ids:
        return {}
    rows = (
        VisitService.query.filter(
            VisitService.salon_id == salon_id,
            VisitService.visit_id.in_(visit_ids),
        )
        .order_by(VisitService.sort_order.asc(), VisitService.created_at.asc())
        .all()
    )
    out: dict[uuid.UUID, list[VisitService]] = defaultdict(list)
    for row in rows:
        out[row.visit_id].append(row)
    return out


# ---------- Service Staff (no login required, separate from staff login accounts) ----------

@tracking.get("/api/salons/<salon_id>/service-staff")
def list_service_staff(salon_id):
    _, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    sid = uuid.UUID(str(salon_id))
    rows = ServiceStaff.query.filter_by(salon_id=sid).order_by(
        ServiceStaff.is_active.desc(), ServiceStaff.created_at.asc(), ServiceStaff.name.asc()
    ).all()
    return jsonify(
        {
            "items": [_serialize_service_staff(r) for r in rows],
            "active_count": sum(1 for r in rows if r.is_active),
        }
    )


@tracking.post("/api/salons/<salon_id>/service-staff")
def create_service_staff(salon_id):
    actor, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(str(salon_id))
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    phone = str(data.get("phone") or "").strip() or None
    if not 0 < len(name) <= 120:
        return error("Staff name is required (up to 120 characters).")
    if phone and len(phone) > 32:
        return error("Phone number must be 32 characters or fewer.")
    row = ServiceStaff(id=uuid.uuid4(), salon_id=sid, name=name, phone=phone, is_active=True)
    db.session.add(row)
    db.session.flush()
    record_audit(
        "service_staff.created",
        salon_id=sid,
        actor_staff_id=actor.id,
        actor_type="staff",
        entity_type="service_staff",
        entity_id=row.id,
        metadata={"name": row.name, "has_phone": bool(row.phone)},
    )
    db.session.commit()
    return jsonify(_serialize_service_staff(row)), 201


@tracking.patch("/api/salons/<salon_id>/service-staff/<uuid:staff_id>")
def update_service_staff(salon_id, staff_id):
    actor, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    sid = uuid.UUID(str(salon_id))
    row = ServiceStaff.query.filter_by(id=staff_id, salon_id=sid).first()
    if not row:
        return error("Service staff member not found", 404)
    data = request.get_json(silent=True) or {}
    changes: dict = {}
    if "name" in data:
        name = str(data.get("name") or "").strip()
        if not 0 < len(name) <= 120:
            return error("Staff name is required (up to 120 characters).")
        if name != row.name:
            changes["name"] = {"from": row.name, "to": name}
            row.name = name
    if "phone" in data:
        phone = str(data.get("phone") or "").strip() or None
        if phone and len(phone) > 32:
            return error("Phone number must be 32 characters or fewer.")
        if phone != row.phone:
            changes["has_phone"] = bool(phone)
            row.phone = phone
    event_type = "service_staff.updated"
    if "is_active" in data:
        if type(data["is_active"]) is not bool:
            return error("is_active must be true or false")
        if data["is_active"] != row.is_active:
            row.is_active = data["is_active"]
            changes["is_active"] = row.is_active
            event_type = "service_staff.reactivated" if row.is_active else "service_staff.deactivated"
    if changes:
        record_audit(
            event_type,
            salon_id=sid,
            actor_staff_id=actor.id,
            actor_type="staff",
            entity_type="service_staff",
            entity_id=row.id,
            metadata=changes,
        )
        db.session.commit()
    return jsonify(_serialize_service_staff(row))


# ---------- Popup Queue, Pending Details & One-Time Locked Save / Skip ----------

@tracking.get("/api/salons/<salon_id>/tracking/queue")
def tracking_queue(salon_id):
    _, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    now = utcnow()
    if not salon.track_staff_services:
        return jsonify(
            {
                "enabled": False,
                "server_time": now.isoformat(),
                "timezone": salon.timezone,
                "popup_window_seconds": DETAILS_POPUP_WINDOW_SECONDS,
                "active_popup_queue": [],
                "pending_count": 0,
                "service_staff": [],
                "services": [],
            }
        )

    cutoff = now - timedelta(seconds=DETAILS_POPUP_WINDOW_SECONDS)
    active_rows = (
        db.session.execute(
            select(Visit, Customer)
            .join(Customer, Customer.id == Visit.customer_id)
            .where(
                Visit.salon_id == salon.id,
                Visit.status == "stamped",
                Visit.tracking_enabled_at_visit.is_(True),
                Visit.details_status == "pending",
                Visit.stamped_at > cutoff,
            )
            .order_by(Visit.stamped_at.asc())
            .limit(25)
        ).all()
    )
    pending_count = (
        db.session.query(db.func.count(Visit.id))
        .filter(
            Visit.salon_id == salon.id,
            Visit.status == "stamped",
            Visit.tracking_enabled_at_visit.is_(True),
            or_(
                and_(Visit.details_status == "pending", Visit.stamped_at <= cutoff),
                Visit.details_status == "skipped",
            ),
        )
        .scalar()
        or 0
    )
    staff_rows = (
        ServiceStaff.query.filter_by(salon_id=salon.id, is_active=True)
        .order_by(ServiceStaff.created_at.asc(), ServiceStaff.name.asc())
        .all()
    )
    svc_rows = _sort_services(SalonService.query.filter_by(salon_id=salon.id, is_active=True).all())
    return jsonify(
        {
            "enabled": True,
            "server_time": now.isoformat(),
            "timezone": salon.timezone,
            "popup_window_seconds": DETAILS_POPUP_WINDOW_SECONDS,
            "active_popup_queue": [
                {
                    "visit_id": str(v.id),
                    "customer_id": str(c.id),
                    "customer_name": c.display_name,
                    "member_code": c.member_code,
                    "stamped_at": v.stamped_at.isoformat(),
                    "details_expires_at": (v.stamped_at + timedelta(seconds=DETAILS_POPUP_WINDOW_SECONDS)).isoformat(),
                    "seconds_remaining": max(
                        0,
                        int(((v.stamped_at + timedelta(seconds=DETAILS_POPUP_WINDOW_SECONDS)) - now).total_seconds()),
                    ),
                }
                for v, c in active_rows
            ],
            "pending_count": int(pending_count),
            "service_staff": [_serialize_service_staff(r) for r in staff_rows],
            "services": [_serialize_service_option(r) for r in svc_rows],
        }
    )


@tracking.put("/api/salons/<salon_id>/visits/<uuid:visit_id>/details")
def save_visit_details(salon_id, visit_id):
    actor, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    if not salon.track_staff_services:
        return error("Turn on 'Track staff and services' in Settings before saving visit details.", 409, "tracking_disabled")

    data = request.get_json(silent=True) or {}
    raw_items = data.get("items")
    if not isinstance(raw_items, list) or len(raw_items) == 0:
        return error("Select at least one service and staff member before saving.", 400, "items_required")
    if len(raw_items) > MAX_SERVICES_PER_VISIT:
        return error(f"You can add up to {MAX_SERVICES_PER_VISIT} services per visit.", 400, "too_many_items")

    parsed_pairs: list[tuple[uuid.UUID, uuid.UUID]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            return error("Each item must include service_id and service_staff_id.", 400, "invalid_item")
        try:
            svc_id = uuid.UUID(str(item.get("service_id") or ""))
            stf_id = uuid.UUID(str(item.get("service_staff_id") or ""))
        except (ValueError, TypeError):
            return error("Select a valid service and staff member for each line.", 400, "invalid_item")
        parsed_pairs.append((svc_id, stf_id))

    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")

    scope = f"visit.details:{visit_id}"
    req_hash = canonical_request_hash(
        scope,
        {"items": [{"service_id": str(s), "service_staff_id": str(t)} for s, t in parsed_pairs]},
    )
    try:
        cached = lookup_idempotent_response(salon.id, scope, idem_key, req_hash)
        if cached is not None:
            return jsonify(cached[0]), cached[1]
    except IdempotencyConflictError as exc:
        return error(str(exc), 409, "idempotency_conflict")

    visit = db.session.execute(
        select(Visit)
        .where(Visit.id == visit_id, Visit.salon_id == salon.id)
        .with_for_update()
    ).scalar_one_or_none()
    if not visit:
        return error("Visit not found", 404, "visit_not_found")
    if visit.status != "stamped":
        return error("Cannot enter details for a voided visit.", 409, "visit_voided")
    if visit.details_status == "saved":
        return error(
            "These visit details are already saved and cannot be changed.",
            409,
            "details_locked",
        )

    svc_ids = {s for s, _ in parsed_pairs}
    stf_ids = {t for _, t in parsed_pairs}
    services_by_id = {
        s.id: s
        for s in SalonService.query.filter(
            SalonService.salon_id == salon.id,
            SalonService.id.in_(svc_ids),
            SalonService.is_active.is_(True),
        ).all()
    }
    staff_by_id = {
        t.id: t
        for t in ServiceStaff.query.filter(
            ServiceStaff.salon_id == salon.id,
            ServiceStaff.id.in_(stf_ids),
            ServiceStaff.is_active.is_(True),
        ).all()
    }
    for svc_id, stf_id in parsed_pairs:
        if svc_id not in services_by_id:
            return error("Selected service was not found or is hidden for this salon.", 400, "invalid_service")
        if stf_id not in staff_by_id:
            return error("Selected staff member was not found or is inactive for this salon.", 400, "invalid_service_staff")

    now = utcnow()
    created_rows: list[VisitService] = []
    snapshot_meta = []
    for idx, (svc_id, stf_id) in enumerate(parsed_pairs):
        svc = services_by_id[svc_id]
        stf = staff_by_id[stf_id]
        vs = VisitService(
            id=uuid.uuid4(),
            salon_id=salon.id,
            visit_id=visit.id,
            service_id=svc.id,
            service_staff_id=stf.id,
            service_name_snapshot=svc.name,
            price_minor_snapshot=int(svc.price_minor),
            currency_snapshot=svc.currency or "INR",
            staff_name_snapshot=stf.name,
            sort_order=idx * 10,
            created_at=now,
        )
        db.session.add(vs)
        created_rows.append(vs)
        snapshot_meta.append(
            {
                "service_id": str(svc.id),
                "service_name": svc.name,
                "price_minor": int(svc.price_minor),
                "currency": svc.currency or "INR",
                "service_staff_id": str(stf.id),
                "staff_name": stf.name,
            }
        )

    visit.tracking_enabled_at_visit = True
    visit.details_status = "saved"
    visit.details_saved_at = now
    visit.details_saved_by_staff_id = actor.id
    visit.service_id = parsed_pairs[0][0]

    record_audit(
        "visit.details_saved",
        salon_id=salon.id,
        actor_staff_id=actor.id,
        actor_type="staff",
        entity_type="visit",
        entity_id=visit.id,
        metadata={
            "items": snapshot_meta,
            "listed_value_minor": sum(m["price_minor"] for m in snapshot_meta),
            "locked": True,
        },
    )
    payload = {
        "ok": True,
        "visit_id": str(visit.id),
        "server_time": now.isoformat(),
        **visit_details_metadata(visit, created_rows, now),
    }
    save_idempotent_response(salon.id, scope, idem_key, req_hash, 200, payload)
    db.session.commit()
    return jsonify(payload), 200


@tracking.post("/api/salons/<salon_id>/visits/<uuid:visit_id>/details/skip")
def skip_visit_details(salon_id, visit_id):
    actor, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    try:
        idem_key = read_idempotency_key()
    except InvalidIdempotencyKeyError as exc:
        return error(str(exc), 400, "invalid_idempotency_key")
    scope = f"visit.details.skip:{visit_id}"
    req_hash = canonical_request_hash(scope, {"visit_id": str(visit_id)})
    try:
        cached = lookup_idempotent_response(salon.id, scope, idem_key, req_hash)
        if cached is not None:
            return jsonify(cached[0]), cached[1]
    except IdempotencyConflictError as exc:
        return error(str(exc), 409, "idempotency_conflict")

    visit = db.session.execute(
        select(Visit)
        .where(Visit.id == visit_id, Visit.salon_id == salon.id)
        .with_for_update()
    ).scalar_one_or_none()
    if not visit:
        return error("Visit not found", 404, "visit_not_found")
    if visit.status != "stamped":
        return error("Visit is voided.", 409, "visit_voided")
    if visit.details_status == "saved":
        return error(
            "These visit details are already saved and cannot be changed.",
            409,
            "details_locked",
        )

    now = utcnow()
    if visit.details_status != "skipped":
        visit.tracking_enabled_at_visit = True
        visit.details_status = "skipped"
        visit.details_skipped_at = now
        record_audit(
            "visit.details_skipped",
            salon_id=salon.id,
            actor_staff_id=actor.id,
            actor_type="staff",
            entity_type="visit",
            entity_id=visit.id,
            metadata={},
        )
    payload = {
        "ok": True,
        "visit_id": str(visit.id),
        "server_time": now.isoformat(),
        **visit_details_metadata(visit, [], now),
    }
    save_idempotent_response(salon.id, scope, idem_key, req_hash, 200, payload)
    db.session.commit()
    return jsonify(payload), 200


@tracking.get("/api/salons/<salon_id>/tracking/pending")
def tracking_pending(salon_id):
    _, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    now = utcnow()
    cutoff = now - timedelta(seconds=DETAILS_POPUP_WINDOW_SECONDS)
    rows = (
        db.session.execute(
            select(Visit, Customer)
            .join(Customer, Customer.id == Visit.customer_id)
            .where(
                Visit.salon_id == salon.id,
                Visit.status == "stamped",
                Visit.tracking_enabled_at_visit.is_(True),
                or_(
                    and_(Visit.details_status == "pending", Visit.stamped_at <= cutoff),
                    Visit.details_status == "skipped",
                ),
            )
            .order_by(Visit.stamped_at.desc())
            .limit(100)
        ).all()
    )
    staff_rows = (
        ServiceStaff.query.filter_by(salon_id=salon.id, is_active=True)
        .order_by(ServiceStaff.created_at.asc(), ServiceStaff.name.asc())
        .all()
    )
    svc_rows = _sort_services(SalonService.query.filter_by(salon_id=salon.id, is_active=True).all())
    return jsonify(
        {
            "enabled": bool(salon.track_staff_services),
            "server_time": now.isoformat(),
            "timezone": salon.timezone,
            "items": [
                {
                    "visit_id": str(v.id),
                    "customer_id": str(c.id),
                    "customer_name": c.display_name,
                    "member_code": c.member_code,
                    "stamped_at": v.stamped_at.isoformat(),
                    **visit_details_metadata(v, [], now),
                }
                for v, c in rows
            ],
            "service_staff": [_serialize_service_staff(r) for r in staff_rows],
            "services": [_serialize_service_option(r) for r in svc_rows],
        }
    )


@tracking.get("/api/salons/<salon_id>/tracking/history")
def tracking_history(salon_id):
    _, err = auth_guard(salon_id, "owner", "manager", "receptionist", "staff")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    try:
        start_date, end_date, start_utc, end_utc, _ = _date_bounds_utc(
            salon,
            (request.args.get("from") or "").strip() or None,
            (request.args.get("to") or "").strip() or None,
            default_days=30,
        )
    except ValueError as exc:
        return error(str(exc), 400)

    staff_filter_raw = (request.args.get("service_staff_id") or "").strip()
    service_filter_raw = (request.args.get("service_id") or "").strip()
    status_filter = (request.args.get("status") or "all").strip().lower()
    staff_filter = None
    service_filter = None
    try:
        if staff_filter_raw:
            staff_filter = uuid.UUID(staff_filter_raw)
        if service_filter_raw:
            service_filter = uuid.UUID(service_filter_raw)
    except ValueError:
        return error("Invalid filter ID", 400)

    q = (
        select(Visit, Customer)
        .join(Customer, Customer.id == Visit.customer_id)
        .where(Visit.salon_id == salon.id)
    )
    if start_utc:
        q = q.where(Visit.stamped_at >= start_utc)
    if end_utc:
        q = q.where(Visit.stamped_at < end_utc)
    if status_filter == "voided":
        q = q.where(Visit.status == "voided")
    elif status_filter in ("saved", "pending", "skipped"):
        q = q.where(Visit.status == "stamped", Visit.details_status == status_filter)

    rows = db.session.execute(q.order_by(Visit.stamped_at.desc()).limit(250)).all()
    vs_map = _load_visit_services_map(salon.id, [v.id for v, _ in rows])
    now = utcnow()
    items = []
    for v, c in rows:
        lines = vs_map.get(v.id, [])
        if staff_filter and not any(ln.service_staff_id == staff_filter for ln in lines):
            continue
        if service_filter and not any(ln.service_id == service_filter for ln in lines):
            continue
        items.append(
            {
                "visit_id": str(v.id),
                "customer_id": str(c.id),
                "customer_name": c.display_name,
                "member_code": c.member_code,
                "visit_status": v.status,
                "included_in_reports": v.status == "stamped" and v.details_status == "saved",
                "stamped_at": v.stamped_at.isoformat(),
                "voided_at": v.voided_at.isoformat() if v.voided_at else None,
                "void_reason": v.void_reason,
                **visit_details_metadata(v, lines, now),
            }
        )

    all_staff = ServiceStaff.query.filter_by(salon_id=salon.id).order_by(
        ServiceStaff.is_active.desc(), ServiceStaff.name.asc()
    ).all()
    all_services = _sort_services(SalonService.query.filter_by(salon_id=salon.id).all())
    return jsonify(
        {
            "enabled": bool(salon.track_staff_services),
            "server_time": now.isoformat(),
            "timezone": salon.timezone,
            "from": start_date.isoformat() if start_date else None,
            "to": end_date.isoformat() if end_date else None,
            "items": items,
            "staff_options": [_serialize_service_staff(r) for r in all_staff],
            "service_options": [_serialize_service_option(r) for r in all_services],
        }
    )


@tracking.get("/api/salons/<salon_id>/tracking/report")
def tracking_report(salon_id):
    _, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    try:
        start_date, end_date, start_utc, end_utc, tz = _date_bounds_utc(
            salon,
            (request.args.get("from") or "").strip() or None,
            (request.args.get("to") or "").strip() or None,
            default_days=30,
        )
    except ValueError as exc:
        return error(str(exc), 400)

    staff_filter_raw = (request.args.get("service_staff_id") or "").strip()
    service_filter_raw = (request.args.get("service_id") or "").strip()
    staff_filter = None
    service_filter = None
    try:
        if staff_filter_raw:
            staff_filter = uuid.UUID(staff_filter_raw)
        if service_filter_raw:
            service_filter = uuid.UUID(service_filter_raw)
    except ValueError:
        return error("Invalid filter ID", 400)

    # Strictly include stamped, saved visits only — voided visits are excluded from all report totals.
    q = (
        select(VisitService, Visit)
        .join(Visit, Visit.id == VisitService.visit_id)
        .where(
            VisitService.salon_id == salon.id,
            Visit.salon_id == salon.id,
            Visit.status == "stamped",
            Visit.details_status == "saved",
        )
    )
    if start_utc:
        q = q.where(Visit.stamped_at >= start_utc)
    if end_utc:
        q = q.where(Visit.stamped_at < end_utc)
    if staff_filter:
        q = q.where(VisitService.service_staff_id == staff_filter)
    if service_filter:
        q = q.where(VisitService.service_id == service_filter)

    rows = db.session.execute(q.order_by(Visit.stamped_at.desc())).all()
    all_staff = ServiceStaff.query.filter_by(salon_id=salon.id).order_by(
        ServiceStaff.is_active.desc(), ServiceStaff.name.asc()
    ).all()
    staff_active_map = {s.id: bool(s.is_active) for s in all_staff}
    all_services = _sort_services(SalonService.query.filter_by(salon_id=salon.id).all())
    svc_active_map = {s.id: bool(s.is_active) for s in all_services}

    seen_visits: set[uuid.UUID] = set()
    total_value = 0
    currency = "INR"
    by_date_map: dict[str, dict] = {}
    by_staff_map: dict[tuple[str, str], dict] = {}
    by_service_map: dict[tuple[str, str], dict] = {}

    for vs, v in rows:
        seen_visits.add(v.id)
        price = int(vs.price_minor_snapshot or 0)
        currency = vs.currency_snapshot or currency
        total_value += price

        local_day = v.stamped_at.astimezone(tz).date().isoformat()
        d_entry = by_date_map.setdefault(
            local_day,
            {"date": local_day, "visit_ids": set(), "services_count": 0, "listed_value_minor": 0},
        )
        d_entry["visit_ids"].add(v.id)
        d_entry["services_count"] += 1
        d_entry["listed_value_minor"] += price

        stf_key = (str(vs.service_staff_id) if vs.service_staff_id else "", vs.staff_name_snapshot)
        st_entry = by_staff_map.setdefault(
            stf_key,
            {
                "service_staff_id": str(vs.service_staff_id) if vs.service_staff_id else None,
                "staff_name": vs.staff_name_snapshot,
                "is_active": staff_active_map.get(vs.service_staff_id, False) if vs.service_staff_id else False,
                "visit_ids": set(),
                "services_count": 0,
                "listed_value_minor": 0,
            },
        )
        st_entry["visit_ids"].add(v.id)
        st_entry["services_count"] += 1
        st_entry["listed_value_minor"] += price

        svc_key = (str(vs.service_id) if vs.service_id else "", vs.service_name_snapshot)
        sv_entry = by_service_map.setdefault(
            svc_key,
            {
                "service_id": str(vs.service_id) if vs.service_id else None,
                "service_name": vs.service_name_snapshot,
                "is_active": svc_active_map.get(vs.service_id, False) if vs.service_id else False,
                "services_count": 0,
                "listed_value_minor": 0,
            },
        )
        sv_entry["services_count"] += 1
        sv_entry["listed_value_minor"] += price

    by_date = [
        {
            "date": k,
            "visits_count": len(v["visit_ids"]),
            "services_count": v["services_count"],
            "listed_value_minor": v["listed_value_minor"],
        }
        for k, v in sorted(by_date_map.items(), reverse=True)
    ]
    by_staff = [
        {
            "service_staff_id": v["service_staff_id"],
            "staff_name": v["staff_name"],
            "is_active": v["is_active"],
            "visits_count": len(v["visit_ids"]),
            "services_count": v["services_count"],
            "listed_value_minor": v["listed_value_minor"],
        }
        for v in sorted(by_staff_map.values(), key=lambda x: (-x["listed_value_minor"], -x["services_count"], x["staff_name"]))
    ]
    by_service = sorted(
        by_service_map.values(),
        key=lambda x: (-x["listed_value_minor"], -x["services_count"], x["service_name"]),
    )

    return jsonify(
        {
            "enabled": bool(salon.track_staff_services),
            "timezone": salon.timezone,
            "from": start_date.isoformat() if start_date else None,
            "to": end_date.isoformat() if end_date else None,
            "value_label": "Listed service value",
            "value_note": "Based on menu prices at the time of each visit — not payment received.",
            "totals": {
                "visits_count": len(seen_visits),
                "services_count": len(rows),
                "listed_value_minor": total_value,
                "currency": currency,
            },
            "by_date": by_date,
            "by_staff": by_staff,
            "by_service": by_service,
            "staff_options": [_serialize_service_staff(r) for r in all_staff],
            "service_options": [_serialize_service_option(r) for r in all_services],
        }
    )


def _csv_cell(value) -> str:
    s = "" if value is None else str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


@tracking.get("/api/salons/<salon_id>/tracking/export.csv")
def export_visit_logs_csv(salon_id):
    """Download filtered visit & service logs as an on-demand in-memory CSV (formula-injection safe)."""
    actor, err = auth_guard(salon_id, "owner", "manager")
    if err:
        return err
    salon = get_salon(salon_id)
    if not salon:
        return error("Salon not found", 404)
    try:
        start_date, end_date, start_utc, end_utc, tz = _date_bounds_utc(
            salon,
            (request.args.get("from") or "").strip() or None,
            (request.args.get("to") or "").strip() or None,
            default_days=30,
        )
    except ValueError as exc:
        return error(str(exc), 400)

    staff_filter_raw = (request.args.get("service_staff_id") or "").strip()
    service_filter_raw = (request.args.get("service_id") or "").strip()
    status_filter = (request.args.get("status") or "all").strip().lower()
    staff_filter = None
    service_filter = None
    try:
        if staff_filter_raw:
            staff_filter = uuid.UUID(staff_filter_raw)
        if service_filter_raw:
            service_filter = uuid.UUID(service_filter_raw)
    except ValueError:
        return error("Invalid filter ID", 400)

    q = (
        select(Visit, Customer)
        .join(Customer, Customer.id == Visit.customer_id)
        .where(Visit.salon_id == salon.id)
    )
    if start_utc:
        q = q.where(Visit.stamped_at >= start_utc)
    if end_utc:
        q = q.where(Visit.stamped_at < end_utc)
    if status_filter == "voided":
        q = q.where(Visit.status == "voided")
    elif status_filter in ("saved", "pending", "skipped"):
        q = q.where(Visit.status == "stamped", Visit.details_status == status_filter)

    rows = db.session.execute(q.order_by(Visit.stamped_at.desc()).limit(5000)).all()
    vs_map = _load_visit_services_map(salon.id, [v.id for v, _ in rows])

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "visit_date",
            "visit_time",
            "visit_id",
            "member_code",
            "customer_name",
            "visit_status",
            "details_status",
            "details_locked",
            "service_name",
            "staff_name",
            "listed_service_value",
            "currency",
            "included_in_reports",
            "saved_at",
            "void_reason",
        ]
    )

    exported_rows = 0
    for v, c in rows:
        lines = vs_map.get(v.id, [])
        if staff_filter and not any(ln.service_staff_id == staff_filter for ln in lines):
            continue
        if service_filter and not any(ln.service_id == service_filter for ln in lines):
            continue

        local_dt = v.stamped_at.astimezone(tz)
        saved_str = v.details_saved_at.astimezone(tz).isoformat() if v.details_saved_at else ""
        included = "yes" if (v.status == "stamped" and v.details_status == "saved") else "no"
        locked = "yes" if v.details_status == "saved" else "no"

        if lines:
            for ln in lines:
                if staff_filter and ln.service_staff_id != staff_filter:
                    continue
                if service_filter and ln.service_id != service_filter:
                    continue
                writer.writerow(
                    [
                        _csv_cell(local_dt.date().isoformat()),
                        _csv_cell(local_dt.strftime("%H:%M")),
                        _csv_cell(v.id),
                        _csv_cell(c.member_code),
                        _csv_cell(c.display_name),
                        _csv_cell(v.status),
                        _csv_cell(v.details_status),
                        locked,
                        _csv_cell(ln.service_name_snapshot),
                        _csv_cell(ln.staff_name_snapshot),
                        f"{(int(ln.price_minor_snapshot or 0) / 100):.2f}",
                        _csv_cell(ln.currency_snapshot or "INR"),
                        included,
                        _csv_cell(saved_str),
                        _csv_cell(v.void_reason or ""),
                    ]
                )
                exported_rows += 1
        else:
            writer.writerow(
                [
                    _csv_cell(local_dt.date().isoformat()),
                    _csv_cell(local_dt.strftime("%H:%M")),
                    _csv_cell(v.id),
                    _csv_cell(c.member_code),
                    _csv_cell(c.display_name),
                    _csv_cell(v.status),
                    _csv_cell(v.details_status),
                    locked,
                    "",
                    "",
                    "",
                    "",
                    "no",
                    _csv_cell(saved_str),
                    _csv_cell(v.void_reason or ""),
                ]
            )
            exported_rows += 1

    record_audit(
        "visit.logs_exported_csv",
        salon_id=salon.id,
        actor_staff_id=actor.id,
        actor_type="staff",
        entity_type="salon",
        entity_id=salon.id,
        metadata={
            "from": start_date.isoformat() if start_date else None,
            "to": end_date.isoformat() if end_date else None,
            "status": status_filter,
            "rows": exported_rows,
        },
    )
    db.session.commit()

    fname = f"visit-logs-{start_date.isoformat() if start_date else 'all'}-to-{end_date.isoformat() if end_date else 'today'}.csv"
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
