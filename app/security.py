"""Cryptographic tokens, password hashing (Argon2id + Werkzeug fallback), signed unsubscribe & HMAC webhooks."""
import hashlib
import hmac
import secrets
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from itsdangerous import BadSignature, SignatureExpired, URLSafeSerializer, URLSafeTimedSerializer
from werkzeug.security import check_password_hash as werkzeug_check_password_hash

_ph = PasswordHasher()
_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # unambiguous alphanumeric


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def new_numeric_challenge(digits: int = 8) -> str:
    return f"{secrets.randbelow(10 ** digits):0{digits}d}"


def new_otp_code(digits: int = 6) -> str:
    return f"{secrets.randbelow(10 ** digits):0{digits}d}"


def otp_hash(code: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), f"loyaltyflow-otp:{code.strip()}".encode("utf-8"), hashlib.sha256).hexdigest()


def new_referral_code(length: int = 8) -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(length))


def new_redemption_code() -> str:
    left = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
    right = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(4))
    return f"LF-{left}-{right}"


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def format_salon_code(salon_id) -> str:
    """Return a deterministic, human-readable salon code (SLN-XXXXXX, 6 digits 0-9) without DB migration."""
    if not salon_id:
        return ""
    digest = hashlib.sha256(f"lf-salon:{str(salon_id).lower()}".encode("utf-8")).hexdigest()
    num = (int(digest[:8], 16) % 900000) + 100000
    return f"SLN-{num}"


def hash_ip(ip_addr: str | None, secret: str) -> str | None:
    if not ip_addr:
        return None
    return hmac.new(secret.encode("utf-8"), ip_addr.encode("utf-8"), hashlib.sha256).hexdigest()


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> tuple[bool, bool]:
    """Return (is_valid, needs_rehash). Supports Argon2id and legacy Werkzeug hashes."""
    if not stored_hash or not password:
        return False, False
    if stored_hash.startswith("$argon2"):
        try:
            _ph.verify(stored_hash, password)
            return True, _ph.check_needs_rehash(stored_hash)
        except (VerifyMismatchError, InvalidHashError):
            return False, False
    # Legacy Werkzeug scrypt / pbkdf2 compatibility
    ok = werkzeug_check_password_hash(stored_hash, password)
    return ok, ok


def _unsubscribe_serializer(secret_key: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret_key, salt="loyaltyflow-email-unsubscribe")


def generate_unsubscribe_token(secret_key: str, customer_id: str, salon_id: str) -> str:
    return _unsubscribe_serializer(secret_key).dumps({"cid": str(customer_id), "sid": str(salon_id)})


def verify_unsubscribe_token(secret_key: str, token: str, max_age_seconds: int = 60 * 60 * 24 * 365) -> dict | None:
    try:
        data = _unsubscribe_serializer(secret_key).loads(token, max_age=max_age_seconds)
        if not isinstance(data, dict) or "cid" not in data or "sid" not in data:
            return None
        return data
    except (BadSignature, SignatureExpired):
        return None


def _kiosk_serializer(secret_key: str) -> URLSafeSerializer:
    return URLSafeSerializer(secret_key, salt="loyaltyflow-kiosk-display")


def generate_kiosk_token(secret_key: str, salon_id: str) -> str:
    """Create an HMAC-signed kiosk display token (stored ONLY hashed in salons.kiosk_token_hash)."""
    return _kiosk_serializer(secret_key).dumps({"sid": str(salon_id), "n": secrets.token_urlsafe(24)})


def verify_kiosk_token(secret_key: str, token: str) -> dict | None:
    if not token or len(token) > 512:
        return None
    try:
        data = _kiosk_serializer(secret_key).loads(token)
        if not isinstance(data, dict) or not data.get("sid") or not data.get("n"):
            return None
        return data
    except BadSignature:
        return None


def _onboarding_serializer(secret_key: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret_key, salt="loyaltyflow-verified-email-onboarding")


def generate_onboarding_token(secret_key: str, email: str, salon_id: str | None = None) -> str:
    """Issue a short-lived signed token proving ownership of email after OTP verification."""
    return _onboarding_serializer(secret_key).dumps(
        {"email": email.strip().lower(), "sid": str(salon_id) if salon_id else None}
    )


def verify_onboarding_token(secret_key: str, token: str, max_age_seconds: int = 900) -> dict | None:
    if not token or len(token) > 1024:
        return None
    try:
        data = _onboarding_serializer(secret_key).loads(token, max_age=max_age_seconds)
        if not isinstance(data, dict) or not data.get("email"):
            return None
        return data
    except (BadSignature, SignatureExpired):
        return None


def compute_webhook_signature(secret: str, raw_body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def verify_webhook_signature(secret: str, raw_body: bytes, provided_header: str | None) -> bool:
    if not secret or not provided_header:
        return False
    provided = provided_header.strip()
    if provided.lower().startswith("sha256="):
        provided = provided[7:].strip()
    expected = compute_webhook_signature(secret, raw_body)
    return hmac.compare_digest(expected, provided)
