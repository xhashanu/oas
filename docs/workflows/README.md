# Outreach Agent System (OAS v2.0 + Growth OS) — End-to-End Workflow Reference

This directory documents every operational workflow in `c:\xampp\htdocs\oas`, tracing:
1. **Initiation** — REST endpoints (`/api/v1/*`, public/health), MCP tools/resources/prompts (`:8765`), Telegram commands/callbacks, CLI (`oas`), `SchedulerRuntime`, and Hermes cron (`hermes/cron.yaml`).
2. **Pipeline Mechanics** — Exact service classes, state machines, `GuardrailPolicyEngine` evaluations, database transactions (`UoWFactory`), background `job_queue` workers, `outbox_events` fan-out, `SyncGuard` cooldowns, and failure/retry behavior.
3. **Dependencies** — Internal Python modules, SQLite/PostgreSQL tables, external APIs, Python packages, local OS binaries, `.env` (`Settings`) variables, and dynamic DB `RuntimeConfig` flags.
4. **What To Do Next** — Verified gaps, current local workspace state (inspected 2026-12-10), immediate unblocks, and production hardening steps.

---

## 1. Workflow Catalog

| # | Workflow | Document | Core Modules | Live Local State (2026-12-10) |
| :- | :--- | :--- | :--- | :--- |
| 01 | **Auth, RBAC, WebSockets & Dynamic Config** | [01-auth-rbac-and-config.md](./01-auth-rbac-and-config.md) | `AuthService`, `ConfigService`, `DynamicConfigStore`, `WebSocketManager` | Keys & JWT secret set; Redis empty (in-memory fallback active) |
| 02 | **Google Workspace OAuth, DwD & Token Health** | [02-workspace-oauth-and-token-health.md](./02-workspace-oauth-and-token-health.md) | `WorkspaceService`, `WorkspaceApiClient`, `VaultCrypto` | 1 active `oauth2_internal` account (`id=1`, `outreach-primary`, `week_1`, cap `10`) |
| 03 | **Prospect Discovery, Catalog Matching & Domain 360°** | [03-prospect-discovery-and-domain-360.md](./03-prospect-discovery-and-domain-360.md) | `DiscoveryService`, `DomainProspectService`, `SearchRouter`, `LycheeAdapter`, `StaticJsonCatalogAdapter` | `target_domains`: 18, `query_queue`: 0 (not seeded), `prospects`: 0; `lychee` not on PATH (`SafeHttpClient` fallback) |
| 04 | **4-Tier Email Verification, Suppression & RFC 8058 Opt-Out** | [04-email-verification-and-suppression.md](./04-email-verification-and-suppression.md) | `EmailVerificationService`, `EmailVerifier`, `SuppressionService` | Tier 2 API keys empty; `OAS_VERIFY_REQUIRE_VERIFIED_TO_SEND=true`; `OAS_UNSUBSCRIBE_EMAIL` empty |
| 05 | **Draft Generation, Quality Linting & Approvals** | [05-draft-generation-linting-and-approvals.md](./05-draft-generation-linting-and-approvals.md) | `DraftService`, `lint_draft_content`, `GuardrailPolicyEngine` | `drafts`: 0; Telegram bot token empty (UI/API approvals active) |
| 06 | **Outbound Send Engine & Warmup Graduation** | [06-outreach-send-and-warmup-graduation.md](./06-outreach-send-and-warmup-graduation.md) | `OutreachService`, `WorkerRuntime` (`send_email`, `warmup_evaluate`) | `emails_sent`: 0; `week_1` cap `10`/day; gated on Hermes cron or manual trigger |
| 07 | **Inbox Delta Sync, DSN/OOO Triage & Updater PRs** | [07-inbox-sync-and-reply-triage.md](./07-inbox-sync-and-reply-triage.md) | `InboxService`, `UpdaterService`, `GitUpdaterAdapter`, `parse_dsn_bounce` | `replies`: 2; `OAS_REPO_PATH` & `OAS_GITHUB_*` set; `php` not on PATH locally |
| 08 | **11-Funnel Backlink Studio, Brand Kit & Portal Vault** | [08-multi-funnel-backlinks-and-brand-kit.md](./08-multi-funnel-backlinks-and-brand-kit.md) | `BacklinkFunnelService`, `CredentialService` | `backlink_actions`: 18, `portal_credentials`: 0; browser automation flags enabled |
| 09 | **3-Driver Browser Automation, Live Handoff & Proxy Relay** | [09-browser-automation-live-handoff-and-proxy.md](./09-browser-automation-live-handoff-and-proxy.md) | `BrowserUseAdapter`, `HermesBrowserDriver`, `SharedBrowserService`, `BrowserProxyRelay`, `WorkspaceOtpBroker` | `browser_use`/`playwright`/`cdp_use` installed; Chromium via harness/Playwright (`chromium` not on PATH); `OAS_BROWSER_RELAY_TOKEN` empty |
| 10 | **SEO/GEO Audits, Sitemap Parity, Programmatic PRs & Lift** | [10-seo-audits-sitemap-parity-and-programmatic-pr.md](./10-seo-audits-sitemap-parity-and-programmatic-pr.md) | `SeoAuditService`, `SeoAuditor`, `SpaRenderer`, `PageSpeedClient`, `GitUpdaterAdapter` | `seo_audits`: 22, `codebase_prs`: 1; `OAS_PROD_DB_URL` & `OAS_PAGESPEED_API_KEY` empty |
| 11 | **Growth Analytics, Goals, GitHub Engineering & Workspace Sync** | [11-growth-analytics-goals-engineering-and-workspace-sync.md](./11-growth-analytics-goals-engineering-and-workspace-sync.md) | `AnalyticsService`, `GoalService`, `EngineeringService`, `WorkspaceSyncService`, `ReportingService` | `growth_goals`: 0, `bug_reports`: 3, `workspace_sync_bindings`: 0; GA4/GSC/Calendar/Sheet/DataForSEO `.env` vars empty |
| 12 | **Worker Queue, Outbox Relay, Scheduler, Hermes & CI/CD** | [12-runtime-jobs-scheduler-hermes-and-cicd.md](./12-runtime-jobs-scheduler-hermes-and-cicd.md) | `WorkerRuntime`, `SchedulerRuntime`, `hermes_sync`, `HealthService`, GitHub Actions + `deploy/` | `job_queue`: 23, `sync_state`: 14; `~/.hermes` synced with 15 cron jobs; Scheduler fallback covers 8 of 15 |

---

## 2. System Topology & End-to-End Architecture

```mermaid
flowchart LR
  subgraph Control["Control Plane (Initiators)"]
    UI["React + Astryx SPA"]
    API["FastAPI + WebSocket (:8766)"]
    MCP["FastMCP Server (:8765, 68 tools)"]
    HERMES["Hermes Agent (~/.hermes, 15 crons)"]
    TG["Telegram Admin Bot"]
    SCHED["SchedulerRuntime (8 fallback crons)"]
    PUB["Public RFC 8058 (/u/{token})"]
  end

  subgraph Core["Service & Domain Layer"]
    SVC["21 Services (Discovery, Verify, Draft, Outreach, Inbox, Backlinks, SEO, Growth, Workspace, Browser)"]
    POL["GuardrailPolicyEngine + DynamicConfigStore (system_config)"]
    GUARD["SyncGuard (cooldowns) + PolitenessLimiter + MxProbeLimiter"]
  end

  subgraph Persistence["Durable State & Execution Plane"]
    DB["SQLite / PostgreSQL (32 tables)"]
    JQ["job_queue (15 job_types, 30s leases, 60s reaper)"]
    WRK["WorkerRuntime"]
    OB["outbox_events (1s relay)"]
    BUS["Redis PubSub / In-Memory EventBus"]
    EXT["External APIs (Google Workspace, GA4/GSC, GitHub, LLMs, Search, Verifiers, Browser/CDP)"]
  end

  UI --> API
  HERMES --> MCP
  TG --> SVC
  API --> SVC
  MCP --> SVC
  SCHED --> JQ
  PUB --> SVC

  SVC --> POL
  SVC --> GUARD
  SVC --> DB
  SVC --> JQ
  JQ --> WRK --> SVC
  DB --> OB --> BUS
  BUS --> API
  BUS --> TG
  SVC --> EXT
```

---

## 3. Scheduler vs. Hermes Cron Coverage Gap

OAS operates two schedulers designed to avoid duplicate execution:
- **Hermes Cron (`hermes/cron.yaml`):** **15** scheduled jobs invoked via MCP (`:8765`). Authenticated MCP calls update `worker_heartbeats` (`worker_type="hermes"`).
- **OAS `SchedulerRuntime` (`src/oas/runtime/scheduler.py`):** Enqueues idempotent background jobs directly into `job_queue`, **standing down** automatically when a fresh Hermes heartbeat exists within `OAS_SCHEDULER_HERMES_GRACE_MINUTES` (`45` min default). However, `DEFAULT_FALLBACK_SPECS` only implements **8 of the 15** Hermes jobs:

| Schedule (`cron`) | Hermes Job ID (`hermes/cron.yaml`) | Hermes MCP Tool | OAS Fallback (`SchedulerRuntime`) |
| :--- | :--- | :--- | :--- |
| `*/10 * * * *` | `inbox_delta_sync` | `workspace_inbox_sync` | `inbox_sync` |
| `30 1 * * *` | `analytics_daily_sync` | `analytics_sync` | `analytics_sync` |
| `35 1 * * *` | `metrics_snapshot` | `metrics_snapshot_run` | `metrics_snapshot` |
| `45 1 * * *` | `github_daily_sync` | `github_sync` | **None (Hermes/Manual only)** |
| `50 1 * * *` | `goals_daily_evaluate_and_rollover` | `goals_evaluate_and_rollover` | `goals_evaluate` |
| `0 2 * * *` | `discovery_crawl` | `discovery_enqueue` | `discovery_run` |
| `0 2 * * *` | `workspace_ops_daily_mirror` | `workspace_sync_ops` | **None (Hermes/Manual only)** |
| `15 2 * * *` | `workspace_token_health_daily` | `workspace_token_health_check` | **None (Hermes/Manual only)** |
| `15 3 * * *` | `post_win_link_verify` | `jobs_enqueue` (`link_verify`) | `link_verify` |
| `30 3 * * 1` | `weekly_seo_opportunities_scan` | `seo_opportunities` | **None (Hermes/Manual only)** |
| `0 4 * * 1` | `weekly_seo_audit_batch` | `seo_audit_run` | `seo_audit_batch` |
| `0 8 * * 1` | `weekly_growth_brief` | `reporting_generate_weekly` | **None (Hermes/Manual only)** |
| `*/15 9-18 * * 1-5` | `outreach_send_approved_batch` | `outreach_send_approved` | **None (Hermes/Manual only)** |
| `0 9 * * 1-5` | `followup_candidates_check` | `drafts_followup_batch` | **None (Hermes/Manual only)** |
| `30 */6 * * *` | `backlinks_funnel_automation` | `backlinks_run_automation` | `backlink_run_automation` (if `funnel_auto_discover_enabled`) |

---

## 4. Environment & Dependency Readiness Matrix (Verified 2026-12-10)

### 4.1 Environment Configuration (`.env` vs `src/oas/config.py`)
- **Configured & Non-Empty in `.env`:**
  - Core & Security: `OAS_ENV`, `OAS_LOG_LEVEL`, `OAS_PUBLIC_BASE_URL`, `OAS_DATABASE_URL`, `OAS_CATALOG_JSON_PATH`, `OAS_API_KEY`, `OAS_AGENT_KEY`, `OAS_DASHBOARD_KEY`, `OAS_JWT_SECRET`, `OAS_VAULT_KEY`
  - Site & Repo: `OAS_SITE_NAME`, `OAS_SITE_DOMAIN`, `OAS_SITE_BASE_URL`, `OAS_SITE_PUBLIC_DIR`, `OAS_OWNER_NAME`, `OAS_OWNER_EMAIL`, `OAS_REPO_PATH`, `OAS_GITHUB_TOKEN`, `OAS_GITHUB_REPO`
  - OAuth & LLM: `OAS_GOOGLE_OAUTH_CLIENT_ID`, `OAS_GOOGLE_OAUTH_CLIENT_SECRET`, `OAS_LLM_API_KEY`, `OAS_LLM_BASE_URL`, `OAS_LLM_MODEL`
  - Policy & Browser: `OAS_TELEGRAM_ADMIN_CHAT_IDS`, `OAS_BROWSER_USE_*` driver/enabled flags, `OAS_SHARED_BROWSER_*` flags, `OAS_FUNNEL_AUTO_*` flags, `OAS_VERIFY_*` flags
- **Empty in `.env` (features degraded or disabled locally):**
  - Search providers: `OAS_SERPER_API_KEY`, `OAS_SERPAPI_KEY`, `OAS_BRAVE_API_KEY`, `OAS_GOOGLE_CSE_API_KEY`, `OAS_GOOGLE_CSE_CX`
  - Email Verifiers (Tier 2): `OAS_REOON_API_KEY`, `OAS_ZEROBOUNCE_API_KEY`, `OAS_EMAILVERIFY_API_KEY`
  - Analytics / Workspace Ops / SEO Intel: `OAS_GA4_PROPERTY_ID`, `OAS_GSC_SITE_URL`, `OAS_GOOGLE_CALENDAR_ID`, `OAS_GOOGLE_SHEET_ID`, `OAS_DATAFORSEO_LOGIN`, `OAS_DATAFORSEO_PASSWORD`
  - Messaging / Infra / Compliance: `OAS_TELEGRAM_BOT_TOKEN`, `OAS_REDIS_URL`, `OAS_PROD_DB_URL`, `OAS_UNSUBSCRIBE_EMAIL`, `OAS_GOOGLE_OAUTH_REDIRECT_URI`, `OAS_BROWSER_RELAY_TOKEN`
- **Absent from `.env` (using `config.py` defaults):** `OAS_PAGESPEED_API_KEY`, `OAS_PAGESPEED_ENABLED`, `OAS_SITE_MIGRATIONS_DIR`, `OAS_TRUSTED_PROXIES`, `OAS_AUTH_LOGIN_RATE_LIMIT`, `OAS_AUTH_LOGIN_WINDOW_SECONDS`, and granular `OAS_BROWSER_USE_*` timeouts/OTP/retry flags.

### 4.2 Local Binaries & Python Packages (`.venv`)
- **Installed in `.venv`:** All core + optional extras (`browser_use`, `playwright`, `cdp_use`, `aiomysql`, `asyncpg`, `redis`, `python_socks`, `mcp`, `cryptography`, `telegram`, `bs4`, `dnspython`, `httpx`, `jinja2`, `prometheus_client`, `structlog`, `tenacity`, `typer`).
- **PATH Binaries:** `git`, `node`, `npm` are available; **`lychee`** and **`php`** are missing on Windows PATH (causing `LycheeAdapter` to fall back to `SafeHttpClient` and `GitUpdaterAdapter` PHP syntax validation to be skipped locally).
- **Hermes Home (`~/.hermes`):** Configured (`mcp_url = "http://127.0.0.1:8765/mcp"`, `15` cron jobs synced, `OAS_AGENT_KEY` synced).

---

## 5. Master "What To Do Next" Checklist

1. **Seed Discovery Queries Immediately:** `query_queue` has `0` rows. Run `.venv\Scripts\oas.exe db seed-queries` (or add queries via Settings UI / `queries_add`) before running `discovery_crawl`.
2. **Configure Search & Verification Keys:** Supply at least one search key (`OAS_SERPER_API_KEY` or `OAS_BRAVE_API_KEY`) for discovery, and configure either Tier 2 verification (`OAS_REOON_API_KEY` / `OAS_ZEROBOUNCE_API_KEY`) or review `verify_allow_high_confidence_mailto_guess` / `verify_smtp_control_probe` policy in `system_config`, otherwise `require_verified_to_send=true` blocks auto-discovered outreach.
3. **Set RFC 8058 Unsubscribe Mailto & Public URL:** Populate `OAS_UNSUBSCRIBE_EMAIL` and ensure `OAS_PUBLIC_BASE_URL` resolves to the live API base before sending external campaigns.
4. **Connect Growth OS Properties:** Link GA4 (`analytics.readonly`), GSC (`webmasters.readonly`), Google Calendar (`calendar`), and Google Sheets (`spreadsheets`) either via `workspace_sync_bindings` (Settings -> Workspace & Sync) or `.env` IDs (`OAS_GA4_PROPERTY_ID`, `OAS_GSC_SITE_URL`).
5. **Account for the 7 Hermes-Only Cron Jobs:** Keep Hermes active on `http://127.0.0.1:8765/mcp` (or run `oas hermes sync`), or manually trigger `outreach_send_approved` and `drafts_followup_batch` if operating without Hermes, because `SchedulerRuntime` only covers 8 of the 15 schedules.
6. **Optional Tooling & Production Infrastructure:** Install `lychee` and `php` in production (or on local PATH if testing PHP updater patches), configure `OAS_REDIS_URL` for multi-worker distributed locks/pub-sub, and set `OAS_PROD_DB_URL` if direct MariaDB catalog/SEO content reads are desired.
