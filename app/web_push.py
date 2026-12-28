"""Pure-Python Web Push delivery using RFC 8291 (aes128gcm) and RFC 8292 (VAPID ES256).

Uses only Python stdlib + cryptography (already in requirements.txt). Zero extra dependencies.
HTTP 200/201/202 means ACCEPTED BY PUSH SERVICE — never "read" or guaranteed displayed.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import socket
import struct
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


@dataclass
class WebPushResult:
    ok: bool
    status_code: int | None = None
    gone: bool = False
    error: str | None = None


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(val: str) -> bytes:
    clean = (val or "").strip()
    pad = "=" * ((4 - len(clean) % 4) % 4)
    return base64.urlsafe_b64decode(clean + pad)


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256((endpoint or "").strip().encode("utf-8")).hexdigest()


def generate_vapid_keypair() -> tuple[str, str]:
    """Generate a URL-safe base64 (public_key, private_key) P-256 VAPID keypair."""
    priv = ec.generate_private_key(ec.SECP256R1())
    priv_raw = priv.private_numbers().private_value.to_bytes(32, "big")
    pub_raw = priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    return _b64url_encode(pub_raw), _b64url_encode(priv_raw)


def _load_vapid_private_key(raw: str):
    cleaned = (raw or "").strip()
    if not cleaned:
        raise ValueError("VAPID_PRIVATE_KEY is missing")
    if "BEGIN " in cleaned:
        return serialization.load_pem_private_key(cleaned.encode("utf-8"), password=None)
    scalar = _b64url_decode(cleaned)
    if len(scalar) != 32:
        raise ValueError("VAPID_PRIVATE_KEY must be a 32-byte base64url P-256 scalar or PEM")
    return ec.derive_private_key(int.from_bytes(scalar, "big"), ec.SECP256R1())


def vapid_status(cfg) -> dict:
    pub = str(cfg.get("VAPID_PUBLIC_KEY") or "").strip()
    priv = str(cfg.get("VAPID_PRIVATE_KEY") or "").strip()
    subj = str(cfg.get("VAPID_SUBJECT") or "").strip()
    configured = bool(pub and priv and subj)
    return {
        "configured": configured,
        "public_key": pub if configured else None,
    }


def validate_push_endpoint(endpoint: str, *, allow_http_local: bool = False) -> tuple[bool, str | None]:
    """Validate push subscription endpoint to prevent SSRF."""
    url = (endpoint or "").strip()
    if not url or len(url) > 2048:
        return False, "Invalid push endpoint URL"
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().strip()
    if not host:
        return False, "Push endpoint host is missing"
    if scheme == "http":
        if allow_http_local and host in {"localhost", "127.0.0.1"}:
            return True, None
        return False, "Push endpoint must use https://"
    if scheme != "https":
        return False, "Push endpoint must use https://"
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        return False, "Private or local push endpoints are not allowed"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False, "Private IP push endpoints are not allowed"
    except ValueError:
        # Hostname — optionally resolve DNS only if not in tests to block internal IPs.
        if not allow_http_local:
            try:
                infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
                for info in infos:
                    ip = ipaddress.ip_address(info[4][0])
                    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                        return False, "Push endpoint resolves to a private address"
            except OSError:
                # Let HTTPS delivery fail cleanly if DNS is temporarily unavailable.
                pass
    return True, None


def build_vapid_auth_header(
    *,
    endpoint: str,
    subject: str,
    public_key_b64: str,
    private_key_b64: str,
    now_ts: int | None = None,
    ttl_seconds: int = 12 * 3600,
) -> str:
    """Build RFC 8292 Authorization header: `vapid t=<JWT>, k=<pub_b64url>`."""
    parsed = urlparse(endpoint)
    aud = f"{parsed.scheme}://{parsed.netloc}"
    exp = int(now_ts if now_ts is not None else time.time()) + max(60, min(ttl_seconds, 24 * 3600))
    header = _b64url_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
    claims = _b64url_encode(json.dumps({"aud": aud, "exp": exp, "sub": subject}, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header}.{claims}".encode("ascii")
    priv = _load_vapid_private_key(private_key_b64)
    der_sig = priv.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    jwt_tok = f"{header}.{claims}.{_b64url_encode(raw_sig)}"
    return f"vapid t={jwt_tok}, k={public_key_b64.strip()}"


def encrypt_web_push_payload(
    plaintext: bytes,
    p256dh_b64: str,
    auth_b64: str,
    *,
    salt: bytes | None = None,
    server_private_key=None,
) -> bytes:
    """Encrypt plaintext using RFC 8291 (aes128gcm content encoding)."""
    ua_pub_bytes = _b64url_decode(p256dh_b64)
    auth_secret = _b64url_decode(auth_b64)
    if len(ua_pub_bytes) != 65 or ua_pub_bytes[0] != 0x04:
        raise ValueError("Invalid subscription p256dh key")
    if len(auth_secret) != 16:
        raise ValueError("Invalid subscription auth secret")

    ua_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub_bytes)
    as_priv = server_private_key or ec.generate_private_key(ec.SECP256R1())
    as_pub_bytes = as_priv.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )
    ecdh_secret = as_priv.exchange(ec.ECDH(), ua_pub)
    salt_bytes = salt if salt is not None else os.urandom(16)
    if len(salt_bytes) != 16:
        raise ValueError("Salt must be 16 bytes")

    # RFC 8291 Section 3.4: PRK_key + IKM
    ikm_info = b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth_secret, info=ikm_info).derive(ecdh_secret)

    # RFC 8188 aes128gcm content key & nonce
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt_bytes, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt_bytes, info=b"Content-Encoding: nonce\x00").derive(ikm)

    # Single-record final delimiter 0x02 (RFC 8188 Section 2)
    padded = plaintext + b"\x02"
    ciphertext = AESGCM(cek).encrypt(nonce, padded, None)

    rs = 4096
    header = salt_bytes + struct.pack("!IB", rs, len(as_pub_bytes)) + as_pub_bytes
    return header + ciphertext


def send_web_push(
    *,
    endpoint: str,
    p256dh: str,
    auth: str,
    payload: dict,
    cfg,
    ttl_seconds: int = 86400,
    timeout: int = 15,
) -> WebPushResult:
    """Encrypt and POST a Web Push notification to a browser push service."""
    st = vapid_status(cfg)
    if not st["configured"]:
        return WebPushResult(ok=False, error="Web push VAPID keys are not configured on this server")

    allow_local = bool(cfg.get("TESTING"))
    valid, url_err = validate_push_endpoint(endpoint, allow_http_local=allow_local)
    if not valid:
        return WebPushResult(ok=False, gone=True, error=url_err or "Invalid push endpoint")

    try:
        plaintext = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(plaintext) > 3500:
            plaintext = json.dumps(
                {
                    "title": str(payload.get("title") or "")[:100],
                    "body": str(payload.get("body") or "")[:240],
                    "url": str(payload.get("url") or "/updates"),
                    "tag": str(payload.get("tag") or "loyaltyflow-update"),
                    "salon_id": str(payload.get("salon_id") or ""),
                },
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        body = encrypt_web_push_payload(plaintext, p256dh, auth)
        auth_header = build_vapid_auth_header(
            endpoint=endpoint,
            subject=str(cfg["VAPID_SUBJECT"]),
            public_key_b64=str(cfg["VAPID_PUBLIC_KEY"]),
            private_key_b64=str(cfg["VAPID_PRIVATE_KEY"]),
        )
    except ValueError as exc:
        return WebPushResult(ok=False, gone=True, error=str(exc)[:180])

    req = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Authorization": auth_header,
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(max(60, min(ttl_seconds, 7 * 86400))),
            "Urgency": "normal",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(resp.status)
            return WebPushResult(ok=200 <= status < 300, status_code=status)
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        detail = exc.read().decode("utf-8", errors="replace")[:180]
        gone = code in (404, 410)
        return WebPushResult(
            ok=False,
            status_code=code,
            gone=gone,
            error=f"Push service HTTP {code}: {detail}".strip()[:255],
        )
    except urllib.error.URLError as exc:
        return WebPushResult(ok=False, error=f"Push network error: {exc.reason}"[:255])
    except OSError as exc:
        return WebPushResult(ok=False, error=str(exc)[:255])
