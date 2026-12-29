"""Single-tenant salon configuration loaded strictly from environment variables."""
import hashlib
import os
import re
from urllib.parse import urlparse


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


def _origins(raw: str) -> list[str]:
    origins = [x.strip().rstrip("/") for x in raw.split(",") if x.strip()]
    if "*" in origins:
        raise ValueError("Wildcard '*' is forbidden in FRONTEND_ORIGINS when credentials are enabled")
    return origins


def _normalize_db_url(raw: str) -> str:
    if not raw:
        return "postgresql+psycopg://loyalty:change-me@localhost:5432/loyaltyflow_salon"
    return re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", raw.strip())


class Config:
    ENV = os.environ.get("APP_ENV", os.environ.get("FLASK_ENV", "development")).lower()
    TESTING = False

    # Per-salon identity (completely isolated per clone/deployment)
    SALON_NAME = os.environ.get("SALON_NAME", "LoyaltyFlow Salon").strip()
    SALON_SLUG = os.environ.get("SALON_SLUG", "salon").strip().lower()
    APP_VERSION = os.environ.get("APP_VERSION", "2.0.0").strip()

    # Remote control bridge (Central Admin -> Salon HTTPS API)
    HOST_ADMIN_ORIGIN = os.environ.get("HOST_ADMIN_ORIGIN", "").strip().rstrip("/")
    ADMIN_CONTROL_SECRET = os.environ.get("ADMIN_CONTROL_SECRET", "").strip()
    ADMIN_TIMESTAMP_SKEW_SECONDS = _int("ADMIN_TIMESTAMP_SKEW_SECONDS", 60)
    SALON_SUSPENDED = _bool("SALON_SUSPENDED", False)

    # Off-server encrypted backup key (Fernet key generated per salon)
    BACKUP_ENCRYPTION_KEY = os.environ.get("BACKUP_ENCRYPTION_KEY", "").strip()

    # Core Flask & JWT secrets (unique per salon!)
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-this-secret-minimum-32-chars!!")
    JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY") or hashlib.sha256(
        f"loyaltyflow-salon-jwt:{SALON_SLUG}:{SECRET_KEY}".encode("utf-8")
    ).hexdigest()
    JWT_ISSUER = os.environ.get("JWT_ISSUER", f"loyaltyflow-{SALON_SLUG}")
    JWT_AUDIENCE = os.environ.get("JWT_AUDIENCE", "loyaltyflow-staff")
    JWT_ACCESS_TTL_SECONDS = _int("JWT_ACCESS_TTL_SECONDS", 900)  # 15 minutes
    JWT_REFRESH_TTL_SECONDS = _int("JWT_REFRESH_TTL_SECONDS", 604800)  # 7 days
    OWNER_REMEMBER_TTL_SECONDS = _int("OWNER_REMEMBER_TTL_SECONDS", 365 * 86400)
    OWNER_REVERIFY_SECONDS = _int("OWNER_REVERIFY_SECONDS", 10 * 86400)
    JWT_ACCESS_COOKIE_NAME = os.environ.get("JWT_ACCESS_COOKIE_NAME", "lf_access")
    JWT_REFRESH_COOKIE_NAME = os.environ.get("JWT_REFRESH_COOKIE_NAME", "lf_refresh")
    CSRF_COOKIE_NAME = os.environ.get("CSRF_COOKIE_NAME", "lf_csrf")
    COOKIE_SECURE = _bool("COOKIE_SECURE", ENV == "production")
    COOKIE_SAMESITE = os.environ.get("COOKIE_SAMESITE", "Lax")
    COOKIE_DOMAIN = os.environ.get("COOKIE_DOMAIN") or None

    # Isolated customer session cookies & passwordless OTP auth
    CUSTOMER_JWT_AUDIENCE = os.environ.get("CUSTOMER_JWT_AUDIENCE", "loyaltyflow-customer")
    CUSTOMER_ACCESS_COOKIE_NAME = os.environ.get("CUSTOMER_ACCESS_COOKIE_NAME", "lfc_access")
    CUSTOMER_REFRESH_COOKIE_NAME = os.environ.get("CUSTOMER_REFRESH_COOKIE_NAME", "lfc_refresh")
    CUSTOMER_CSRF_COOKIE_NAME = os.environ.get("CUSTOMER_CSRF_COOKIE_NAME", "lfc_csrf")
    CUSTOMER_OTP_TTL_SECONDS = _int("CUSTOMER_OTP_TTL_SECONDS", 600)
    CUSTOMER_OTP_MAX_ATTEMPTS = _int("CUSTOMER_OTP_MAX_ATTEMPTS", 5)
    CUSTOMER_OTP_RESEND_SECONDS = _int("CUSTOMER_OTP_RESEND_SECONDS", 60)
    DEV_LOG_OTP = _bool("DEV_LOG_OTP", False)

    # Optional OIDC stub (disabled by default)
    OIDC_ENABLED = _bool("OIDC_ENABLED", False)
    OIDC_ISSUER = os.environ.get("OIDC_ISSUER", "")
    OIDC_CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "")
    OIDC_CLIENT_SECRET = os.environ.get("OIDC_CLIENT_SECRET", "")
    OIDC_REDIRECT_URI = os.environ.get("OIDC_REDIRECT_URI", "")
    OIDC_JWKS_URL = os.environ.get("OIDC_JWKS_URL", "")
    OIDC_AUDIENCE = os.environ.get("OIDC_AUDIENCE", "")

    # Single-tenant salon: public signup disabled in production by default (use `flask seed` or owner invite)
    ALLOW_PUBLIC_SALON_SIGNUP = _bool("ALLOW_PUBLIC_SALON_SIGNUP", ENV == "development")

    # Dedicated per-salon Neon PostgreSQL database
    SQLALCHEMY_DATABASE_URI = _normalize_db_url(os.environ.get("DATABASE_URL", ""))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = (
        {
            "pool_pre_ping": _bool("DB_POOL_PRE_PING", True),
            "pool_size": _int("DB_POOL_SIZE", 5),
            "max_overflow": _int("DB_MAX_OVERFLOW", 5),
            "pool_timeout": _int("DB_POOL_TIMEOUT", 10),
            "pool_recycle": _int("DB_POOL_RECYCLE_SECONDS", 240),
            # prepare_threshold=None disables server-side prepared statements for Neon/PgBouncer transaction pooling.
            "connect_args": {"connect_timeout": _int("DB_CONNECT_TIMEOUT", 5), "prepare_threshold": None},
        }
        if not SQLALCHEMY_DATABASE_URI.startswith("sqlite")
        else {}
    )

    # Optional Redis (falls back to thread-safe in-memory TTL cache when blank)
    REDIS_URL = os.environ.get("REDIS_URL", "").strip()
    CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", REDIS_URL or "memory://")
    CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", REDIS_URL or "cache+memory://")
    CELERY_BEAT_SCHEDULE_FILENAME = os.environ.get("CELERY_BEAT_SCHEDULE_FILENAME", "/tmp/celerybeat-schedule")

    # Public URLs & CORS allowlist
    PUBLIC_FRONTEND_BASE_URL = os.environ.get("PUBLIC_FRONTEND_BASE_URL", "").strip().rstrip("/")
    PUBLIC_CUSTOMER_BASE_URL = (
        os.environ.get("PUBLIC_CUSTOMER_BASE_URL") or PUBLIC_FRONTEND_BASE_URL
    ).strip().rstrip("/")
    PUBLIC_OWNER_BASE_URL = (
        os.environ.get("PUBLIC_OWNER_BASE_URL") or PUBLIC_FRONTEND_BASE_URL
    ).strip().rstrip("/")
    PUBLIC_API_BASE_URL = os.environ.get("PUBLIC_API_BASE_URL", "").strip().rstrip("/")
    FRONTEND_ORIGINS = _origins(os.environ.get("FRONTEND_ORIGINS", "http://localhost:3000"))

    # Loyalty mechanics defaults
    PENDING_SESSION_SECONDS = _int("PENDING_SESSION_SECONDS", 60)
    SALON_QR_TTL_MINUTES = _int(
        "SALON_QR_TTL_MINUTES",
        _int("DAILY_QR_ROTATION_MINUTES", 60),
    )
    DAILY_QR_ROTATION_MINUTES = SALON_QR_TTL_MINUTES
    VISIT_COOLDOWN_HOURS = _int("VISIT_COOLDOWN_HOURS", 20)
    MAX_SCAN_ACCURACY_METERS = _int("MAX_SCAN_ACCURACY_METERS", 150)
    DEFAULT_STAMPS_REQUIRED = _int("DEFAULT_STAMPS_REQUIRED", 8)
    DEFAULT_REWARD_VALIDITY_DAYS = _int("DEFAULT_REWARD_VALIDITY_DAYS", 30)
    DEFAULT_REFERRAL_BONUS_STAMPS = _int("DEFAULT_REFERRAL_BONUS_STAMPS", 1)
    WINBACK_DAYS = _int("WINBACK_DAYS", 45)
    IDEMPOTENCY_TTL_HOURS = _int("IDEMPOTENCY_TTL_HOURS", 24)
    DAILY_QR_CACHE_TTL_SECONDS = _int(
        "DAILY_QR_CACHE_TTL_SECONDS",
        max(SALON_QR_TTL_MINUTES * 60 * 2, 3600),
    )

    # SMTP & Brevo email settings (per-salon credentials strictly from env)
    BREVO_API_KEY = os.environ.get("BREVO_API_KEY", "").strip()
    BREVO_API_URL = os.environ.get("BREVO_API_URL", "https://api.brevo.com/v3/smtp/email").strip()
    BREVO_SENDER_EMAIL = os.environ.get("BREVO_SENDER_EMAIL", "").strip()
    BREVO_SENDER_NAME = os.environ.get("BREVO_SENDER_NAME", "").strip()
    SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
    SMTP_PORT = _int("SMTP_PORT", 587)
    SMTP_USE_TLS = _bool("SMTP_USE_TLS", True)
    SMTP_USE_SSL = _bool("SMTP_USE_SSL", False)
    SMTP_USER = os.environ.get("SMTP_USER", "").strip()
    SMTP_PASS = (os.environ.get("SMTP_PASS") or os.environ.get("SMTP_PASSWORD") or "").strip()
    SMTP_PASSWORD = SMTP_PASS  # Alias for legacy helper compatibility
    SENDER_EMAIL = (
        os.environ.get("SENDER_EMAIL")
        or BREVO_SENDER_EMAIL
        or os.environ.get("EMAIL_FROM")
        or os.environ.get("SMTP_FROM")
        or "no-reply@loyaltyflow.local"
    ).strip()
    EMAIL_FROM = SENDER_EMAIL
    SMTP_FROM = SENDER_EMAIL
    EMAIL_FROM_NAME = (
        os.environ.get("EMAIL_FROM_NAME")
        or BREVO_SENDER_NAME
        or os.environ.get("SMTP_FROM_NAME")
        or SALON_NAME
        or "LoyaltyFlow"
    ).strip()
    SMTP_FROM_NAME = EMAIL_FROM_NAME

    # Optional HTTPS email providers (auto-selects Brevo or SMTP when credentials are set)
    EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "").strip().lower()
    AWS_ACCESS_KEY_ID = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
    AWS_SECRET_ACCESS_KEY = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
    AWS_SESSION_TOKEN = os.environ.get("AWS_SESSION_TOKEN", "").strip()
    AWS_SES_REGION = os.environ.get("AWS_SES_REGION", "ap-south-1").strip()

    # Email is reserved strictly for OTP/verification codes by default.
    # Reminders and monthly summaries always deliver via Customer Updates Inbox + Web Push.
    EMAIL_REMINDERS_ENABLED = _bool("EMAIL_REMINDERS_ENABLED", False)
    MONTHLY_EMAIL_ENABLED = _bool("MONTHLY_EMAIL_ENABLED", False)
    EMAIL_DAILY_GLOBAL_LIMIT = _int("EMAIL_DAILY_GLOBAL_LIMIT", 300)
    EMAIL_OTP_RESERVED_DAILY = _int("EMAIL_OTP_RESERVED_DAILY", 100)
    SMS_DAILY_GLOBAL_LIMIT = _int("SMS_DAILY_GLOBAL_LIMIT", 200)
    SMS_OTP_RESERVED_DAILY = _int("SMS_OTP_RESERVED_DAILY", 50)

    # Web Push (unique VAPID keypair per salon — never shared across salons)
    VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
    VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "").strip()
    DEFAULT_MONTHLY_PUSH_LIMIT = _int("DEFAULT_MONTHLY_PUSH_LIMIT", 500)

    # Optional SMS delivery
    SMS_PROVIDER = os.environ.get("SMS_PROVIDER", "").strip().lower()
    DEFAULT_SMS_COUNTRY_CODE = os.environ.get("DEFAULT_SMS_COUNTRY_CODE", "+91").strip()
    BREVO_SMS_ENABLED = _bool("BREVO_SMS_ENABLED", False)
    BREVO_SMS_API_URL = os.environ.get(
        "BREVO_SMS_API_URL", "https://api.brevo.com/v3/transactionalSMS/send"
    ).strip()
    BREVO_SMS_SENDER = os.environ.get("BREVO_SMS_SENDER", "LoyaltyFlow").strip()
    TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    TWILIO_FROM_NUMBER = os.environ.get("TWILIO_FROM_NUMBER", "").strip()
    SMS_WEBHOOK_URL = os.environ.get("SMS_WEBHOOK_URL", "").strip()
    SMS_WEBHOOK_TOKEN = os.environ.get("SMS_WEBHOOK_TOKEN", "").strip()
    DEV_LOG_SMS = _bool("DEV_LOG_SMS", False)

    # Menu photo -> structured service extraction (optional Gemini Vision + Tesseract OCR fallback)
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
    GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
    MENU_OCR_ENABLED = _bool("MENU_OCR_ENABLED", True)

    # Inbound STOP / opt-out webhook HMAC secret
    OPT_OUT_WEBHOOK_SECRET = os.environ.get("OPT_OUT_WEBHOOK_SECRET", "").strip()

    # Audit retention, rate limiting & proxy settings
    AUDIT_RETENTION_DAYS = _int("AUDIT_RETENTION_DAYS", 365)
    RATE_LIMIT_ENABLED = _bool("RATE_LIMIT_ENABLED", True)
    ENFORCE_DB_RLS = _bool("ENFORCE_DB_RLS", False)
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
    TRUST_PROXY_COUNT = _int("TRUST_PROXY_COUNT", 1 if ENV == "production" else 0)
    MAX_CONTENT_LENGTH = 8 * 1024 * 1024

    # Optional Apple / Google Wallet adapters
    WALLET_PASSES_ENABLED = _bool("WALLET_PASSES_ENABLED", False)
    GOOGLE_WALLET_ENABLED = _bool("GOOGLE_WALLET_ENABLED", False)
    GOOGLE_WALLET_ISSUER_ID = os.environ.get("GOOGLE_WALLET_ISSUER_ID", "").strip()
    GOOGLE_WALLET_KEY_FILE = os.environ.get("GOOGLE_WALLET_KEY_FILE", "").strip()
    GOOGLE_WALLET_KEY_JSON = os.environ.get("GOOGLE_WALLET_KEY_JSON", "").strip()
    APPLE_WALLET_ENABLED = _bool("APPLE_WALLET_ENABLED", False)
    APPLE_WALLET_PASS_TYPE_ID = os.environ.get("APPLE_WALLET_PASS_TYPE_ID", "").strip()
    APPLE_WALLET_TEAM_ID = os.environ.get("APPLE_WALLET_TEAM_ID", "").strip()
    APPLE_WALLET_CERT_FILE = os.environ.get("APPLE_WALLET_CERT_FILE", "").strip()
    APPLE_WALLET_KEY_FILE = os.environ.get("APPLE_WALLET_KEY_FILE", "").strip()
    APPLE_WALLET_KEY_PASSWORD = os.environ.get("APPLE_WALLET_KEY_PASSWORD", "").strip()
    APPLE_WALLET_WWDR_CERT_FILE = os.environ.get("APPLE_WALLET_WWDR_CERT_FILE", "").strip()
    APPLE_WALLET_ORG_NAME = os.environ.get("APPLE_WALLET_ORG_NAME", SALON_NAME or "LoyaltyFlow").strip()

    @classmethod
    def validate_for_runtime(cls, app_config) -> None:
        env = app_config.get("ENV", "development")
        if env != "production":
            return
        weak_prefixes = ("dev-only", "replace-with", "change-me")
        secret = str(app_config.get("SECRET_KEY", ""))
        jwt_secret = str(app_config.get("JWT_SECRET_KEY", ""))
        admin_secret = str(app_config.get("ADMIN_CONTROL_SECRET", ""))

        if len(secret) < 32 or secret.startswith(weak_prefixes):
            raise RuntimeError("SECRET_KEY must be set to at least 32 random characters in production")
        if len(jwt_secret) < 32 or jwt_secret.startswith(weak_prefixes):
            raise RuntimeError("JWT_SECRET_KEY must be set to at least 32 random characters in production")
        if admin_secret and (len(admin_secret) < 32 or admin_secret.startswith(weak_prefixes)):
            raise RuntimeError("ADMIN_CONTROL_SECRET must be at least 32 random characters in production")
        if not app_config.get("COOKIE_SECURE", True):
            raise RuntimeError("COOKIE_SECURE must be true in production")
        for origin in app_config.get("FRONTEND_ORIGINS", []):
            if not origin.startswith("https://"):
                raise RuntimeError(f"Production FRONTEND_ORIGINS must use https:// (got {origin})")
        host_admin_origin = str(app_config.get("HOST_ADMIN_ORIGIN") or "").strip().rstrip("/")
        if host_admin_origin:
            if host_admin_origin == "*" or not host_admin_origin.startswith("https://"):
                raise RuntimeError(
                    f"HOST_ADMIN_ORIGIN must be an exact https:// origin with no trailing slash (got {host_admin_origin})"
                )
        cust_url = str(app_config.get("PUBLIC_CUSTOMER_BASE_URL") or "").strip().rstrip("/")
        if cust_url:
            cust_host = (urlparse(cust_url).hostname or "").lower()
            if not cust_url.startswith("https://") or cust_host in {"localhost", "127.0.0.1", "::1"}:
                raise RuntimeError("PUBLIC_CUSTOMER_BASE_URL must be a public https:// URL in production")
        if app_config.get("DEV_LOG_OTP"):
            raise RuntimeError("DEV_LOG_OTP must be false in production")
        if str(app_config.get("EMAIL_PROVIDER") or "").strip().lower() == "dev":
            raise RuntimeError("EMAIL_PROVIDER=dev is forbidden in production")
