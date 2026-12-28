"""Decrypt and test-restore an encrypted backup into a SCRATCH database ONLY (refuses production URLs!)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet

from db_verify import verify_database


def _norm_pg(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://") :]
    return url


def main() -> int:
    parser = argparse.ArgumentParser(description="Decrypt and restore-test a backup into a SCRATCH DB only.")
    parser.add_argument("--backup", required=True, help="Path to .enc backup file")
    parser.add_argument("--manifest", help="Optional .manifest.json path to verify SHA-256 checksum")
    parser.add_argument("--sqlite-out", help="Test mode: restore encrypted SQLite DB to a scratch path and verify")
    args = parser.parse_args()

    enc_key = (os.environ.get("BACKUP_ENCRYPTION_KEY") or "").strip()
    if not enc_key:
        print("ERROR: BACKUP_ENCRYPTION_KEY is required.", file=sys.stderr)
        return 2

    bak_path = Path(args.backup)
    if not bak_path.exists():
        print("ERROR: backup file not found.", file=sys.stderr)
        return 2

    enc_bytes = bak_path.read_bytes()
    raw_bytes = Fernet(enc_key.encode("utf-8")).decrypt(enc_bytes)
    raw_sha = hashlib.sha256(raw_bytes).hexdigest()

    if args.manifest:
        man = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        if man.get("raw_sha256") != raw_sha:
            print("ERROR: checksum mismatch against manifest!", file=sys.stderr)
            return 1

    if args.sqlite_out:
        out_p = Path(args.sqlite_out)
        out_p.write_bytes(raw_bytes)
        report = verify_database(f"sqlite:///{out_p}")
        print(json.dumps({"ok": report["ok"], "sha256_verified": bool(args.manifest), "report": report}, indent=2))
        return 0 if report["ok"] else 1

    scratch_url = _norm_pg((os.environ.get("SCRATCH_DATABASE_URL") or "").strip())
    prod_url = _norm_pg((os.environ.get("PRODUCTION_DATABASE_URL") or "").strip())
    if not scratch_url:
        print("ERROR: SCRATCH_DATABASE_URL is required for PostgreSQL restore test.", file=sys.stderr)
        return 2
    if prod_url and scratch_url == prod_url:
        print("REFUSED: SCRATCH_DATABASE_URL matches PRODUCTION_DATABASE_URL!", file=sys.stderr)
        return 2
    if "production" in scratch_url.lower() and not os.environ.get("ALLOW_SCRATCH_NAME") == "1":
        print("REFUSED: SCRATCH_DATABASE_URL looks like production. Refusing to restore.", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="lf_rst_") as tmp:
        dump_p = Path(tmp) / "restore.custom"
        dump_p.write_bytes(raw_bytes)
        res = subprocess.run(
            ["pg_restore", "--clean", "--if-exists", "--no-owner", "--no-privileges", "-d", scratch_url, str(dump_p)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            print("ERROR: pg_restore failed on scratch DB (credentials omitted).", file=sys.stderr)
            return 1

    report = verify_database(scratch_url)
    print(json.dumps({"ok": report["ok"], "sha256_verified": bool(args.manifest), "report": report}, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
