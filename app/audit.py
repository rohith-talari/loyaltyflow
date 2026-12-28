"""Immutable audit event helper with request correlation and secret scrubbing."""
from flask import g, has_request_context
from .extensions import db
from .logging_utils import redact
from .models import AuditLog


def mask_email(value: str | None) -> str:
    s = str(value or "").strip()
    if not s or "@" not in s:
        return ""
    local, domain = s.split("@", 1)
    l_mask = (local[:1] + "***") if local else "***"
    parts = domain.split(".")
    d_head = parts[0][:1] + "***" if parts[0] else "***"
    d_tail = ".".join(parts[1:])
    return f"{l_mask}@{d_head}" + (f".{d_tail}" if d_tail else "")


def mask_phone(value: str | None) -> str:
    s = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(s) < 4:
        return "****" if s else ""
    return ("*" * max(4, len(s) - 4)) + s[-4:]


def mask_contact_in_metadata(value):
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in ("email", "owner_email", "reply_to", "reply_to_email", "salon_email") and isinstance(v, str):
                out[k] = mask_email(v)
            elif kl in ("phone", "mobile", "recipient") and isinstance(v, str):
                out[k] = mask_email(v) if "@" in v else mask_phone(v)
            else:
                out[k] = mask_contact_in_metadata(v)
        return out
    if isinstance(value, list):
        return [mask_contact_in_metadata(v) for v in value]
    return value


def record_audit(
    event_type: str,
    *,
    salon_id=None,
    actor_staff_id=None,
    actor_type: str = "system",
    entity_type: str | None = None,
    entity_id=None,
    metadata: dict | None = None,
) -> AuditLog:
    req_id = getattr(g, "request_id", None) if has_request_context() else None
    safe_meta = redact(metadata or {})
    if salon_id is None and db.engine.dialect.name == "postgresql":
        from .db_rls import insert_system_audit

        insert_system_audit(
            actor_staff_id=actor_staff_id,
            actor_type=actor_type,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            request_id=req_id,
            metadata=safe_meta,
        )
        return None
    entry = AuditLog(
        salon_id=salon_id,
        actor_staff_id=actor_staff_id,
        actor_type=actor_type,
        event_type=event_type,
        entity_type=entity_type,
        entity_id=entity_id,
        request_id=req_id,
        metadata_json=safe_meta,
    )
    db.session.add(entry)
    return entry
