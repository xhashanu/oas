# Outreach Agent System (OAS)

> **Autonomous outreach operations for toolbox24.org** — 118,300+ programmatic ISO 80000 conversion/utility pages

[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-green.svg)](https://fastapi.tiangolo.com)
[![MCP](https://img.shields.io/badge/MCP-1.0+-purple.svg)](https://modelcontextprotocol.io)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## Overview

The **Outreach Agent System (OAS)** is a headless, protocol-driven operating layer that:

- **Executes** the `toolbox24-outreach-engine` skill autonomously within Tier 1 guardrails
- **Exposes** all operations via **MCP (Model Context Protocol)** for programmatic control by AI agents (Hermes, Claude, Codex)
- **Provides** a real-time **dashboard** for job tracking, approvals, and observability
- **Integrates** with existing toolbox24.org infrastructure (MariaDB, Redis, Nginx, PHP-FPM, Telegram)

### Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                    OUTREACH AGENT SYSTEM                        │
├─────────────────────────────────────────────────────────────────┤
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────────┐   │
│  │   MCP    │  │  OAS     │  │  Skill   │  │   Data       │   │
│  │  Server  │◄─│  Core    │◄─│Executor  │◄─│  Layer       │   │
│  │(stdio/HTTP)│  │(Scheduler│  │          │  │(SQLite/MariaDB)│ │
│  └──────────┘  │ Queue Mgr)│  └──────────┘  └──────────────┘   │
│                └──────────┘                                      │
│  ┌──────────────────────────────────────────────────────────┐   │
│  │  Dashboard API (FastAPI + WebSocket) + Telegram Bot      │   │
│  └──────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────┘
```

---

## Features

| Feature | Description |
|---------|-------------|
| **🤖 MCP Server** | 18 tools, 8 resources, 4 prompts — stdio + HTTP/SSE transports |
| **📊 Real-time Dashboard** | 7 tabs (Overview, Prospects, Drafts, Replies, Jobs, Warmup, Config) + WebSocket updates |
| **⏰ Automated Scheduler** | 6 recurring jobs: LibGuide pipeline, inbox triage, weekly reports, warmup checks, metrics, cleanup |
| **👷 Background Workers** | 2 concurrent job processors with `FOR UPDATE SKIP LOCKED` |
| **📱 Telegram Bot** | 12 owner commands: `/status`, `/drafts`, `/approve`, `/reject`, `/reply`, `/jobs`, `/warmup`, `/report`, `/pause`, `/resume`, `/config`, `/help` |
| **🛡️ Tier Guardrails** | Tier 1/2/3 enforcement, warmup phases (5→10→25/day), domain dedup (90 days), suppression lists |
| **🔗 Skill Integration** | Wraps `toolbox24-outreach-engine`, `toolbox24-programmatic-updater`, `toolbox24-executive-reporting` |
| **📈 Executive Reporting** | Weekly growth briefs + monthly authority audits via Telegram |

---

## Quick Start

### Prerequisites

- Python 3.11+
- MariaDB (toolbox24 database)
- Redis
- `uv` package manager (recommended) or `pip`

### Installation

```bash
# Clone and enter
git clone https://github.com/xhashanu/oas.git
cd oas

# Install dependencies
uv sync

# Configure environment
cp .env.example .env
# Edit .env with your values (see Configuration below)

# Initialize database
uv run python -c "from oas.db import init_db; import asyncio; asyncio.run(init_db())"

# Generate API keys
uv run python -c "
import secrets
print('MASTER:', 'sk-oas-master-' + secrets.token_urlsafe(32))
print('AGENT:', 'sk-oas-agent-' + secrets.token_urlsafe(32))
print('DASHBOARD:', 'sk-oas-dash-' + secrets.token_urlsafe(32))
print('JWT:', secrets.token_urlsafe(48))
"
```

### Running

**Development (all-in-one):**
```bash
# Terminal 1: API + MCP + Dashboard
uv run python -m oas

# Terminal 2: Scheduler
uv run python -m oas.scheduler

# Terminal 3: Workers (2 processes)
uv run python -m oas.worker

# Terminal 4: Telegram Bot
uv run python -m oas.telegram_bot
```

**Production (systemd):**
```bash
sudo cp deploy/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now oas-api oas-scheduler oas-worker@1 oas-worker@2 oas-telegram
```

**Dashboard:** http://localhost:8766 (or configure Nginx reverse proxy)

---

## Configuration

### Required Environment Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `OAS_API_KEY` | Master key for full access | `sk-oas-master-...` |
| `OAS_AGENT_KEY` | Key for AI agents (Hermes/Claude) | `sk-oas-agent-...` |
| `OAS_DASHBOARD_KEY` | Key for dashboard access | `sk-oas-dash-...` |
| `OAS_JWT_SECRET` | 64-char random for JWT signing | `...` |
| `OAS_TELEGRAM_BOT_TOKEN` | Bot token from @BotFather | `123456:ABC...` |
| `OAS_TELEGRAM_CHAT_ID` | Your Telegram chat ID | `7034128861` |
| `OAS_MARIADB_PASSWORD` | toolbox24 database password | `toolbox24_secure_pass` |
| `OAS_GITHUB_TOKEN` | GitHub PAT for PR creation | `ghp_...` |

### Optional (Phase 2+)

| Variable | Description |
|----------|-------------|
| `OAS_SMTP_HOST` | SMTP server (SendGrid/SES) |
| `OAS_SMTP_PASSWORD` | SMTP password/API key |
| `SERPAPI_KEY` | SerpAPI key for web search |
| `BING_API_KEY` | Bing Web Search API key |

---

## MCP Integration

### Hermes Agent (stdio)

```yaml
# ~/.hermes/mcp_servers.yaml
mcpServers:
  oas:
    command: "uv"
    args: ["run", "python", "-m", "oas.mcp_server"]
    env:
      OAS_AGENT_KEY: "sk-oas-agent-..."
```

### Claude Desktop (stdio)

```json
// ~/Library/Application Support/Claude/claude_desktop_config.json
{
  "mcpServers": {
    "oas": {
      "command": "uv",
      "args": ["run", "python", "-m", "oas.mcp_server"],
      "env": { "OAS_AGENT_KEY": "sk-oas-agent-..." }
    }
  }
}
```

### HTTP/SSE (remote agents)

```
MCP endpoint: http://oas.toolbox24.org/mcp/sse
Local: http://localhost:8765/mcp/sse
```

---

## Available MCP Tools

| Tool | Description |
|------|-------------|
| `prospect_search` | Search prospects by status/domain/source |
| `prospect_create` | Add new prospect manually |
| `draft_create` | Generate personalized outreach draft |
| `draft_list` | List drafts by status |
| `draft_approve` | Approve draft for sending |
| `draft_reject` | Reject draft with reason |
| `outreach_send` | Send approved emails (dry run by default) |
| `inbox_triage` | Fetch and classify replies |
| `reply_handle` | Process classified reply |
| `libguide_pipeline_run` | Run daily broken-link discovery |
| `weekly_report_generate` | Generate weekly growth brief |
| `metrics_get` | Get outreach metrics |
| `job_queue_add` | Enqueue background job |
| `job_status` | Check job status |
| `suppression_check` | Check if email/domain suppressed |
| `suppression_add` | Add to suppression list |
| `warmup_status` | Get warmup phase and caps |
| `deploy_pr_create` | Create GitHub PR for updates |

---

## Available MCP Resources

| URI | Description |
|-----|-------------|
| `oas://prospects/new` | New prospects |
| `oas://drafts/pending` | Drafts awaiting approval |
| `oas://replies/unhandled` | Replies needing triage |
| `oas://metrics/current` | Current week metrics |
| `oas://warmup/status` | Warmup phase info |
| `oas://jobs/active` | Active background jobs |
| `oas://config/guardrails` | Current tier limits |

---

## Available MCP Prompts

| Prompt | Description |
|--------|-------------|
| `daily_outreach_cycle` | Full daily cycle: pipeline → drafts → approve → send |
| `reply_processing_workflow` | Triage inbox → classify → act |
| `weekly_sprint_workflow` | Report → priorities → jobs → notify |
| `prospect_qualification` | Validate prospect against guardrails |

---

## Tier Guardrails (Phase 1)

### Tier 1 (Autonomous)
- Max 10 drafts/day
- Max 250 pages/PR
- Warmup: Week 1=5/day, Week 2=10/day, Week 3+=25/day (after 14 days <3% bounce)
- Domain dedup: 90 days, max 3 contacts/domain
- All sends require owner approval
- Sender domain: `toolbox24.me` only

### Tier 2 (Owner Approval Required)
- Max 50 drafts/day
- Max 5,000 pages/PR
- Max 30 outreach/day
- Deploy PRs require approval
- Sender domains: `toolbox24.me`, `toolbox24.org`

### Tier 3 (Forbidden)
- Buying links/PBNs
- Scraping/spam
- Exposing secrets
- Ignoring opt-outs
- Force-pushing main

---

## Automated Schedule (UTC)

| Time | Job |
|------|-----|
| 02:00 | LibGuide pipeline (2 queries, ≤10 drafts) |
| 03:30, 07:30, 11:30, 15:30 | Inbox triage |
| 04:30 (Mon) | Weekly report |
| 00:05 | Warmup phase check |
| Hourly | Metrics snapshot |
| 03:00 | Cleanup old drafts |

---

## Project Structure

```
oas/
├── OAS.md                      # Technical specification
├── QUICKSTART.md               # Setup & operations guide
├── pyproject.toml              # Dependencies
├── .env.example                # Environment template
├── .gitignore
├── deploy/systemd/             # Systemd service files
├── src/
│   └── oas/
│       ├── main.py             # FastAPI + MCP entry
│       ├── config.py           # Settings
│       ├── db.py               # Database layer
│       ├── auth.py             # API keys + JWT
│       ├── guardrails.py       # Tier enforcement
│       ├── mcp_server.py       # MCP protocol (18 tools)
│       ├── dashboard.py        # Dashboard API + WebSocket
│       ├── scheduler.py        # Background jobs
│       ├── worker.py           # Job processors
│       ├── telegram_bot.py     # Telegram commands
│       ├── skills/
│       │   ├── outreach_engine.py
│       │   ├── programmatic_updater.py
│       │   └── executive_reporting.py
│       └── utils/
│           ├── email.py
│           └── web_search.py
├── src/dashboard/
│   └── index.html              # Alpine.js dashboard
├── tests/
├── drafts/                     # Skill output (JSON)
├── reports/                    # Weekly briefs
├── logs/
└── backups/
```

---

## Testing

```bash
# Syntax check
python3 -m py_compile src/oas/*.py src/oas/skills/*.py src/oas/utils/*.py

# Unit tests
uv run pytest tests/ -v

# Test MCP tools
uv run python -c "
import asyncio
from oas.mcp_server import call_tool
result = asyncio.run(call_tool('metrics_get', {'period_days': 7}))
print(result.content[0].text)
"
```

---

## Roadmap

- **Phase 1** ✅ — Core system: MCP, dashboard, scheduler, workers, guardrails
- **Phase 2** — SMTP email sending, MX verification, bounce handling
- **Phase 3** — Ahrefs backlink verification, crawl budget monitoring, ML prospect scoring
- **Phase 4** — International expansion (.ac.uk, .edu.au), A/B testing, auto-reply drafting

---

## License

MIT License — see [LICENSE](LICENSE) for details.

---

## Support

- **Owner**: Ashanul (Telegram: 7034128861)
- **Repo**: https://github.com/xhashanu/oas
- **Issues**: GitHub Issues or Telegram