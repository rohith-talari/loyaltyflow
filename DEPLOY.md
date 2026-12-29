# Deploy Guide (One Template Repo for Every Salon)

Every salon uses **this exact repo and branch (`main`)**. Salons differ **only** by environment variables, Neon database, Upstash Redis, and secrets.

## Add a New Salon
1. Create a **new empty Neon PostgreSQL database** and a **new Upstash Redis database**.
2. Run:
   ```powershell
   .\scripts\new-salon.ps1 -Name "Salon Name" -Slug "salon-slug" -DryRun   # preview plan
   .\scripts\new-salon.ps1 -Name "Salon Name" -Slug "salon-slug"           # deploy
   ```
   The script prompts (hidden) for Vercel token, Neon URL, Redis URL, Brevo key/sender, and owner email/password; generates all other secrets (including VAPID & backup keys); saves them to git-ignored `.env.<slug>.local`; refuses non-empty DBs; runs `db upgrade` + `seed`; creates/deploys all 3 Vercel projects; checks `/ready` + both sites; and prints the 3 live URLs. Safe to re-run after a failure.
3. Open your admin dashboard (`HOST_ADMIN_ORIGIN`) → **+ Onboard Salon**, enter `display_name`, `slug`, `base_url` (API URL, no trailing slash), and `ADMIN_CONTROL_SECRET` from `.env.<slug>.local`. (Ensure `ALLOWED_SALON_HOST_SUFFIXES` includes `.vercel.app`.)
4. Smoke test **one signup** with a 6-digit email OTP code on the customer site and verify the Bronze card appears.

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
