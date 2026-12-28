"""Idempotency key validation, payload hashing, replay lookup, and response caching."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from flask import current_app, request
from sqlalchemy import select
from .extensions import db
from .models import IdempotencyKey


class IdempotencyConflictError(Exception):
    pass


class InvalidIdempotencyKeyError(Exception):
    pass


def read_idempotency_key() -> str | None:
    raw = request.headers.get("Idempotency-Key")
    if raw is None:
        return None
    key = raw.strip()
    if not key:
        return None
    if len(key) > 128 or not key.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise InvalidIdempotencyKeyError("Idempotency-Key must be 1-128 printable ASCII characters without spaces")
    return key


def canonical_request_hash(scope: str, payload: dict) -> str:
    encoded = json.dumps({"scope": scope, "payload": payload}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def lookup_idempotent_response(salon_id, scope: str, key: str | None, req_hash: str) -> tuple[dict, int] | None:
    if not key:
        return None
    now = datetime.now(timezone.utc)
    row = db.session.execute(
        select(IdempotencyKey).where(
            IdempotencyKey.salon_id == salon_id,
            IdempotencyKey.scope == scope,
            IdempotencyKey.key == key,
        )
    ).scalar_one_or_none()
    if not row:
        return None
    if row.expires_at <= now:
        db.session.delete(row)
        db.session.flush()
        return None
    if row.request_hash != req_hash:
        raise IdempotencyConflictError("Idempotency-Key was already used with a different request payload")
    return row.response_body, row.response_status


def save_idempotent_response(salon_id, scope: str, key: str | None, req_hash: str, status: int, body: dict) -> None:
    if not key:
        return
    ttl_hours = current_app.config.get("IDEMPOTENCY_TTL_HOURS", 24)
    now = datetime.now(timezone.utc)
    db.session.add(
        IdempotencyKey(
            salon_id=salon_id,
            scope=scope,
            key=key,
            request_hash=req_hash,
            response_status=status,
            response_body=body,
            expires_at=now + timedelta(hours=ttl_hours),
        )
    )
