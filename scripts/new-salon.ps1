<#
.SYNOPSIS
  Provision one isolated LoyaltyFlow salon (own Neon DB, Upstash Redis, secrets, 3 Vercel projects).
.EXAMPLE
  .\scripts\new-salon.ps1 -Name "Sharp Studio" -Slug "sharp-studio" -DryRun
  .\scripts\new-salon.ps1 -Name "Sharp Studio" -Slug "sharp-studio"
#>
[CmdletBinding()]
param(
  [Parameter(Mandatory = $true)]
  [ValidateLength(2, 120)]
  [string]$Name,

  [Parameter(Mandatory = $true)]
  [ValidatePattern('^[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?$')]
  [string]$Slug,

  [string]$Repo = "rohith-talari/loyaltyflow",
  [string]$Branch = "main",
  [string]$AdminOrigin = "https://loyaltyflow-admin.vercel.app",
  [string]$Region = "sin1",
  [string]$Timezone = "Asia/Kolkata",
  [string]$TeamId = "",
  [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

$AdminOrigin = $AdminOrigin.Trim().TrimEnd("/")
if ($AdminOrigin -notmatch '^https://[^/]+$') {
  throw "AdminOrigin must be an exact https:// origin with no trailing slash."
}

$EnvFileName = ".env.$Slug.local"
$EnvFilePath = Join-Path $RepoRoot $EnvFileName
$ApiProject  = "loyaltyflow-$Slug-api"
$CustProject = "loyaltyflow-$Slug"
$OwnProject  = "loyaltyflow-$Slug-owner"

# Ensure git ignores the salon env file before ever writing secrets.
$null = git check-ignore -q $EnvFileName 2>$null
if ($LASTEXITCODE -ne 0) {
  throw "Refusing to continue: $EnvFileName is NOT ignored by .gitignore."
}

# Pick Python binary (prefer local .venv).
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$PythonBin = if (Test-Path $VenvPython) { $VenvPython } elseif (Get-Command python -ErrorAction SilentlyContinue) { (Get-Command python).Source } else { "" }
if (-not $PythonBin) {
  throw "Python 3.12+ not found on PATH and .venv is missing."
}

if ($DryRun) {
  Write-Host "DRY RUN OK — no files written, no DB/Vercel changes made."
  Write-Host "  Salon:            $Name ($Slug)"
  Write-Host "  Repo / Branch:    $Repo ($Branch)"
  Write-Host "  Admin Origin:     $AdminOrigin"
  Write-Host "  Region:           $Region"
  Write-Host "  Env File:         $EnvFileName (git-ignored: YES)"
  Write-Host "  Python:           $PythonBin"
  Write-Host "  Vercel Projects:"
  Write-Host "    1. $ApiProject (root: ., preset: flask)"
  Write-Host "    2. $CustProject (root: apps/customer, preset: nextjs)"
  Write-Host "    3. $OwnProject (root: apps/owner, preset: nextjs)"
  Write-Host "  Steps on real run:"
  Write-Host "    1. Hidden prompts: Vercel token, Neon DB URL, Redis URL, Brevo key/sender, owner email/password"
  Write-Host "    2. Generate unique secrets + VAPID + Fernet backup key (reuses existing $EnvFileName on re-run)"
  Write-Host "    3. Verify DB is empty (refuse if salons already has rows), run db upgrade + seed"
  Write-Host "    4. Create/reuse 3 Vercel projects, upload non-SEED env vars, deploy API, check /ready"
  Write-Host "    5. Set API_PROXY_URL on both frontends, deploy, wire FRONTEND_ORIGINS/PUBLIC_* on API, redeploy"
  Write-Host "    6. Probe /ready and both sites; print only the 3 live URLs"
  exit 0
}

function Read-HiddenText([string]$Prompt) {
  $sec = Read-Host -Prompt $Prompt -AsSecureString
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
  try {
    return ([Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)).Trim()
  } finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
  }
}

function Load-EnvMap([string]$Path) {
  $map = [ordered]@{}
  if (-not (Test-Path $Path)) { return $map }
  foreach ($raw in Get-Content -Path $Path -Encoding UTF8) {
    $s = $raw.Trim()
    if (-not $s -or $s.StartsWith("#") -or -not $s.Contains("=")) { continue }
    $idx = $s.IndexOf("=")
    $k = $s.Substring(0, $idx).Trim()
    $v = $s.Substring($idx + 1).Trim()
    if ($v.Length -ge 2 -and (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'")))) {
      $v = $v.Substring(1, $v.Length - 2)
    }
    $map[$k] = $v
  }
  return $map
}

function Save-EnvMap([string]$Path, $Map) {
  $lines = foreach ($k in $Map.Keys) { "$k=$($Map[$k])" }
  [System.IO.File]::WriteAllLines($Path, $lines, [System.Text.UTF8Encoding]::new($false))
}

function Invoke-VercelApi {
  param(
    [string]$Method,
    [string]$Path,
    $Body = $null,
    [string]$Token
  )
  $qs = if ($TeamId) {
    if ($Path.Contains("?")) { "&teamId=$TeamId" } else { "?teamId=$TeamId" }
  } else { "" }
  $headers = @{ Authorization = "Bearer $Token"; Accept = "application/json" }
  $uri = "https://api.vercel.com$Path$qs"
  if ($null -ne $Body) {
    $json = $Body | ConvertTo-Json -Depth 8 -Compress
    return Invoke-RestMethod -Method $Method -Uri $uri -Headers $headers -ContentType "application/json" -Body $json
  }
  return Invoke-RestMethod -Method $Method -Uri $uri -Headers $headers
}

function Wait-VercelDeployment([string]$DeploymentId, [string]$Token, [string]$Label) {
  for ($i = 0; $i -lt 60; $i++) {
    $d = Invoke-VercelApi -Method GET -Path "/v13/deployments/$DeploymentId" -Token $Token
    if ($d.readyState -eq "READY") { return $d }
    if ($d.readyState -in @("ERROR", "CANCELED")) {
      throw "$Label deployment $DeploymentId failed with state $($d.readyState)."
    }
    Start-Sleep -Seconds 5
  }
  throw "$Label deployment $DeploymentId timed out waiting for READY."
}

function Get-OrCreateVercelProject([string]$ProjectName, [string]$RootDir, [string]$Framework, [string]$Token) {
  try {
    $existing = Invoke-VercelApi -Method GET -Path "/v9/projects/$ProjectName" -Token $Token
    return $existing
  } catch {
    # Not found -> create linked to GitHub repo
  }
  $body = @{
    name          = $ProjectName
    framework     = $Framework
    gitRepository = @{ type = "github"; repo = $Repo }
  }
  if ($RootDir) { $body.rootDirectory = $RootDir }
  $created = Invoke-VercelApi -Method POST -Path "/v10/projects" -Body $body -Token $Token
  if ($Framework -eq "flask") {
    $null = Invoke-VercelApi -Method PATCH -Path "/v9/projects/$($created.id)" -Body @{ serverlessFunctionRegion = $Region } -Token $Token
  }
  return $created
}

function Set-VercelProdEnv([string]$ProjectId, [string]$Key, [string]$Value, [string]$Type, [string]$Token) {
  $body = @(@{
    key    = $Key
    value  = $Value
    type   = $Type
    target = @("production")
  })
  $null = Invoke-VercelApi -Method POST -Path "/v10/projects/$ProjectId/env?upsert=true" -Body $body -Token $Token
}

function Get-ProdAliasUrl($Deployment, [string]$FallbackName) {
  if ($Deployment.alias -and $Deployment.alias.Count -gt 0) {
    $clean = $Deployment.alias | Where-Object { $_ -notmatch '-git-' } | Select-Object -First 1
    if ($clean) { return "https://$clean" }
    return "https://$($Deployment.alias[0])"
  }
  return "https://$FallbackName.vercel.app"
}

function New-ProdDeployment([string]$ProjectId, [string]$ProjectName, [string]$Token) {
  $parts = $Repo.Split("/")
  $body = @{
    name      = $ProjectName
    project   = $ProjectId
    target    = "production"
    gitSource = @{ type = "github"; org = $parts[0]; repo = $parts[1]; ref = $Branch }
  }
  return Invoke-VercelApi -Method POST -Path "/v13/deployments?forceNew=1" -Body $body -Token $Token
}

# 1. Hidden prompts (only required values)
$VercelToken = Read-HiddenText "Vercel API token"
$DatabaseUrl = Read-HiddenText "New Neon DATABASE_URL"
$RedisUrl    = Read-HiddenText "New Upstash REDIS_URL"
$BrevoKey    = Read-HiddenText "Brevo API key (BREVO_API_KEY)"
$BrevoSender = Read-HiddenText "Brevo verified sender email (BREVO_SENDER_EMAIL)"
$OwnerEmail  = Read-HiddenText "Owner login email (SEED_OWNER_EMAIL)"
$OwnerPass   = Read-HiddenText "Owner password (min 10 chars, SEED_OWNER_PASSWORD)"

if (-not $VercelToken -or -not $DatabaseUrl -or -not $RedisUrl -or -not $BrevoKey -or -not $BrevoSender -or -not $OwnerEmail -or $OwnerPass.Length -lt 10) {
  throw "All prompts are required and owner password must be at least 10 characters."
}

# 2. Ensure venv & dependencies
if (-not (Test-Path $VenvPython)) {
  Write-Host "Creating Python virtual environment (.venv)..."
  & $PythonBin -m venv (Join-Path $RepoRoot ".venv")
}
$PythonBin = $VenvPython
& $PythonBin -c "import flask, psycopg, cryptography, flask_migrate" 2>$null
if ($LASTEXITCODE -ne 0) {
  Write-Host "Installing requirements.txt into .venv..."
  & $PythonBin -m pip install -q -r (Join-Path $RepoRoot "requirements.txt")
  if ($LASTEXITCODE -ne 0) { throw "pip install failed." }
}

# 3. Load existing env file (safe re-run) & generate any missing secrets (never printed)
$EnvMap = Load-EnvMap $EnvFilePath
$EnvMap["APP_ENV"]                 = "production"
$EnvMap["SALON_NAME"]              = $Name
$EnvMap["SALON_SLUG"]              = $Slug
$EnvMap["HOST_ADMIN_ORIGIN"]       = $AdminOrigin
$EnvMap["COOKIE_SECURE"]           = "true"
$EnvMap["TRUST_PROXY_COUNT"]       = "1"
$EnvMap["DEV_LOG_OTP"]             = "false"
$EnvMap["SALON_SUSPENDED"]         = "false"
$EnvMap["DB_POOL_SIZE"]            = "1"
$EnvMap["ALLOW_PUBLIC_SALON_SIGNUP"] = "false"
$EnvMap["CELERY_BROKER_URL"]       = "memory://"
$EnvMap["CELERY_RESULT_BACKEND"]   = "cache+memory://"
$EnvMap["EMAIL_PROVIDER"]          = "brevo"
$EnvMap["EMAIL_REMINDERS_ENABLED"] = "false"
$EnvMap["MONTHLY_EMAIL_ENABLED"]   = "false"
$EnvMap["DATABASE_URL"]            = $DatabaseUrl
$EnvMap["REDIS_URL"]               = $RedisUrl
$EnvMap["BREVO_API_KEY"]           = $BrevoKey
$EnvMap["BREVO_SENDER_EMAIL"]      = $BrevoSender
$EnvMap["BREVO_SENDER_NAME"]       = $Name
$EnvMap["VAPID_SUBJECT"]           = "mailto:$BrevoSender"
$EnvMap["SEED_SALON_TIMEZONE"]     = $Timezone
$EnvMap["SEED_OWNER_EMAIL"]        = $OwnerEmail
$EnvMap["SEED_OWNER_PASSWORD"]     = $OwnerPass

$GeneratedJson = & $PythonBin -c "
import base64, json, secrets
from app.web_push import generate_vapid_keypair
pub, priv = generate_vapid_keypair()
print(json.dumps({
  'SECRET_KEY': secrets.token_urlsafe(32),
  'JWT_SECRET_KEY': secrets.token_urlsafe(32),
  'ADMIN_CONTROL_SECRET': secrets.token_urlsafe(32),
  'CRON_SECRET': secrets.token_urlsafe(32),
  'OPT_OUT_WEBHOOK_SECRET': secrets.token_urlsafe(32),
  'BACKUP_ENCRYPTION_KEY': base64.urlsafe_b64encode(secrets.token_bytes(32)).decode('ascii'),
  'VAPID_PUBLIC_KEY': pub,
  'VAPID_PRIVATE_KEY': priv,
}))
"
$Generated = $GeneratedJson | ConvertFrom-Json
foreach ($prop in $Generated.PSObject.Properties) {
  if (-not $EnvMap.Contains($prop.Name) -or -not $EnvMap[$prop.Name]) {
    $EnvMap[$prop.Name] = [string]$prop.Value
  }
}

Save-EnvMap -Path $EnvFilePath -Map $EnvMap

# 4. Guard against existing salon or admin registry DB before migrating
foreach ($k in $EnvMap.Keys) { [Environment]::SetEnvironmentVariable($k, $EnvMap[$k], "Process") }
[Environment]::SetEnvironmentVariable("FRONTEND_ORIGINS", "https://$CustProject.vercel.app,https://$OwnProject.vercel.app", "Process")

$DbCheck = & $PythonBin -c "
import os, re, sys, psycopg
url = re.sub(r'^postgres(ql)?(\+psycopg)?://', 'postgresql://', os.environ['DATABASE_URL'])
with psycopg.connect(url, prepare_threshold=None) as conn:
    with conn.cursor() as cur:
        cur.execute(\"SELECT table_name FROM information_schema.tables WHERE table_schema='public'\")
        tables = {r[0] for r in cur.fetchall()}
        if 'admin_users' in tables or 'admin_audit_logs' in tables:
            print('REFUSE_ADMIN_DB'); sys.exit(2)
        if 'salons' in tables:
            cur.execute('SELECT COUNT(*) FROM salons')
            cnt = cur.fetchone()[0]
            if cnt > 0:
                print(f'REFUSE_EXISTING_SALON:{cnt}'); sys.exit(3)
print('DB_EMPTY_OK')
"
if ($LASTEXITCODE -ne 0) {
  throw "Database safety check failed ($DbCheck). Provide a fresh empty Neon database."
}

$FlaskBin = Join-Path $RepoRoot ".venv\Scripts\flask.exe"
& $FlaskBin --app migrate.py db upgrade
if ($LASTEXITCODE -ne 0) { throw "Alembic db upgrade failed." }
& $FlaskBin --app migrate.py seed
if ($LASTEXITCODE -ne 0) { throw "flask seed failed." }

# 5. Create/reuse 3 Vercel projects & upload Production env vars (no SEED_*)
$ApiProjObj  = Get-OrCreateVercelProject -ProjectName $ApiProject  -RootDir ""              -Framework "flask"  -Token $VercelToken
$CustProjObj = Get-OrCreateVercelProject -ProjectName $CustProject -RootDir "apps/customer" -Framework "nextjs" -Token $VercelToken
$OwnProjObj  = Get-OrCreateVercelProject -ProjectName $OwnProject  -RootDir "apps/owner"    -Framework "nextjs" -Token $VercelToken

foreach ($k in $EnvMap.Keys) {
  if ($k.StartsWith("SEED_")) { continue }
  Set-VercelProdEnv -ProjectId $ApiProjObj.id -Key $k -Value $EnvMap[$k] -Type "sensitive" -Token $VercelToken
}
Set-VercelProdEnv -ProjectId $ApiProjObj.id -Key "FRONTEND_ORIGINS" -Value "https://$CustProject.vercel.app,https://$OwnProject.vercel.app" -Type "plain" -Token $VercelToken

$ApiDep = Wait-VercelDeployment -DeploymentId (New-ProdDeployment -ProjectId $ApiProjObj.id -ProjectName $ApiProject -Token $VercelToken).id -Token $VercelToken -Label "API"
$ApiUrl = Get-ProdAliasUrl -Deployment $ApiDep -FallbackName $ApiProject

# 6. Wire API_PROXY_URL on both frontends and deploy
Set-VercelProdEnv -ProjectId $CustProjObj.id -Key "API_PROXY_URL" -Value $ApiUrl -Type "plain" -Token $VercelToken
Set-VercelProdEnv -ProjectId $OwnProjObj.id  -Key "API_PROXY_URL" -Value $ApiUrl -Type "plain" -Token $VercelToken

$CustDep = Wait-VercelDeployment -DeploymentId (New-ProdDeployment -ProjectId $CustProjObj.id -ProjectName $CustProject -Token $VercelToken).id -Token $VercelToken -Label "Customer"
$OwnDep  = Wait-VercelDeployment -DeploymentId (New-ProdDeployment -ProjectId $OwnProjObj.id  -ProjectName $OwnProject  -Token $VercelToken).id -Token $VercelToken -Label "Owner"
$CustUrl = Get-ProdAliasUrl -Deployment $CustDep -FallbackName $CustProject
$OwnUrl  = Get-ProdAliasUrl -Deployment $OwnDep  -FallbackName $OwnProject

# 7. Set final URLs on API and redeploy
Set-VercelProdEnv -ProjectId $ApiProjObj.id -Key "FRONTEND_ORIGINS"         -Value "$CustUrl,$OwnUrl" -Type "plain" -Token $VercelToken
Set-VercelProdEnv -ProjectId $ApiProjObj.id -Key "PUBLIC_CUSTOMER_BASE_URL" -Value $CustUrl           -Type "plain" -Token $VercelToken
Set-VercelProdEnv -ProjectId $ApiProjObj.id -Key "PUBLIC_OWNER_BASE_URL"    -Value $OwnUrl            -Type "plain" -Token $VercelToken
Set-VercelProdEnv -ProjectId $ApiProjObj.id -Key "PUBLIC_API_BASE_URL"      -Value $ApiUrl            -Type "plain" -Token $VercelToken

$null = Wait-VercelDeployment -DeploymentId (New-ProdDeployment -ProjectId $ApiProjObj.id -ProjectName $ApiProject -Token $VercelToken).id -Token $VercelToken -Label "API-redeploy"

# 8. Verify /ready and both sites
$Ready = Invoke-RestMethod -Uri "$ApiUrl/ready" -TimeoutSec 20
if ($Ready.status -ne "ready") { throw "API /ready check returned unexpected status: $($Ready.status)" }
$null = Invoke-WebRequest -Uri $CustUrl -UseBasicParsing -TimeoutSec 20
$null = Invoke-WebRequest -Uri $OwnUrl  -UseBasicParsing -TimeoutSec 20

# Print ONLY the 3 live URLs + env file path (never secrets)
Write-Host ""
Write-Host "API:      $ApiUrl"
Write-Host "Customer: $CustUrl"
Write-Host "Owner:    $OwnUrl"
Write-Host "Secrets saved (git-ignored): $EnvFileName"
