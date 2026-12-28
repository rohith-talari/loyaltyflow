"""Pytest fixtures for LoyaltyFlow Salon Template (single-tenant)."""
import os
import tempfile
import pytest

from app import create_app
from app.cache import InMemoryTTLCache
from app.extensions import db
from app.models import LoyaltyProgram, Salon, SalonSettings, Staff, StaffCredential
from app.security import hash_password

TEST_ADMIN_SECRET = "test-salon-admin-control-secret-32-bytes-minimum!!"


@pytest.fixture()
def app():
    fd, temp_file = tempfile.mkstemp(prefix="lf_salon_test_", suffix=".db")
    os.close(fd)
    db_url = f"sqlite:///{temp_file}"

    application = create_app(
        {
            "ENV": "testing",
            "TESTING": True,
            "SALON_NAME": "Sharp Studio",
            "SALON_SLUG": "sharp-studio",
            "APP_VERSION": "2.0.0",
            "SECRET_KEY": "test-secret-key-at-least-32-characters-long!!",
            "JWT_SECRET_KEY": "test-jwt-secret-key-at-least-32-characters-long!!",
            "ADMIN_CONTROL_SECRET": TEST_ADMIN_SECRET,
            "ADMIN_TIMESTAMP_SKEW_SECONDS": 60,
            "SALON_SUSPENDED": False,
            "SQLALCHEMY_DATABASE_URI": db_url,
            "COOKIE_SECURE": False,
            "FRONTEND_ORIGINS": ["http://localhost:3000"],
            "PUBLIC_FRONTEND_BASE_URL": "http://localhost:3000",
            "PUBLIC_CUSTOMER_BASE_URL": "http://localhost:3000",
            "PUBLIC_API_BASE_URL": "http://localhost:5000",
            "OPT_OUT_WEBHOOK_SECRET": "test-webhook-secret",
            "ALLOW_PUBLIC_SALON_SIGNUP": True,
            "RATE_LIMIT_ENABLED": True,
            "EMAIL_REMINDERS_ENABLED": True,
            "MONTHLY_EMAIL_ENABLED": True,
        },
        redis_client=InMemoryTTLCache(),
    )
    with application.app_context():
        db.create_all()
        yield application
        db.session.remove()
        db.drop_all()
        db.engine.dispose()

    if os.path.exists(temp_file):
        os.remove(temp_file)


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def seeded_salon(app):
    salon = Salon(
        name="Sharp Studio",
        timezone="Asia/Kolkata",
        cooldown_hours=0,
        latitude=12.9716,
        longitude=77.5946,
        geofence_radius_meters=150,
        birthday_emails_enabled=True,
        service_reminders_enabled=True,
        winback_days=45,
    )
    db.session.add(salon)
    db.session.flush()
    db.session.add(
        SalonSettings(id="salon", salon_name="Sharp Studio", salon_slug="sharp-studio", is_suspended=False)
    )
    program = LoyaltyProgram(
        salon_id=salon.id,
        stamps_required=8,
        reward_name="Free Haircut",
        reward_validity_days=30,
        referral_bonus_stamps=1,
    )
    db.session.add(program)
    owner = Staff(
        salon_id=salon.id,
        email="owner@sharpstudio.local",
        full_name="Sharp Owner",
        role="owner",
        is_active=True,
    )
    db.session.add(owner)
    db.session.flush()
    db.session.add(
        StaffCredential(
            staff_id=owner.id,
            salon_id=salon.id,
            email=owner.email,
            password_hash=hash_password("OwnerPass123!"),
        )
    )
    db.session.commit()
    return salon, program, owner
