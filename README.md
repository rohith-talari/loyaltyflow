# LoyaltyFlow Salon Template (Single-Tenant)

Standalone, completely isolated **Flask + SQLAlchemy + Neon PostgreSQL** backend template for a **single salon** (e.g. Trend Salon, Sharp Studio). Every salon runs its own GitHub repository, Render service, Neon database, VAPID keys, backup encryption key, SMTP credentials, and `ADMIN_CONTROL_SECRET` — with **zero shared runtime state** across salons.

## Included Features
- **60-minute rotating shop QR codes** with DST-safe IANA timezone alignment and optional revocable kiosk link.
- **Customer QR badge check-ins & direct scan-to-stamp** with Haversine geofence radius verification, `20h` cooldown, and atomic/idempotent `FOR UPDATE` locking.
- **8-stamp rewards** (configurable per salon), 30-day expiration, permanent earned badges (`Bronze`, `Silver`, `Gold`, `VIP`), referrals, and full owner void/reversal logic.
- **Unisex hair & skin service menus** with price lists, preset loader, menu photo OCR/Vision parser, and stylist visit tracking.
- **Immutable `audit_logs`, `stamp_ledger`, `consent_records`, and `visit_services`** enforced at both SQLAlchemy and PostgreSQL trigger levels.
- **Automated birthday, haircut/service, win-back & monthly digest jobs** delivered via per-salon SMTP email (respecting `marketing_ok` opt-in, `List-Unsubscribe`, and OTP quota headroom), in-app Customer Updates Inbox, and RFC 8291/8292 Web Push.
- **Secure Central Admin Bridge (`app/admin_bridge.py`)** authenticated with `X-Admin-Secret` (`hmac.compare_digest`), 60-second `X-Admin-Timestamp` replay check, and optional `X-Admin-Nonce` deduplication:
  - `GET /internal/admin/health`
  - `GET /internal/admin/stats`
  - `POST /internal/admin/suspend` (toggles `salon_settings.is_suspended` so owner/customer apps immediately receive HTTP `503` maintenance responses and browsers render `maintenance.html`)
  - `POST /internal/admin/rotate-secret` (dual-secret grace window rollover)
- **Zero hard dependency on Redis**: uses `REDIS_URL` when supplied, or automatically falls back to a thread-safe in-memory TTL cache for single-instance Render free-tier deployments.

## Step-by-Step: Clone & Deploy a New Salon on Render + Neon

### 1. Create a Dedicated Repository for the Salon
1. Create a **new private GitHub repo** (e.g. `loyaltyflow-trend-salon`).
2. Copy the contents of `loyaltyflow-salon-template/` into that repo and push to `main`.

### 2. Provision a Dedicated Neon PostgreSQL Database
1. In Neon, create a **brand-new project** named after the salon (e.g. `trend-salon-db`). Never reuse another salon's project or branch.
2. Copy its pooled connection string (`postgresql://...?sslmode=require`).

### 3. Generate Unique Per-Salon Secrets
Run locally inside a virtualenv:
```bash
python -m venv .venv
.venv\Scripts\activate      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

flask --app run.py generate-admin-secret   # -> ADMIN_CONTROL_SECRET (save for loyaltyflow-admin!)
flask --app run.py generate-backup-key     # -> BACKUP_ENCRYPTION_KEY
flask --app run.py generate-vapid-keys     # -> VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, VAPID_SUBJECT
```
Generate two more 32-byte random strings for `SECRET_KEY` and `JWT_SECRET_KEY` (or let Render `generateValue: true` create them).

### 4. Deploy on Render
1. In Render, click **New -> Blueprint** (or **New -> Web Service** using Docker) pointing at the salon's new GitHub repo.
2. Fill in every environment variable listed in `.env.example` / `render.yaml`:
   - `DATABASE_URL` -> the salon's dedicated Neon URL
   - `SALON_NAME` -> e.g. `Trend Salon`
   - `SALON_SLUG` -> e.g. `trend-salon`
   - `ADMIN_CONTROL_SECRET` -> the unique secret generated in step 3
   - `BACKUP_ENCRYPTION_KEY`, `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, `VAPID_SUBJECT`
   - `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SENDER_EMAIL`
   - `PUBLIC_CUSTOMER_BASE_URL`, `PUBLIC_OWNER_BASE_URL`, `PUBLIC_API_BASE_URL`, `FRONTEND_ORIGINS` (all `https://`)
3. Set `RUN_MIGRATIONS=true`. On first boot, `entrypoint.sh` automatically runs:
   ```bash
   flask --app migrate.py db upgrade
   ```
   which creates all tables plus PostgreSQL immutability triggers.
4. Seed the initial salon row, preset unisex hair & skin menu, and owner account once (either set `RUN_SEED=true` for one deploy with `SEED_OWNER_EMAIL` + `SEED_OWNER_PASSWORD`, then switch `RUN_SEED=false`, or run `flask --app migrate.py seed` from the Render Shell).

### 5. Register the Salon in Central Admin (`loyaltyflow-admin`)
1. Open `https://loyalityflow-admin.onrender.com/` and click **Onboard Salon**.
2. Enter `Display Name`, `Slug`, `Base URL` (e.g. `https://trend-salon-api.onrender.com`), and `ADMIN_CONTROL_SECRET`.
3. Central Admin executes `GET /internal/admin/health` first and only saves the salon if the handshake returns `200` with `db_ok: true`.

### 6. Schedule Automated Birthday / Haircut / Monthly Jobs (Optional)
- **Single-instance Render free tier**: configure Render Cron Jobs (or external scheduler) calling:
  - Daily: `flask --app run.py run-reminders`
  - 1st of month: `flask --app run.py run-monthly-digest`
- **Scaled deployment with Redis**: run Celery worker + Beat (`celery -A app.celery_entry.celery worker --beat`).

### 7. Encrypted Backups
```bash
BACKUP_DATABASE_URL="$DATABASE_URL" BACKUP_ENCRYPTION_KEY="$BACKUP_ENCRYPTION_KEY" \
  python scripts/db_backup.py --out trend-salon.dump.enc
```
Test decryption & restore into a **scratch** database ONLY with `scripts/db_restore_test.py`.

## Suspension / Maintenance Mode Behavior
- Live toggle: `POST /internal/admin/suspend` writes `salon_settings.is_suspended` in this salon's own DB.
- Emergency env override: setting `SALON_SUSPENDED=true` in Render forces maintenance mode immediately.
- When suspended:
  - `/api/*` returns HTTP `503` with `{"code": "salon_suspended", "suspended": true, ...}` so customer/owner frontends display a maintenance screen.
  - Non-API browser requests render `app/templates/maintenance.html` with HTTP `503`.
  - `/health`, `/ready`, `/api/public/status`, and `/internal/admin/*` remain reachable so Central Admin can monitor and unsuspend.

## Emergency Secret Recovery
If you lose sync between Central Admin and a DB-rotated secret, run inside this salon's Render Shell:
```bash
flask --app run.py clear-rotated-admin-secret
```
This clears the DB override so the `ADMIN_CONTROL_SECRET` Render env var is active again.

## Running Tests Locally
```bash
pip install -r requirements-dev.txt
pytest -v tests
```
