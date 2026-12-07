# OAS Quick Start Guide

## Overview

The **Outreach Agent System (OAS)** is a headless, protocol-driven operating layer for autonomous outreach operations on toolbox24.org. It exposes all operations via **MCP (Model Context Protocol)** for programmatic control by AI agents (Hermes, Claude, Codex) and provides a real-time **dashboard** for monitoring and approvals.

## Prerequisites

- Python 3.11+
- MariaDB (toolbox24 database)
- Redis
- Node.js (for dashboard development only)
- `uv` package manager (recommended) or `pip`

## Installation

```bash
# 1. Navigate to OAS directory
cd /home/hermes/toolbox24-ops/outreach-agent-os

# 2. Install dependencies with uv (recommended)
uv sync

# Or with pip
pip install -e ".[dev]"

# 3. Copy and configure environment
cp .env.example .env
# Edit .env with your actual values (see Configuration below)

# 4. Initialize database
uv run python -c "import asyncio; from oas.db import init_db; asyncio.run(init_db())"

# 5. Generate API keys
uv run python -c "
import secrets
print('MASTER:', 'sk-oas-master-' + secrets.token_urlsafe(32))
print('AGENT:', 'sk-oas-agent-' + secrets.token_urlsafe(32))
print('DASHBOARD:', 'sk-oas-dash-' + secrets.token_urlsafe(32))
print('JWT:', secrets.token_urlsafe(48))
"
# Add these to .env
```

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

## Running OAS

### Development Mode (All-in-One)

```bash
# Terminal 1: API + MCP Server + Dashboard
uv run python -m oas

# Terminal 2: Scheduler
uv run python -m oas.scheduler

# Terminal 3: Workers (2 processes)
uv run python -m oas.worker

# Terminal 4: Telegram Bot
uv run python -m oas.telegram_bot
```

### Production Mode (systemd)

```bash
# Install systemd services
sudo cp deploy/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload

# Enable and start
sudo systemctl enable --now oas-api oas-scheduler oas-worker@1 oas-worker@2 oas-telegram

# Check status
sudo systemctl status oas-api
sudo journalctl -u oas-api -f
```

### Nginx Reverse Proxy (for Dashboard)

```nginx
# /etc/nginx/sites-available/oas-dashboard
server {
    listen 80;
    server_name oas.toolbox24.org;

    location / {
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
    }

    location /mcp {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/oas-dashboard /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

## Using the Dashboard

1. Open `http://oas.toolbox24.org` (or `http://localhost:8766`)
2. Enter your Dashboard API Key when prompted (stored in localStorage)
3. Navigate tabs: Overview, Prospects, Drafts, Replies, Jobs, Warmup, Config

### Key Dashboard Actions

| Tab | Action |
|-----|--------|
| **Drafts** | Review pending drafts → Approve/Reject → Send (dry run) |
| **Replies** | Filter by sentiment → Suppress/Log Win/Invoke Updater/Human Reply |
| **Jobs** | Monitor background jobs → Retry failed jobs |
| **Warmup** | Track phase, daily caps, bounce rate |
| **Config** | Adjust Tier 1/2/3 limits |

## Using MCP with AI Agents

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
      "env": {
        "OAS_AGENT_KEY": "sk-oas-agent-..."
      }
    }
  }
}
```

### HTTP/SSE (for remote agents)

```bash
# MCP HTTP endpoint: http://oas.toolbox24.org/mcp/sse
# Or locally: http://localhost:8765/mcp/sse
```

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

## Available MCP Prompts

| Prompt | Description |
|--------|-------------|
| `daily_outreach_cycle` | Full daily cycle: pipeline → drafts → approve → send |
| `reply_processing_workflow` | Triage inbox → classify → act |
| `weekly_sprint_workflow` | Report → priorities → jobs → notify |
| `prospect_qualification` | Validate prospect against guardrails |

## Telegram Bot Commands

| Command | Description |
|---------|-------------|
| `/status` | Current metrics + queue |
| `/drafts` | List pending drafts |
| `/approve <id>` | Approve draft |
| `/reject <id> <reason>` | Reject draft |
| `/reply <id> <action>` | Handle reply (suppress/win/updater/human) |
| `/jobs` | Active jobs |
| `/warmup` | Warmup phase + caps |
| `/report` | Generate weekly report now |
| `/pause` | Pause outbound |
| `/resume` | Resume outbound |
| `/config` | Show guardrails |

## Daily Operations

### Automated (via Scheduler)

| Time (UTC) | Job |
|------------|-----|
| 02:00 | LibGuide pipeline (2 queries, ≤10 drafts) |
| 03:30, 07:30, 11:30, 15:30 | Inbox triage |
| 04:30 (Mon) | Weekly report |
| 00:05 | Warmup phase check |
| Hourly | Metrics snapshot |
| 03:00 | Cleanup old drafts |

### Manual (Owner)

1. **Review Drafts** — Dashboard → Drafts tab → Approve/Reject
2. **Process Replies** — Dashboard → Replies tab → Handle each
3. **Monitor Warmup** — Dashboard → Warmup tab → Check caps
4. **Weekly Review** — Telegram `/report` or Dashboard → Overview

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

## Testing

```bash
# Run unit tests
uv run pytest tests/ -v

# Run integration tests
uv run pytest tests/integration/ -v

# Test MCP tools
uv run python -c "
import asyncio
from oas.mcp_server import call_tool
result = asyncio.run(call_tool('metrics_get', {'period_days': 7}))
print(result.content[0].text)
"
```

## Troubleshooting

### Dashboard shows "Unauthorized"
- Check `X-OAS-API-Key` header or localStorage
- Verify `OAS_DASHBOARD_KEY` in .env matches

### MCP connection fails
- Verify `OAS_AGENT_KEY` in .env
- Check stdio transport: `uv run python -m oas.mcp_server`
- Check HTTP transport: `curl http://localhost:8765/mcp/sse`

### Jobs stuck in "pending"
- Check worker status: `systemctl status oas-worker@1`
- Check Redis: `redis-cli INFO`
- Check logs: `journalctl -u oas-worker@1 -f`

### Telegram bot not responding
- Verify `OAS_TELEGRAM_BOT_TOKEN`
- Check bot is running: `systemctl status oas-telegram`
- Test: `/start` in Telegram chat

### Database errors
- Check MariaDB: `systemctl status mariadb`
- Check SQLite permissions: `ls -la /home/hermes/toolbox24-ops/outreach.db`
- Run migrations: `uv run python -c "from oas.db import init_db; import asyncio; asyncio.run(init_db())"`

## File Structure

```
/home/hermes/toolbox24-ops/outreach-agent-os/
├── OAS.md                      # This specification
├── pyproject.toml              # Dependencies
├── .env.example                # Environment template
├── .env                        # Your config (gitignored)
├── src/
│   └── oas/
│       ├── __init__.py
│       ├── main.py             # FastAPI + MCP entry
│       ├── config.py           # Settings
│       ├── db.py               # Database layer
│       ├── auth.py             # API keys + JWT
│       ├── guardrails.py       # Tier enforcement
│       ├── mcp_server.py       # MCP protocol
│       ├── dashboard.py        # Dashboard API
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
├── deploy/
│   └── systemd/                # Systemd service files
├── tests/
├── drafts/                     # Skill output (JSON)
├── reports/                    # Weekly briefs
├── logs/
└── backups/
```

## Next Steps

1. **Phase 1 Complete** — Core system running with dashboard, MCP, scheduler, workers
2. **Phase 2** — Add SMTP email sending, MX verification, bounce handling
3. **Phase 3** — Add Ahrefs backlink verification, crawl budget monitoring, ML prospect scoring
4. **Phase 4** — International expansion (.ac.uk, .edu.au), A/B testing, auto-reply drafting

## Support

- **Owner**: Ashanul (Telegram: 7034128861)
- **Repo**: https://github.com/xhashanu/toolbox24
- **Issues**: GitHub Issues or Telegram