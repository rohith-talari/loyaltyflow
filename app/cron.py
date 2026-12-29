"""Daily scheduled jobs, called by Vercel Cron (replaces Celery beat on serverless)."""
import hmac
import os
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request

from .tasks import cleanup_idempotency_keys, expire_rewards, send_campaigns, send_monthly_digest

cron = Blueprint("cron", __name__)


@cron.get("/api/cron/daily")
def daily():
    secret = os.environ.get("CRON_SECRET", "")
    given = request.headers.get("Authorization", "")
    if not secret or not hmac.compare_digest(given.encode(), f"Bearer {secret}".encode()):
        return jsonify({"error": "unauthorized"}), 401
    expire_rewards()
    cleanup_idempotency_keys()
    send_campaigns()
    if datetime.now(timezone.utc).day == 1:
        send_monthly_digest()
    return jsonify({"ok": True})
