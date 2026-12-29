# Deploying a New Salon (One Template Repo, Zero Shared Data)

Every salon uses **this exact repository and branch (`main`)** with zero code edits. Salons differ **only** by environment variables, database, Redis instance, and secrets.

---

## 1. Provision Isolated Resources
For each new salon (replace `<slug>` with e.g. `sharp-studio`):
1. **Database**: Create a **new empty Neon PostgreSQL database** (never reuse another salon's DB or the `loyaltyflow-admin` registry DB). Copy its pooled connection string (`DATABASE_URL`).
2. **Redis**: Create a **new Upstash Redis database** (copy `REDIS_URL`, `rediss://...`).
3. **Email (OTP only)**: Use a verified sender in Brevo (`BREVO_API_KEY`, `BREVO_SENDER_EMAIL`). Leave `EMAIL_REMINDERS_ENABLED=false` and `MONTHLY_EMAIL_ENABLED=false` so reminders stay on Updates Inbox + Web Push.

## 2. Generate Fresh Secrets & Local Env File
Create `.env.<slug>.local` (git-ignored by `.env.*`) and generate **brand-new** secrets for this salon:
```powershell
python -c "import base64, secrets; [print(f'{k}={secrets.token_urlsafe(32)}') for k in ['SECRET_KEY','JWT_SECRET_KEY','ADMIN_CONTROL_SECRET','CRON_SECRET','OPT_OUT_WEBHOOK_SECRET']]; print('BACKUP_ENCRYPTION_KEY=' + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
flask --app run.py generate-vapid-keys
```
Fill in `SALON_NAME`, `SALON_SLUG`, `HOST_ADMIN_ORIGIN`, `DATABASE_URL`, `REDIS_URL`, `BREVO_API_KEY`, `BREVO_SENDER_EMAIL`, `VAPID_SUBJECT=mailto:<sender>`, plus temporary local `SEED_OWNER_EMAIL` and `SEED_OWNER_PASSWORD`.

## 3. Migrate & Seed the New Database (Before First Deploy)
With `.env.<slug>.local` loaded in your shell:
```powershell
flask --app migrate.py db upgrade
flask --app migrate.py seed
```
Verify no errors and record `SALON_ID` printed by `seed`. Never upload `SEED_*` variables to Vercel.

## 4. Create 3 Vercel Projects (Same Repo, Branch `main`)
1. **`loyaltyflow-<slug>-api`** — Root Directory: `.`, Framework Preset: **Flask**, Region: `sin1`.
   - Upload all Production env vars from `.env.<slug>.local` **excluding `SEED_*`** (see `.env.example`). Include a temporary HTTPS `FRONTEND_ORIGINS` value so the first boot passes validation.
   - Deploy and confirm `https://<api>.vercel.app/ready` returns `200` with `"database":"ok"` and `"cache":"redis"`.
2. **`loyaltyflow-<slug>`** (customer) — Root Directory: `apps/customer`, Framework Preset: **Next.js**.
   - Set Production env var: `API_PROXY_URL=https://<api>.vercel.app`.
   - Deploy.
3. **`loyaltyflow-<slug>-owner`** (owner) — Root Directory: `apps/owner`, Framework Preset: **Next.js**.
   - Set Production env var: `API_PROXY_URL=https://<api>.vercel.app`.
   - Deploy.

## 5. Wire Final URLs on the API & Redeploy
On `loyaltyflow-<slug>-api` (Production), set:
- `FRONTEND_ORIGINS=https://<customer>.vercel.app,https://<owner>.vercel.app`
- `PUBLIC_CUSTOMER_BASE_URL=https://<customer>.vercel.app`
- `PUBLIC_OWNER_BASE_URL=https://<owner>.vercel.app`
- `PUBLIC_API_BASE_URL=https://<api>.vercel.app`

Redeploy `loyaltyflow-<slug>-api`. Verify `/ready`, `/api/public/status` through both frontends, and both home pages return HTTP `200`.

## 6. Onboard in Control Plane
In `loyaltyflow-admin`:
1. Confirm `ALLOWED_SALON_HOST_SUFFIXES` includes `.vercel.app`.
2. Click **+ Onboard Salon** and enter `display_name`, `slug`, `base_url` (`https://<api>.vercel.app`, no trailing slash), and this salon's `ADMIN_CONTROL_SECRET`.

---

## Running New Migrations on EVERY Salon Database
**Always migrate ALL salon databases BEFORE pushing code that depends on new columns or tables:**
1. Keep a local git-ignored `.env.<slug>.local` for each salon (or pull `DATABASE_URL` from a secure vault).
2. For **each** salon one by one:
   ```powershell
   # Load that salon's DATABASE_URL into your current PowerShell session, then:
   flask --app migrate.py db current     # confirm expected revision
   flask --app migrate.py db upgrade     # apply new migration (never drop/reset!)
   ```
3. Only **after every salon database succeeds**, push the new code to `main` (Vercel will auto-deploy all connected salon projects together).
