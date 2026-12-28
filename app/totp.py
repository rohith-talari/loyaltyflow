"""RFC 6238 TOTP authenticator-app 2FA, Fernet secret encryption, and recovery codes."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

from cryptography.fernet import Fernet, InvalidToken


def _fernet_from_key(raw_key: str) -> Fernet:
    digest = hashlib.sha256(f"loyaltyflow-host-totp:{raw_key}".encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_totp_secret(secret_b32: str, enc_key: str) -> str:
    return _fernet_from_key(enc_key).encrypt(secret_b32.encode("utf-8")).decode("ascii")


def decrypt_totp_secret(ciphertext: str, enc_key: str) -> str | None:
    try:
        return _fernet_from_key(enc_key).decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return None


def generate_totp_secret(nbytes: int = 20) -> str:
    return base64.b32encode(secrets.token_bytes(nbytes)).decode("ascii").rstrip("=")


def build_otpauth_uri(*, secret_b32: str, email: str, issuer: str = "LoyaltyFlow Host Admin") -> str:
    label = urllib.parse.quote(f"{issuer}:{email}", safe=":@")
    params = urllib.parse.urlencode(
        {
            "secret": secret_b32,
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": "6",
            "period": "30",
        }
    )
    return f"otpauth://totp/{label}?{params}"


def totp_code_for_step(secret_b32: str, step: int, digits: int = 6) -> str:
    padded = secret_b32.strip().upper().replace(" ", "")
    padding = "=" * ((8 - len(padded) % 8) % 8)
    key = base64.b32decode(padded + padding, casefold=True)
    counter = struct.pack(">Q", int(step))
    digest = hmac.new(key, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(code_int).zfill(digits)


def verify_totp(
    secret_b32: str,
    code: str,
    *,
    last_used_step: int | None = None,
    now_ts: float | None = None,
    window: int = 1,
) -> int | None:
    """Return the matched 30s time step on valid TOTP (rejecting replay), or None."""
    cleaned = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(cleaned) != 6:
        return None
    current_step = int((now_ts if now_ts is not None else time.time()) // 30)
    for delta in range(-window, window + 1):
        step = current_step + delta
        if last_used_step is not None and step <= last_used_step:
            continue
        expected = totp_code_for_step(secret_b32, step)
        if hmac.compare_digest(expected, cleaned):
            return step
    return None


def generate_recovery_codes(count: int = 10) -> list[str]:
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    codes: list[str] = []
    for _ in range(count):
        left = "".join(secrets.choice(alphabet) for _ in range(4))
        right = "".join(secrets.choice(alphabet) for _ in range(4))
        codes.append(f"{left}-{right}")
    return codes


def hash_recovery_code(code: str, secret_key: str) -> str:
    norm = str(code or "").strip().upper().replace(" ", "")
    return hmac.new(
        secret_key.encode("utf-8"),
        f"lf-host-recovery:{norm}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
