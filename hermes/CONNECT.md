# Connecting Hermes Agent to OAS v2.0

This guide explains how **Hermes Agent** connects to, authenticates with, verifies, and operates **Outreach Agent System (OAS) v2.0** over **MCP** (`mcp 2.3.0`).

> **Security Note:** Never commit or prompt-embed raw keys, Google OAuth secrets, or `.env` contents. Read `OAS_AGENT_KEY` only from the local runtime environment or untracked config.

---

## 1. Quick Connection Summary

| Setting | Local Dev Default | Production Notes |
| --- | --- | --- |
| **Primary Transport (Streamable HTTP)** | `http://127.0.0.1:8765/mcp` | Bind behind TLS reverse proxy or WireGuard/SSH tunnel |
| **SSE Transport (Legacy MCP clients)** | `http://127.0.0.1:8765/sse` (`POST /messages/`) | Served by the same `oas mcp --transport http` process |
| **Stdio Transport (Local subprocess)** | `oas mcp --transport stdio` | Windows `.venv`: `c:\xampp\htdocs\oas\.venv\Scripts\oas.exe mcp --transport stdio` |
| **Auth Header** | `Authorization: Bearer ${OAS_AGENT_KEY}` | Alternative headers accepted: `X-OAS-API-Key` or `X-API-Key` |
| **Required HTTP `Accept` Header** | `Accept: application/json, text/event-stream` | Required by MCP Streamable HTTP (`POST /mcp`) |
| **Role & Scope Granted** | Role: `agent` (`agent:mcp`, `prospects:write`, `drafts:create`, `jobs:enqueue`) | Cannot approve drafts, send standalone manual emails, or read Vault tokens |

---

## 2. Prerequisites on the OAS Host

Before Hermes connects, ensure OAS is migrated and the MCP server is running:

```bash
# Run from the OAS repository root
oas db upgrade
oas mcp --transport http --host 127.0.0.1 --port 8765
```

Or on Windows inside `.venv`:

```powershell
.\.venv\Scripts\oas.exe db upgrade
.\.venv\Scripts\oas.exe mcp --transport http --host 127.0.0.1 --port 8765
```

*(Ensure background workers are also running via `oas dev` in local development or `oas worker --concurrency 4` in production so enqueued jobs execute.)*

---

## 3. Hermes Client Configuration Templates

Pick **one** transport below depending on how your Hermes Agent runtime connects to MCP servers.

### Option A — Streamable HTTP *(Recommended when OAS runs continuously)*

```yaml
mcp_servers:
  oas:
    transport: streamable_http
    url: http://127.0.0.1:8765/mcp
    headers:
      Authorization: "Bearer ${OAS_AGENT_KEY}"
      Accept: "application/json, text/event-stream"
```

### Option B — SSE Fallback *(For MCP clients expecting `/sse` + `/messages/`)*

```yaml
mcp_servers:
  oas:
    transport: sse
    url: http://127.0.0.1:8765/sse
    headers:
      Authorization: "Bearer ${OAS_AGENT_KEY}"
```

### Option C — Local Stdio Subprocess *(No HTTP port needed on same host)*

Linux / macOS (`uv` or active venv):

```json
{
  "mcpServers": {
    "oas": {
      "command": "oas",
      "args": ["mcp", "--transport", "stdio"],
      "cwd": "/path/to/oas",
      "env": {
        "OAS_DATABASE_URL": "sqlite+aiosqlite:///./data/oas.db"
      }
    }
  }
}
```

Windows PowerShell / `.venv`:

```json
{
  "mcpServers": {
    "oas": {
      "command": "c:\\xampp\\htdocs\\oas\\.venv\\Scripts\\oas.exe",
      "args": ["mcp", "--transport", "stdio"],
      "cwd": "c:\\xampp\\htdocs\\oas"
    }
  }
}
```

*(Note: `stdio` runs directly inside the OAS environment and loads settings/keys from `.env` cleanly without HTTP middleware, while Streamable HTTP verifies `OAS_AGENT_KEY` via `MCPAuthMiddleware` on every request.)*

---

## 4. Step-by-Step Self-Verification Sequence

Once connected, Hermes should perform this 3-step handshake check:

### Step 1 — Verify HTTP Auth & MCP Initialize (`POST /mcp`)

```bash
curl -sS -X POST http://127.0.0.1:8765/mcp \
  -H "Authorization: Bearer ${OAS_AGENT_KEY}" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
      "protocolVersion": "2025-03-26",
      "capabilities": {},
      "clientInfo": {"name": "hermes-agent", "version": "1.0"}
    }
  }'
```

Expected: HTTP `200` returning `serverInfo` (`"name": "oas"`) and an `Mcp-Session-Id` response header for subsequent JSON-RPC requests in the session.

*(If `OAS_AGENT_KEY` is missing or invalid, OAS returns HTTP `401` with `{"jsonrpc":"2.0","error":{"code":-32001,"message":"Unauthorized MCP client"}}`.)*

### Step 2 — Check System & Workspace Readiness
Call MCP tool **`system_status()`** and **`workspace_accounts_list()`**:
- Confirm `status == "ready"` and `components.primary_db == "ok"`.
- Confirm `components.active_workers >= 1` before expecting async jobs (`discovery_enqueue`, `outreach_send_approved`) to run.
- Confirm connected accounts show `status == "active"`, and inspect each account's `label` and `account_role` (`outreach`, `workspace_ops`, or `both`) before calling Workspace or Outreach tools.

### Step 3 — Read Guardrail Configuration & Suppression Rules
Read resource **`oas://config/guardrails`** to inspect current `outbound_paused`, `autonomy_tier`, `daily_draft_cap`, `domain_cooldown_days`, `bounce_rate_breaker_pct`, and `min_send_gap_seconds` / `max_send_gap_seconds`.

---

## 5. Authentication Boundary & Security Rules

Hermes connects using `OAS_AGENT_KEY` (never `OAS_API_KEY` or `OAS_DASHBOARD_KEY`). Enforced inside `AuthService` and `GuardrailPolicyEngine`:

1. **No Self-Approval:** There is **no** `drafts_approve` MCP tool. Hermes authors drafts with `drafts_create`; only the human owner can approve/reject via the Dashboard or Telegram (`OAS_DASHBOARD_KEY` / owner Telegram ID).
2. **No Dashboard Login or Config Override:** `OAS_AGENT_KEY` is rejected (`403`) on `/api/v1/auth/login`, `/api/v1/config`, `/api/v1/control/pause`, `/api/v1/control/resume`, `/api/v1/drafts/{id}/approve`, and `/api/v1/workspaces/{id}/messages/send`.
3. **Google Workspace Credential Isolation:** OAS stores all OAuth refresh tokens and DwD Service Account JSON encrypted in `workspace_accounts` (`OAS_VAULT_KEY`). Hermes passes `account_label` to OAS tools and never handles tokens directly.
4. **Role-Gated Google Workspace Access (`account_role`):**
   - `outreach`: Holds `gmail.send`, `gmail.readonly`, `gmail.modify`. Can send outreach (`outreach_send_approved`) and sync inbox (`workspace_inbox_sync`), **cannot** call Drive/Calendar/Sheets/GA4/GSC tools.
   - `workspace_ops`: Holds `gmail.readonly`, `drive.readonly`, `calendar.events`, `spreadsheets`, `analytics.readonly`, `webmasters.readonly`. Can run Analytics/GSC ingestion, Calendar/Sheets Workspace sync, and read-only Workspace context tools; **blocked** from `outreach_send_approved`.
   - `both`: Eligible for both outreach and Workspace Ops tools.

---

## 6. Available MCP Tools, Resources & Prompts

### 68 MCP Tools

#### Scheduled Cron & Funnel Tools *(Pass `idempotency_key` on recurring runs)*
| Tool | Key Arguments | Purpose |
| --- | --- | --- |
| `workspace_inbox_sync` | `account_label`, `idempotency_key?` | Incremental Gmail `history.list` sync + auto-opt-out & DSN hard-bounce suppression |
| `outreach_send_approved` | `account_label="auto"`, `limit=5`, `idempotency_key?` | Enqueues staggered `90–180s` `send_email` jobs for owner-approved drafts within 24h warmup caps (`auto` rotates across active `outreach` accounts by MX affinity, bounce rate, and capacity) |
| `discovery_enqueue` | `query_ids?`, `max_queries=3`, `idempotency_key?` | Queues async SSRF-safe broken-link crawling & MX qualification |
| `metrics_snapshot_run` | `idempotency_key?` | Records current funnel + site catalog snapshot and evaluates phase-scoped warmup graduation |
| `drafts_prepare_followup_candidates` | `limit=25` | Lists contacted prospects eligible for step-2/3 follow-ups |
| `drafts_followup_batch` | `limit=25`, `template_variant="auto"` | Automatically drafts eligible Step 2/3 follow-ups within `daily_draft_cap` (`auto` rotates copy variants) |
| `reporting_generate_weekly` | *(none)* | Generates structured + Markdown weekly growth report |
| `weekly_report_generate` | *(none)* | v1 alias for `reporting_generate_weekly` |

#### CRM, Drafting, Replies, Suppression & Queue Tools
| Tool | Key Arguments | Purpose |
| --- | --- | --- |
| `prospects_list` | `status="all"`, `domain?`, `search?`, `limit=50`, `offset=0` | Search/filter outreach prospects (`prospect_search` alias also available) |
| `prospects_create` | `target_url`, `contact_email?`, `contact_name?`, `broken_url?`, `page_section?`, `anchor_text?`, `suggested_tool_url?`, `notes?` | Create a prospect manually (enforces suppression check) |
| `prospects_verify_batch` | `limit=50`, `prospect_ids?`, `force=false` | Run Sellbird 4-tier email verification waterfall on unverified prospects; auto-suppresses invalid |
| `discovery_scan_url_lychee` | `url`, `persist=true`, `require_converter_anchor=false`, `discovery_mode="broken_link"` | Fetch URL via SSRF-hardened `SafeHttpClient`, scan broken outbound links via `lychee`, extract & verify contacts |
| `discovery_run_mode` | `mode`, `target?`, `limit=10`, `persist=true` | Run expanded discovery (`brand_mention`, `competitor_resource`, or `topic_match` on target URL) |
| `drafts_list` | `status="pending"`, `limit=50` | List active outreach drafts |
| `drafts_create` | `prospect_id`, `step_number=1`, `sender_domain?`, `template_variant?`, `custom_subject?`, `custom_body?` | Create versioned pending draft for owner approval (checks daily cap, domain cooldown, suppression; supports `default`, `value_first`, `concise_nudge`, `auto`) |
| `replies_list` | `classification="all"`, `status="new"`, `limit=50` | List inbound replies |
| `reply_handle` | `reply_id`, `action` (`suppress` \| `log_win` \| `invoke_updater` \| `draft_human_reply` \| `ignore`), `notes?`, `operations?`, `branch_name?` | Triage a reply cleanly; `log_win` schedules `+3d/+14d/+30d` `link_verify` checks; `invoke_updater` runs dry-run synthesis/validation for owner PR approval |
| `suppression_check` | `email_or_domain` | Check email & parent domain chain before outreach |
| `suppression_add` | `value`, `reason="manual"`, `source_ref?` | Add email or domain to suppression list |
| `queries_list` | *(none)* | List configured discovery queries |
| `queries_add` | `query_text`, `category="broken_link"`, `priority=50`, `cadence_hours=168` | Add a discovery query |
| `jobs_enqueue` | `job_type`, `payload?`, `priority=50`, `scheduled_at?`, `idempotency_key?` | Enqueue an async background job |
| `jobs_status` | `job_id?`, `status="all"`, `limit=20` | Inspect specific job + logs or list queue |
| `system_status` | *(none)* | Check DB, Redis, catalog, workers, pause flag, and Workspace readiness |
| `warmup_status` | `account_label?` | Check rolling 24h quota usage & warmup phase |
| `warmup_evaluate` | `account_label?` | Evaluate phase-scoped warmup graduation across active `outreach`/`both` accounts |

#### Backlink Funnels & 3-Driver Browser Tools
| Tool | Key Arguments | Purpose |
| --- | --- | --- |
| `backlinks_action_preview` | `action_id` | Run `.env` LLM dry-run preview on a browser action (`pending_approval`/`needs_human`) |
| `backlinks_action_execute` | `action_id` | Execute an owner-approved action via `.env` LLM / GitHub PR / funnel handler |
| `browser_use_browse` | `queries_csv?`, `seed_urls_csv?`, `target_url?`, `task_prompt?`, `limit=10` | Run `.env` LLM discovery or single-page form inspection |
| `browser_session_open` | `url?`, `action_id?` | Open SSRF/domain-guarded CDP session using Hermes's own brain (zero extra LLM cost) |
| `browser_session_inspect` | `session_id`, `capture_screenshot=false` | Read page URL, title, `captcha_detected`, interactive form selectors, and text |
| `browser_session_act` | `session_id`, `action`, `selector?`, `value?`, `x?`, `y?`, `key?`, `url?`, `wait_seconds=1.0` | Execute `goto`/`fill`/`select`/`click`/`press`/`scroll`/`wait`; refuses CAPTCHA targets |
| `browser_session_fetch_otp` | `session_id`, `hint=""` | Poll scoped Gmail OTP or verification URL via `WorkspaceOtpBroker` |
| `browser_session_close` | `session_id`, `outcome="completed"`, `result_url?`, `needs_human_reason?`, `summary?`, `detected_fields?` | Persist cookies/screenshot, release browser lease, and update action within Tier 1 RBAC |

#### Programmatic Website Updater Tools
| Tool | Key Arguments | Purpose |
| --- | --- | --- |
| `updater_dry_run` | `plan_json` | Validate a `PatchPlan` JSON inside an isolated git worktree and return unified diff |
| `deploy_pr_create` | `plan_json` | Apply validated `PatchPlan` in an isolated git worktree and open a GitHub PR |

#### Google Workspace Read-Only Context Tools
| Tool | Required Scope / Role | Key Arguments |
| --- | --- | --- |
| `workspace_accounts_list` | *(any)* | *(none)* — lists connected accounts, roles, scopes, and 24h quotas (no secrets) |
| `workspace_gmail_read` | `gmail.readonly` (`outreach` / `workspace_ops` / `both`) | `account_label`, `thread_id` |
| `workspace_drive_search` | `drive.readonly` (`workspace_ops` / `both`) | `account_label`, `query`, `page_size=10` |
| `workspace_calendar_list` | `calendar.readonly` or `calendar.events` (`workspace_ops` / `both`) | `account_label`, `time_min?`, `time_max?`, `max_results=20` |
| `workspace_sheets_read` | `spreadsheets.readonly` or `spreadsheets` (`workspace_ops` / `both`) | `account_label`, `spreadsheet_id`, `range_a1` |

#### Growth OS Tools (GA4 + GSC + Goals + Bugs + PRs + Workspace Sync)
| Tool | Required Scope / Role | Key Arguments |
| --- | --- | --- |
| `analytics_sync` | `analytics.readonly`, `webmasters.readonly` (`workspace_ops` / `both`) | `days_back=5`, `inspect_limit=20`, `inspect_urls?`, `account_label?`, `idempotency_key?` |
| `seo_opportunities` | *(DB read)* | `min_impressions=300`, `max_ctr=0.025`, `pos_min=4`, `pos_max=18`, `filter_mode="all"`, `limit=50` |
| `seo_intel_status` | *(config/quota read)* | *(none)* |
| `seo_audit_run` | *(DB read/write + `SyncGuard` 24h)* | `url?`, `urls?`, `limit=5`, `check_internal_links=false`, `force=false` |
| `seo_audit_propose_pr` | *(Git worktree / GitHub PR)* | `audit_id`, `patch_operations?`, `create_root_ai_files=true`, `branch_name?`, `dry_run=true` |
| `goals_list` | *(DB read)* | `cadence="all"`, `status="all"`, `limit=50` |
| `goals_create` | *(DB write)* | `title`, `cadence="weekly"`, `goal_type="manual"`, `target_value=1`, `metric_key?`, `is_recurring=false` |
| `goals_update` | *(DB write)* | `goal_id`, `current_value?`, `target_value?`, `status?`, `title?`, `description?` |
| `goals_evaluate_and_rollover` | *(DB write; optional sync)* | `sync_workspace=false`, `idempotency_key?` |
| `bugs_list` | *(DB read)* | `source="all"`, `severity="all"`, `status="all"`, `limit=50` |
| `bugs_create` | *(DB write)* | `title`, `description`, `severity="medium"`, `source="hermes"`, `affected_url?`, `push_to_github=false` |
| `bugs_update` | *(DB write)* | `bug_id`, `status?`, `severity?`, `description?`, `linked_pr_id?` |
| `github_sync` | *(GitHub PAT)* | `labels?`, `idempotency_key?` |
| `prs_list` | *(DB read)* | `status="all"`, `source="all"`, `limit=50` |
| `workspace_sync_ops` | `calendar.events`, `spreadsheets` (`workspace_ops` / `both`) | `calendar=true`, `sheets=true`, `account_label?`, `idempotency_key?` |

### 8 MCP Resources
- `oas://prospects/new` — Qualified prospects ready for drafting
- `oas://drafts/pending` — Pending owner-approval drafts
- `oas://replies/unhandled` — New inbound replies needing triage
- `oas://metrics/current` — Rolling 7-day & 28-day outreach funnel KPIs
- `oas://warmup/status` — Workspace accounts & 24h warmup usage
- `oas://jobs/active` — Queued & running background jobs
- `oas://config/guardrails` — Live `RuntimeConfig` guardrails & pause state
- `oas://workspaces/accounts` — Registered Google Workspace accounts (metadata only)

### 4 MCP Workflow Prompts
- `daily_outreach_cycle(account_label="outreach-primary", max_drafts=10)`
- `reply_processing_workflow(account_label="outreach-primary")`
- `weekly_sprint_workflow()`
- `prospect_qualification(email_or_domain)`

---

## 7. Cron & Operational Loop Setup

Reference [hermes/cron.yaml](cron.yaml) and [hermes/AGENTS.md](AGENTS.md) for the default schedule, or run `oas hermes sync` to configure `~/.hermes/` automatically (`oas scheduler` provides an optional Redis-leader-locked fallback when Hermes is offline):
- Every 10 minutes: `workspace_inbox_sync` (with `idempotency_key`) -> triage non-opt-out/non-bounce human replies.
- Weekdays 09:00–18:00 (every 15 min): `outreach_send_approved(account_label=..., limit=5, idempotency_key=...)`.
- Daily: `discovery_enqueue` + `metrics_snapshot_run` + `drafts_prepare_followup_candidates`.
- Weekly (Monday 08:00): `reporting_generate_weekly`.

---

## 8. Error Handling & Troubleshooting

| Error / Code | Cause | Recommended Action for Hermes |
| --- | --- | --- |
| HTTP `401` / `-32001 Unauthorized MCP client` | Missing/wrong `OAS_AGENT_KEY`, or accidentally sent `OAS_DASHBOARD_KEY` | Verify `Authorization: Bearer ${OAS_AGENT_KEY}` matches `.env` |
| Missing `Accept` header error on `/mcp` | Streamable HTTP requires dual media types | Send `Accept: application/json, text/event-stream` |
| `[OUTBOUND_PAUSED]` | Global kill-switch or 7d bounce circuit breaker active | Stop sending; alert/wait for owner resume via Dashboard or Telegram |
| `[ACCOUNT_ROLE_FORBIDDEN]` | Attempted outreach send using a `workspace_ops` account | Switch to an `outreach` or `both` account label via `workspace_accounts_list` |
| `[MISSING_GOOGLE_SCOPE]` | Called Drive/Calendar/Sheets on an `outreach`-only account | Route the call to an account with `account_role` = `workspace_ops` or `both` |
| `[SUPPRESSED_TARGET]` | Recipient or parent domain is in `suppression_list` | Skip target permanently; do not retry |
| `[WARMUP_CAP_EXCEEDED]` | Rolling 24h cap reached on account | Wait for rolling 24h window to free capacity or rotate to another active `outreach` account |
| `active_workers: 0` in `system_status` | Worker daemon not running | Notify owner to start `oas worker` or `oas dev` before relying on queued jobs |
