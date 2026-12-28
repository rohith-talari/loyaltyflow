"""Google review URL validation and policy-compliant click tracking.

Google prohibits incentivizing reviews (no stamps, badges, or rewards) and
prohibits selective filtering (review gating). This module only validates the
owner's official Google review link and records voluntary button clicks — it
never awards stamps or claims a review was posted.
"""
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse
import sqlalchemy as sa
from .db_types import GUID, UTCDateTime
from .extensions import db

_GOOGLE_HOST_RE = re.compile(
    r"^(?:g\.page|maps\.app\.goo\.gl|goo\.gl|(?:(?:www|maps|search)\.)?google\.[a-z]{2,}(?:\.[a-z]{2})?)$",
    re.IGNORECASE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def validate_google_review_url(raw: str | None) -> tuple[str | None, str | None]:
    """Validate an optional owner-supplied Google review URL.

    Returns (normalized_url_or_none, error_message_or_none).
    """
    value = str(raw or "").strip()
    if not value:
        return None, None
    if len(value) > 500:
        return None, "Google review link must be 500 characters or fewer"
    parsed = urlparse(value)
    if parsed.scheme != "https":
        return None, "Google review link must start with https://"
    if parsed.username or parsed.password:
        return None, "Google review link must not contain credentials"
    host = (parsed.hostname or "").lower()
    if not host or not _GOOGLE_HOST_RE.match(host):
        return None, "Enter a valid Google review or Google Maps link (e.g. https://g.page/r/.../review)"
    return value, None


def has_google_review_column() -> bool:
    """Check whether salons.google_review_url exists without crashing older DBs."""
    try:
        bind = db.session.get_bind()
        if bind.dialect.name == "postgresql":
            row = db.session.execute(
                sa.text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'salons' AND column_name = 'google_review_url' LIMIT 1"
                )
            ).first()
            return bool(row)
        rows = db.session.execute(sa.text("PRAGMA table_info(salons)")).all()
        return any(r[1] == "google_review_url" for r in rows)
    except Exception:
        return False


def has_google_reviews_table() -> bool:
    """Check whether salon_google_review_clicks exists."""
    return has_google_review_clicks_table()


def has_google_review_clicks_table() -> bool:
    try:
        bind = db.session.get_bind()
        if bind.dialect.name == "postgresql":
            row = db.session.execute(
                sa.text(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'salon_google_review_clicks' LIMIT 1"
                )
            ).first()
            return bool(row)
        row = db.session.execute(
            sa.text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='salon_google_review_clicks' LIMIT 1")
        ).first()
        return bool(row)
    except Exception:
        return False


def get_salon_google_review_url(salon_id) -> str | None:
    if not salon_id or not has_google_review_column():
        return None
    stmt = sa.text("SELECT google_review_url FROM salons WHERE id = :id").bindparams(
        sa.bindparam("id", type_=GUID())
    )
    val = db.session.execute(stmt, {"id": salon_id}).scalar()
    return str(val).strip() if val else None


def set_salon_google_review_url(salon_id, url: str | None) -> bool:
    """Persist validated URL respecting RLS. Returns False if migration 0011 is not applied."""
    if not has_google_review_column():
        return False
    stmt = sa.text("UPDATE salons SET google_review_url = :url WHERE id = :id").bindparams(
        sa.bindparam("id", type_=GUID())
    )
    db.session.execute(stmt, {"url": url, "id": salon_id})
    return True


def resolve_customer_review_info(salon, customer_id=None) -> dict:
    """Return owner-configured official Google review link for voluntary display to every customer."""
    if not salon:
        return {
            "google_review_url": None,
            "google_review_direct": False,
            "google_review_status": None,
            "google_review_supported": False,
            "google_review_stamps_awarded": 0,
        }
    direct = get_salon_google_review_url(salon.id)
    return {
        "google_review_url": direct or None,
        "google_review_direct": bool(direct),
        "google_review_status": None,
        "google_review_supported": has_google_review_clicks_table(),
        "google_review_stamps_awarded": 0,
    }


def record_google_review_click(*, salon_id, customer_id, visit_id=None) -> tuple[dict | None, str | None, int]:
    """Record a button click on 'Review us on Google' (never claims a review was posted)."""
    if not get_salon_google_review_url(salon_id):
        return None, "This salon has not configured a Google review link yet.", 400
    now = _utcnow()
    click_id = uuid.uuid4()
    valid_visit_id = None
    if visit_id:
        try:
            from .models import Visit

            cand = uuid.UUID(str(visit_id))
            v = Visit.query.filter_by(id=cand, salon_id=salon_id, customer_id=customer_id).first()
            if v:
                valid_visit_id = v.id
        except (ValueError, TypeError):
            valid_visit_id = None

    if has_google_review_clicks_table():
        from .models import SalonGoogleReviewClick

        db.session.add(
            SalonGoogleReviewClick(
                id=click_id,
                salon_id=salon_id,
                customer_id=customer_id,
                visit_id=valid_visit_id,
                clicked_at=now,
            )
        )
    from .models import AuditLog

    db.session.add(
        AuditLog(
            salon_id=salon_id,
            actor_type="customer",
            event_type="review.link_clicked",
            entity_type="salon",
            entity_id=salon_id,
            metadata_json={
                "customer_id": str(customer_id),
                "visit_id": str(valid_visit_id) if valid_visit_id else None,
            },
            created_at=now,
        )
    )
    db.session.commit()
    return {"recorded": True, "clicked_at": now.isoformat()}, None, 201


def count_salon_review_clicks(salon_id) -> int:
    if not salon_id or not has_google_review_clicks_table():
        return 0
    from .models import SalonGoogleReviewClick

    return int(SalonGoogleReviewClick.query.filter_by(salon_id=salon_id).count())


def list_salon_reviews(salon_id) -> list[dict]:
    """Legacy read compatibility — returns empty list for reward claims (review rewards are disabled)."""
    return []


def submit_google_review_claim(*, salon_id, customer_id, reviewer_name: str):
    return (
        None,
        "Stamps and rewards for Google reviews are disabled to comply with Google policy.",
        410,
    )


def decide_google_review_claim(*, salon_id, review_id, staff_id, approve: bool):
    return (
        None,
        "Stamps and rewards for Google reviews are disabled to comply with Google policy.",
        410,
    )
