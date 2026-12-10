<#
.SYNOPSIS
    Pre-flight check, push, and promote OAS to production via GitHub Actions Release CD.
.DESCRIPTION
    1. Verifies git status and GitHub CLI (`gh`) authentication.
    2. Runs local backend (ruff, mypy) and frontend (typecheck, build, astryx doctor) checks.
    3. Pushes source branch to origin and fast-forwards `production` (or dispatches deploy-release.yml).
    4. Watches the GitHub Actions release pipeline (`gh run watch`) until published.
#>
[CmdletBinding()]
param(
    [string]$Branch = "",
    [string]$DeployBranch = "production",
    [string]$CommitMessage = "",
    [switch]$SkipLocalChecks,
    [switch]$RunTests,
    [switch]$UseWorkflowDispatch,
    [string]$Notes = "",
    [switch]$NoWatch
)

$ErrorActionPreference = "Continue"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

function Require-Command([string]$Name) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Required command '$Name' was not found on PATH."
    }
}

Require-Command "git"
Require-Command "gh"

gh auth status *> $null
if ($LASTEXITCODE -ne 0) {
    throw "gh CLI is not authenticated. Run: gh auth login"
}

if ([string]::IsNullOrWhiteSpace($Branch)) {
    $Branch = (git rev-parse --abbrev-ref HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw "git rev-parse --abbrev-ref HEAD failed." }
}
if ($Branch -eq "HEAD") {
    throw "Repository is in detached HEAD state. Checkout a branch (e.g. main) or pass -Branch."
}

$Dirty = git status --porcelain
if ($Dirty) {
    if ([string]::IsNullOrWhiteSpace($CommitMessage)) {
        Write-Host "Uncommitted changes detected:" -ForegroundColor Yellow
        $Dirty | ForEach-Object { Write-Host "  $_" }
        throw "Commit your changes first or pass -CommitMessage '...' to commit and deploy."
    }
    git add -A
    $StagedEnv = git diff --cached --name-only | Where-Object { $_ -eq ".env" -or $_ -eq ".deploy.env" }
    if ($StagedEnv) {
        git reset HEAD -- .env .deploy.env *> $null
        throw "Refusing to commit .env or .deploy.env secrets."
    }
    git commit -m $CommitMessage
    if ($LASTEXITCODE -ne 0) { throw "git commit failed." }
}

if (-not $SkipLocalChecks) {
    $VenvPy = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path $VenvPy)) {
        throw "Local .venv not found at $VenvPy. Run .\deploy\setup.ps1 -WithDev first, or pass -SkipLocalChecks."
    }

    Write-Host "==> Running ruff check..." -ForegroundColor Cyan
    & $VenvPy -m ruff check src tests migrations
    if ($LASTEXITCODE -ne 0) { throw "ruff check failed." }

    Write-Host "==> Running mypy --strict src/oas..." -ForegroundColor Cyan
    & $VenvPy -m mypy --strict src/oas
    if ($LASTEXITCODE -ne 0) { throw "mypy --strict failed." }

    if ($RunTests) {
        Write-Host "==> Running pytest tests/..." -ForegroundColor Cyan
        & $VenvPy -m pytest tests/ -q
        if ($LASTEXITCODE -ne 0) { throw "pytest failed." }
    }

    if (Get-Command npm.cmd -ErrorAction SilentlyContinue) {
        Write-Host "==> Running frontend typecheck, build, and astryx doctor..." -ForegroundColor Cyan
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
}

$GitNetArgs = @()
if (-not [string]::IsNullOrWhiteSpace($env:GIT_SSL_CAINFO)) {
    # Honor GIT_SSL_CAINFO (e.g. proxy CA bundle) because Git for Windows schannel ignores it.
    $GitNetArgs = @("-c", "http.sslBackend=openssl")
}

Write-Host "==> Pushing '$Branch' to origin..." -ForegroundColor Cyan
& git @GitNetArgs push origin $Branch
if ($LASTEXITCODE -ne 0) { throw "git push origin $Branch failed." }

$TargetSha = (git rev-parse $Branch).Trim()
if ($LASTEXITCODE -ne 0) { throw "git rev-parse $Branch failed." }
Write-Host "==> Triggering deployment release for $Branch ($($TargetSha.Substring(0,7)))..." -ForegroundColor Cyan

if ($UseWorkflowDispatch) {
    $ArgsList = @("workflow", "run", "deploy-release.yml", "--ref", $Branch)
    if (-not [string]::IsNullOrWhiteSpace($Notes)) {
        $ArgsList += @("-f", "notes=$Notes")
    }
    & gh @ArgsList
    if ($LASTEXITCODE -ne 0) { throw "gh workflow run failed." }
} else {
    & git @GitNetArgs push origin "${Branch}:${DeployBranch}"
    if ($LASTEXITCODE -ne 0) { throw "git push origin ${Branch}:${DeployBranch} failed." }
}

if ($NoWatch) {
    Write-Host "Release pipeline triggered. Check status with: gh run list --workflow deploy-release.yml" -ForegroundColor Green
    exit 0
}

Write-Host "==> Waiting for deploy-release.yml workflow run to register on GitHub..." -ForegroundColor Cyan
$RunId = ""
for ($i = 0; $i -lt 15; $i++) {
    Start-Sleep -Seconds 2
    $JsonRaw = gh run list --workflow deploy-release.yml --limit 5 --json databaseId,headSha,status 2>$null
    if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($JsonRaw)) {
        $Runs = $JsonRaw | ConvertFrom-Json
        $Match = $Runs | Where-Object { $_.headSha -eq $TargetSha } | Select-Object -First 1
        if ($Match) {
            $RunId = [string]$Match.databaseId
            break
        }
    }
}

if ([string]::IsNullOrWhiteSpace($RunId)) {
    Write-Host "Triggered pipeline, but run did not appear in polling window. Check: gh run list --workflow deploy-release.yml" -ForegroundColor Yellow
    exit 0
}

Write-Host "==> Watching GitHub Actions run #$RunId..." -ForegroundColor Cyan
gh run watch $RunId --exit-status
if ($LASTEXITCODE -ne 0) {
    throw "GitHub Actions deploy-release run #$RunId failed. Inspect with: gh run view $RunId --log-failed"
}

Write-Host "==> Latest GitHub Release published:" -ForegroundColor Green
gh release view --json tagName,targetCommitish,publishedAt,url
Write-Host "Server timer (oas-deploy.timer) will pull and deploy automatically within 2 minutes." -ForegroundColor Green
