"""Encrypted PostgreSQL backup script (pg_dump + Fernet AES-128-CBC/HMAC-SHA256 + SHA-256 checksum + optional S3/R2 HTTPS upload).

Usage (deliberate terminal step — never prints connection strings or keys):
  BACKUP_DATABASE_URL=... BACKUP_ENCRYPTION_KEY=... python scripts/db_backup.py --out backup.dump.enc
  BACKUP_DATABASE_URL=... BACKUP_ENCRYPTION_KEY=... BACKUP_S3_BUCKET=... BACKUP_S3_ENDPOINT=... \
    BACKUP_S3_ACCESS_KEY=... BACKUP_S3_SECRET_KEY=... python scripts/db_backup.py --upload
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from cryptography.fernet import Fernet


def _normalize_pg_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://") :]
    return url


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _encrypt_bytes(data: bytes, fernet_key: str) -> bytes:
    return Fernet(fernet_key.encode("utf-8")).encrypt(data)


def _sigv4_put_s3(
    *,
    endpoint: str,
    bucket: str,
    key: str,
    data: bytes,
    access_key: str,
    secret_key: str,
    region: str = "auto",
) -> None:
    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    base = endpoint.rstrip("/")
    url = f"{base}/{bucket}/{key.lstrip('/')}"
    parsed = urlparse(url)
    host = parsed.netloc
    canonical_uri = parsed.path
    payload_hash = hashlib.sha256(data).hexdigest()

    headers_lower = {
        "content-type": "application/octet-stream",
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    sorted_keys = sorted(headers_lower.keys())
    canonical_headers = "".join(f"{k}:{headers_lower[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)
    canonical_request = f"PUT\n{canonical_uri}\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )

    def sign(k: bytes, m: str) -> bytes:
        return hmac.new(k, m.encode("utf-8"), hashlib.sha256).digest()

    k_signing = sign(sign(sign(sign(("AWS4" + secret_key).encode("utf-8"), date_stamp), region), "s3"), "aws4_request")
    sig = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    req = urllib.request.Request(
        url,
        data=data,
        method="PUT",
        headers={
            "Content-Type": "application/octet-stream",
            "Host": host,
            "X-Amz-Date": amz_date,
            "X-Amz-Content-Sha256": payload_hash,
            "Authorization": f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed_headers}, Signature={sig}",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        if not 200 <= resp.status < 300:
            raise RuntimeError(f"Off-server upload failed with HTTP {resp.status}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Create an encrypted PostgreSQL backup (never prints secrets).")
    parser.add_argument("--out", help="Output path for encrypted dump (.enc)")
    parser.add_argument("--upload", action="store_true", help="Upload encrypted backup to S3/R2 off-server bucket")
    parser.add_argument("--sqlite-file", help="Test mode: encrypt a SQLite DB file instead of running pg_dump")
    args = parser.parse_args()

    enc_key = (os.environ.get("BACKUP_ENCRYPTION_KEY") or "").strip()
    if not enc_key:
        print("ERROR: BACKUP_ENCRYPTION_KEY is required (generate with Fernet.generate_key()).", file=sys.stderr)
        return 2

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = Path(args.out or f"loyaltyflow-{ts}.dump.enc")

    with tempfile.TemporaryDirectory(prefix="lf_bak_") as tmp:
        if args.sqlite_file:
            raw_path = Path(args.sqlite_file)
            if not raw_path.exists():
                print("ERROR: --sqlite-file does not exist.", file=sys.stderr)
                return 2
        else:
            db_url = _normalize_pg_url((os.environ.get("BACKUP_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip())
            if not db_url:
                print("ERROR: BACKUP_DATABASE_URL (or DATABASE_URL) is required.", file=sys.stderr)
                return 2
            raw_path = Path(tmp) / "dump.custom"
            res = subprocess.run(
                ["pg_dump", "--format=custom", "--no-owner", "--no-privileges", "-f", str(raw_path), db_url],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                print("ERROR: pg_dump failed (check connection/permissions; credentials omitted).", file=sys.stderr)
                return 1

        raw_bytes = raw_path.read_bytes()
        enc_bytes = _encrypt_bytes(raw_bytes, enc_key)
        out_path.write_bytes(enc_bytes)
        manifest = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "filename": out_path.name,
            "raw_bytes": len(raw_bytes),
            "raw_sha256": hashlib.sha256(raw_bytes).hexdigest(),
            "encrypted_bytes": len(enc_bytes),
            "encrypted_sha256": _sha256_file(out_path),
        }
        manifest_path = out_path.with_suffix(out_path.suffix + ".manifest.json")
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(json.dumps({"ok": True, **manifest}))

        if args.upload:
            endpoint = (os.environ.get("BACKUP_S3_ENDPOINT") or "").strip()
            bucket = (os.environ.get("BACKUP_S3_BUCKET") or "").strip()
            ak = (os.environ.get("BACKUP_S3_ACCESS_KEY") or "").strip()
            sk = (os.environ.get("BACKUP_S3_SECRET_KEY") or "").strip()
            reg = (os.environ.get("BACKUP_S3_REGION") or "auto").strip()
            if not all([endpoint, bucket, ak, sk]):
                print("ERROR: BACKUP_S3_ENDPOINT, BACKUP_S3_BUCKET, BACKUP_S3_ACCESS_KEY, BACKUP_S3_SECRET_KEY are required for --upload.", file=sys.stderr)
                return 2
            _sigv4_put_s3(endpoint=endpoint, bucket=bucket, key=f"backups/{out_path.name}", data=enc_bytes, access_key=ak, secret_key=sk, region=reg)
            _sigv4_put_s3(endpoint=endpoint, bucket=bucket, key=f"backups/{manifest_path.name}", data=manifest_path.read_bytes(), access_key=ak, secret_key=sk, region=reg)
            print(json.dumps({"uploaded": True, "bucket": bucket, "key": f"backups/{out_path.name}"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
