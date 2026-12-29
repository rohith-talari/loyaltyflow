"""Celery background tasks: timezone QR rotation, expiry sweeps, in-app inbox & Web Push updates/reminders.

EMAIL POLICY: Brevo / email provider is strictly for ONE-TIME verification & login codes (`send_otp_email`).
Salon updates, birthday greetings, win-back nudges, and service reminders are delivered via the
Customer Updates Inbox + Web Push notifications (with optional SMS when configured).
"""
import calendar
import re
import threading
import urllib.error
from datetime import datetime, timedelta, timezone
from celery import shared_task
from flask import current_app
from sqlalchemy import func
from .audit import record_audit
from .db_rls import cleanup_null_idempotency_keys, list_active_salon_ids, tenant_context
from .email_provider import (
    EmailPayload,
    EmailSendResult,
    email_sender_address,
    get_email_provider,
    release_email_quota,
    reserve_email_quota,
)
from .extensions import db
from .models import (
    Customer,
    CustomerInboxItem,
    CustomerProfile,
    DailyQr,
    IdempotencyKey,
    Message,
    PushSubscription,
    Reward,
    Salon,
    SalonPushUsage,
    SalonService,
    SalonUpdate,
    Staff,
    Visit,
    utcnow,
)
from .qr_service import ensure_daily_qr, salon_today
from .security import format_salon_code
from .sms import (
    deliver_sms,
    get_last_sms_error,
    release_sms_quota,
    reserve_sms_quota,
    salon_marketing_sms_sent_today,
)
from .web_push import WebPushResult, send_web_push


def _salon_contact_email(salon: Salon, update: SalonUpdate | None = None) -> str | None:
    if salon.reply_to_email:
        return salon.reply_to_email
    if salon.email:
        return salon.email
    if update and update.created_by_staff_id:
        creator = db.session.get(Staff, update.created_by_staff_id)
        if creator and creator.email:
            return creator.email
    return None


def deliver_email(
    *,
    to: str,
    subject: str,
    text: str,
    from_name: str | None = None,
    reply_to: str | None = None,
    unsubscribe_url: str | None = None,
) -> EmailSendResult:
    """Send reminder/digest email via this salon's configured SMTP/email provider (marketing quota guarded)."""
    cfg = current_app.config
    if not cfg.get("EMAIL_REMINDERS_ENABLED", True):
        return EmailSendResult(
            ok=False,
            provider="disabled",
            error="Automated reminder emails are disabled (EMAIL_REMINDERS_ENABLED=false).",
        )
    provider = get_email_provider(cfg)
    if provider.name == "none":
        return EmailSendResult(ok=False, provider="none", error="Email provider is not configured")
    sender = email_sender_address(cfg) or "no-reply@loyaltyflow.local"
    return provider.send(
        EmailPayload(
            to=to,
            subject=subject,
            text=text,
            from_email=sender,
            from_name=from_name or str(cfg.get("EMAIL_FROM_NAME") or cfg.get("SALON_NAME") or "LoyaltyFlow"),
            reply_to=reply_to,
            unsubscribe_url=unsubscribe_url,
        )
    )


def _usage_month(ref_now: datetime) -> str:
    return ref_now.strftime("%Y-%m")


def salon_push_used_month(salon_id, *, now_utc: datetime | None = None) -> int:
    ref = now_utc or utcnow()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    row = db.session.get(SalonPushUsage, (salon_id, _usage_month(ref)))
    return int(row.accepted_count) if row else 0


def _bump_salon_push_usage(salon_id, *, accepted: int = 0, failed: int = 0, now_utc: datetime) -> None:
    month_key = _usage_month(now_utc)
    row = db.session.get(SalonPushUsage, (salon_id, month_key))
    if not row:
        row = SalonPushUsage(
            salon_id=salon_id,
            usage_month=month_key,
            accepted_count=max(0, accepted),
            failed_count=max(0, failed),
            updated_at=now_utc,
        )
        db.session.add(row)
    else:
        row.accepted_count = int(row.accepted_count or 0) + max(0, accepted)
        row.failed_count = int(row.failed_count or 0) + max(0, failed)
        row.updated_at = now_utc


_otp_error_local = threading.local()


def _redact_secret(text: str | None) -> str:
    if not text:
        return "provider rejected the request"
    cleaned = re.sub(r"xkeysib-[A-Za-z0-9\-_]+", "[REDACTED]", str(text))
    cleaned = re.sub(r"(?i)(bearer|api[-_ ]?key)\s+[A-Za-z0-9\-_\.]+", r"\1 [REDACTED]", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:180]


def get_last_otp_error() -> tuple[str | None, str | None]:
    """Return (code, redacted_message) for the most recent send_otp_email failure on this thread."""
    return getattr(_otp_error_local, "last", (None, None))


def send_otp_email(
    *,
    to: str,
    code: str,
    salon_name: str,
    purpose: str,
    ttl_minutes: int = 10,
    reply_to: str | None = None,
    salon_code: str | None = None,
) -> bool:
    """Send a transactional one-time code email (the ONLY email type sent by Brevo/SES/SMTP)."""
    _otp_error_local.last = (None, None)
    cfg = current_app.config
    provider = get_email_provider(cfg)
    if provider.name == "none":
        _otp_error_local.last = ("email_unconfigured", "Email delivery is not configured on this server yet.")
        return False

    allowed, reason = reserve_email_quota("transactional", cfg)
    if not allowed:
        _otp_error_local.last = ("quota_exhausted", "Daily code email limit reached. Please try again later.")
        current_app.logger.error(
            "otp_email_quota_exhausted",
            extra={"fields": {"purpose": purpose, "reason": reason}},
        )
        return False

    verb = {
        "signup": "finish creating your account",
        "claim": "claim your stamp card",
        "verify_salon": "verify your salon email address",
        "reset_password": "reset your password",
        "login": "sign in",
    }.get(purpose, "sign in")
    sender = email_sender_address(cfg) or "no-reply@loyaltyflow.local"
    salon_line = f"{salon_name} (Salon Code: {salon_code})" if salon_code else salon_name
    contact_line = f"\nSalon contact: {reply_to}" if reply_to else ""
    if provider.name == "dev" and cfg.get("ENV") == "development" and cfg.get("DEV_LOG_OTP"):
        print(
            f"[DEV OTP] salon={salon_line} reply_to={reply_to or '-'} purpose={purpose} email={to} code={code}",
            flush=True,
        )
        return True

    res = provider.send(
        EmailPayload(
            to=to,
            subject=f"Your {salon_name} verification code: {code}" + (f" [{salon_code}]" if salon_code else ""),
            text=(
                f"Your one-time verification code to {verb} at {salon_line} is:\n\n"
                f"    {code}\n\n"
                f"This code expires in {ttl_minutes} minutes. If you didn't request this email, you can safely ignore it."
                f"{contact_line}"
            ),
            from_email=sender,
            from_name=salon_name or str(cfg.get("EMAIL_FROM_NAME") or "LoyaltyFlow"),
            reply_to=reply_to,
        )
    )
    if not res.ok:
        release_email_quota("transactional")
        redacted = _redact_secret(res.error or f"{res.provider} rejected the email")
        _otp_error_local.last = ("email_send_failed", redacted)
        current_app.logger.warning(
            "otp_email_send_failed",
            extra={"fields": {"provider": res.provider, "error": redacted}},
        )
        return False
    return True


@shared_task(name="app.tasks.rotate_daily_qrs")
def rotate_daily_qrs() -> dict:
    """Idempotently rotate 60-minute salon QR windows and expire stale tokens per salon timezone."""
    now = utcnow()
    expired = 0
    ensured = 0
    for sid in list_active_salon_ids():
        try:
            with tenant_context(sid):
                expired += DailyQr.query.filter(
                    DailyQr.salon_id == sid,
                    DailyQr.status == "active",
                    DailyQr.expires_at.isnot(None),
                    DailyQr.expires_at <= now,
                ).update({"status": "expired", "rotated_at": now}, synchronize_session=False)
                db.session.commit()
                salon = db.session.get(Salon, sid)
                if not salon or not salon.is_active:
                    continue
                _, raw = ensure_daily_qr(salon, now_utc=now)
                ensured += int(bool(raw))
        except Exception:
            db.session.rollback()
            current_app.logger.exception("rotate_salon_qr_failed", extra={"fields": {"salon_id": str(sid)}})
    return {"ensured": ensured, "expired": expired}


rotate_salon_qrs = rotate_daily_qrs


@shared_task(name="app.tasks.expire_rewards")
def expire_rewards() -> dict:
    now = utcnow()
    expired_total = 0
    for sid in list_active_salon_ids():
        with tenant_context(sid):
            stale = Reward.query.filter(
                Reward.salon_id == sid, Reward.status == "available", Reward.expires_at <= now
            ).all()
            for reward in stale:
                reward.status = "expired"
                record_audit(
                    "reward.expired",
                    salon_id=reward.salon_id,
                    actor_type="system",
                    entity_type="reward",
                    entity_id=reward.id,
                    metadata={"customer_id": str(reward.customer_id), "redemption_code": reward.redemption_code},
                )
            if stale:
                db.session.commit()
                expired_total += len(stale)
    return {"expired": expired_total}


@shared_task(name="app.tasks.cleanup_idempotency_keys")
def cleanup_idempotency_keys() -> dict:
    now = utcnow()
    deleted = 0
    for sid in list_active_salon_ids():
        with tenant_context(sid):
            deleted += IdempotencyKey.query.filter(
                IdempotencyKey.salon_id == sid, IdempotencyKey.expires_at <= now
            ).delete(synchronize_session=False)
            db.session.commit()
    deleted += cleanup_null_idempotency_keys(now)
    db.session.commit()
    return {"deleted": deleted}


def _queue_inbox_item_if_new(
    *,
    salon_id,
    customer_id,
    kind: str,
    key: str,
    title: str,
    body: str,
    now: datetime,
    update_id=None,
) -> bool:
    if CustomerInboxItem.query.filter_by(customer_id=customer_id, key=key).first():
        return False
    db.session.add(
        CustomerInboxItem(
            salon_id=salon_id,
            customer_id=customer_id,
            update_id=update_id,
            kind=kind,
            key=key[:96],
            title=title[:120],
            body=body,
            created_at=now,
        )
    )
    return True


def _queue_message_if_new(
    *,
    salon_id,
    customer_id,
    kind: str,
    channel: str,
    key: str,
    subject: str,
    text: str,
    now: datetime,
    priority: str = "marketing",
    update_id=None,
    subscription_id=None,
) -> bool:
    if Message.query.filter_by(customer_id=customer_id, key=key[:96]).first():
        return False
    db.session.add(
        Message(
            salon_id=salon_id,
            customer_id=customer_id,
            kind=kind,
            channel=channel,
            priority=priority,
            update_id=update_id,
            subscription_id=subscription_id,
            key=key[:96],
            subject=subject[:200],
            text=text,
            status="queued",
            created_at=now,
        )
    )
    return True


def _recalc_update_counts(update_ids: set) -> None:
    for uid in update_ids:
        if not uid:
            continue
        upd = db.session.get(SalonUpdate, uid)
        if not upd:
            continue
        rows = (
            db.session.query(Message.channel, Message.status, func.count(Message.id))
            .filter(Message.update_id == uid)
            .group_by(Message.channel, Message.status)
            .all()
        )
        by_chan: dict[tuple[str, str], int] = {(c, s): int(n) for c, s, n in rows}
        q_push = by_chan.get(("push", "queued"), 0) + by_chan.get(("push", "sending"), 0)
        s_push = by_chan.get(("push", "sent"), 0)
        f_push = by_chan.get(("push", "failed"), 0)
        sup_push = by_chan.get(("push", "suppressed"), 0)

        q_sms = by_chan.get(("sms", "queued"), 0) + by_chan.get(("sms", "sending"), 0)
        s_sms = by_chan.get(("sms", "sent"), 0)
        f_sms = by_chan.get(("sms", "failed"), 0)
        sup_sms = by_chan.get(("sms", "suppressed"), 0)

        upd.push_queued_count = q_push
        upd.push_accepted_count = s_push
        upd.push_failed_count = f_push
        upd.push_unsubscribed_count = sup_push

        q_cnt = q_push + q_sms
        s_cnt = s_push + s_sms
        f_cnt = f_push + f_sms
        sup_cnt = sup_push + sup_sms
        upd.queued_count = q_cnt
        upd.sent_count = s_cnt
        upd.failed_count = f_cnt
        upd.suppressed_count = sup_cnt

        if not upd.send_push and not upd.send_sms:
            upd.status = "published"
        elif q_cnt > 0 and s_cnt == 0 and f_cnt == 0:
            upd.status = "queued"
        elif q_cnt > 0 or f_cnt > 0:
            upd.status = "partial"
        else:
            upd.status = "sent"
    if update_ids:
        db.session.commit()


def _flush_queued_messages(
    *,
    ref_now: datetime,
    sender=None,
    sms_sender=None,
    push_sender=None,
    only_salon_id=None,
) -> dict:
    """Flush queued push and SMS messages with atomic leases, consent checks, quotas, and dead-sub cleanup.

    Any legacy queued email row is strictly suppressed (`email_codes_only`) so Brevo never sends marketing emails.
    """
    sms_fn = sms_sender or deliver_sms
    push_fn = push_sender or send_web_push
    sent_count = 0
    push_accepted_count = 0
    push_failed_count = 0
    push_unsubscribed_count = 0
    sms_sent_count = 0
    suppressed_count = 0
    failed_count = 0
    deferred_count = 0
    touched_updates: set = set()
    salon_sms_sent_cache: dict = {}
    salon_push_month_cache: dict = {}

    stale_cutoff = ref_now - timedelta(minutes=15)
    q = (
        db.session.query(Message, CustomerProfile, Salon)
        .join(CustomerProfile, CustomerProfile.customer_id == Message.customer_id)
        .join(Salon, Salon.id == Message.salon_id)
        .filter(
            Message.sent_at.is_(None),
            (Message.status == "queued") | ((Message.status == "sending") & (Message.claimed_at < stale_cutoff)),
        )
        .order_by(Message.created_at.asc())
    )
    if only_salon_id is not None:
        q = q.filter(Message.salon_id == only_salon_id)

    pending = q.all()
    for message, profile, salon in pending:
        claimed = db.session.query(Message).filter(
            Message.id == message.id,
            Message.sent_at.is_(None),
            (Message.status == "queued") | ((Message.status == "sending") & (Message.claimed_at < stale_cutoff)),
        ).update({"status": "sending", "claimed_at": ref_now}, synchronize_session=False)
        db.session.commit()
        if not claimed:
            continue
        db.session.refresh(message)

        if message.update_id:
            touched_updates.add(message.update_id)
        channel = message.channel or "email"

        # Automated email channel (SMTP / configured provider; respects marketing opt-in & reserved OTP headroom).
        if channel == "email":
            if not current_app.config.get("EMAIL_REMINDERS_ENABLED", True):
                message.status = "suppressed"
                message.suppressed_at = ref_now
                message.claimed_at = None
                message.suppression_reason = "email_reminders_disabled"
                suppressed_count += 1
                db.session.commit()
                continue
            if not profile.marketing_ok or profile.opted_out_at is not None or not profile.email:
                message.status = "suppressed"
                message.suppressed_at = ref_now
                message.claimed_at = None
                message.suppression_reason = profile.opt_out_reason or "customer_email_opt_out"
                suppressed_count += 1
                db.session.commit()
                continue
            email_quota_ok, _ = reserve_email_quota(message.priority or "marketing", current_app.config, now_utc=ref_now)
            if not email_quota_ok:
                message.status = "queued"
                message.claimed_at = None
                db.session.commit()
                deferred_count += 1
                continue
            message.attempts += 1
            unsub_url = None
            pub_api = str(current_app.config.get("PUBLIC_API_BASE_URL") or "").rstrip("/")
            if pub_api:
                from .security import generate_unsubscribe_token

                unsub_tok = generate_unsubscribe_token(
                    current_app.config["SECRET_KEY"], str(profile.customer_id), str(salon.id)
                )
                unsub_url = f"{pub_api}/api/unsubscribe?token={unsub_tok}"
            email_fn = sender or deliver_email
            res = email_fn(
                to=profile.email,
                subject=message.subject,
                text=message.text,
                from_name=salon.email_from_name or salon.name,
                reply_to=_salon_contact_email(salon),
                unsubscribe_url=unsub_url,
            )
            if isinstance(res, bool):
                ok = res
                err_text = None
                msg_id = None
            else:
                ok = bool(res.ok)
                err_text = res.error
                msg_id = res.provider_message_id
            if ok:
                message.status = "sent"
                message.sent_at = ref_now
                message.claimed_at = None
                message.provider_message_id = msg_id
                sent_count += 1
            else:
                release_email_quota(message.priority or "marketing", now_utc=ref_now)
                message.last_error = _redact_secret(err_text)[:255]
                message.claimed_at = None
                message.status = "failed" if ("not configured" in (err_text or "").lower() or message.attempts >= 5) else "queued"
                failed_count += 1
            db.session.commit()
            continue

        if channel == "push":
            if not profile.push_ok or profile.opted_out_at is not None:
                message.status = "suppressed"
                message.suppressed_at = ref_now
                message.claimed_at = None
                message.suppression_reason = "customer_push_opt_out"
                push_unsubscribed_count += 1
                suppressed_count += 1
                db.session.commit()
                continue

            sub = db.session.get(PushSubscription, message.subscription_id) if message.subscription_id else None
            if not sub or not sub.is_active or sub.salon_id != salon.id or sub.customer_id != profile.customer_id:
                message.status = "suppressed"
                message.suppressed_at = ref_now
                message.claimed_at = None
                message.suppression_reason = "subscription_inactive"
                push_unsubscribed_count += 1
                suppressed_count += 1
                db.session.commit()
                continue

            if salon.id not in salon_push_month_cache:
                salon_push_month_cache[salon.id] = salon_push_used_month(salon.id, now_utc=ref_now)
            monthly_limit = int(
                salon.monthly_push_limit
                if salon.monthly_push_limit is not None
                else current_app.config.get("DEFAULT_MONTHLY_PUSH_LIMIT", 200)
            )
            if salon_push_month_cache[salon.id] >= monthly_limit:
                message.status = "queued"
                message.claimed_at = None
                db.session.commit()
                deferred_count += 1
                continue

            message.attempts += 1
            payload = {
                "title": message.subject,
                "body": message.text,
                "url": "/updates",
                "salon_id": str(salon.id),
                "tag": f"lf-{salon.id}-{message.kind}",
            }
            try:
                raw_res = push_fn(
                    endpoint=sub.endpoint,
                    p256dh=sub.p256dh,
                    auth=sub.auth,
                    payload=payload,
                    cfg=current_app.config,
                )
            except (OSError, urllib.error.URLError) as exc:
                raw_res = WebPushResult(ok=False, error=str(exc)[:255])

            if raw_res.ok:
                message.status = "sent"
                message.sent_at = ref_now
                message.claimed_at = None
                sub.last_accepted_at = ref_now
                sub.failure_count = 0
                sub.last_error = None
                _bump_salon_push_usage(salon.id, accepted=1, now_utc=ref_now)
                salon_push_month_cache[salon.id] = salon_push_month_cache.get(salon.id, 0) + 1
                push_accepted_count += 1
                sent_count += 1
            elif raw_res.gone:
                # HTTP 404/410: remove/deactivate dead subscription immediately.
                sub.is_active = False
                sub.deactivated_at = ref_now
                sub.deactivated_reason = f"http_{raw_res.status_code or 'gone'}"
                sub.last_error = (raw_res.error or "Subscription expired")[:255]
                message.status = "suppressed"
                message.suppressed_at = ref_now
                message.claimed_at = None
                message.suppression_reason = sub.deactivated_reason
                remaining_active = (
                    PushSubscription.query.filter_by(
                        salon_id=salon.id, customer_id=profile.customer_id, is_active=True
                    ).count()
                )
                if remaining_active == 0:
                    profile.push_ok = False
                push_unsubscribed_count += 1
                suppressed_count += 1
            else:
                sub.failure_count = int(sub.failure_count or 0) + 1
                sub.last_error = (raw_res.error or "Push service rejected request")[:255]
                message.last_error = sub.last_error
                message.claimed_at = None
                _bump_salon_push_usage(salon.id, failed=1, now_utc=ref_now)
                if "not configured" in (raw_res.error or "").lower() or message.attempts >= 5:
                    message.status = "failed"
                else:
                    message.status = "queued"
                push_failed_count += 1
                failed_count += 1
            db.session.commit()
            continue

        # SMS channel (kept optional when explicitly enabled & configured)
        sms_allowed = bool(profile.sms_ok and profile.opted_out_at is None and profile.phone)
        if not sms_allowed:
            message.status = "suppressed"
            message.suppressed_at = ref_now
            message.claimed_at = None
            message.suppression_reason = profile.opt_out_reason or ("missing_phone" if not profile.phone else "opted_out")
            suppressed_count += 1
            db.session.commit()
            continue

        if salon.id not in salon_sms_sent_cache:
            salon_sms_sent_cache[salon.id] = salon_marketing_sms_sent_today(salon.id, now_utc=ref_now)
        if salon_sms_sent_cache[salon.id] >= int(salon.daily_sms_limit if salon.daily_sms_limit is not None else 50):
            message.status = "queued"
            message.claimed_at = None
            db.session.commit()
            deferred_count += 1
            continue

        sms_quota_ok, _ = reserve_sms_quota(message.priority or "marketing", current_app.config, now_utc=ref_now)
        if not sms_quota_ok:
            message.status = "queued"
            message.claimed_at = None
            db.session.commit()
            deferred_count += 1
            continue

        message.attempts += 1
        try:
            s_code = format_salon_code(salon.id)
            try:
                delivered = sms_fn(to=profile.phone, text=message.text, salon_name=salon.name, salon_code=s_code)
            except TypeError:
                delivered = sms_fn(to=profile.phone, text=message.text, salon_name=salon.name)
            if delivered:
                message.status = "sent"
                message.sent_at = ref_now
                message.claimed_at = None
                sms_sent_count += 1
                sent_count += 1
                salon_sms_sent_cache[salon.id] = salon_sms_sent_cache.get(salon.id, 0) + 1
            else:
                release_sms_quota(message.priority or "marketing", now_utc=ref_now)
                sms_code, sms_err = get_last_sms_error()
                message.last_error = (sms_err or "SMS provider rejected message")[:255]
                message.claimed_at = None
                message.status = "failed" if (sms_code == "sms_unconfigured" or message.attempts >= 5) else "queued"
                failed_count += 1
            db.session.commit()
        except (OSError, urllib.error.URLError) as exc:
            release_sms_quota(message.priority or "marketing", now_utc=ref_now)
            message.last_error = str(exc)[:255]
            message.claimed_at = None
            message.status = "failed" if message.attempts >= 5 else "queued"
            failed_count += 1
            db.session.commit()

    _recalc_update_counts(touched_updates)
    return {
        "sent": sent_count,
        "push_accepted": push_accepted_count,
        "push_failed": push_failed_count,
        "push_unsubscribed": push_unsubscribed_count,
        "sms_sent": sms_sent_count,
        "suppressed": suppressed_count,
        "failed": failed_count,
        "deferred": deferred_count,
    }


def dispatch_salon_update(
    update_id,
    *,
    salon_id=None,
    now_utc: datetime | None = None,
    sender=None,
    sms_sender=None,
    push_sender=None,
) -> dict:
    """Publish a SalonUpdate to every member's Updates Inbox and push/SMS opted-in clients (NEVER email)."""
    from contextlib import nullcontext

    ctx = tenant_context(salon_id) if salon_id is not None else nullcontext()
    with ctx:
        return _dispatch_salon_update_scoped(
            update_id,
            now_utc=now_utc,
            sender=sender,
            sms_sender=sms_sender,
            push_sender=push_sender,
        )


def _dispatch_salon_update_scoped(
    update_id,
    *,
    now_utc: datetime | None = None,
    sender=None,
    sms_sender=None,
    push_sender=None,
) -> dict:
    ref_now = now_utc or utcnow()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    update = db.session.get(SalonUpdate, update_id)
    if not update:
        return {"queued": 0, "sent": 0, "push_accepted": 0, "push_failed": 0, "push_unsubscribed": 0, "sms_sent": 0, "suppressed": 0, "failed": 0}
    salon = db.session.get(Salon, update.salon_id)
    if not salon or not salon.is_active:
        return {"queued": 0, "sent": 0, "push_accepted": 0, "push_failed": 0, "push_unsubscribed": 0, "sms_sent": 0, "suppressed": 0, "failed": 0}
    from .suspension import is_salon_suspended

    if is_salon_suspended():
        return {"queued": 0, "sent": 0, "push_accepted": 0, "push_failed": 0, "push_unsubscribed": 0, "sms_sent": 0, "suppressed": 0, "failed": 0, "paused": True}

    rows = (
        db.session.query(CustomerProfile, Customer)
        .join(Customer, Customer.id == CustomerProfile.customer_id)
        .filter(
            CustomerProfile.salon_id == salon.id,
            Customer.is_active.is_(True),
        )
        .all()
    )

    queued = 0
    inbox_created = 0
    push_targets = 0
    subs_by_cust: dict = {}
    if update.send_push:
        for sub in PushSubscription.query.filter_by(salon_id=salon.id, is_active=True).all():
            subs_by_cust.setdefault(sub.customer_id, []).append(sub)

    for profile, customer in rows:
        # Always write into Updates Inbox so customers without push can still read it!
        if update.is_public or (update.send_push and profile.push_ok) or (update.send_sms and profile.sms_ok):
            if _queue_inbox_item_if_new(
                salon_id=salon.id,
                customer_id=customer.id,
                update_id=update.id,
                kind=update.kind or "salon_update",
                key=f"upd-{update.id}",
                title=update.title,
                body=update.body,
                now=ref_now,
            ):
                inbox_created += 1

        if profile.opted_out_at is not None:
            continue

        if update.send_push and profile.push_ok:
            cust_subs = subs_by_cust.get(customer.id, [])
            if cust_subs:
                push_targets += 1
            for sub in cust_subs:
                if _queue_message_if_new(
                    salon_id=salon.id,
                    customer_id=customer.id,
                    kind=update.kind or "salon_update",
                    channel="push",
                    priority="marketing",
                    update_id=update.id,
                    subscription_id=sub.id,
                    key=f"upd-{update.id}-p-{str(sub.id)[:16]}",
                    subject=f"{salon.name}: {update.title}",
                    text=update.body[:300],
                    now=ref_now,
                ):
                    queued += 1

        if update.send_sms and profile.sms_ok and profile.phone:
            if _queue_message_if_new(
                salon_id=salon.id,
                customer_id=customer.id,
                kind=update.kind or "salon_update",
                channel="sms",
                priority="marketing",
                update_id=update.id,
                key=f"upd-{update.id}-sms",
                subject=update.title,
                text=f"{update.title} — {update.body}",
                now=ref_now,
            ):
                queued += 1

    update.push_target_count = push_targets
    db.session.commit()
    flushed = _flush_queued_messages(
        ref_now=ref_now,
        sms_sender=sms_sender,
        push_sender=push_sender,
        only_salon_id=salon.id,
    )
    _recalc_update_counts({update.id})
    return {"queued": queued, "inbox_created": inbox_created, **flushed}


@shared_task(name="app.growth.send_campaigns")
def send_campaigns(
    *,
    now_utc: datetime | None = None,
    sender=None,
    sms_sender=None,
    push_sender=None,
    only_salon_id=None,
) -> dict:
    """Queue birthday, win-back, and service reminders via Customer Inbox + Web Push (+ optional SMS).

    Never sends reminders or promotions by email — Brevo is strictly for one-time codes only.
    """
    ref_now = now_utc or utcnow()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    queued_count = 0
    inbox_count = 0
    totals = {
        "sent": 0,
        "push_accepted": 0,
        "push_failed": 0,
        "push_unsubscribed": 0,
        "sms_sent": 0,
        "suppressed": 0,
        "failed": 0,
        "deferred": 0,
    }

    salon_ids = [only_salon_id] if only_salon_id is not None else list_active_salon_ids()
    for sid in salon_ids:
        with tenant_context(sid):
            salon = db.session.get(Salon, sid)
            if not salon or not salon.is_active:
                continue
            from .suspension import is_salon_suspended

            if is_salon_suspended():
                continue
            today = salon_today(salon, ref_now)
            winback_days = salon.winback_days or current_app.config["WINBACK_DAYS"]
            push_reminders_on = bool(getattr(salon, "push_reminders_enabled", True))
            reminder_services = (
                SalonService.query.filter(
                    SalonService.salon_id == salon.id,
                    SalonService.is_active.is_(True),
                    SalonService.reminder_days.isnot(None),
                ).all()
                if salon.service_reminders_enabled
                else []
            )
            services_by_id = {s.id: s for s in reminder_services}
            default_haircut = next(
                (s for s in sorted(reminder_services, key=lambda x: x.reminder_days) if "haircut" in s.name.lower() or "hair cut" in s.name.lower()),
                None,
            )

            subs_by_cust: dict = {}
            if push_reminders_on:
                for sub in PushSubscription.query.filter_by(salon_id=salon.id, is_active=True).all():
                    subs_by_cust.setdefault(sub.customer_id, []).append(sub)

            rows = (
                db.session.query(CustomerProfile, Customer)
                .join(Customer, Customer.id == CustomerProfile.customer_id)
                .filter(
                    CustomerProfile.salon_id == salon.id,
                    Customer.is_active.is_(True),
                )
                .all()
            )

            for profile, customer in rows:
                if profile.opted_out_at is not None:
                    continue
                push_ok = bool(push_reminders_on and profile.push_ok and subs_by_cust.get(customer.id))
                sms_ok = bool(profile.sms_ok and profile.phone and salon.sms_reminders_enabled)
                email_ok = bool(
                    current_app.config.get("EMAIL_REMINDERS_ENABLED", True)
                    and profile.marketing_ok
                    and profile.email
                )

                def _emit(kind: str, base_key: str, title: str, body: str):
                    nonlocal inbox_count, queued_count
                    if _queue_inbox_item_if_new(
                        salon_id=salon.id,
                        customer_id=customer.id,
                        kind=kind,
                        key=base_key,
                        title=title,
                        body=body,
                        now=ref_now,
                    ):
                        inbox_count += 1
                    if email_ok:
                        if _queue_message_if_new(
                            salon_id=salon.id,
                            customer_id=customer.id,
                            kind=kind,
                            channel="email",
                            key=f"{base_key}-email",
                            subject=title,
                            text=body,
                            now=ref_now,
                        ):
                            queued_count += 1
                    if push_ok:
                        for sub in subs_by_cust[customer.id]:
                            if _queue_message_if_new(
                                salon_id=salon.id,
                                customer_id=customer.id,
                                kind=kind,
                                channel="push",
                                key=f"{base_key}-p-{str(sub.id)[:16]}",
                                subject=title,
                                text=body[:300],
                                subscription_id=sub.id,
                                now=ref_now,
                            ):
                                queued_count += 1

                if salon.birthday_emails_enabled and profile.birthday:
                    born = profile.birthday
                    bday_day = 28 if (born.month, born.day) == (2, 29) and not calendar.isleap(today.year) else born.day
                    if (born.month, bday_day) == (today.month, today.day):
                        _emit(
                            "birthday",
                            f"birthday-{today.year}",
                            f"Happy birthday from {salon.name}!",
                            f"Happy birthday, {customer.display_name}! Show this note at {salon.name} this week for a birthday treat.",
                        )

                last_stamped = db.session.query(func.max(Visit.stamped_at)).filter(
                    Visit.customer_id == customer.id,
                    Visit.salon_id == salon.id,
                    Visit.status == "stamped",
                ).scalar()

                if salon.winback_emails_enabled and last_stamped and (ref_now - last_stamped) >= timedelta(days=winback_days):
                    _emit(
                        "winback",
                        f"winback-{last_stamped.date().isoformat()}",
                        f"We miss you at {salon.name}",
                        f"We miss you, {customer.display_name}. Your {customer.stamps_balance} stamp(s) are waiting at {salon.name}.",
                    )

                if salon.service_reminders_enabled and services_by_id:
                    from .models import VisitService

                    tagged_map: dict = {}
                    for svc_id, svc_last in (
                        db.session.query(Visit.service_id, func.max(Visit.stamped_at))
                        .filter(
                            Visit.customer_id == customer.id,
                            Visit.salon_id == salon.id,
                            Visit.status == "stamped",
                            Visit.service_id.isnot(None),
                        )
                        .group_by(Visit.service_id)
                        .all()
                    ):
                        if svc_id and svc_last:
                            tagged_map[svc_id] = svc_last
                    for svc_id, svc_last in (
                        db.session.query(VisitService.service_id, func.max(Visit.stamped_at))
                        .join(Visit, Visit.id == VisitService.visit_id)
                        .filter(
                            Visit.customer_id == customer.id,
                            Visit.salon_id == salon.id,
                            VisitService.salon_id == salon.id,
                            Visit.status == "stamped",
                            VisitService.service_id.isnot(None),
                        )
                        .group_by(VisitService.service_id)
                        .all()
                    ):
                        if svc_id and svc_last and (svc_id not in tagged_map or svc_last > tagged_map[svc_id]):
                            tagged_map[svc_id] = svc_last
                    tagged = list(tagged_map.items())
                    candidates: list[tuple[SalonService, datetime]] = []
                    for svc_id, svc_last in tagged:
                        svc = services_by_id.get(svc_id)
                        if svc and svc_last and (ref_now - svc_last) >= timedelta(days=svc.reminder_days):
                            candidates.append((svc, svc_last))

                    if not tagged and last_stamped:
                        fallback_svc = services_by_id.get(profile.preferred_service_id) or default_haircut
                        if fallback_svc and (ref_now - last_stamped) >= timedelta(days=fallback_svc.reminder_days):
                            candidates.append((fallback_svc, last_stamped))

                    for svc, svc_last in candidates:
                        days_ago = max(1, (ref_now - svc_last).days)
                        subj = f"Time for your next {svc.name} at {salon.name}"
                        body_text = (
                            f"Hi {customer.display_name}, it's been {days_ago} days since your last "
                            f"{svc.name} at {salon.name}. Drop in soon and collect another stamp!"
                        )
                        _emit(
                            "service_reminder",
                            f"svc-{svc.id}-{svc_last.date().isoformat()}",
                            subj,
                            body_text,
                        )
                        if sms_ok:
                            if _queue_message_if_new(
                                salon_id=salon.id,
                                customer_id=customer.id,
                                kind="service_reminder",
                                channel="sms",
                                key=f"svc-{svc.id}-{svc_last.date().isoformat()}-sms",
                                subject=subj,
                                text=body_text,
                                now=ref_now,
                            ):
                                queued_count += 1
            db.session.commit()

            flushed = _flush_queued_messages(
                ref_now=ref_now,
                sender=sender,
                sms_sender=sms_sender,
                push_sender=push_sender,
                only_salon_id=sid,
            )
            for k in totals:
                totals[k] += flushed.get(k, 0)

    return {"queued": queued_count, "inbox_created": inbox_count, **totals}


@shared_task(name="app.tasks.send_monthly_digest")
def send_monthly_digest(
    *,
    now_utc: datetime | None = None,
    sender=None,
    push_sender=None,
    only_salon_id=None,
) -> dict:
    """Queue and send a monthly loyalty summary (stamps balance, badge, rewards) to opted-in customers."""
    from .suspension import is_salon_suspended

    if is_salon_suspended():
        return {"queued": 0, "inbox_created": 0, "sent": 0, "paused": True}

    ref_now = now_utc or utcnow()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    month_key = ref_now.strftime("%Y-%m")
    queued_count = 0
    inbox_count = 0
    totals = {
        "sent": 0,
        "push_accepted": 0,
        "push_failed": 0,
        "push_unsubscribed": 0,
        "sms_sent": 0,
        "suppressed": 0,
        "failed": 0,
        "deferred": 0,
    }

    salon_ids = [only_salon_id] if only_salon_id is not None else list_active_salon_ids()
    for sid in salon_ids:
        with tenant_context(sid):
            salon = db.session.get(Salon, sid)
            if not salon or not salon.is_active:
                continue
            rows = (
                db.session.query(CustomerProfile, Customer)
                .join(Customer, Customer.id == CustomerProfile.customer_id)
                .filter(CustomerProfile.salon_id == salon.id, Customer.is_active.is_(True))
                .all()
            )
            subs_by_cust: dict = {}
            for sub in PushSubscription.query.filter_by(salon_id=salon.id, is_active=True).all():
                subs_by_cust.setdefault(sub.customer_id, []).append(sub)

            for profile, customer in rows:
                if profile.opted_out_at is not None:
                    continue
                avail_rewards = Reward.query.filter_by(
                    salon_id=salon.id, customer_id=customer.id, status="available"
                ).count()
                base_key = f"monthly-{month_key}"
                title = f"Your {salon.name} monthly loyalty update ({month_key})"
                body = (
                    f"Hi {customer.display_name},\n\n"
                    f"Here is your monthly summary at {salon.name}:\n"
                    f"- Current stamps balance: {customer.stamps_balance}\n"
                    f"- Lifetime stamps earned: {customer.lifetime_stamps}\n"
                    f"- Current badge: {customer.loyalty_badge}\n"
                    f"- Available rewards: {avail_rewards}\n\n"
                    f"Drop by anytime and scan the counter QR to keep earning stamps!"
                )
                if _queue_inbox_item_if_new(
                    salon_id=salon.id,
                    customer_id=customer.id,
                    kind="monthly_digest",
                    key=base_key,
                    title=title,
                    body=body,
                    now=ref_now,
                ):
                    inbox_count += 1
                if (
                    current_app.config.get("EMAIL_REMINDERS_ENABLED", False)
                    and current_app.config.get("MONTHLY_EMAIL_ENABLED", False)
                    and profile.marketing_ok
                    and profile.email
                ):
                    if _queue_message_if_new(
                        salon_id=salon.id,
                        customer_id=customer.id,
                        kind="monthly_digest",
                        channel="email",
                        key=f"{base_key}-email",
                        subject=title,
                        text=body,
                        now=ref_now,
                    ):
                        queued_count += 1
                if profile.push_ok and getattr(salon, "push_reminders_enabled", True):
                    for sub in subs_by_cust.get(customer.id, []):
                        if _queue_message_if_new(
                            salon_id=salon.id,
                            customer_id=customer.id,
                            kind="monthly_digest",
                            channel="push",
                            key=f"{base_key}-p-{str(sub.id)[:16]}",
                            subject=title,
                            text=body[:300],
                            subscription_id=sub.id,
                            now=ref_now,
                        ):
                            queued_count += 1
            db.session.commit()
            flushed = _flush_queued_messages(
                ref_now=ref_now,
                sender=sender,
                push_sender=push_sender,
                only_salon_id=sid,
            )
            for k in totals:
                totals[k] += flushed.get(k, 0)

    return {"queued": queued_count, "inbox_created": inbox_count, **totals}
