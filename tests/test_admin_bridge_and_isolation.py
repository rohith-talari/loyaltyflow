"""Tests for single-tenant isolation, admin bridge auth/endpoints, suspension mode, and reminder jobs."""
import secrets
import time
from datetime import date, datetime, timedelta, timezone

import pytest

from app.email_provider import EmailSendResult
from app.extensions import db
from app.loyalty_service import redeem_reward_atomic, scan_to_stamp_atomic
from app.models import (
    AuditLog,
    Customer,
    CustomerProfile,
    ImmutableRecordError,
    SalonService,
    SalonSettings,
    StampLedger,
    utcnow,
)
from app.qr_service import ensure_daily_qr
from app.security import new_referral_code, new_token, token_hash
from app.tasks import send_campaigns, send_monthly_digest
from conftest import TEST_ADMIN_SECRET


def _admin_headers(secret=TEST_ADMIN_SECRET, ts=None, nonce=None):
    return {
        "X-Admin-Secret": secret,
        "X-Admin-Timestamp": str(int(time.time() if ts is None else ts)),
        "X-Admin-Nonce": nonce if nonce is not None else secrets.token_urlsafe(12),
    }


def _create_customer(salon, *, name, email, birthday=None, marketing_ok=True):
    cust = Customer(
        salon_id=salon.id,
        member_code=str(secrets.randbelow(89999999) + 10000000),
        display_name=name,
        member_token_hash=token_hash(new_token(24)),
        stamps_balance=0,
        lifetime_stamps=0,
        loyalty_badge="Bronze",
    )
    db.session.add(cust)
    db.session.flush()
    prof = CustomerProfile(
        customer_id=cust.id,
        salon_id=salon.id,
        email=email,
        birthday=birthday,
        marketing_ok=marketing_ok,
        referral_code=new_referral_code(8),
    )
    db.session.add(prof)
    db.session.commit()
    return cust, prof


def test_zero_multi_tenant_tables_exist(app):
    table_names = set(db.metadata.tables.keys())
    forbidden = {
        "host_admins",
        "host_admin_sessions",
        "host_admin_audit_logs",
        "platform_settings",
        "salon_subscriptions",
        "subscription_payments",
        "razorpay_webhook_events",
        "salon_registry_exports",
    }
    assert table_names.isdisjoint(forbidden), f"Unexpected multi-tenant tables: {table_names & forbidden}"
    assert "salon_settings" in table_names
    assert "audit_logs" in table_names


def test_admin_bridge_auth_and_replay_protection(client, seeded_salon):
    # Missing headers -> 401
    assert client.get("/internal/admin/health").status_code == 401
    # Wrong secret -> 401
    assert client.get("/internal/admin/health", headers=_admin_headers(secret="wrong-secret")).status_code == 401
    # Expired timestamp (> 60s old) -> 401
    assert client.get("/internal/admin/health", headers=_admin_headers(ts=time.time() - 65)).status_code == 401
    # Far-future timestamp (> 60s ahead) -> 401
    assert client.get("/internal/admin/health", headers=_admin_headers(ts=time.time() + 65)).status_code == 401
    # Nonce replay rejected
    hdrs = _admin_headers(nonce="fixed-nonce-123")
    assert client.get("/internal/admin/health", headers=hdrs).status_code == 200
    assert client.get("/internal/admin/health", headers=hdrs).status_code == 401


def test_admin_bridge_health_and_stats_accuracy(client, seeded_salon):
    salon, _program, owner = seeded_salon
    c1, _ = _create_customer(salon, name="Asha", email="asha@example.com")

    # Award 8 stamps across 8 distinct QR rotation windows to unlock 1 free reward (no customer GPS required).
    salon.latitude = None
    salon.longitude = None
    db.session.commit()
    base_time = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    for i in range(8):
        visit_time = base_time + timedelta(hours=2 * i)
        _row, raw_qr = ensure_daily_qr(salon, now_utc=visit_time)
        body, status = scan_to_stamp_atomic(
            salon=salon,
            customer=c1,
            qr_token=raw_qr,
            now_utc=visit_time,
        )
        assert status == 200

    # Redeem the unlocked reward
    from app.models import Reward
    reward = Reward.query.filter_by(customer_id=c1.id, status="available").first()
    assert reward is not None
    redeem_reward_atomic(salon_id=salon.id, staff=owner, reward_id=reward.id)

    h_res = client.get("/internal/admin/health", headers=_admin_headers())
    assert h_res.status_code == 200
    h = h_res.get_json()
    assert h["status"] == "ok"
    assert h["salon_name"] == "Sharp Studio"
    assert h["salon_slug"] == "sharp-studio"
    assert h["db_ok"] is True
    assert h["version"] == "2.0.0"
    assert h["suspended"] is False

    s_res = client.get("/internal/admin/stats", headers=_admin_headers())
    assert s_res.status_code == 200
    s = s_res.get_json()
    assert s["customers_count"] == 1
    assert s["stamps_issued"] == 8
    assert s["rewards_redeemed"] == 1
    assert s["last_activity_at"] is not None


def test_fresh_db_defaults_to_active_not_suspended(client):
    # No salon_settings row created yet -> must safely default to active (suspended=False).
    status_res = client.get("/api/public/status")
    assert status_res.status_code == 200
    assert status_res.get_json()["suspended"] is False
    h_res = client.get("/internal/admin/health", headers=_admin_headers())
    assert h_res.status_code == 200
    assert h_res.get_json()["suspended"] is False


def test_suspend_toggles_maintenance_screen_and_503_api(app, client, seeded_salon):
    salon, _program, _owner = seeded_salon
    # Before suspension: public API returns 200
    assert client.get(f"/api/salons/{salon.id}/public").status_code == 200

    # Suspend remotely via admin bridge
    res = client.post(
        "/internal/admin/suspend",
        headers=_admin_headers(),
        json={"suspended": True, "reason": "Scheduled DB check"},
    )
    assert res.status_code == 200
    assert res.get_json()["suspended"] is True

    # API returns 503 JSON with salon_suspended code and non-cacheable retry headers
    api_res = client.get(f"/api/salons/{salon.id}/public")
    assert api_res.status_code == 503
    assert api_res.get_json()["code"] == "salon_suspended"
    assert api_res.headers.get("Retry-After") == "300"
    assert "no-store" in (api_res.headers.get("Cache-Control") or "")
    assert api_res.headers.get("X-Maintenance-Mode") == "1"

    # Browser root renders HTML maintenance page with 503 and non-cacheable retry headers
    html_res = client.get("/")
    assert html_res.status_code == 503
    assert html_res.headers.get("Retry-After") == "300"
    assert "no-store" in (html_res.headers.get("Cache-Control") or "")
    assert b"Maintenance Mode" in html_res.data
    assert b"Scheduled DB check" in html_res.data

    # Health, public status, and internal admin bridge remain reachable
    assert client.get("/health").status_code == 200
    assert client.get("/api/public/status").get_json()["suspended"] is True
    assert client.get("/internal/admin/health", headers=_admin_headers()).get_json()["suspended"] is True

    # Unsuspend restores access
    unsusp = client.post(
        "/internal/admin/suspend",
        headers=_admin_headers(),
        json={"suspended": False},
    )
    assert unsusp.status_code == 200
    assert unsusp.get_json()["suspended"] is False
    assert client.get(f"/api/salons/{salon.id}/public").status_code == 200

    # Env kill switch override takes precedence
    app.config["SALON_SUSPENDED"] = True
    try:
        ov = client.post("/internal/admin/suspend", headers=_admin_headers(), json={"suspended": False})
        assert ov.status_code == 200
        assert ov.get_json()["env_override"] is True
        assert ov.get_json()["suspended"] is True
    finally:
        app.config["SALON_SUSPENDED"] = False


def test_rotate_secret_dual_secret_transition_and_no_secret_in_audit(client, seeded_salon):
    new_secret = "rotated-brand-new-admin-secret-at-least-32-chars!!"
    rot = client.post(
        "/internal/admin/rotate-secret",
        headers=_admin_headers(secret=TEST_ADMIN_SECRET),
        json={"new_secret": new_secret, "grace_seconds": 3600},
    )
    assert rot.status_code == 200
    assert rot.get_json()["ok"] is True
    assert rot.get_json()["previous_secret_valid_until"] is not None

    # Both new and old work during dual-secret grace window
    assert client.get("/internal/admin/health", headers=_admin_headers(secret=new_secret)).status_code == 200
    assert client.get("/internal/admin/health", headers=_admin_headers(secret=TEST_ADMIN_SECRET)).status_code == 200

    # Expire grace period -> old secret is rejected while new secret continues working
    settings = db.session.get(SalonSettings, "salon")
    settings.admin_secret_prev_expires_at = utcnow() - timedelta(seconds=5)
    db.session.commit()
    assert client.get("/internal/admin/health", headers=_admin_headers(secret=TEST_ADMIN_SECRET)).status_code == 401
    assert client.get("/internal/admin/health", headers=_admin_headers(secret=new_secret)).status_code == 200

    # Ensure audit log never stores raw secret material
    logs = AuditLog.query.filter_by(event_type="admin_bridge.secret_rotated").all()
    assert len(logs) == 1
    assert new_secret not in str(logs[0].metadata_json)
    assert TEST_ADMIN_SECRET not in str(logs[0].metadata_json)


def test_immutable_audit_logs_and_stamp_ledger(app, seeded_salon):
    salon, _program, _owner = seeded_salon
    c, _ = _create_customer(salon, name="Vikram", email="vikram@example.com")
    log = AuditLog(salon_id=salon.id, actor_type="system", event_type="test.immutable", metadata_json={})
    ledger = StampLedger(salon_id=salon.id, customer_id=c.id, entry_type="adjustment", delta=1, balance_after=1)
    db.session.add_all([log, ledger])
    db.session.commit()

    log.event_type = "tampered"
    with pytest.raises(ImmutableRecordError):
        db.session.flush()
    db.session.rollback()

    reloaded_ledger = db.session.get(StampLedger, ledger.id)
    db.session.delete(reloaded_ledger)
    with pytest.raises(ImmutableRecordError):
        db.session.flush()
    db.session.rollback()


def test_birthday_haircut_and_monthly_email_jobs(app, seeded_salon):
    salon, _program, _owner = seeded_salon
    today = date(2026, 12, 29)
    now = datetime(2026, 12, 29, 9, 0, tzinfo=timezone.utc)

    # Unisex haircut service with 28-day reminder cycle
    haircut = SalonService(
        salon_id=salon.id,
        name="Haircut & Styling",
        category="Haircuts & Styling",
        audience="unisex",
        duration_minutes=45,
        price_minor=35000,
        currency="INR",
        reminder_days=28,
        is_active=True,
    )
    db.session.add(haircut)
    db.session.flush()

    opted_in, _ = _create_customer(salon, name="Priya", email="priya@example.com", birthday=date(1996, 12, 29), marketing_ok=True)
    opted_out, _ = _create_customer(salon, name="NoMail", email="nomail@example.com", birthday=date(1996, 12, 29), marketing_ok=False)

    # Give Priya a stamped visit 35 days ago so haircut reminder triggers
    old_time = now - timedelta(days=35)
    _row, raw_qr = ensure_daily_qr(salon, now_utc=old_time)
    scan_to_stamp_atomic(
        salon=salon,
        customer=opted_in,
        qr_token=raw_qr,
        latitude=12.9716,
        longitude=77.5946,
        now_utc=old_time,
    )

    sent_emails = []

    def fake_sender(**kwargs):
        sent_emails.append(kwargs)
        return EmailSendResult(ok=True, provider="smtp", provider_message_id="msg-1")

    res = send_campaigns(now_utc=now, sender=fake_sender)
    assert res["sent"] >= 2  # birthday + haircut reminder
    recipients = {m["to"] for m in sent_emails}
    assert "priya@example.com" in recipients
    assert "nomail@example.com" not in recipients
    assert any("birthday" in m["subject"].lower() for m in sent_emails)
    assert any("haircut" in m["subject"].lower() for m in sent_emails)

    sent_monthly = []

    def fake_monthly_sender(**kwargs):
        sent_monthly.append(kwargs)
        return EmailSendResult(ok=True, provider="smtp", provider_message_id="msg-m")

    m_res = send_monthly_digest(now_utc=now, sender=fake_monthly_sender)
    assert m_res["sent"] == 1
    assert sent_monthly[0]["to"] == "priya@example.com"
    assert "monthly" in sent_monthly[0]["subject"].lower()


def test_host_admin_origin_cors_is_strict_and_exact():
    import os
    import tempfile
    from app import create_app
    from app.cache import InMemoryTTLCache

    fd, temp_file = tempfile.mkstemp(prefix="lf_cors_test_", suffix=".db")
    os.close(fd)
    try:
        test_app = create_app(
            {
                "ENV": "testing",
                "TESTING": True,
                "HOST_ADMIN_ORIGIN": "https://my-admin.vercel.app/",
                "FRONTEND_ORIGINS": ["https://trend-salon.vercel.app"],
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{temp_file}",
                "ADMIN_CONTROL_SECRET": TEST_ADMIN_SECRET,
            },
            redis_client=InMemoryTTLCache(),
        )
        c = test_app.test_client()
        ok = c.options(
            "/internal/admin/health",
            headers={
                "Origin": "https://my-admin.vercel.app",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Admin-Secret,X-Admin-Timestamp,X-Admin-Nonce",
            },
        )
        assert ok.headers.get("Access-Control-Allow-Origin") == "https://my-admin.vercel.app"
        blocked = c.options(
            "/internal/admin/health",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert blocked.headers.get("Access-Control-Allow-Origin") is None
    finally:
        if os.path.exists(temp_file):
            os.remove(temp_file)


def test_forgot_password_and_login_specific_errors(client, seeded_salon, monkeypatch):
    import app.auth as auth_mod

    sent = []
    monkeypatch.setattr(auth_mod, "send_otp_email", lambda **kwargs: sent.append(kwargs) or True)

    _salon, _program, owner = seeded_salon

    # Unregistered email -> 404, no email sent
    unreg = client.post(
        "/api/auth/password/forgot/request-code",
        json={"email": "nobody@example.com"},
    )
    assert unreg.status_code == 404
    assert "not registered" in unreg.get_json()["error"].lower()
    assert sent == []

    # Registered salon owner email -> 200, code sent
    reg = client.post(
        "/api/auth/password/forgot/request-code",
        json={"email": owner.email},
    )
    assert reg.status_code == 200
    assert reg.get_json()["status"] == "code_sent"
    assert len(sent) == 1
    assert sent[0]["to"] == owner.email

    # Login: wrong email vs wrong password clearly distinguished
    bad_email = client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "SomeLongPassword123!"},
    )
    assert bad_email.status_code == 401
    assert "email" in bad_email.get_json()["error"].lower()

    bad_pass = client.post(
        "/api/auth/login",
        json={"email": owner.email, "password": "WrongPassword123!"},
    )
    assert bad_pass.status_code == 401
    assert "password" in bad_pass.get_json()["error"].lower()


def test_admin_bridge_audit_logs_returns_profile_changes(client, seeded_salon):
    salon, _program, owner = seeded_salon
    log = AuditLog(
        salon_id=salon.id,
        actor_staff_id=owner.id,
        actor_type="staff",
        event_type="salon.settings_updated",
        entity_type="salon",
        metadata_json={"name": "Sharp Studio Updated", "api_token": "should-redact"},
    )
    unrelated = AuditLog(
        salon_id=salon.id,
        actor_type="customer",
        event_type="visit.stamped",
        entity_type="visit",
        metadata_json={},
    )
    db.session.add_all([log, unrelated])
    db.session.commit()

    # Unauthenticated blocked
    assert client.get("/internal/admin/audit-logs").status_code == 401

    res = client.get("/internal/admin/audit-logs", headers=_admin_headers())
    assert res.status_code == 200
    items = res.get_json()["items"]
    assert len(items) == 1
    assert items[0]["event_type"] == "salon.settings_updated"
    assert items[0]["actor"] == owner.email
    assert items[0]["metadata"]["name"] == "Sharp Studio Updated"
    assert items[0]["metadata"]["api_token"] == "[REDACTED]"
