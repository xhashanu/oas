# OAS v2.0 CI/CD Setup & Bare-Metal Deployment Guide

This repository uses a **CI-gated, pull-based bare-metal deployment architecture**:

- **No Docker required in production.** The Linux VPS runs OAS natively via `.venv` + `systemd`.
- **No self-hosted GitHub Actions runner or inbound SSH port required.** GitHub Actions tests and builds releases; the VPS pulls verified releases using its installed `gh` CLI (`oas-deploy.timer` every 2 minutes, or optionally via HMAC-signed webhook).
- **Prebuilt Frontend + Locked Dependencies.** GitHub Actions compiles the React/Astryx SPA (`src/oas/transport/api/static/` is gitignored), validates `astryx doctor`, and attaches `oas-frontend-static.tar.gz` + `deploy-manifest.json` + `SHA256SUMS.txt` to an immutable GitHub Release.
- **Automatic Backup & Rollback.** Before touching code or running `oas db upgrade`, the server backs up SQLite + the current static bundle, restarts `systemd`, checks `/health/live` and `/health/ready`, and rolls back automatically if anything fails.

---

## 1. Pipeline Architecture

```mermaid
flowchart LR
  Dev["Local Dev (Windows/Linux)"] -->|"1. push-to-deploy.ps1\n(push main -> production)"| GH["GitHub (xhashanu/oas)"]
  GH -->|"2. CI Gate (ci.yml & deploy-release.yml)\nruff + mypy --strict + pytest + vite + astryx"| Rel["GitHub Release\n(prod-YYYYMMDD-SHA)\n+ static.tar.gz + SHA256SUMS"]
  VPS["Linux VPS (systemd + gh CLI)\noas-deploy.timer (every 2m)"] -->|"3. Pull & Verify\ngh release view/download + sha256sum"| Rel
  VPS -->|"4. Backup DB -> git checkout SHA\n-> pip requirements.lock -> oas db upgrade\n-> systemctl restart -> /health/ready"| Live["Live OAS Services\n(api :8766, mcp :8765, workers, scheduler, telegram)"]
```

### GitHub Workflows

| Workflow | File | Triggers | What It Does |
| :--- | :--- | :--- | :--- |
| **CI** | [.github/workflows/ci.yml](../.github/workflows/ci.yml) | Push / PR to `main` & `production` | Installs `requirements-dev.lock` (including vendored `browser-use`), validates `deploy/*.sh` & `webhook-listener.py`, runs `ruff`, `mypy --strict`, `pytest`, `tsc`, `vite build`, and `npx astryx doctor`. |
| **Release CD** | [.github/workflows/deploy-release.yml](../.github/workflows/deploy-release.yml) | Push to `production`, tags `deploy-*` / `v*`, or `workflow_dispatch` | Runs full backend + frontend CI gates, packages `oas-frontend-static.tar.gz`, generates `deploy-manifest.json` + `SHA256SUMS.txt`, and publishes the GitHub Release (`--latest`). |

---

## 2. Local Workstation Setup (Windows / macOS / Linux)

### 2.1 One-Time Local Setup

1. Ensure Git, Python 3.11+, Node.js 22+, and GitHub CLI (`gh`) are installed and authenticated:
   ```powershell
   gh auth status
   gh auth setup-git
   ```
2. Install local Python dev dependencies, Playwright, and frontend dependencies:
   ```powershell
   .\deploy\setup.ps1 -WithDev
   ```
   *(On Linux/macOS: `WITH_DEV=1 bash deploy/setup.sh`.)*
3. Populate your local `.env` secrets if running locally:
   ```powershell
   .\.venv\Scripts\oas.exe db keygen
   ```
4. Verify your local coding & deployment environment anytime with:
   ```powershell
   .\deploy\check-local.ps1
   ```

### 2.2 Day-to-Day "Push to Deployment" Workflow

When you finish changes and tell your assistant **"push to deployment"** (or run it yourself):

- **Option A — PowerShell helper (Windows):**
  ```powershell
  # If changes are already committed on main:
  .\deploy\push-to-deploy.ps1

  # Or commit working-tree changes, run local checks + tests, push, and watch release:
  .\deploy\push-to-deploy.ps1 -CommitMessage "feat: describe change" -RunTests

  # Or dispatch directly from main without touching production branch:
  .\deploy\push-to-deploy.ps1 -UseWorkflowDispatch -Notes "Hotfix release"
  ```
- **Option B — Bash helper (Linux / macOS / Git Bash):**
  ```bash
  bash deploy/push-to-deploy.sh -m "feat: describe change"
  ```
- **Option C — Direct git + gh commands:**
  ```powershell
  git push origin main
  git push origin main:production
  gh run list --workflow deploy-release.yml --limit 1
  gh run watch <RUN_ID> --exit-status
  ```

Within ~2 minutes after `deploy-release.yml` finishes publishing the GitHub Release, your server's `oas-deploy.timer` pulls and activates it automatically.

---

## 3. Linux VPS Bare-Metal Server Setup

### 3.1 Install OS Prerequisites

On Ubuntu/Debian:
```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates python3 python3-venv python3-pip \
  tar coreutils util-linux sudo nginx redis-server
```

Install `gh` CLI if not already installed (you noted `gh` is already on your server):
```bash
gh --version
```

Optional but recommended tools on the VPS:
- **Lychee** (fast Rust broken-link checker; falls back cleanly to `SafeHttpClient` if omitted):
  Download the Linux binary from `https://github.com/lycheeverse/lychee/releases/latest` into `/usr/local/bin/lychee`.
- **Chromium system libraries** (if running browser automation / Playwright headless on the VPS):
  After `.venv` is installed, run `sudo /path/to/oas/.venv/bin/python -m playwright install-deps chromium`.

### 3.2 Create Dedicated Service User & Clone Repo

Example using user `hermes` and path `/home/hermes/toolbox24-ops/outreach-agent-os` (any user/path works; `install-server.sh` adapts automatically):

```bash
sudo useradd -m -s /bin/bash hermes   # skip if user already exists
sudo mkdir -p /home/hermes/toolbox24-ops
sudo chown -R hermes:hermes /home/hermes/toolbox24-ops

sudo -u hermes -H bash -lc '
  cd /home/hermes/toolbox24-ops
  gh auth login          # authenticate gh CLI if not already signed in
  gh auth setup-git      # configure git HTTPS auth via gh
  gh repo clone xhashanu/oas outreach-agent-os
'
```

*(If already cloned under another path, e.g. `/opt/oas`, just use that path in the next step.)*

### 3.3 Configure Production `.env` and `.deploy.env`

1. Create `.env` from template and generate fresh cryptographic keys:
   ```bash
   sudo -u hermes -H bash -lc '
     cd /home/hermes/toolbox24-ops/outreach-agent-os
     cp .env.example .env
     chmod 600 .env
     cp deploy/deploy.env.example .deploy.env
     chmod 600 .deploy.env
   '
   ```
2. Install Python environment first or generate keys after `install-server.sh`, then edit `.env`:
   - Set `OAS_ENV=prod`
   - Set `OAS_PUBLIC_BASE_URL=https://oas.yourdomain.com` (HTTPS is strictly required in `prod`)
   - Populate `OAS_API_KEY`, `OAS_AGENT_KEY`, `OAS_DASHBOARD_KEY`, `OAS_JWT_SECRET`, `OAS_VAULT_KEY` (from `.venv/bin/oas db keygen`)
   - Set `OAS_REDIS_URL=redis://127.0.0.1:6379/1` (if Redis is running)
   - Set `OAS_GITHUB_REPO=xhashanu/toolbox24`, `OAS_GITHUB_TOKEN`, `OAS_REPO_PATH` (if opening target-site PRs)
   - Set `OAS_TELEGRAM_BOT_TOKEN` & `OAS_TELEGRAM_ADMIN_CHAT_IDS` (if using Telegram alerts/approvals)
   - Set `OAS_GOOGLE_OAUTH_CLIENT_ID` & `OAS_GOOGLE_OAUTH_CLIENT_SECRET`
   - Set `OAS_SHARED_BROWSER_ENABLED=false` (or configure `novnc_proxy` / headless Playwright + `OAS_BROWSER_RELAY_TOKEN` if running shared browser on VPS)

### 3.4 Run the Bare-Metal Installer (`install-server.sh`)

If you already published a GitHub Release, pass `--skip-frontend` (the deploy script downloads the CI-built `oas-frontend-static.tar.gz` so Node.js does not even need to be installed on the VPS!). If you haven't published a release yet and Node 22+ is on the VPS, omit `--skip-frontend`:

```bash
cd /home/hermes/toolbox24-ops/outreach-agent-os
sudo bash deploy/install-server.sh \
  --user hermes \
  --dir /home/hermes/toolbox24-ops/outreach-agent-os \
  --workers 2 \
  --poll-interval 2min \
  --skip-frontend \
  --enable-telegram
```

What `install-server.sh` configures:
1. Validates `gh auth status` and configures `gh auth setup-git` for `hermes`.
2. Creates `.venv`, installs locked packages from `requirements.lock` + vendored `browser-use`/`browser-harness`/`cdp-use`, installs Playwright Chromium into `vendor/ms-playwright`, and runs `oas db upgrade`.
3. Renders and installs all systemd units into `/etc/systemd/system/`:
   - `oas-api.service` (`127.0.0.1:8766`)
   - `oas-mcp.service` (`127.0.0.1:8765`)
   - `oas-worker@1.service`, `oas-worker@2.service`
   - `oas-scheduler.service` (fallback cron scheduler)
   - `oas-telegram.service` (if `--enable-telegram`)
   - `oas-deploy.service` + `oas-deploy.timer` (polls `gh release view` every `2min`)
4. Installs a least-privilege `/etc/sudoers.d/oas-deploy` rule (no wildcards; exact `oas-*` unit restart/stop/start/is-active only) validated via `visudo -cf`.
5. Enables and starts all configured services and `oas-deploy.timer`.

### 3.5 Initial Release Pull & Verification

Trigger the first release pull immediately (instead of waiting 2 minutes):
```bash
sudo -u hermes -H bash /home/hermes/toolbox24-ops/outreach-agent-os/deploy/server-deploy.sh --force
```

Verify health and services:
```bash
systemctl status oas-api oas-mcp oas-worker@1 oas-scheduler oas-deploy.timer
curl -fsS http://127.0.0.1:8766/health/live
curl -fsS http://127.0.0.1:8766/health/ready
```

### 3.6 Nginx Reverse Proxy + TLS (API, SPA, WebSockets, MCP)

Add `/etc/nginx/sites-available/oas.conf` (and obtain TLS cert via Certbot):
```nginx
server {
    listen 80;
    server_name oas.yourdomain.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name oas.yourdomain.com;

    # ssl_certificate /etc/letsencrypt/live/oas.yourdomain.com/fullchain.pem;
    # ssl_certificate_key /etc/letsencrypt/live/oas.yourdomain.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 86400;
    }

    location /mcp {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

### 3.7 Optional: Instant Deploy via HMAC Webhook

By default, `oas-deploy.timer` checks GitHub Releases every 2 minutes with zero inbound ports needed. If you want near-instant (<5s) deploys when a release is published:

1. Generate a webhook secret (`openssl rand -hex 32`) and put it in `.deploy.env`:
   ```ini
   OAS_GITHUB_WEBHOOK_SECRET=<your-64-char-hex-secret>
   ```
2. Expose `/hooks/oas-deploy` in your Nginx `443` server block:
   ```nginx
   location = /hooks/oas-deploy {
       proxy_pass http://127.0.0.1:9000/hooks/oas-deploy;
       proxy_set_header Host $host;
       proxy_set_header X-Real-IP $remote_addr;
   }
   ```
3. Enable the webhook service:
   ```bash
   sudo systemctl enable --now oas-deploy-webhook.service
   ```
4. In GitHub repo **Settings -> Webhooks -> Add webhook**:
   - **Payload URL:** `https://oas.yourdomain.com/hooks/oas-deploy`
   - **Content type:** `application/json`
   - **Secret:** `<your-64-char-hex-secret>`
   - **Events:** Let me select individual events -> **Releases**

---

## 4. Operations, Rollbacks & Troubleshooting

```bash
# View deploy logs on server
journalctl -u oas-deploy.service -n 100 --no-pager
tail -f /home/hermes/toolbox24-ops/outreach-agent-os/logs/deploy.log

# Check currently deployed release state
cat /home/hermes/toolbox24-ops/outreach-agent-os/data/deploy/current_release.json

# Deploy a specific release tag manually
sudo -u hermes -H bash /home/hermes/toolbox24-ops/outreach-agent-os/deploy/server-deploy.sh --tag prod-20261210-120000-abc1234

# Roll back immediately to the previous release
sudo -u hermes -H bash /home/hermes/toolbox24-ops/outreach-agent-os/deploy/server-deploy.sh --rollback

# Check GitHub Actions workflow status from local or server
gh run list --repo xhashanu/oas --limit 10
gh release list --repo xhashanu/oas --limit 10
```
