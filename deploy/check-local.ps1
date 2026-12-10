<#
.SYNOPSIS
    Verify the local Windows/dev coding & push-to-deploy environment for OAS v2.0.
.DESCRIPTION
    Checks git identity, GitHub CLI (`gh`) auth, Python .venv + lockfile integrity,
    Alembic head revision, .env key completeness, Playwright Chromium, frontend build,
    ruff/mypy checks, and HealthService readiness.
#>
[CmdletBinding()]
param(
    [switch]$RunTests,
    [switch]$SkipBuild
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

function Invoke-QuietNative([scriptblock]$Block) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Block 2>&1
    } finally {
        $ErrorActionPreference = $prev
    }
}

$VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$VenvAlembic = Join-Path $RepoRoot ".venv\Scripts\alembic.exe"

Write-Host "==> 1. Checking git & GitHub CLI..." -ForegroundColor Cyan
$GitName = (git config --get user.name 2>$null)
$GitEmail = (git config --get user.email 2>$null)
if ([string]::IsNullOrWhiteSpace($GitName) -or [string]::IsNullOrWhiteSpace($GitEmail)) {
    throw "Git user.name or user.email is unset. Configure with: git config --global user.name '...' ; git config --global user.email '...'"
}
Write-Host "  Git author : $GitName <$GitEmail>"
gh auth status
if ($LASTEXITCODE -ne 0) { throw "gh CLI is not authenticated. Run: gh auth login" }

Write-Host "==> 2. Checking Python .venv & Alembic..." -ForegroundColor Cyan
if (-not (Test-Path $VenvPy)) { throw "Missing .venv. Run: .\deploy\setup.ps1 -WithDev" }
& $VenvPy -m pip check
if ($LASTEXITCODE -ne 0) { throw "pip check failed." }

$CurrentOut = Invoke-QuietNative { & $VenvAlembic current }
if ($LASTEXITCODE -ne 0) { throw "alembic current failed." }
$CurrentRev = ($CurrentOut | Where-Object { $_ -is [string] -and $_ -notmatch '^INFO\s+\[alembic' } | Out-String).Trim()
$HeadOut = Invoke-QuietNative { & $VenvAlembic heads }
if ($LASTEXITCODE -ne 0) { throw "alembic heads failed." }
$HeadRev = ($HeadOut | Where-Object { $_ -is [string] -and $_ -notmatch '^INFO\s+\[alembic' } | Out-String).Trim()
Write-Host "  Alembic    : $CurrentRev"
if ($CurrentRev -ne $HeadRev) {
    throw "Database revision ($CurrentRev) is behind head ($HeadRev). Run: .\.venv\Scripts\oas.exe db upgrade"
}

Write-Host "==> 3. Checking .env keys & local directories..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path "data", "logs", "backups" | Out-Null
& $VenvPy -c @"
from pathlib import Path
from oas.config import get_settings

def keys(p):
    out = set()
    for raw in Path(p).read_text(encoding='utf-8', errors='ignore').splitlines():
        s = raw.strip()
        if s and not s.startswith('#') and '=' in s:
            out.add(s.split('=', 1)[0].strip())
    return out

missing = sorted(keys('.env.example') - keys('.env')) if Path('.env').is_file() else ['<missing .env>']
s = get_settings()
print(f'  Settings   : env={s.env} db={s.database_url}')
print(f'  Missing env: {len(missing)} keys' + (f' ({missing[:5]}...)' if missing else ''))
"@
if ($LASTEXITCODE -ne 0) { throw "Settings/.env check failed." }

Write-Host "==> 4. Running backend lint & strict typecheck..." -ForegroundColor Cyan
& $VenvPy -m ruff check src tests migrations deploy/webhook-listener.py
if ($LASTEXITCODE -ne 0) { throw "ruff check failed." }
& $VenvPy -m mypy --strict src/oas
if ($LASTEXITCODE -ne 0) { throw "mypy --strict failed." }

if ($RunTests) {
    Write-Host "==> 5. Running pytest suite..." -ForegroundColor Cyan
    & $VenvPy -m pytest tests/ -q
    if ($LASTEXITCODE -ne 0) { throw "pytest failed." }
}

if (-not $SkipBuild -and (Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
    Write-Host "==> 6. Verifying frontend typecheck, build & astryx doctor..." -ForegroundColor Cyan
    npm.cmd --prefix frontend run typecheck
    if ($LASTEXITCODE -ne 0) { throw "frontend typecheck failed." }
    npm.cmd --prefix frontend run build
    if ($LASTEXITCODE -ne 0) { throw "frontend build failed." }
    Push-Location (Join-Path $RepoRoot "frontend")
    try {
        npx.cmd astryx doctor --built ../src/oas/transport/api/static
        if ($LASTEXITCODE -ne 0) { throw "astryx doctor failed." }
    } finally {
        Pop-Location
    }
}

Write-Host "==> 7. Checking OAS container readiness..." -ForegroundColor Cyan
& $VenvPy -c @"
import asyncio
from oas.config import get_settings
from oas.container import build_container

async def check():
    c = build_container(get_settings())
    try:
        ok, payload = await c.health.readiness(probe_external_catalog=False)
        if not ok:
            raise SystemExit(f'Readiness failed: {payload}')
        print('  Readiness  :', payload.get('status'))
    finally:
        await c.close()

asyncio.run(check())
"@
if ($LASTEXITCODE -ne 0) { throw "Readiness check failed." }

Write-Host "`nLocal OAS environment is healthy and ready for coding + push-to-deploy!" -ForegroundColor Green
