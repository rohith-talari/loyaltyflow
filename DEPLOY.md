# Deploy Guide (One Template Repo for Every Salon)

Every salon uses **this exact repo and branch (`main`)**. Salons differ **only** by environment variables, Neon database, Upstash Redis, and secrets.

## Add a New Salon (1 Command)
1. Create a **new empty Neon PostgreSQL database** and a **new Upstash Redis database**.
2. Optionally set `$env:VERCEL_TOKEN` (and `$env:VERCEL_TEAM_ID` for teams) so you don't have to paste your token for each salon.
3. Run the interactive wizard (auto-generates the slug, keeps saved values on re-run, optionally configures separate SMS keys):
   ```powershell
   .\scripts\new-salon.ps1
   ```
   Or pass flags directly:
   ```powershell
   .\scripts\new-salon.ps1 -Name "Salon Name" -Slug "salon-slug" -DryRun
   .\scripts\new-salon.ps1 -Name "Salon Name" -Slug "salon-slug"
   ```
4. At the end, open your Admin portal (`HOST_ADMIN_ORIGIN`) → **Onboard Isolated Salon** and paste:
   - **Display Name**, **Slug**, and **Base URL = the `-api` URL** (no trailing slash — NOT `-owner`)
   - **Admin Secret** = `ADMIN_CONTROL_SECRET` from git-ignored `.env.<slug>.local`
5. Smoke test one customer email OTP signup and one QR scan.

## Add or Change Separate SMS Keys for Any Salon
Each salon has its own isolated API project (`loyaltyflow-<slug>-api`). Supported providers: `twilio`, `brevo`, or `webhook`.
```powershell
.\scripts\new-salon.ps1 -Slug "trend-salon" -SmsOnly
```
Then turn on **Also send reminders by SMS (optional)** in Owner Settings.

## Migrate Every Salon Database (Before Pushing Schema Changes)
Always migrate **every** salon database **before** pushing code that relies on a schema change:
```powershell
# Repeat for each salon's .env.<slug>.local (never drop/reset data):
Get-Content .env.<slug>.local | ForEach-Object {
  if ($_ -match '^([^#=]+)=(.*)$') { [Environment]::SetEnvironmentVariable($matches[1].Trim(), $matches[2].Trim(), 'Process') }
}
.\.venv\Scripts\flask.exe --app migrate.py db current
.\.venv\Scripts\flask.exe --app migrate.py db upgrade
```
Only push to `main` after every salon database upgrades cleanly.
