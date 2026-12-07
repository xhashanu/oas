# Outreach Agent System (OAS) — Technical Specification
**Version:** 1.0  
**Owner:** Ashanul / taza24  
**Target:** toolbox24.org (118,300+ programmatic ISO 80000 conversion/utility pages)  
**Status:** Draft for Implementation  

---

## 1. Purpose & Scope

This document specifies the **Outreach Agent System (OAS)** — a headless, protocol-driven operating layer that:
- Executes the `toolbox24-outreach-engine` skill autonomously within Tier 1 guardrails
- Exposes all operations via **MCP (Model Context Protocol)** for programmatic control
- Provides a **real-time dashboard** for job tracking, approvals, and observability
- Integrates with existing toolbox24.org infrastructure (MariaDB, Redis, Nginx, PHP-FPM, Telegram alerts)

**Non-Goals:** Email sending infrastructure (handled by external provider), link buying, PBN management, scraping.

---

## 2. Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                         OUTREACH AGENT SYSTEM (OAS)                         │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐    ┌──────────┐  │
│  │   MCP        │    │   OAS Core   │    │   Skill      │    │  Data    │  │
│  │   Server     │◄───│   (Runtime)  │◄───│   Executor   │◄───│  Layer   │  │
│  │   (stdio/    │    │              │    │              │    │          │  │
│  │   HTTP/SSE)  │    │ - Scheduler  │    │ - Outreach   │    │ - SQLite │  │
│  └──────┬───────┘    │ - Queue Mgr  │    │ - Reporting  │    │ - MariaDB│  │
│         │            │ - AuthZ      │    │ - Program.   │    │ - Redis  │  │
│         │            │ - Audit Log  │    │   Updater    │    │ - Files  │  │
│         ▼            └──────┬───────┘    └──────────────┘    └──────────┘  │
│  ┌──────────────────────────┼────────────────────────────────────────────┐  │
│  │        PROTOCOL LAYER    │              DASHBOARD API                 │  │
│  │  ┌────────┐ ┌────────┐   │  ┌──────────────┐  ┌──────────────────┐   │  │
│  │  │ MCP    │ │ REST   │   │  │ WebSocket    │  │ Telegram Bot     │   │  │
│  │  │ Tools  │ │ Webhook│   │  │ Server       │  │ (Alerts/Commands)│   │  │
│  │  └────────┘ └────────┘   │  └──────────────┘  └──────────────────┘   │  │
│  └──────────────────────────┴────────────────────────────────────────────┘  │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

### 2.1 Component Responsibilities

| Component | Responsibility | Technology |
|-----------|---------------|------------|
| **MCP Server** | Protocol endpoint for AI agents (Hermes, Claude, Codex) | Python `mcp` SDK, stdio + HTTP/SSE transports |
| **OAS Core** | Scheduler, queue manager, authZ, audit logging | Python 3.11+, `apscheduler`, `redis-py` |
| **Skill Executor** | Loads and runs toolbox24-* skills with sandboxing | Dynamic import, subprocess isolation |
| **Data Layer** | Persistent state for prospects, emails, replies, metrics | SQLite (ops), MariaDB (prod), Redis (cache/queue) |
| **Dashboard API** | Real-time job status, approvals, metrics | FastAPI + WebSocket |
| **Telegram Bot** | Owner alerts, approval commands, status queries | `python-telegram-bot` |

---

## 3. Data Model

### 3.1 Core Tables (SQLite: `/home/hermes/toolbox24-ops/outreach.db`)

```sql
-- Prospects discovered but not yet contacted
CREATE TABLE prospects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    domain TEXT NOT NULL,                    -- e.g., "mit.edu"
    contact_email TEXT NOT NULL,             -- librarian@mit.edu
    contact_name TEXT,                       -- "Jane Smith"
    source TEXT NOT NULL,                    -- "libguide", "broken_link", "resource_page", "unlinked_mention"
    source_url TEXT NOT NULL,                -- Exact page URL
    broken_url TEXT,                         -- Dead link found (if applicable)
    target_toolbox_url TEXT NOT NULL,        -- Our replacement page
    anchor_text TEXT,                        -- Link text on their page
    page_section TEXT,                       -- "Physics Resources > Unit Conversion"
    status TEXT DEFAULT 'new',               -- new, drafted, approved, sent, replied, won, suppressed
    priority INTEGER DEFAULT 50,             -- 1-100
    domain_contact_count_90d INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(domain, contact_email)
);

-- Email drafts pending approval
CREATE TABLE drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prospect_id INTEGER NOT NULL REFERENCES prospects(id),
    step_number INTEGER NOT NULL,            -- 1, 2, 3
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    body_hash TEXT NOT NULL,                 -- SHA256 for dedupe
    recipient_email TEXT NOT NULL,
    sender_domain TEXT NOT NULL,             -- toolbox24.me (secondary)
    status TEXT DEFAULT 'pending',           -- pending, approved, rejected, sent
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    approved_at TIMESTAMP,
    approved_by TEXT,                        -- "owner" or "auto-tier1"
    UNIQUE(prospect_id, step_number)
);

-- Sent emails tracking
CREATE TABLE emails_sent (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id INTEGER NOT NULL REFERENCES drafts(id),
    prospect_id INTEGER NOT NULL REFERENCES prospects(id),
    message_id TEXT,                         -- SMTP Message-ID
    sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    bounced BOOLEAN DEFAULT FALSE,
    bounce_reason TEXT,
    opened_at TIMESTAMP,
    clicked_at TIMESTAMP
);

-- Replies received
CREATE TABLE replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prospect_id INTEGER NOT NULL REFERENCES prospects(id),
    email_sent_id INTEGER REFERENCES emails_sent(id),
    received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    from_email TEXT NOT NULL,
    subject TEXT,
    body TEXT NOT NULL,
    sentiment TEXT,                          -- opt_out, positive, feature_request, question, neutral
    action_needed TEXT,                      -- suppress, log_win, invoke_updater, human_reply
    suggested_site_change TEXT,              -- If feature_request
    handled BOOLEAN DEFAULT FALSE,
    handled_at TIMESTAMP,
    handled_by TEXT
);

-- Suppression list (opt-outs, bounces, policy)
CREATE TABLE suppression_list (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_or_domain TEXT NOT NULL,           -- "john@mit.edu" or "mit.edu"
    reason TEXT NOT NULL,                    -- opt_out, hard_bounce, policy, manual
    source TEXT,                             -- "reply", "bounce", "manual"
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(email_or_domain)
);

-- Query queue for libguide pipeline
CREATE TABLE query_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    query TEXT NOT NULL,                     -- e.g., 'intitle:"resources" "unit conversion" site:.edu'
    last_run_at TIMESTAMP,
    run_count INTEGER DEFAULT 0,
    active BOOLEAN DEFAULT TRUE,
    priority INTEGER DEFAULT 50
);

-- System metrics snapshots
CREATE TABLE metrics_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    metric_name TEXT NOT NULL,               -- "drafts_created", "emails_sent", "replies_received", "links_won", "bounce_rate"
    value REAL NOT NULL,
    period_start TIMESTAMP NOT NULL,
    period_end TIMESTAMP NOT NULL,
    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Job queue for async operations
CREATE TABLE job_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type TEXT NOT NULL,                  -- "libguide_pipeline", "inbox_triage", "weekly_report", "deploy_pr", "cache_purge"
    payload_json TEXT NOT NULL,              -- JSON args
    status TEXT DEFAULT 'pending',           -- pending, running, completed, failed, cancelled
    priority INTEGER DEFAULT 50,
    scheduled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMP,
    completed_at TIMESTAMP,
    result_json TEXT,
    error_text TEXT,
    retry_count INTEGER DEFAULT 0,
    max_retries INTEGER DEFAULT 3
);

-- Audit log for all state changes
CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    actor TEXT NOT NULL,                     -- "mcp:hermes", "mcp:claude", "dashboard:owner", "cron", "auto"
    action TEXT NOT NULL,                    -- "draft_created", "draft_approved", "email_sent", "reply_received", "prospect_suppressed"
    entity_type TEXT NOT NULL,               -- "prospect", "draft", "email", "reply", "job"
    entity_id INTEGER NOT NULL,
    old_state_json TEXT,
    new_state_json TEXT,
    metadata_json TEXT
);
```

### 3.2 Indexes

```sql
CREATE INDEX idx_prospects_status ON prospects(status);
CREATE INDEX idx_prospects_domain ON prospects(domain);
CREATE INDEX idx_drafts_status ON drafts(status);
CREATE INDEX idx_emails_sent_prospect ON emails_sent(prospect_id);
CREATE INDEX idx_replies_prospect ON replies(prospect_id);
CREATE INDEX idx_replies_sentiment ON replies(sentiment);
CREATE INDEX idx_job_queue_status ON job_queue(status);
CREATE INDEX idx_audit_log_entity ON audit_log(entity_type, entity_id);
CREATE INDEX idx_metrics_period ON metrics_snapshots(metric_name, period_start);
```

---

## 4. MCP Protocol Interface

### 4.1 Transport

- **Primary:** stdio (for Hermes Agent subprocess invocation)
- **Secondary:** HTTP + SSE on `localhost:8765` (for dashboard, external agents)
- **Auth:** API key header `X-OAS-API-Key` (generated at deploy, stored in `/home/hermes/.oas/api_key`)

### 4.2 MCP Tools (Exposed to AI Agents)

```python
# tools/outreach.py - MCP Tool Definitions

OUTREACH_TOOLS = [
    {
        "name": "prospect_search",
        "description": "Search prospects by status, domain, source, or date range",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["new", "drafted", "approved", "sent", "replied", "won", "suppressed", "all"]},
                "domain": {"type": "string"},
                "source": {"type": "string", "enum": ["libguide", "broken_link", "resource_page", "unlinked_mention", "newsletter", "all"]},
                "limit": {"type": "integer", "default": 50},
                "offset": {"type": "integer", "default": 0}
            }
        }
    },
    {
        "name": "prospect_create",
        "description": "Add a new prospect manually (e.g., from partner reply)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "contact_email": {"type": "string", "format": "email"},
                "contact_name": {"type": "string"},
                "source": {"type": "string", "enum": ["libguide", "broken_link", "resource_page", "unlinked_mention", "newsletter", "manual"]},
                "source_url": {"type": "string", "format": "uri"},
                "broken_url": {"type": "string", "format": "uri"},
                "target_toolbox_url": {"type": "string", "format": "uri"},
                "anchor_text": {"type": "string"},
                "page_section": {"type": "string"},
                "priority": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50}
            },
            "required": ["domain", "contact_email", "source", "source_url", "target_toolbox_url"]
        }
    },
    {
        "name": "draft_create",
        "description": "Generate personalized outreach draft for a prospect (Tier 1 autonomous)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prospect_id": {"type": "integer"},
                "step_number": {"type": "integer", "enum": [1, 2, 3]},
                "custom_subject": {"type": "string"},
                "custom_body": {"type": "string"}
            },
            "required": ["prospect_id", "step_number"]
        }
    },
    {
        "name": "draft_list",
        "description": "List drafts by status (pending approval, approved, rejected)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["pending", "approved", "rejected", "all"]},
                "limit": {"type": "integer", "default": 50}
            }
        }
    },
    {
        "name": "draft_approve",
        "description": "Approve a draft for sending (Owner or Tier 1 auto-approve)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "draft_id": {"type": "integer"},
                "actor": {"type": "string", "enum": ["owner", "auto-tier1"]}
            },
            "required": ["draft_id", "actor"]
        }
    },
    {
        "name": "draft_reject",
        "description": "Reject a draft with reason",
        "inputSchema": {
            "type": "object",
            "properties": {
                "draft_id": {"type": "integer"},
                "reason": {"type": "string"}
            },
            "required": ["draft_id", "reason"]
        }
    },
    {
        "name": "outreach_send",
        "description": "Send approved emails (requires owner approval in Phase 1)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "draft_ids": {"type": "array", "items": {"type": "integer"}},
                "dry_run": {"type": "boolean", "default": true}
            },
            "required": ["draft_ids"]
        }
    },
    {
        "name": "inbox_triage",
        "description": "Run reply classification on unprocessed emails (cron job)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 100}
            }
        }
    },
    {
        "name": "reply_handle",
        "description": "Process a classified reply (suppress, log win, invoke updater, draft human reply)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "reply_id": {"type": "integer"},
                "action": {"type": "string", "enum": ["suppress", "log_win", "invoke_updater", "draft_human_reply"]},
                "notes": {"type": "string"}
            },
            "required": ["reply_id", "action"]
        }
    },
    {
        "name": "libguide_pipeline_run",
        "description": "Execute the daily libguide broken-link discovery pipeline",
        "inputSchema": {
            "type": "object",
            "properties": {
                "queries_to_process": {"type": "integer", "default": 2},
                "max_drafts": {"type": "integer", "default": 10}
            }
        }
    },
    {
        "name": "weekly_report_generate",
        "description": "Generate weekly growth brief per toolbox24-executive-reporting skill",
        "inputSchema": {
            "type": "object",
            "properties": {
                "week_start": {"type": "string", "format": "date"},
                "include_alerts": {"type": "boolean", "default": true}
            }
        }
    },
    {
        "name": "metrics_get",
        "description": "Get current outreach metrics (sent, replied, won, bounce rate, opt-outs)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "period_days": {"type": "integer", "default": 7}
            }
        }
    },
    {
        "name": "job_queue_add",
        "description": "Enqueue a background job",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_type": {"type": "string", "enum": ["libguide_pipeline", "inbox_triage", "weekly_report", "deploy_pr", "cache_purge", "custom"]},
                "payload": {"type": "object"},
                "priority": {"type": "integer", "default": 50},
                "scheduled_at": {"type": "string", "format": "date-time"}
            },
            "required": ["job_type", "payload"]
        }
    },
    {
        "name": "job_status",
        "description": "Get status of queued/running jobs",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "integer"},
                "status": {"type": "string", "enum": ["pending", "running", "completed", "failed", "all"]},
                "limit": {"type": "integer", "default": 20}
            }
        }
    },
    {
        "name": "suppression_check",
        "description": "Check if email/domain is suppressed",
        "inputSchema": {
            "type": "object",
            "properties": {
                "email_or_domain": {"type": "string"}
            },
            "required": ["email_or_domain"]
        }
    },
    {
        "name": "suppression_add",
        "description": "Manually add to suppression list",
        "inputSchema": {
            "type": "object",
            "properties": {
                "email_or_domain": {"type": "string"},
                "reason": {"type": "string", "enum": ["opt_out", "hard_bounce", "policy", "manual"]},
                "source": {"type": "string"}
            },
            "required": ["email_or_domain", "reason"]
        }
    },
    {
        "name": "warmup_status",
        "description": "Get current warmup phase and daily send cap",
        "inputSchema": {}
    },
    {
        "name": "deploy_pr_create",
        "description": "Create GitHub PR for programmatic updates (invokes toolbox24-programmatic-updater)",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "branch_name": {"type": "string"},
                "affected_urls": {"type": "array", "items": {"type": "string"}},
                "change_type": {"type": "string", "enum": ["meta", "schema", "internal_links", "content", "calculator", "iso_constant"]}
            },
            "required": ["title", "description", "branch_name", "change_type"]
        }
    }
]
```

### 4.3 MCP Resources (Read-Only Context)

```python
OUTREACH_RESOURCES = [
    "oas://prospects/new",           # List of new prospects
    "oas://drafts/pending",          # Drafts awaiting approval
    "oas://replies/unhandled",       # Replies needing action
    "oas://metrics/current",         # Current week metrics
    "oas://warmup/status",           # Warmup phase, caps, bounce rate
    "oas://jobs/active",             # Running/pending jobs
    "oas://config/guardrails",       # Current Tier 1/2/3 limits
    "oas://changelog/recent"         # Recent deployments
]
```

### 4.4 MCP Prompts (Reusable Workflows)

```python
OUTREACH_PROMPTS = [
    {
        "name": "daily_outreach_cycle",
        "description": "Run full daily cycle: libguide pipeline → draft creation → approval check → send (if approved)",
        "arguments": [
            {"name": "max_drafts", "type": "integer", "default": 10},
            {"name": "auto_approve_tier1", "type": "boolean", "default": false}
        ]
    },
    {
        "name": "reply_processing_workflow",
        "description": "Triage inbox → classify replies → execute actions (suppress, log win, invoke updater)",
        "arguments": []
    },
    {
        "name": "weekly_sprint_workflow",
        "description": "Generate report → identify top 3 priorities → create jobs → notify owner",
        "arguments": [
            {"name": "week_start", "type": "string", "format": "date"}
        ]
    },
    {
        "name": "prospect_qualification",
        "description": "Validate prospect against guardrails (suppression, domain dedup, MX check, warmup cap)",
        "arguments": [
            {"name": "prospect_id", "type": "integer"}
        ]
    }
]
```

---

## 5. Dashboard Specification

### 5.1 Tech Stack

- **Backend:** FastAPI (Python 3.11) on `localhost:8766`
- **Frontend:** Vanilla JS + HTMX + Tailwind (served from `/dashboard` static)
- **Real-time:** WebSocket `/ws/dashboard` for live job/status updates
- **Auth:** JWT (short-lived, issued via `/auth/login` with API key)

### 5.2 Routes

| Route | Method | Purpose |
|-------|--------|---------|
| `/dashboard` | GET | Main dashboard HTML |
| `/api/v1/prospects` | GET | Paginated prospect list with filters |
| `/api/v1/prospects/:id` | GET | Prospect detail + drafts + replies |
| `/api/v1/drafts` | GET | Drafts with status filter |
| `/api/v1/drafts/:id/approve` | POST | Approve draft |
| `/api/v1/drafts/:id/reject` | POST | Reject draft |
| `/api/v1/replies` | GET | Replies with sentiment filter |
| `/api/v1/replies/:id/handle` | POST | Execute reply action |
| `/api/v1/metrics` | GET | Current metrics (7d, 28d) |
| `/api/v1/jobs` | GET | Job queue status |
| `/api/v1/jobs/:id` | GET | Job detail + logs |
| `/api/v1/warmup` | GET | Warmup status |
| `/api/v1/config` | GET/PUT | Guardrail config (Tier limits) |
| `/ws/dashboard` | WS | Real-time updates |

### 5.3 Dashboard Views

#### 5.3.1 Overview (Default)
```
┌─────────────────────────────────────────────────────────────────────────────┐
│  OUTREACH AGENT SYSTEM — toolbox24.org                    [●] Live  [⚙] Config │
├─────────────────────────────────────────────────────────────────────────────┤
│  METRICS (7d)    │  QUEUE STATUS           │  RECENT ACTIVITY                │
│  ─────────────   │  ──────────────         │  ────────────────               │
│  📧 Drafts: 47   │  🟢 libguide_pipeline   │  10:23 Draft #124 approved      │
│  📤 Sent: 12     │     (completed 10:20)   │  10:15 Reply #89 → positive    │
│  💬 Replied: 3   │  🟡 inbox_triage        │  09:45 PR #234 deployed         │
│  🔗 Won: 2       │     (running...)        │  09:30 10 drafts created        │
│  📉 Bounce: 1.2% │  ⏳ weekly_report       │  02:00 LibGuide pipeline done   │
│  🚫 Opt-outs: 1  │     (scheduled 10:00)   │                                 │
│                  │                         │  [View All →]                   │
├─────────────────────────────────────────────────────────────────────────────┤
│  ACTIONS REQUIRED                                                          │
│  ──────────────────                                                        │
│  ⚠  3 drafts awaiting approval (oldest: 4h ago)        [Review Drafts]    │
│  ⚠  1 unhandled positive reply (link offer)            [Handle Reply]     │
│  ⚠  Warmup Week 2: cap 10/day, sent 8 today            [View Warmup]      │
└─────────────────────────────────────────────────────────────────────────────┘
```

#### 5.3.2 Prospects Table
- Columns: Domain, Contact, Source, Status, Target URL, Priority, Created, Actions
- Filters: Status, Source, Domain search, Date range
- Bulk actions: Export CSV, Create drafts, Suppress domain

#### 5.3.3 Drafts Review
- Side-by-side: Prospect context (left) ↔ Draft content (right)
- Buttons: Approve, Reject, Edit, Preview
- Shows: Step #, warmup eligibility, suppression check result

#### 5.3.4 Replies Triage
- Sentiment badges: 🟢 Positive, 🔴 Opt-out, 🟡 Feature Request, 🔵 Question
- One-click actions per sentiment type
- Feature requests → "Create PR" button (invokes programmatic-updater)

#### 5.3.5 Job Monitor
- Real-time log streaming for running jobs
- Retry button for failed jobs
- Schedule/cancel controls

#### 5.3.6 Warmup Tracker
- Visual phase indicator (Week 1/2/3+)
- Daily cap vs sent progress bar
- Bounce rate trend (14-day requirement)
- Domain diversity meter

#### 5.3.7 Config Panel (Owner Only)
- Tier 1/2/3 limits (editable)
- Sender domains management
- Telegram chat ID
- API key rotation

---

## 6. Scheduler & Cron Jobs

### 6.1 Scheduled Jobs (apscheduler, persisted in job_queue)

| Job | Schedule | Function | Tier |
|-----|----------|----------|------|
| `libguide_pipeline` | Daily 02:00 UTC | Run 2 queries, create ≤10 drafts | 1 |
| `inbox_triage` | Every 4h 09:00–21:00 IST | Fetch IMAP, classify replies | 1 |
| `weekly_report` | Monday 10:00 IST | Generate brief, send Telegram | 1 |
| `warmup_check` | Daily 00:05 UTC | Advance phase if criteria met | 1 |
| `metrics_snapshot` | Hourly | Record metrics to DB | 1 |
| `cleanup_old_drafts` | Daily 03:00 UTC | Archive drafts >30 days old | 1 |

### 6.2 Job Queue Processing

```python
# Worker process (run via systemd: oas-worker@1, oas-worker@2)
async def job_worker():
    while True:
        job = await db.fetchone("""
            SELECT * FROM job_queue 
            WHERE status='pending' AND scheduled_at <= NOW()
            ORDER BY priority DESC, scheduled_at ASC
            LIMIT 1 FOR UPDATE SKIP LOCKED
        """)
        if not job:
            await asyncio.sleep(5)
            continue
        
        await db.execute("UPDATE job_queue SET status='running', started_at=NOW() WHERE id=?", job.id)
        try:
            result = await execute_job(job.job_type, job.payload_json)
            await db.execute("""
                UPDATE job_queue SET status='completed', completed_at=NOW(), result_json=?
                WHERE id=?
            """, json.dumps(result), job.id)
            await audit_log("job_completed", "job", job.id, {"result": result})
        except Exception as e:
            await handle_job_failure(job, e)
```

---

## 7. Integration Points

### 7.1 toolbox24-outreach-engine Skill
- **Invocation:** `libguide_pipeline_run` MCP tool → calls `/home/hermes/toolbox24-ops/scripts/libguide_pipeline.py`
- **Draft Output:** Skill writes JSON to `/home/hermes/toolbox24-ops/drafts/outreach-$(date +%F).json` → OAS imports to `drafts` table
- **Reply Triage:** Skill logic embedded in `inbox_triage` job → writes to `replies` table
- **Programmatic Updates:** `reply_handle` with `invoke_updater` → calls `deploy_pr_create` MCP tool

### 7.2 toolbox24-programmatic-updater Skill
- **Trigger:** Partner feature requests from replies, or SEO optimizations from GSC
- **Flow:** `deploy_pr_create` MCP tool → creates feature branch → validates → pushes PR → notifies owner
- **Deploy:** Tier 2+ only (owner approval required in Phase 1)

### 7.3 toolbox24-executive-reporting Skill
- **Trigger:** `weekly_report_generate` MCP tool (cron + manual)
- **Output:** Markdown to `~/toolbox24-ops/reports/` + Telegram delivery
- **Data Sources:** `outreach.db` + `seo_metrics.db` + GitHub PRs + changelog

### 7.4 Telegram Bot Commands

| Command | Description | Permission |
|---------|-------------|------------|
| `/status` | Current metrics + queue | Owner |
| `/drafts` | List pending drafts | Owner |
| `/approve <draft_id>` | Approve draft | Owner |
| `/reject <draft_id> <reason>` | Reject draft | Owner |
| `/reply <reply_id> <action>` | Handle reply | Owner |
| `/jobs` | Active jobs | Owner |
| `/warmup` | Warmup phase + caps | Owner |
| `/report` | Generate weekly report now | Owner |
| `/pause` | Pause all outbound | Owner |
| `/resume` | Resume outbound | Owner |
| `/config` | Show current guardrails | Owner |

### 7.5 External Systems

| System | Integration | Auth |
|--------|-------------|------|
| **MariaDB (tool)** | Read `tools_registry` for target URLs, write `tools_content_custom` for partner features | `toolbox24` user |
| **Redis** | Cache FPC keys for cache_purge jobs, rate limiting | Local |
| **Nginx** | Log parsing for 5xx alerts (via toolbox24-executive-reporting) | File read |
| **GitHub** | PR creation via `gh` CLI, webhook for deploy status | `gh` auth |
| **Email Provider** | SMTP send (SendGrid/SES/MSG91) — **Phase 2 only** | API key |
| **Ahrefs/SEMrush** | Backlink verification, keyword data — **Phase 2** | API key |

---

## 8. Security & Guardrails

### 8.1 Authentication & Authorization

```python
# API Key hierarchy
MASTER_API_KEY      # /home/hermes/.oas/master_key — full access, rotates quarterly
AGENT_API_KEY       # /home/hermes/.oas/agent_key — Hermes/Claude/Codex, Tier 1 only
DASHBOARD_API_KEY   # /home/hermes/.oas/dashboard_key — Dashboard backend, read + approve
TELEGRAM_BOT_TOKEN  # /home/hermes/.oas/telegram_token — Bot commands
```

### 8.2 Tier Enforcement (Code-Level)

```python
TIER_LIMITS = {
    "tier1": {
        "max_drafts_per_day": 10,
        "max_pages_per_pr": 250,
        "max_outreach_per_day": 5,      # Week 1, scales with warmup
        "require_approval": ["send_email", "deploy_pr", "nginx_change", "redis_flush"],
        "allowed_sender_domains": ["toolbox24.me"],
        "forbidden": ["buy_links", "scrape", "cold_email_primary_domain"]
    },
    "tier2": {
        "max_drafts_per_day": 50,
        "max_pages_per_pr": 5000,
        "max_outreach_per_day": 30,
        "require_approval": ["deploy_pr", "nginx_change", "redis_flush", "new_tool_category"],
        "allowed_sender_domains": ["toolbox24.me", "toolbox24.org"],
    },
    "tier3": {
        "forbidden": ["buy_links", "PBN", "scrape_spam", "expose_secrets", "ignore_optouts", "force_push_main"]
    }
}

def enforce_tier(action: str, tier: str = "tier1"):
    limits = TIER_LIMITS[tier]
    if action in limits.get("forbidden", []):
        raise PermissionError(f"{action} forbidden in {tier}")
    if action in limits.get("require_approval", []):
        if not has_owner_approval(action):
            raise PermissionError(f"{action} requires owner approval")
```

### 8.3 Data Protection

- **PII:** Only contact emails/names stored; encrypted at rest (SQLCipher or `cryptography.fernet`)
- **Secrets:** Never in code — all via env files (`/home/hermes/.oas/.env`) with `chmod 600`
- **Audit:** Every state change logged to `audit_log` with actor, timestamp, diff
- **Retention:** Drafts 30 days, replies 1 year, audit log 2 years, metrics forever

---

## 9. Deployment & Operations

### 9.1 Directory Structure

```
/home/hermes/toolbox24-ops/
├── outreach-agent-os/
│   ├── OAS.md                    # This file
│   ├── src/
│   │   ├── oas/
│   │   │   ├── __init__.py
│   │   │   ├── main.py           # FastAPI + MCP server entry
│   │   │   ├── mcp_server.py     # MCP protocol implementation
│   │   │   ├── dashboard.py      # FastAPI routes + WebSocket
│   │   │   ├── scheduler.py      # apscheduler jobs
│   │   │   ├── worker.py         # Job queue processor
│   │   │   ├── telegram_bot.py   # Bot commands
│   │   │   ├── db.py             # Database layer (SQLite + MariaDB)
│   │   │   ├── models.py         # Pydantic models
│   │   │   ├── auth.py           # API keys, JWT
│   │   │   ├── guardrails.py     # Tier enforcement
│   │   │   ├── skills/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── outreach_engine.py
│   │   │   │   ├── programmatic_updater.py
│   │   │   │   └── executive_reporting.py
│   │   │   └── utils/
│   │   │       ├── email.py      # SMTP send (Phase 2)
│   │   │       ├── imap.py       # Inbox fetch
│   │   │       └── web_search.py # LibGuide queries
│   │   └── dashboard/
│   │       ├── index.html
│   │       ├── app.js
│   │       └── style.css
│   ├── tests/
│   ├── requirements.txt
│   ├── pyproject.toml
│   └── Dockerfile
├── drafts/                       # Skill output (JSON)
├── reports/                      # Weekly briefs
├── logs/
│   ├── oas.log
│   ├── worker.log
│   └── scheduler.log
├── outreach.db                   # SQLite ops DB
├── seo_metrics.db                # GSC/GA4 metrics
└── .oas/
    ├── master_key
    ├── agent_key
    ├── dashboard_key
    ├── telegram_token
    └── .env
```

### 9.2 Systemd Services

```ini
# /etc/systemd/system/oas-api.service
[Unit]
Description=OAS API + MCP Server
After=network.target redis.service mariadb.service

[Service]
Type=simple
User=hermes
WorkingDirectory=/home/hermes/toolbox24-ops/outreach-agent-os
Environment=PYTHONPATH=/home/hermes/toolbox24-ops/outreach-agent-os/src
ExecStart=/home/hermes/.local/bin/uv run python -m oas.main
Restart=on-failure
RestartSec=5
StandardOutput=append:/home/hermes/toolbox24-ops/logs/oas.log
StandardError=append:/home/hermes/toolbox24-ops/logs/oas.log

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/oas-worker@.service
[Unit]
Description=OAS Job Worker %i
After=network.target redis.service

[Service]
Type=simple
User=hermes
WorkingDirectory=/home/hermes/toolbox24-ops/outreach-agent-os
Environment=PYTHONPATH=/home/hermes/toolbox24-ops/outreach-agent-os/src
ExecStart=/home/hermes/.local/bin/uv run python -m oas.worker
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/oas-scheduler.service
[Unit]
Description=OAS Scheduler
After=network.target redis.service

[Service]
Type=simple
User=hermes
WorkingDirectory=/home/hermes/toolbox24-ops/outreach-agent-os
Environment=PYTHONPATH=/home/hermes/toolbox24-ops/outreach-agent-os/src
ExecStart=/home/hermes/.local/bin/uv run python -m oas.scheduler
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/oas-telegram.service
[Unit]
Description=OAS Telegram Bot
After=network.target

[Service]
Type=simple
User=hermes
WorkingDirectory=/home/hermes/toolbox24-ops/outreach-agent-os
Environment=PYTHONPATH=/home/hermes/toolbox24-ops/outreach-agent-os/src
ExecStart=/home/hermes/.local/bin/uv run python -m oas.telegram_bot
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

### 9.3 Nginx Reverse Proxy (Dashboard)

```nginx
# /etc/nginx/sites-available/oas-dashboard
server {
    listen 80;
    server_name oas.toolbox24.org;  # or localhost for dev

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
    }
}
```

### 9.4 Health Checks

```python
# GET /health
{
    "status": "healthy",
    "version": "1.0.0",
    "components": {
        "db_sqlite": "ok",
        "db_mariadb": "ok",
        "redis": "ok",
        "scheduler": "running",
        "workers": 2,
        "telegram": "connected"
    },
    "metrics": {
        "pending_drafts": 3,
        "unhandled_replies": 1,
        "active_jobs": 1,
        "warmup_phase": "week_2"
    }
}
```

---

## 10. Implementation Phases

### Phase 1 (Week 1-2): Core + Dashboard + MCP
- [ ] SQLite schema + migrations
- [ ] FastAPI + MCP server (stdio + HTTP)
- [ ] Dashboard with Overview, Prospects, Drafts, Replies, Jobs
- [ ] Telegram bot with basic commands
- [ ] Scheduler with libguide_pipeline, inbox_triage, weekly_report
- [ ] Worker pool (2 processes)
- [ ] Tier 1 guardrails enforcement
- [ ] Integration with existing `libguide_pipeline.py`
- [ ] Unit tests for all MCP tools

### Phase 2 (Week 3-4): Email + Warmup + Advanced
- [ ] SMTP send integration (SendGrid/SES)
- [ ] Warmup tracker with auto-phase-advance
- [ ] MX/Deliverability pre-checks
- [ ] Domain dedup enforcement (90-day)
- [ ] Bounce/webhook handling
- [ ] Dashboard: Warmup view, Config panel
- [ ] `deploy_pr_create` MCP tool → programmatic-updater
- [ ] Reply → PR automation for feature requests

### Phase 3 (Week 5-6): Observability + Scale
- [ ] Metrics snapshots + historical trends
- [ ] Alert digests (5xx, indexation, bounce, hot leads)
- [ ] Crawl budget monitoring integration
- [ ] Backlink verification (Ahrefs API)
- [ ] Multi-agent MCP support (Hermes + Claude + Codex concurrent)
- [ ] Load testing (100 drafts/day)
- [ ] Disaster recovery: backup/restore, failover

### Phase 4 (Ongoing): Optimization
- [ ] ML-based prospect scoring
- [ ] A/B testing for templates
- [ ] Auto-reply drafting for common questions
- [ ] Competitor backlink gap analysis
- [ ] Internationalization (.edu → .ac.uk, .edu.au, etc.)

---

## 11. Configuration Reference

### 11.1 Environment Variables (`.env`)

```bash
# Core
OAS_ENV=production
OAS_API_KEY=sk-oas-...           # Master key
OAS_AGENT_KEY=sk-oas-agent-...   # For Hermes/Claude
OAS_DASHBOARD_KEY=sk-oas-dash-...
OAS_JWT_SECRET=...               # 64-char random

# Database
OAS_SQLITE_PATH=/home/hermes/toolbox24-ops/outreach.db
OAS_MARIADB_HOST=localhost
OAS_MARIADB_PORT=3306
OAS_MARIADB_DATABASE=tool
OAS_MARIADB_USER=toolbox24
OAS_MARIADB_PASSWORD=toolbox24_secure_pass

# Redis
OAS_REDIS_URL=redis://localhost:6379/1

# Telegram
OAS_TELEGRAM_BOT_TOKEN=...
OAS_TELEGRAM_CHAT_ID=7034128861
OAS_TELEGRAM_ALLOWED_USERS=7034128861

# Email (Phase 2)
OAS_SMTP_HOST=smtp.sendgrid.net
OAS_SMTP_PORT=587
OAS_SMTP_USER=apikey
OAS_SMTP_PASSWORD=...
OAS_SENDER_DOMAINS=toolbox24.me,toolbox24.org
OAS_PRIMARY_DOMAIN=toolbox24.org

# GitHub
OAS_GITHUB_TOKEN=ghp_...
OAS_GITHUB_REPO=xhashanu/toolbox24

# Monitoring
OAS_SENTRY_DSN=...               # Optional
OAS_LOG_LEVEL=INFO

# MCP
OAS_MCP_HTTP_PORT=8765
OAS_MCP_SSE_PATH=/mcp/sse
OAS_DASHBOARD_PORT=8766
```

### 11.2 Guardrails Config (Editable via Dashboard)

```yaml
# /home/hermes/toolbox24-ops/outreach-agent-os/config/guardrails.yaml
tier1:
  max_drafts_per_day: 10
  max_pages_per_pr: 250
  warmup:
    week_1: { daily_cap: 5, sender_domain: "toolbox24.me" }
    week_2: { daily_cap: 10, sender_domain: "toolbox24.me" }
    week_3_plus: 
      daily_cap: 25
      sender_domain: "toolbox24.me"
      requires: "bounce_rate < 3% for 14 consecutive days"
  domain_dedup_days: 90
  suppression_check: true
  mx_check: true
  require_approval_for_send: true

tier2:
  max_drafts_per_day: 50
  max_pages_per_pr: 5000
  max_outreach_per_day: 30
  require_approval_for_send: false  # After warmup graduation
  require_approval_for_deploy: true

tier3_forbidden:
  - buy_links
  - pbn
  - scrape_spam
  - expose_secrets
  - ignore_optouts
  - force_push_main
```

---

## 12. API Examples

### 12.1 MCP Tool Call (Hermes Agent)

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "libguide_pipeline_run",
    "arguments": {
      "queries_to_process": 2,
      "max_drafts": 10
    }
  }
}
```

**Response:**
```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "queries_processed": 2,
    "prospects_found": 47,
    "prospects_new": 12,
    "drafts_created": 8,
    "draft_ids": [124, 125, 126, 127, 128, 129, 130, 131],
    "saved_to": "/home/hermes/toolbox24-ops/drafts/outreach-2026-12-06.json",
    "duration_seconds": 47.3
  }
}
```

### 12.2 Dashboard WebSocket Event

```json
{
  "type": "job_completed",
  "timestamp": "2026-12-06T10:20:15Z",
  "payload": {
    "job_id": 45,
    "job_type": "libguide_pipeline",
    "status": "completed",
    "result": {
      "drafts_created": 8,
      "prospects_new": 12
    }
  }
}
```

### 12.3 Telegram Alert

```
🚨 ALERT — toolbox24.org
Type: hot_lead
Details: Reply from librarian@mit.edu — "Added your torque converter to our Physics LibGuide"
Prospect: mit.edu / librarian@mit.edu
Action: Logged win, updating MEMORY.md
Link: /api/v1/replies/89
```

---

## 13. Testing Strategy

### 13.1 Unit Tests (pytest)

```python
# tests/test_mcp_tools.py
async def test_prospect_search_filters():
    # Create test prospects
    # Call prospect_search with various filters
    # Assert correct results

async def test_draft_creation_personalization():
    # Create prospect with broken link
    # Call draft_create
    # Assert body contains exact broken URL, target URL, page section

async def test_guardrails_enforcement():
    # Attempt send in Tier 1 without approval
    # Assert PermissionError
    # Attempt >250 pages in PR
    # Assert PermissionError
```

### 13.2 Integration Tests

```python
# tests/test_integration.py
async def test_full_daily_cycle():
    # Run libguide_pipeline_run
    # Verify drafts in DB
    # Call draft_approve (owner)
    # Call outreach_send (dry_run=true)
    # Verify emails_sent records

async def test_reply_triage_flow():
    # Inject test email via IMAP mock
    # Run inbox_triage
    # Verify reply classified correctly
    # Call reply_handle with log_win
    # Verify prospect status → won
```

### 13.3 Load Test

```bash
# 100 drafts creation
for i in {1..100}; do
  curl -X POST http://localhost:8765/mcp/tools/call \
    -H "X-OAS-API-Key: $OAS_AGENT_KEY" \
    -d '{"name":"draft_create","arguments":{"prospect_id":1,"step_number":1}}' &
done
wait
```

---

## 14. Rollback & Disaster Recovery

| Scenario | Recovery Procedure |
|----------|-------------------|
| **Bad deploy** | `git revert <commit> && systemctl reload oas-api` |
| **DB corruption** | Restore `/home/hermes/toolbox24-ops/outreach.db` from daily backup (cron 03:00) |
| **Redis OOM** | `redis-cli FLUSHDB` (ops DB only) + restart workers |
| **Email provider down** | Pause outbound via `/pause` Telegram, resume when restored |
| **Telegram bot blocked** | Rotate token in `.env`, restart `oas-telegram` service |
| **MCP server crash** | systemd auto-restart (5s), check logs at `/logs/oas.log` |

**Backup Cron (add to crontab):**
```bash
0 3 * * * /home/hermes/.local/bin/uv run python -c "
import sqlite3, shutil, datetime
src = '/home/hermes/toolbox24-ops/outreach.db'
dst = f'/home/hermes/toolbox24-ops/backups/outreach-{datetime.date.today()}.db'
shutil.copy2(src, dst)
# Keep 30 days
import glob, os
for f in sorted(glob.glob('/home/hermes/toolbox24-ops/backups/outreach-*.db'))[:-30]:
    os.remove(f)
"
```

---

## 15. Success Metrics (KPIs)

| Metric | Target | Measurement |
|--------|--------|-------------|
| **Drafts/day (Tier 1)** | 10 | `metrics_snapshots` |
| **Reply rate** | >15% | `replies.count / emails_sent.count` |
| **Link win rate** | >5% | `sentiment=positive / emails_sent` |
| **Bounce rate** | <3% | `emails_sent.bounced.count / total` |
| **Opt-out rate** | <1% | `suppression_list.reason=opt_out / total` |
| **Warmup graduation** | Week 3 | `warmup_phase` auto-advance |
| **Pipeline uptime** | 99.9% | `job_queue.status=completed` |
| **Alert response** | <15 min | Telegram ack timestamp |
| **PR deploy time** | <30 min | `changelog` deploy timestamp |

---

## 16. Appendix: Skill Integration Patterns

### 16.1 outreach_engine.py Wrapper

```python
# src/oas/skills/outreach_engine.py
from pathlib import Path
import subprocess
import json

class OutreachEngineSkill:
    def __init__(self, ops_dir: Path):
        self.ops_dir = ops_dir
        self.script = ops_dir / "scripts" / "libguide_pipeline.py"
        self.drafts_dir = ops_dir / "drafts"
    
    async def run_pipeline(self, queries: int = 2, max_drafts: int = 10) -> dict:
        # Set env for script
        env = {
            **os.environ,
            "OAS_DB_PATH": str(self.ops_dir / "outreach.db"),
            "MAX_DRAFTS": str(max_drafts),
            "QUERIES_TO_PROCESS": str(queries)
        }
        result = subprocess.run(
            ["python", str(self.script)],
            capture_output=True, text=True, env=env, timeout=300
        )
        if result.returncode != 0:
            raise RuntimeError(f"Pipeline failed: {result.stderr}")
        
        # Import drafts JSON to DB
        draft_files = sorted(self.drafts_dir.glob("outreach-*.json"))
        if draft_files:
            latest = draft_files[-1]
            with open(latest) as f:
                drafts = json.load(f)
            # Insert to drafts table...
            return {"drafts_created": len(drafts), "draft_ids": [...]}
        return {"drafts_created": 0}
```

### 16.2 programmatic_updater.py Wrapper

```python
# src/oas/skills/programmatic_updater.py
class ProgrammaticUpdaterSkill:
    async def create_pr(self, title: str, description: str, branch: str, 
                       affected_urls: list, change_type: str) -> dict:
        # 1. Validate suggestion (search intent, anti-cannibalization, ISO accuracy)
        # 2. Create feature branch
        # 3. Apply changes (delegate to subprocess or direct Python)
        # 4. Run validation suite (syntax, HTTP, schema, CWV)
        # 5. Push branch, create PR via gh CLI
        # 6. Return PR URL + diff path
        pass
```

---

## 17. Next Steps for Implementation

1. **Initialize repo structure** at `/home/hermes/toolbox24-ops/outreach-agent-os/`
2. **Create `pyproject.toml`** with dependencies: `fastapi`, `uvicorn`, `mcp`, `apscheduler`, `redis`, `aiosqlite`, `python-telegram-bot`, `httpx`, `pydantic`, `pyyaml`, `sqlalchemy`
3. **Implement `db.py`** with SQLAlchemy async + SQLite/MariaDB engines
4. **Build `mcp_server.py`** exposing all 18 tools + resources + prompts
5. **Build `dashboard.py`** with all 6 views + WebSocket
6. **Wire scheduler + worker** with job_queue table
7. **Deploy systemd services** + Nginx config
8. **Run integration tests** against staging data
9. **Configure Telegram bot** + test commands
10. **Phase 1 go-live** with owner approval gate on all sends

---

**Document Status:** Ready for implementation  
**Reviewers:** Ashanul (Owner)  
**Next Review:** Post-Phase 1 deployment  
**Location:** `/home/hermes/toolbox24-ops/outreach-agent-os/OAS.md`