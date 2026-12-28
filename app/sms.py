"""Pluggable SMS delivery adapter (Brevo Transactional SMS API, Twilio REST API, generic webhook, or local dev logging)."""
import base64
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from flask import current_app

_sms_error_local = threading.local()


def _redact_sms_error(text: str | None) -> str:
    if not text:
        return "SMS provider rejected the request"
    cleaned = re.sub(r"(?i)(bearer|basic)\s+[A-Za-z0-9\-_\.=+/]+", r"\1 [REDACTED]", str(text))
    cleaned = re.sub(r"xkeysib-[A-Za-z0-9\-_]+", "[REDACTED_BREVO_KEY]", cleaned)
    cleaned = re.sub(r"AC[0-9a-fA-F]{32}", "[REDACTED_SID]", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:180]


def _brevo_sms_sender(raw: str | None) -> str:
    """Brevo sender must be <=11 alphanumeric chars or <=15 numeric digits."""
    cleaned = "".join(ch for ch in (raw or "") if ch.isalnum())
    if not cleaned:
        return "LoyaltyFlow"
    if cleaned.isdigit():
        return cleaned[:15]
    return cleaned[:11]


def _active_sms_provider(cfg) -> str:
    explicit = str(cfg.get("SMS_PROVIDER") or "").strip().lower()
    has_twilio = bool(
        str(cfg.get("TWILIO_ACCOUNT_SID") or "").strip()
        and str(cfg.get("TWILIO_AUTH_TOKEN") or "").strip()
        and str(cfg.get("TWILIO_FROM_NUMBER") or "").strip()
    )
    has_webhook = bool(str(cfg.get("SMS_WEBHOOK_URL") or "").strip())
    has_brevo = bool(
        str(cfg.get("BREVO_API_KEY") or "").strip()
        and (bool(cfg.get("BREVO_SMS_ENABLED")) or explicit == "brevo")
    )
    has_dev = bool(cfg.get("ENV") == "development" and cfg.get("DEV_LOG_SMS"))

    if explicit == "brevo":
        return "brevo" if has_brevo else "none"
    if explicit == "twilio":
        return "twilio" if has_twilio else "none"
    if explicit == "webhook":
        return "webhook" if has_webhook else "none"
    if explicit == "dev_log":
        return "dev_log" if has_dev else "none"

    if has_twilio:
        return "twilio"
    if has_webhook:
        return "webhook"
    if has_brevo:
        return "brevo"
    if has_dev:
        return "dev_log"
    return "none"


def get_last_sms_error() -> tuple[str | None, str | None]:
    """Return (code, redacted_message) for the most recent deliver_sms failure on this thread."""
    return getattr(_sms_error_local, "last", (None, None))


def sms_provider_status(cfg=None) -> dict:
    """Return active SMS transport info without exposing secrets."""
    c = cfg if cfg is not None else current_app.config
    provider = _active_sms_provider(c)
    return {"configured": provider != "none", "provider": provider}


def normalize_phone(phone: str | None, *, default_country_code: str = "+91") -> str | None:
    if not phone:
        return None
    raw = str(phone).strip()
    if not raw:
        return None
    has_plus = raw.startswith("+")
    cleaned = "".join(ch for ch in raw if ch.isdigit() or ch == "+")
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
        has_plus = True
    digits = "".join(ch for ch in cleaned if ch.isdigit())
    if len(digits) < 7 or len(digits) > 15:
        return None
    if has_plus:
        return f"+{digits}"
    # Local 10-digit Indian mobile numbers (starting 6-9) should not become +98/+86 etc.
    if len(digits) == 10 and digits[0] in "6789" and default_country_code:
        cc = default_country_code if default_country_code.startswith("+") else f"+{default_country_code}"
        return f"{cc}{digits}"
    return f"+{digits}"


def format_sms_body(
    *,
    text: str,
    salon_name: str | None = None,
    salon_code: str | None = None,
    include_opt_out: bool = True,
    max_len: int = 320,
) -> str:
    """Format an SMS body prefixed with the salon name/code while preserving opt-out text."""
    body = text.strip()
    label = f"{salon_name} ({salon_code})" if (salon_name and salon_code) else (salon_name or salon_code or "")
    prefix = f"{label}: " if (label and not body.startswith(label)) else ""
    suffix = " Reply STOP to opt out." if (include_opt_out and "STOP" not in body.upper()) else ""
    budget = max(0, max_len - len(prefix) - len(suffix))
    if len(body) > budget:
        body = body[: max(0, budget - 1)].rstrip() + ("…" if budget > 0 else "")
    return f"{prefix}{body}{suffix}"[:max_len]


def deliver_sms(
    *,
    to: str,
    text: str,
    salon_name: str | None = None,
    salon_code: str | None = None,
    include_opt_out: bool = True,
    sms_type: str = "marketing",
) -> bool:
    """Deliver a marketing/reminder or transactional OTP SMS via Brevo, Twilio, webhook, or dev log."""
    _sms_error_local.last = (None, None)
    cfg = current_app.config
    default_cc = str(cfg.get("DEFAULT_SMS_COUNTRY_CODE") or "+91")
    phone = normalize_phone(to, default_country_code=default_cc)
    if not phone:
        _sms_error_local.last = ("invalid_phone", "Phone number is invalid.")
        return False

    body = format_sms_body(
        text=text,
        salon_name=salon_name,
        salon_code=salon_code,
        include_opt_out=include_opt_out,
    )

    provider = _active_sms_provider(cfg)

    if provider == "twilio":
        sid = str(cfg.get("TWILIO_ACCOUNT_SID") or "").strip()
        token = str(cfg.get("TWILIO_AUTH_TOKEN") or "").strip()
        from_num = str(cfg.get("TWILIO_FROM_NUMBER") or "").strip()
        url = f"https://api.twilio.com/2010-04-01/Accounts/{urllib.parse.quote(sid)}/Messages.json"
        payload = urllib.parse.urlencode({"To": phone, "From": from_num, "Body": body}).encode("utf-8")
        auth = base64.b64encode(f"{sid}:{token}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Basic {auth}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    _sms_error_local.last = ("sms_send_failed", f"Twilio returned HTTP {resp.status}")
                return ok
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"Twilio HTTP {exc.code}: {detail}"))
            return False
        except (urllib.error.URLError, OSError) as exc:
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"Twilio network error: {exc}"))
            return False

    if provider == "webhook":
        webhook_url = str(cfg.get("SMS_WEBHOOK_URL") or "").strip()
        headers = {"Content-Type": "application/json"}
        wh_token = str(cfg.get("SMS_WEBHOOK_TOKEN") or "").strip()
        if wh_token:
            headers["Authorization"] = f"Bearer {wh_token}"
        payload = json.dumps(
            {
                "to": phone,
                "message": body,
                "sender": salon_name or "LoyaltyFlow",
                "salon_code": salon_code or "",
            }
        ).encode("utf-8")
        req = urllib.request.Request(webhook_url, data=payload, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    _sms_error_local.last = ("sms_send_failed", f"SMS webhook returned HTTP {resp.status}")
                return ok
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"SMS webhook HTTP {exc.code}: {detail}"))
            return False
        except (urllib.error.URLError, OSError) as exc:
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"SMS webhook error: {exc}"))
            return False

    if provider == "brevo":
        brevo_key = str(cfg.get("BREVO_API_KEY") or "").strip()
        brevo_url = str(cfg.get("BREVO_SMS_API_URL") or "https://api.brevo.com/v3/transactionalSMS/send").strip()
        sender = _brevo_sms_sender(str(cfg.get("BREVO_SMS_SENDER") or "").strip())
        kind = "transactional" if sms_type == "transactional" else "marketing"
        payload = json.dumps(
            {
                "sender": sender,
                "recipient": phone.lstrip("+"),
                "content": body,
                "type": kind,
                "unicodeEnabled": any(ord(ch) > 127 for ch in body),
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            brevo_url,
            data=payload,
            method="POST",
            headers={
                "accept": "application/json",
                "api-key": brevo_key,
                "content-type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    _sms_error_local.last = ("sms_send_failed", f"Brevo SMS returned HTTP {resp.status}")
                return ok
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"Brevo SMS HTTP {exc.code}: {detail}"))
            return False
        except (urllib.error.URLError, OSError) as exc:
            _sms_error_local.last = ("sms_send_failed", _redact_sms_error(f"Brevo SMS network error: {exc}"))
            return False

    if provider == "dev_log":
        print(f"[DEV SMS] to={phone} body={body}", flush=True)
        return True

    _sms_error_local.last = (
        "sms_unconfigured",
        "SMS reminders aren't connected yet. Please contact support to enable text messages.",
    )
    return False


# ---------- Per-Salon & Shared Global Daily SMS Quota (reserves OTP headroom) ----------

def _sms_quota_limits(cfg) -> tuple[int, int, int]:
    daily_cap = max(1, int(cfg.get("SMS_DAILY_GLOBAL_LIMIT", 200)))
    otp_reserved = max(0, min(daily_cap, int(cfg.get("SMS_OTP_RESERVED_DAILY", 50))))
    marketing_cap = max(0, daily_cap - otp_reserved)
    return daily_cap, otp_reserved, marketing_cap


def _ensure_sms_quota_row(usage_date, daily_cap: int, now):
    from sqlalchemy import select
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    from .extensions import db
    from .models import SmsQuotaUsage

    ins = pg_insert if db.engine.dialect.name == "postgresql" else sqlite_insert
    stmt = (
        ins(SmsQuotaUsage)
        .values(
            usage_date=usage_date,
            transactional_sent=0,
            marketing_sent=0,
            daily_cap=daily_cap,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=["usage_date"])
    )
    db.session.execute(stmt)
    row = db.session.execute(
        select(SmsQuotaUsage).where(SmsQuotaUsage.usage_date == usage_date).with_for_update()
    ).scalar_one()
    row.daily_cap = daily_cap
    return row


def get_sms_quota_snapshot(cfg, *, now_utc=None) -> dict:
    from datetime import datetime, timezone
    from .extensions import db
    from .models import SmsQuotaUsage

    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    daily_cap, otp_reserved, marketing_cap = _sms_quota_limits(cfg)
    row = db.session.get(SmsQuotaUsage, ref.date())
    tx = int(row.transactional_sent) if row else 0
    mkt = int(row.marketing_sent) if row else 0
    total_remaining = max(0, daily_cap - (tx + mkt))
    return {
        "usage_date": ref.date().isoformat(),
        "daily_cap": daily_cap,
        "otp_reserved": otp_reserved,
        "marketing_cap": marketing_cap,
        "transactional_sent": tx,
        "marketing_sent": mkt,
        "marketing_remaining": min(total_remaining, max(0, marketing_cap - mkt)),
        "transactional_remaining": total_remaining,
    }


def reserve_sms_quota(priority: str, cfg, *, now_utc=None) -> tuple[bool, str | None]:
    from datetime import datetime, timezone
    from .extensions import db

    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    daily_cap, _otp_reserved, marketing_cap = _sms_quota_limits(cfg)
    row = _ensure_sms_quota_row(ref.date(), daily_cap, ref)
    total_used = int(row.transactional_sent) + int(row.marketing_sent)

    if priority == "transactional":
        if total_used >= daily_cap:
            db.session.rollback()
            return False, "global_daily_sms_quota_exhausted"
        row.transactional_sent = int(row.transactional_sent) + 1
        row.updated_at = ref
        db.session.commit()
        return True, None

    if int(row.marketing_sent) >= marketing_cap or total_used >= daily_cap:
        db.session.rollback()
        return False, "sms_marketing_quota_reserved_for_otp"
    row.marketing_sent = int(row.marketing_sent) + 1
    row.updated_at = ref
    db.session.commit()
    return True, None


def release_sms_quota(priority: str, *, now_utc=None) -> None:
    from datetime import datetime, timezone
    from sqlalchemy import select
    from .extensions import db
    from .models import SmsQuotaUsage

    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    row = db.session.execute(
        select(SmsQuotaUsage).where(SmsQuotaUsage.usage_date == ref.date()).with_for_update()
    ).scalar_one_or_none()
    if not row:
        return
    if priority == "transactional" and int(row.transactional_sent) > 0:
        row.transactional_sent = int(row.transactional_sent) - 1
    elif priority != "transactional" and int(row.marketing_sent) > 0:
        row.marketing_sent = int(row.marketing_sent) - 1
    row.updated_at = ref
    db.session.commit()


def salon_marketing_sms_sent_today(salon_id, *, now_utc=None) -> int:
    from datetime import datetime, timezone
    from sqlalchemy import func
    from .extensions import db
    from .models import Message

    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    start_of_day = datetime(ref.year, ref.month, ref.day, tzinfo=timezone.utc)
    return int(
        db.session.query(func.count(Message.id))
        .filter(
            Message.salon_id == salon_id,
            Message.channel == "sms",
            Message.priority == "marketing",
            Message.status == "sent",
            Message.sent_at >= start_of_day,
        )
        .scalar()
        or 0
    )
