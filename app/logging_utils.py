"""Structured JSON logging with automatic secret redaction and request correlation IDs."""
import json
import logging
import sys
import time
import uuid
from datetime import datetime, timezone
from flask import g, has_request_context, request

REDACTED_KEYS = frozenset({
    "password",
    "password_hash",
    "current_password",
    "new_password",
    "token",
    "access_token",
    "refresh_token",
    "member_token",
    "daily_token",
    "challenge",
    "authorization",
    "cookie",
    "set-cookie",
    "secret",
    "secret_key",
    "smtp_password",
    "smtp_pass",
    "admin_control_secret",
    "x-admin-secret",
    "new_secret",
    "backup_encryption_key",
    "registry_master_key",
    "private_key",
    "vapid_private_key",
    "csrf_token",
    "x-csrf-token",
    "redemption_token",
    "code",
    "otp",
    "otp_code",
    "code_hash",
    "api_key",
    "brevo_api_key",
    "aws_access_key_id",
    "aws_secret_access_key",
    "aws_session_token",
    "razorpay_key_secret",
    "razorpay_webhook_secret",
    "totp_secret",
    "totp_secret_enc",
    "recovery_code",
    "kiosk_token",
    "kiosk_token_hash",
    "member_token_hash",
})


def redact(value):
    if isinstance(value, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in REDACTED_KEYS else redact(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if has_request_context():
            payload["request_id"] = getattr(g, "request_id", None)
            payload["method"] = request.method
            payload["path"] = request.path
            staff = getattr(g, "current_staff", None)
            if staff is not None:
                payload["staff_id"] = str(staff.id)
                payload["salon_id"] = str(staff.salon_id) if staff.salon_id else None
        extra_fields = getattr(record, "fields", None)
        if isinstance(extra_fields, dict):
            payload.update(redact(extra_fields))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(app) -> None:
    level_name = app.config.get("LOG_LEVEL", "INFO")
    level = getattr(logging, level_name, logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    app.logger.handlers = []
    app.logger.propagate = True
    app.logger.setLevel(level)

    @app.before_request
    def _attach_request_meta():
        incoming = request.headers.get("X-Request-Id", "").strip()
        g.request_id = incoming[:64] if incoming and incoming.isascii() else str(uuid.uuid4())
        g.request_started_at = time.monotonic()

    @app.after_request
    def _log_and_secure_response(response):
        req_id = getattr(g, "request_id", None)
        if req_id:
            response.headers["X-Request-Id"] = req_id
        # Security headers
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(self), geolocation=(self), microphone=()")
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        if app.config.get("ENV") == "production":
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

        if request.path not in ("/health", "/ready"):
            started = getattr(g, "request_started_at", None)
            duration_ms = round((time.monotonic() - started) * 1000, 2) if started else None
            app.logger.info(
                "http_request",
                extra={
                    "fields": {
                        "status": response.status_code,
                        "duration_ms": duration_ms,
                    }
                },
            )
        return response
