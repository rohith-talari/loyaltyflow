"""Per-salon email provider adapter (SMTP primary via SMTP_HOST/PORT/USER/PASS/SENDER_EMAIL,
plus optional Brevo / Amazon SES v2 / local dev logging) and daily quota tracking.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .extensions import db
from .models import EmailQuotaUsage, Message

DEFAULT_BREVO_URL = "https://api.brevo.com/v3/smtp/email"


@dataclass
class EmailPayload:
    to: str
    subject: str
    text: str
    from_email: str
    from_name: str = ""
    reply_to: str | None = None
    unsubscribe_url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class EmailSendResult:
    ok: bool
    provider: str
    provider_message_id: str | None = None
    error: str | None = None


class EmailProvider:
    name: str = "base"

    def send(self, payload: EmailPayload) -> EmailSendResult:
        raise NotImplementedError


class SmtpEmailProvider(EmailProvider):
    """Per-salon SMTP transport configured via SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SENDER_EMAIL."""

    name = "smtp"

    def __init__(self, *, host: str, port: int, use_tls: bool, use_ssl: bool, user: str, password: str, timeout: int = 20):
        self.host = host
        self.port = port
        self.use_tls = use_tls
        self.use_ssl = use_ssl
        self.user = user
        self.password = password
        self.timeout = timeout

    def send(self, payload: EmailPayload) -> EmailSendResult:
        if not self.host or not payload.from_email:
            return EmailSendResult(ok=False, provider=self.name, error="SMTP_HOST or SENDER_EMAIL is missing")
        mail = EmailMessage()
        mail["From"] = f"{payload.from_name} <{payload.from_email}>" if payload.from_name else payload.from_email
        mail["To"] = payload.to
        mail["Subject"] = payload.subject
        if payload.reply_to:
            mail["Reply-To"] = payload.reply_to
        for hk, hv in (payload.headers or {}).items():
            mail[hk] = hv
        body_text = payload.text
        if payload.unsubscribe_url:
            mail["List-Unsubscribe"] = f"<{payload.unsubscribe_url}>"
            mail["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
            body_text = f"{body_text}\n\nUnsubscribe anytime: {payload.unsubscribe_url}"
        mail.set_content(body_text)
        try:
            if self.use_ssl or self.port == 465:
                with smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout) as smtp:
                    if self.user:
                        smtp.login(self.user, self.password)
                    smtp.send_message(mail)
            else:
                with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as smtp:
                    if self.use_tls:
                        smtp.starttls()
                    if self.user:
                        smtp.login(self.user, self.password)
                    smtp.send_message(mail)
            return EmailSendResult(ok=True, provider=self.name)
        except (OSError, smtplib.SMTPException) as exc:
            return EmailSendResult(ok=False, provider=self.name, error=str(exc)[:255])


class BrevoEmailProvider(EmailProvider):
    name = "brevo"

    def __init__(self, *, api_key: str, api_url: str = DEFAULT_BREVO_URL, timeout: int = 20):
        self.api_key = api_key
        self.api_url = api_url or DEFAULT_BREVO_URL
        self.timeout = timeout

    def send(self, payload: EmailPayload) -> EmailSendResult:
        if not self.api_key or not payload.from_email:
            return EmailSendResult(ok=False, provider=self.name, error="BREVO_API_KEY or SENDER_EMAIL is missing")

        body_text = payload.text
        headers = dict(payload.headers or {})
        if payload.unsubscribe_url:
            headers.setdefault("List-Unsubscribe", f"<{payload.unsubscribe_url}>")
            headers.setdefault("List-Unsubscribe-Post", "List-Unsubscribe=One-Click")
            body_text = f"{body_text}\n\nUnsubscribe anytime: {payload.unsubscribe_url}"

        body: dict = {
            "sender": {"email": payload.from_email, "name": payload.from_name or "LoyaltyFlow"},
            "to": [{"email": payload.to}],
            "subject": payload.subject,
            "textContent": body_text,
        }
        if payload.reply_to:
            body["replyTo"] = {"email": payload.reply_to}
        if headers:
            body["headers"] = headers

        req = urllib.request.Request(
            self.api_url,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "api-key": self.api_key,
                "accept": "application/json",
                "content-type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw.strip().startswith("{") else {}
                msg_id = parsed.get("messageId")
                return EmailSendResult(
                    ok=200 <= resp.status < 300,
                    provider=self.name,
                    provider_message_id=str(msg_id)[:128] if msg_id else None,
                )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            return EmailSendResult(ok=False, provider=self.name, error=f"Brevo HTTP {exc.code}: {detail}")
        except urllib.error.URLError as exc:
            return EmailSendResult(ok=False, provider=self.name, error=f"Brevo network error: {exc.reason}"[:255])


def _sigv4_sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def build_ses_v2_signed_request(
    *,
    payload: EmailPayload,
    access_key: str,
    secret_key: str,
    region: str = "ap-south-1",
    session_token: str = "",
    now_utc: datetime | None = None,
) -> tuple[str, bytes, dict[str, str]]:
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    clean_region = (region or "ap-south-1").strip()
    host = f"email.{clean_region}.amazonaws.com"
    canonical_uri = "/v2/email/outbound-emails"
    endpoint = f"https://{host}{canonical_uri}"

    mail = EmailMessage()
    mail["From"] = f"{payload.from_name} <{payload.from_email}>" if payload.from_name else payload.from_email
    mail["To"] = payload.to
    mail["Subject"] = payload.subject
    if payload.reply_to:
        mail["Reply-To"] = payload.reply_to
    body_text = payload.text
    for hk, hv in (payload.headers or {}).items():
        mail[hk] = hv
    if payload.unsubscribe_url:
        mail["List-Unsubscribe"] = f"<{payload.unsubscribe_url}>"
        mail["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        body_text = f"{body_text}\n\nUnsubscribe anytime: {payload.unsubscribe_url}"
    mail.set_content(body_text)

    body_bytes = json.dumps(
        {
            "FromEmailAddress": payload.from_email,
            "Destination": {"ToAddresses": [payload.to]},
            "Content": {"Raw": {"Data": base64.b64encode(mail.as_bytes()).decode("ascii")}},
        }
    ).encode("utf-8")
    payload_hash = hashlib.sha256(body_bytes).hexdigest()

    headers_lower = {
        "content-type": "application/json",
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if session_token:
        headers_lower["x-amz-security-token"] = session_token

    sorted_keys = sorted(headers_lower.keys())
    canonical_headers = "".join(f"{k}:{headers_lower[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)
    canonical_request = f"POST\n{canonical_uri}\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
    scope = f"{date_stamp}/{clean_region}/ses/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )
    k_date = _sigv4_sign(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _sigv4_sign(k_date, clean_region)
    k_service = _sigv4_sign(k_region, "ses")
    k_signing = _sigv4_sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    req_headers = {
        "Content-Type": "application/json",
        "Host": host,
        "X-Amz-Date": amz_date,
        "X-Amz-Content-Sha256": payload_hash,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    if session_token:
        req_headers["X-Amz-Security-Token"] = session_token
    return endpoint, body_bytes, req_headers


class SesEmailProvider(EmailProvider):
    name = "ses"

    def __init__(self, *, access_key: str, secret_key: str, region: str = "ap-south-1", session_token: str = "", timeout: int = 20):
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region or "ap-south-1"
        self.session_token = session_token
        self.timeout = timeout

    def send(self, payload: EmailPayload) -> EmailSendResult:
        if not self.access_key or not self.secret_key or not payload.from_email:
            return EmailSendResult(ok=False, provider=self.name, error="Amazon SES credentials or SENDER_EMAIL missing")
        endpoint, body_bytes, headers = build_ses_v2_signed_request(
            payload=payload,
            access_key=self.access_key,
            secret_key=self.secret_key,
            region=self.region,
            session_token=self.session_token,
        )
        req = urllib.request.Request(endpoint, data=body_bytes, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw.strip().startswith("{") else {}
                msg_id = parsed.get("MessageId")
                return EmailSendResult(
                    ok=200 <= resp.status < 300,
                    provider=self.name,
                    provider_message_id=str(msg_id)[:128] if msg_id else None,
                )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            return EmailSendResult(ok=False, provider=self.name, error=f"SES HTTP {exc.code}: {detail}")
        except urllib.error.URLError as exc:
            return EmailSendResult(ok=False, provider=self.name, error=f"SES network error: {exc.reason}"[:255])


class DevLogEmailProvider(EmailProvider):
    name = "dev"

    def send(self, payload: EmailPayload) -> EmailSendResult:
        print(
            f"[DEV EMAIL] from='{payload.from_name} <{payload.from_email}>' "
            f"to={payload.to} subject={payload.subject!r}",
            flush=True,
        )
        return EmailSendResult(ok=True, provider=self.name, provider_message_id="dev-log")


class UnconfiguredEmailProvider(EmailProvider):
    name = "none"

    def send(self, payload: EmailPayload) -> EmailSendResult:
        return EmailSendResult(ok=False, provider=self.name, error="Email provider is not configured")


def _is_real_sender(sender: str) -> bool:
    s = (sender or "").strip().lower()
    return bool(s and "@" in s and not s.endswith(".local"))


def email_sender_address(cfg, **_kwargs) -> str:
    return str(cfg.get("SENDER_EMAIL") or cfg.get("EMAIL_FROM") or cfg.get("SMTP_FROM") or "").strip()


def resolve_provider_name(cfg, **_kwargs) -> str:
    explicit = str(cfg.get("EMAIL_PROVIDER") or "").strip().lower()
    if explicit:
        return explicit
    sender = email_sender_address(cfg)
    if cfg.get("SMTP_HOST") and _is_real_sender(sender):
        return "smtp"
    if cfg.get("BREVO_API_KEY") and _is_real_sender(sender):
        return "brevo"
    if cfg.get("AWS_ACCESS_KEY_ID") and cfg.get("AWS_SECRET_ACCESS_KEY") and _is_real_sender(sender):
        return "ses"
    if cfg.get("ENV") == "development" and cfg.get("DEV_LOG_OTP"):
        return "dev"
    if cfg.get("TESTING"):
        return "dev"
    return "none"


def email_provider_status(cfg) -> dict:
    name = resolve_provider_name(cfg)
    sender = email_sender_address(cfg)
    if name == "smtp":
        configured = bool(cfg.get("SMTP_HOST") and _is_real_sender(sender))
    elif name == "brevo":
        configured = bool(cfg.get("BREVO_API_KEY") and _is_real_sender(sender))
    elif name == "ses":
        configured = bool(cfg.get("AWS_ACCESS_KEY_ID") and cfg.get("AWS_SECRET_ACCESS_KEY") and _is_real_sender(sender))
    elif name == "dev":
        configured = cfg.get("ENV") == "development" or bool(cfg.get("TESTING"))
    else:
        configured = False
    return {"provider": name, "configured": configured, "from_email": sender or None}


def build_provider_by_name(name: str, cfg, *, ses_region: str | None = None) -> EmailProvider:
    clean = (name or "").strip().lower()
    if clean == "smtp":
        if not cfg.get("SMTP_HOST"):
            return UnconfiguredEmailProvider()
        return SmtpEmailProvider(
            host=str(cfg["SMTP_HOST"]),
            port=int(cfg.get("SMTP_PORT", 587)),
            use_tls=bool(cfg.get("SMTP_USE_TLS", True)),
            use_ssl=bool(cfg.get("SMTP_USE_SSL", False)),
            user=str(cfg.get("SMTP_USER") or ""),
            password=str(cfg.get("SMTP_PASS") or cfg.get("SMTP_PASSWORD") or ""),
        )
    if clean == "brevo":
        if not cfg.get("BREVO_API_KEY"):
            return UnconfiguredEmailProvider()
        return BrevoEmailProvider(
            api_key=str(cfg["BREVO_API_KEY"]),
            api_url=str(cfg.get("BREVO_API_URL") or DEFAULT_BREVO_URL),
        )
    if clean == "ses":
        if not cfg.get("AWS_ACCESS_KEY_ID") or not cfg.get("AWS_SECRET_ACCESS_KEY"):
            return UnconfiguredEmailProvider()
        return SesEmailProvider(
            access_key=str(cfg["AWS_ACCESS_KEY_ID"]),
            secret_key=str(cfg["AWS_SECRET_ACCESS_KEY"]),
            region=str(ses_region or cfg.get("AWS_SES_REGION") or "ap-south-1"),
            session_token=str(cfg.get("AWS_SESSION_TOKEN") or ""),
        )
    if clean == "dev" and (cfg.get("ENV") == "development" or cfg.get("TESTING")):
        return DevLogEmailProvider()
    return UnconfiguredEmailProvider()


def get_email_provider(cfg) -> EmailProvider:
    return build_provider_by_name(resolve_provider_name(cfg), cfg)


# ---------- Daily Email Quota (reserves headroom for login/OTP codes) ----------

def _quota_limits(cfg) -> tuple[int, int, int]:
    daily_cap = max(1, int(cfg.get("EMAIL_DAILY_GLOBAL_LIMIT", 300)))
    otp_reserved = max(0, min(daily_cap, int(cfg.get("EMAIL_OTP_RESERVED_DAILY", 100))))
    marketing_cap = max(0, daily_cap - otp_reserved)
    return daily_cap, otp_reserved, marketing_cap


def _ensure_quota_row(usage_date, daily_cap: int, now: datetime) -> EmailQuotaUsage:
    if db.engine.dialect.name == "postgresql":
        stmt = (
            pg_insert(EmailQuotaUsage)
            .values(usage_date=usage_date, transactional_sent=0, marketing_sent=0, daily_cap=daily_cap, updated_at=now)
            .on_conflict_do_nothing(index_elements=["usage_date"])
        )
    else:
        stmt = (
            sqlite_insert(EmailQuotaUsage)
            .values(usage_date=usage_date, transactional_sent=0, marketing_sent=0, daily_cap=daily_cap, updated_at=now)
            .on_conflict_do_nothing(index_elements=["usage_date"])
        )
    db.session.execute(stmt)
    row = db.session.execute(
        select(EmailQuotaUsage).where(EmailQuotaUsage.usage_date == usage_date).with_for_update()
    ).scalar_one()
    row.daily_cap = daily_cap
    return row


def get_quota_snapshot(cfg, *, now_utc: datetime | None = None) -> dict:
    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    daily_cap, otp_reserved, marketing_cap = _quota_limits(cfg)
    row = db.session.get(EmailQuotaUsage, ref.date())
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


def reserve_email_quota(priority: str, cfg, *, now_utc: datetime | None = None) -> tuple[bool, str | None]:
    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    daily_cap, _otp_reserved, marketing_cap = _quota_limits(cfg)
    row = _ensure_quota_row(ref.date(), daily_cap, ref)
    total_used = int(row.transactional_sent) + int(row.marketing_sent)

    if priority == "transactional":
        if total_used >= daily_cap:
            db.session.rollback()
            return False, "global_daily_quota_exhausted"
        row.transactional_sent = int(row.transactional_sent) + 1
        row.updated_at = ref
        db.session.commit()
        return True, None

    if int(row.marketing_sent) >= marketing_cap or total_used >= daily_cap:
        db.session.rollback()
        return False, "marketing_quota_reserved_for_otp"
    row.marketing_sent = int(row.marketing_sent) + 1
    row.updated_at = ref
    db.session.commit()
    return True, None


def release_email_quota(priority: str, *, now_utc: datetime | None = None) -> None:
    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    row = db.session.execute(
        select(EmailQuotaUsage).where(EmailQuotaUsage.usage_date == ref.date()).with_for_update()
    ).scalar_one_or_none()
    if not row:
        return
    if priority == "transactional" and int(row.transactional_sent) > 0:
        row.transactional_sent = int(row.transactional_sent) - 1
    elif priority != "transactional" and int(row.marketing_sent) > 0:
        row.marketing_sent = int(row.marketing_sent) - 1
    row.updated_at = ref
    db.session.commit()


def salon_marketing_emails_sent_today(salon_id, *, now_utc: datetime | None = None) -> int:
    ref = now_utc or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    start_of_day = datetime(ref.year, ref.month, ref.day, tzinfo=timezone.utc)
    return int(
        db.session.query(func.count(Message.id))
        .filter(
            Message.salon_id == salon_id,
            Message.channel == "email",
            Message.priority == "marketing",
            Message.status == "sent",
            Message.sent_at >= start_of_day,
        )
        .scalar()
        or 0
    )
