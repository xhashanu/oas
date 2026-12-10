# Native Windows bare-metal deployment setup (no Docker required)
param(
    [string]$Python = "python",
    [switch]$WithDev,
    [switch]$SkipFrontend,
    [switch]$SkipBrowserDownload
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    & $Python -m venv $VenvDir
}

& $VenvPy -m pip install --upgrade pip
$LockFile = if ($WithDev) { "requirements-dev.lock" } else { "requirements.lock" }
& $VenvPy -m pip install -r $LockFile
& $VenvPy -m pip install --no-deps -e .

if (-not $SkipBrowserDownload) {
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $RepoRoot "vendor\ms-playwright"
    New-Item -ItemType Directory -Force -Path $env:PLAYWRIGHT_BROWSERS_PATH | Out-Null
    & $VenvPy -m playwright install chromium
}

if (-not $SkipFrontend -and (Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
    Push-Location (Join-Path $RepoRoot "frontend")
    try {
        npm.cmd ci
        npm.cmd run build
    } finally {
        Pop-Location
    }
}

New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "data"), (Join-Path $RepoRoot "logs"), (Join-Path $RepoRoot "backups") | Out-Null

$EnvFile = Join-Path $RepoRoot ".env"
if (-not (Test-Path $EnvFile)) {
    Copy-Item (Join-Path $RepoRoot ".env.example") $EnvFile
    Write-Host "Created .env from .env.example. Populate secrets with: .\.venv\Scripts\oas.exe db keygen"
}

& (Join-Path $VenvDir "Scripts\oas.exe") db upgrade
Write-Host "OAS bare-metal setup complete. Start with: .\.venv\Scripts\oas.exe dev"
