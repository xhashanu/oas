# Outreach Agent System (OAS) v2.0

> **Execution Plane, Guardrail Enforcer & Google Workspace Environment Host** — designed to pair with **Hermes Agent** as the Control Plane.

---

## Overview

OAS v2.0 separates reasoning/orchestration from guarded execution:

- **Hermes Agent (Control Plane):** Owns cron schedules ([hermes/cron.yaml](hermes/cron.yaml)), campaign strategy, personalization, and ambiguous reply reasoning via authenticated **MCP** (`oas-mcp` on port `8765` or `stdio`).
- **OAS v2.0 (Execution Plane & Workspace Host):** Owns persistent state (SQLite WAL / PostgreSQL + Alembic), unbypassable **rolling 24h guardrails**, Fernet-encrypted **Google Workspace OAuth 2.0 / DwD credentials**, native **Gmail REST API** sending & `users.history.list` delta sync, **RFC 8058** one-click unsubscribe (`/u/{token}`), background workers, React Dashboard (`:8766`), and Telegram owner approvals.

See [OAS_ACHIEVEMENTS_AND_ROADMAP.md](OAS_ACHIEVEMENTS_AND_ROADMAP.md) for the complete architecture dossier, external API/repository inventory, observed system gaps, and 20-point autonomous improvement roadmap.

### Process Topology (`oas` CLI)

| Process | Command | Responsibility |
|---------|---------|----------------|
| **API + SPA** (`oas-api`) | `oas api` (`127.0.0.1:8766`) | `/api/v1/*`, `/ws/dashboard`, `/u/{token}`, OAuth callbacks, `/health/*`, `/metrics`, React SPA |
| **MCP Server** (`oas-mcp`) | `oas mcp --transport http` (`:8765`) or `stdio` | Authenticated Streamable HTTP/SSE + stdio MCP server for Hermes |
| **Workers** (`oas-worker@N`) | `oas worker --concurrency 4` | Atomic `UPDATE ... RETURNING` jobs, lease heartbeats, outbox → Telegram/WS |
| **Telegram Bot** (`oas-telegram`) | `oas telegram` | Owner `/pause`, `/resume`, `/status`, inline draft Approve/Reject |
| **Local Dev** | `oas dev` | Single-process API + embedded worker (`127.0.0.1:8766`) |

---

## Quick Start

```bash
# 1. Install dependencies (Python >=3.11)
pip install -e ".[dev]"

# 2. Generate .env secrets & Fernet vault key
cp .env.example .env
oas db keygen   # Copy keys into .env (OAS_API_KEY, OAS_AGENT_KEY, OAS_DASHBOARD_KEY, OAS_JWT_SECRET, OAS_VAULT_KEY)

# 3. Run Alembic migrations and seed discovery queries
oas db upgrade
oas db seed-queries

# 4. Build React dashboard bundle (uses npm.cmd on Windows PowerShell)
npm --prefix frontend install
npm --prefix frontend run build

# 5. Start local dev (API + embedded worker + static SPA)
oas dev
```

Open **http://127.0.0.1:8766**, sign in with `OAS_DASHBOARD_KEY` (exchanged for a short-lived JWT), and visit **Workspaces & Agents** to connect Google Workspace.

---

## Google Workspace Connection & Gmail Compliance

1. **Google Cloud Console (`console.cloud.google.com`):**
   - Enable **Gmail API**, **Google Drive API**, **Google Calendar API**, and **Google Sheets API**.
   - Set **OAuth Consent Screen → User Type: Internal** (bypasses external verification / CASA review for your Workspace org).
   - Create an **OAuth 2.0 Client ID (Web Application)** with Redirect URI:
     - Local: `http://127.0.0.1:8766/api/v1/workspaces/oauth/callback`
     - Prod: `https://<your-oas-domain>/api/v1/workspaces/oauth/callback`
   - Put `OAS_GOOGLE_OAUTH_CLIENT_ID` and `OAS_GOOGLE_OAUTH_CLIENT_SECRET` in `.env`.
2. **Google Workspace Admin & DNS (`admin.google.com`):**
   - Enable **2048-bit DKIM** under *Apps → Google Workspace → Gmail → Authenticate email*.
   - Publish Workspace **SPF** (`v=spf1 include:_spf.google.com ~all`) and **DMARC** (`v=DMARC1; p=none;` minimum).
   - Register your sending domain in **Google Postmaster Tools** (`< 0.1%` spam target).
3. **Role Isolation (`account_role`):**
   - `outreach`: Gmail Send/Read/Modify scopes only — eligible for staggered cold outreach.
   - `workspace_ops`: Read-only Gmail/Drive/Calendar/Sheets scopes — blocked by `GuardrailPolicyEngine` from cold outreach.
   - `both`: Combined scopes (explicit opt-in).

---

## Testing & Verification

```bash
ruff check src tests migrations
mypy --strict src/oas
pytest tests/ -v --cov=oas
npm --prefix frontend run typecheck
npm --prefix frontend run build
```
