# OAS v2.0 Quick Start & Operations Guide

## 1. Environment & Secrets

Generate fresh production secrets and a Fernet `OAS_VAULT_KEY`:

```bash
oas db keygen
```

Set `OAS_ENV=prod` and `OAS_PUBLIC_BASE_URL=https://oas.yourdomain.com` in production (HTTPS is strictly enforced in `prod` so RFC 8058 one-click unsubscribe headers work directly without redirects).

---

## 2. Database Migrations & v1.0 Import

```bash
# Apply Alembic schema migrations
oas db upgrade

# Optional: import prospects, suppression entries, and queries from a v1.0 SQLite DB
oas db migrate-v1 /path/to/legacy/outreach.db

# Seed initial .edu discovery queries
oas db seed-queries
```

---

## 3. Running Services

### Bare-Metal Deployment (No Docker, Vendored & Locked)
All browser-use dependencies (`vendor/browser-use`, `vendor/browser-harness`, `vendor/cdp-use`) are vendored in-repo with locked versions in `vendor/vendor-lock.json`, `requirements.lock`, and `frontend/package-lock.json`.

- **Windows (PowerShell):** `.\deploy\setup.ps1`
- **Linux / macOS:** `bash deploy/setup.sh`

### Local Development (Single Process)
```bash
oas dev
```

### Production (Bare-Metal Systemd + Pull-Based GitHub CD)
See [deploy/CICD_GUIDE.md](deploy/CICD_GUIDE.md) for the complete local & Linux VPS CI/CD setup guide (`gh` CLI release polling, automatic backups, and zero-downtime rollbacks):

```bash
sudo bash deploy/install-server.sh --user hermes --dir /home/hermes/toolbox24-ops/outreach-agent-os --workers 2
```

Manual systemd unit copy (if installing manually):
```bash
sudo cp deploy/systemd/*.service deploy/systemd/*.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now oas-api oas-mcp oas-worker@1 oas-worker@2 oas-scheduler oas-telegram oas-deploy.timer
```

### Production (Docker Compose)
```bash
docker compose up -d --build
```

### Nginx Reverse Proxy (API + RFC 8058 + WebSockets + MCP)

```nginx
server {
    listen 443 ssl http2;
    server_name oas.yourdomain.com;

    # Public RFC 8058 One-Click Unsubscribe + API + Dashboard SPA + WebSockets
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

    # Authenticated MCP Endpoint for Hermes Agent
    location /mcp {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
    }
}
```

---

## 4. Hermes Agent Control Plane Setup

See [hermes/AGENTS.md](hermes/AGENTS.md) and [hermes/cron.yaml](hermes/cron.yaml) for the MCP server wiring (`OAS_AGENT_KEY`) and recommended cron intervals (`workspace_inbox_sync`, `outreach_send_approved`, `discovery_enqueue`, `metrics_snapshot_run`, `drafts_prepare_followup_candidates`, `reporting_generate_weekly`).

---

## 5. First Test Send Verification (Gmail Compliance)

1. Connect an `outreach` Google Workspace mailbox in the **Workspaces & Agents** tab.
2. Create a test prospect, generate a draft, approve it, and trigger **Send Now**.
3. Open the received message in Gmail → **Show original**:
   - Confirm `SPF`, `DKIM` (2048-bit), and `DMARC` pass.
   - Confirm `DKIM-Signature` `h=` covers both `list-unsubscribe` and `list-unsubscribe-post`.
   - Confirm `List-Unsubscribe` starts with `<https://.../u/...>` followed by `<mailto:...>`.
