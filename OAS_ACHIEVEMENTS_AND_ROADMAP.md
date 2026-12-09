# Outreach Agent System (OAS) v2.0 + Growth OS — Achievements, Architecture, Integrations & 20-Point Improvement Roadmap

> **Snapshot Date:** 2026-12-09  
> **Git Baseline:** `d2a9a50` (`main`) + uncommitted working-tree expansion (Migrations `0004`–`0007`, Growth OS, `SyncGuard`, Lychee, Sellbird, Claude-SEO v2.5.0, Astryx UI)  
> **Live SQLite Schema Revision:** `0007_lychee_sellbird_seo_audits` (`26` application tables + `alembic_version`)  
> **Target Property:** `toolbox24.org` ([xhashanu/toolbox24](file:///c:/xampp/htdocs/toolbox24))

---

## 1. Executive Summary & Measured Scale

**OAS v2.0** is an asynchronous, policy-hardened **Execution Plane, Guardrail Enforcer, Google Workspace Environment Host, and Growth OS** designed to pair with **Hermes Agent** as an external **Control Plane** over MCP (`mcp>=2.0.0`). Rather than trusting an autonomous AI agent with raw OAuth credentials, unrestricted email sending, or direct pushes to `main`, OAS isolates reasoning from guarded execution: Hermes proposes actions (discovery crawls, prospect verification, personalized drafts, SEO/GEO audits, git worktree PRs), while OAS enforces deterministic policy gates, human-in-the-loop approvals, rolling 24-hour warmup limits, SSRF network boundaries, and persistent DB-first caching.

### Measured Codebase Footprint

| Layer / Surface | Verified Scale | Key Entry Points |
| :--- | :--- | :--- |
| **Backend Python (`src/oas/`)** | `110` files · `24,964` LOC | [cli.py](file:///c:/xampp/htdocs/oas/src/oas/cli.py), [container.py](file:///c:/xampp/htdocs/oas/src/oas/container.py), [config.py](file:///c:/xampp/htdocs/oas/src/oas/config.py) |
| **Database & Migrations** | `26` SQLAlchemy tables (`27` incl. `alembic_version`) · `7` Alembic revisions (`8` files, `1,307` LOC) | [models.py](file:///c:/xampp/htdocs/oas/src/oas/db/models.py), [uow.py](file:///c:/xampp/htdocs/oas/src/oas/db/uow.py), [migrations/versions](file:///c:/xampp/htdocs/oas/migrations/versions) |
| **MCP Server (`oas-mcp`)** | `46` `@safe_tool()` tools · `8` `oas://` resources · `4` workflow prompts | [server.py](file:///c:/xampp/htdocs/oas/src/oas/transport/mcp/server.py), [auth.py](file:///c:/xampp/htdocs/oas/src/oas/transport/mcp/auth.py) |
| **HTTP / WebSocket API (`oas-api`)** | `95` FastAPI routes across `17` modules · `1` WebSocket (`/ws/dashboard`) · `/metrics` · `/u/{token}` | [app.py](file:///c:/xampp/htdocs/oas/src/oas/transport/api/app.py), [ws.py](file:///c:/xampp/htdocs/oas/src/oas/transport/api/ws.py) |
| **Frontend SPA (`frontend/src/`)** | `26` TS/TSX/CSS files · `10,503` LOC · `13` operational views + `LoginView` · Astryx `@astryxdesign/core` v0.7.21 | [App.tsx](file:///c:/xampp/htdocs/oas/frontend/src/App.tsx), [AppShell.tsx](file:///c:/xampp/htdocs/oas/frontend/src/components/AppShell.tsx) |
| **Automated Test Suite (`tests/`)** | `28` files · `6,233` LOC · `76` collected tests (`unit`, `integration`, `contract`) | [tests](file:///c:/xampp/htdocs/oas/tests), [ci.yml](file:///c:/xampp/htdocs/oas/.github/workflows/ci.yml) |
| **Total Tracked Source** | **`172` files · `43,007` lines of code** (excluding `.venv`, `node_modules`, built bundles) | [pyproject.toml](file:///c:/xampp/htdocs/oas/pyproject.toml) |

---

## 2. How Much We Have Achieved Till Now (Chronological Evolution)

### Phase 0 — Initial v1.0 Prototype (`bc6c2fe`)
- Built the foundational broken-link outreach system around a monolithic `outreach.db` layout (`main.py`, `mcp_server.py`, `scheduler.py` using `apscheduler`, `worker.py`, `dashboard.py`, `skills/*`, and a single-file `src/dashboard/index.html`).
- Validated the core workflow: searching `.edu` resource/libguide pages for broken converter links, proposing `toolbox24.org` replacements, drafting outreach emails, and opening site PRs.

### Phase 1 — OAS v2.0 Execution Plane & Workspace Host Rebuild (`1c9d4cb`, 2026-12-07)
- **What Changed:** Complete architectural rebuild (`152` files changed, `+20,202 / -6,047` lines) from single-process scripts into a clean multi-process, domain-driven platform.
- **Key Achievements:**
  - **5-Layer DDD Separation:** Split into `domain/`, `db/` (SQLAlchemy 2.0 async + Alembic `0001_initial_schema`), `infra/`, `services/`, `runtime/`, and `transport/` (`api`, `mcp`, `telegram`).
  - **Zero-I/O Guardrail Engine & RBAC:** Implemented [GuardrailPolicyEngine](file:///c:/xampp/htdocs/oas/src/oas/domain/guardrails.py) and `master` / `dashboard` / `agent` key scopes in [AuthService](file:///c:/xampp/htdocs/oas/src/oas/services/auth_service.py), strictly preventing `OAS_AGENT_KEY` from approving drafts or logging into the dashboard.
  - **Google Workspace Host & Vault:** Added PKCE OAuth 2.0 + headless Service Account Domain-Wide Delegation (RS256 JWT assertions) encrypted at rest via `MultiFernet` in [VaultCrypto](file:///c:/xampp/htdocs/oas/src/oas/infra/vault.py), with cross-process token-refresh locking.
  - **Compliant Gmail Transport & RFC 8058:** Native Gmail REST API sending (`build_mime_raw`), `users.history.list` incremental inbox sync, RFC 3464 DSN bounce parsing, 7-day rolling bounce circuit breaker, and scanner-safe public `/u/{token}` one-click unsubscribe ([unsubscribe.py](file:///c:/xampp/htdocs/oas/src/oas/transport/api/routes/unsubscribe.py)).
  - **SSRF & Git Worktree Isolation:** Built DNS-pinning [SafeHttpClient](file:///c:/xampp/htdocs/oas/src/oas/infra/http_safe.py) and ephemeral `git worktree` [GitUpdaterAdapter](file:///c:/xampp/htdocs/oas/src/oas/infra/site_adapters/git_updater.py) with path-traversal guards and GitHub PR creation.
  - **Concurrency & Ops Surfaces:** Atomic `UPDATE ... RETURNING` job claiming, 30s lease heartbeats, 60s stale-lease reaper, transactional `outbox_events` relay, interactive [OASTelegramBot](file:///c:/xampp/htdocs/oas/src/oas/transport/telegram/bot.py), Prometheus `/metrics`, Docker Compose, systemd unit files, and initial React + Vite SPA.

### Phase 2 — Multi-Account Safety, Google CSE Quota & Mailbox Viewer (`d2a9a50`, 2026-12-08)
- **What Changed:** `31` files changed (`+3,290 / -137` lines), Migrations `0002` & `0003`.
- **Key Achievements:**
  - **Safe Multi-Account Removal (`0002`):** Converted `emails_sent.workspace_account_id` to nullable `ON DELETE SET NULL` so removing a Workspace account preserves historical email logs, suppression audit trails, and RFC 8058 unsubscribe tokens while reverting queued drafts cleanly ([workspace_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/workspace_service.py#L446-L500)).
  - **In-App Gmail Mailbox & Manual 1-to-1 Dispatch (`0003`):** Added `send_source` and `client_request_id` double-click idempotency, thread-ownership verification (`gmail_verify_thread_exists`), and [MailboxView.tsx](file:///c:/xampp/htdocs/oas/frontend/src/views/MailboxView.tsx) with folder tabs, search, CSP-sandboxed `srcdoc` HTML rendering, unread toggling, and in-thread reply/compose.
  - **Quota-Guarded Google Custom Search:** Added [GoogleCustomSearchProvider](file:///c:/xampp/htdocs/oas/src/oas/infra/search_providers.py#L169-L282) enforcing the `100/day` `America/Los_Angeles` PT ceiling with upstream `429`/`403` auto-tripping.

### Phase 3 — Growth OS Core & Multi-Property Scoping (`0004` & `0005`, working tree)
- **Key Achievements:**
  - **GA4 & Google Search Console Ingestion:** Implemented [Ga4Client](file:///c:/xampp/htdocs/oas/src/oas/infra/ga4_client.py) (Data API v1beta + Admin API `accountSummaries` + query-stripped landing-page aggregation) and [GscClient](file:///c:/xampp/htdocs/oas/src/oas/infra/gsc_client.py) (daily rollups, two-query page+top_query merge, and PT-quota-capped URL Inspection API).
  - **WoW Anomaly & Opportunity Engine:** [AnalyticsService](file:///c:/xampp/htdocs/oas/src/oas/services/analytics_service.py) detects lag-safe 7d WoW click drops (`>=30%`) and `PASS -> FAIL/NEUTRAL` URL inspection regressions, auto-filing `gsc_anomaly` `BugReport` rows and Telegram critical alerts, while surfacing striking-distance (`pos 4–18`), low-CTR (`<2.5%`), and index-issue opportunities.
  - **Daily/Weekly/Milestone Goal Engine:** [GoalService](file:///c:/xampp/htdocs/oas/src/oas/services/goal_service.py) evaluates `11` automated metric keys (GSC, GA4, Outreach, Engineering), links bugs/PRs, and rolls over recurring goals in `OAS_GOAL_TIMEZONE` (`Asia/Kolkata`).
  - **Engineering & GitHub Sync:** [GitHubSyncClient](file:///c:/xampp/htdocs/oas/src/oas/infra/github_sync.py) and [EngineeringService](file:///c:/xampp/htdocs/oas/src/oas/services/engineering_service.py) sync GitHub Issues & PRs, push OAS bugs to GitHub, auto-resolve linked bugs on merged PRs, and track `codebase_prs`.
  - **Google Calendar & 4-Tab Master Google Sheet Mirror:** [WorkspaceOpsSyncClient](file:///c:/xampp/htdocs/oas/src/oas/infra/workspace_ops_sync.py) and [WorkspaceSyncService](file:///c:/xampp/htdocs/oas/src/oas/services/workspace_sync_service.py) provision secondary calendars/sheets, upsert color-coded all-day goal events keyed by `privateExtendedProperty` (`oas_goal_id`), and mirror `Daily_KPIs`, `Goals_Board`, `Bug_Reports`, and `Codebase_PRs` using `valueInputOption="RAW"` (blocking sheet formula injection).
  - **Pluggable SEO Intelligence Provider:** Added [SeoIntelProvider](file:///c:/xampp/htdocs/oas/src/oas/infra/seo_intel_provider.py) with `NullSeoIntelProvider` default and quota-capped `DataForSeoProvider` (keyword metrics, SERP competitors, backlink summaries).

### Phase 4 — DB-First Freshness Guard & Multi-Namespace Caching (`0006`, working tree)
- **Key Achievements:**
  - Built [SyncGuard](file:///c:/xampp/htdocs/oas/src/oas/services/sync_guard.py) backed by `sync_state` and `api_response_cache` tables (`0006_sync_freshness_and_cache.py`).
  - Enforces **24-hour cooldowns** across Analytics, Snapshots, GitHub, Workspace Ops, and SEO Audits; **15-minute failure backoff**; **SHA-256 dirty-hash checks** skipping unchanged Calendar/Sheets writes; **ETag `If-None-Match` (`304 Not Modified`)** for GitHub; and **owner-only `force=true`** (`FORCE_SYNC_OWNER_ONLY` rejects agent bypasses with HTTP `403`).
  - Added TTL caching for Search (`24h`), DataForSEO (`24h`), Gmail thread lists (`45s`, busted on refresh/send/read), decoded Gmail message bodies (`7d`), and Analytics source discovery (`24h`), surfaced in UI via [SyncFreshnessBar.tsx](file:///c:/xampp/htdocs/oas/frontend/src/components/SyncFreshnessBar.tsx).

### Phase 5 — Lychee + Sellbird 4-Tier Verification + Claude-SEO v2.5.0 GEO (`0007`, working tree)
- **Key Achievements:**
  - **SSRF-Safe Lychee Link Discovery:** [LycheeAdapter](file:///c:/xampp/htdocs/oas/src/oas/infra/lychee_adapter.py) strips unsafe schemes (`file:`, `javascript:`, `data:`, `mailto:`), embedded credentials, and private/loopback/metadata hosts into a sanitized HTML stub before invoking the Rust `lychee` CLI (falling back seamlessly to concurrency-8 `SafeHttpClient` probing with soft-404 detection).
  - **Sellbird-Inspired 4-Tier Email Verifier & Pattern Engine:** [EmailVerifier](file:///c:/xampp/htdocs/oas/src/oas/infra/email_verifier.py) & [EmailVerificationService](file:///c:/xampp/htdocs/oas/src/oas/services/email_verification_service.py) implement:
    - *Tier 0:* RFC 5322 syntax, `50` disposable domains, and `14` trap/role prefixes (`noreply`, `postmaster`, `abuse`, etc.).
    - *Tier 1:* `dnspython` async MX/A/AAAA resolution, mail-host provider classification (`google_workspace`, `microsoft_365`, `proofpoint_mimecast`, `zoho`, `fastmail`), and optional keyless SMTP control-checked `RCPT TO` probing.
    - *Tier 2:* MX-routed external API waterfall (`ZeroBounce` preferred for M365/Google Workspace; `Reoon` first otherwise; `EmailVerify.io` fallback) capped at `100/day` PT with `30-day` caching, auto-suppression of `invalid`, Cloudflare XOR hex (`/cdn-cgi/l/email-protection#...`) & `[at]/(dot)` deobfuscation, and `domain_email_intel` pattern inference (`{first}.{last}`, `{f}{last}`, etc.).
    - *Send Gate:* Enforced inside `GuardrailPolicyEngine._eval_email_verification` + Phase 0 pre-send 30-day stale re-verification in [OutreachService](file:///c:/xampp/htdocs/oas/src/oas/services/outreach_service.py#L278-L312).
  - **Claude-SEO v2.5.0 On-Page & 5-Pillar GEO Auto-PR Engine:** [SeoAuditor](file:///c:/xampp/htdocs/oas/src/oas/infra/seo_auditor.py) scores Technical (`25%`), On-Page (`25%`), Schema (`20%`, treating retired `FAQPage` and `HowTo` as informational), Anti-Gaming (`prompt_injection`, hidden CSS keyword blocks), and 5-Pillar GEO (`30%`: Citability `25%`, Structural Readability `20%`, Authority/E-E-A-T `20%`, Multi-Modal `15%`, Technical AI Access `20%` separating `OAI-SearchBot`/`PerplexityBot`/`Claude-SearchBot` from training bots and checking `/llms.txt`). Honors `toolbox24.org`'s top-500 `is_indexable` crawl-budget boundary (`TECH_ACCIDENTAL_NOINDEX` vs `TECH_INTENTIONAL_NOINDEX`) and generates root `robots.txt`/`llms.txt` PRs or AltumCode DB/PHP remediation payloads via [SeoAuditService](file:///c:/xampp/htdocs/oas/src/oas/services/seo_audit_service.py).

### Phase 6 — Astryx Design System Frontend Upgrade (working tree)
- Migrated the entire React 19 + TypeScript SPA to **Astryx Design System** (`@astryxdesign/core` v0.7.21, `@astryxdesign/theme-neutral`, `@stylexjs/stylex`), adding `4` new Growth/SEO views ([SeoAuditStudioView.tsx](file:///c:/xampp/htdocs/oas/frontend/src/views/SeoAuditStudioView.tsx), [GrowthSeoView.tsx](file:///c:/xampp/htdocs/oas/frontend/src/views/GrowthSeoView.tsx), [GoalsOpsView.tsx](file:///c:/xampp/htdocs/oas/frontend/src/views/GoalsOpsView.tsx), [EngineeringView.tsx](file:///c:/xampp/htdocs/oas/frontend/src/views/EngineeringView.tsx)) for `13` sidebar tabs + `LoginView`, `Cmd/Ctrl+K` [CommandPalette.tsx](file:///c:/xampp/htdocs/oas/frontend/src/components/CommandPalette.tsx), light/dark/system [ThemeProvider.tsx](file:///c:/xampp/htdocs/oas/frontend/src/components/ThemeProvider.tsx), TanStack [DataTable.tsx](file:///c:/xampp/htdocs/oas/frontend/src/components/DataTable.tsx), slide-over [Sheet.tsx](file:///c:/xampp/htdocs/oas/frontend/src/components/Sheet.tsx), and Recharts visualizations, compiled into [src/oas/transport/api/static](file:///c:/xampp/htdocs/oas/src/oas/transport/api/static).

---

## 3. How We Built It (Architecture & Technical Mechanics)

### System Topology

```mermaid
flowchart TB
  subgraph ControlPlane["External Control Plane"]
    Hermes["Hermes Agent (cron.yaml + AGENTS.md + skills/seo)"]
    Owner["Human Owner (SPA :8766 + Telegram Bot)"]
  end

  subgraph ExecutionPlane["OAS v2.0 Execution Plane"]
    MCP["oas-mcp :8765 (46 Tools, 8 Resources, 4 Prompts)"]
    API["oas-api :8766 (95 REST Routes, WS, /u/{token}, SPA)"]
    TG["oas-telegram (Commands & Inline Approve/Reject)"]
    Services["19 Domain Services + GuardrailPolicyEngine + SyncGuard"]
    Worker["oas-worker (Claim, Lease Keeper, Reaper, Outbox)"]
    DB[("SQLite WAL / PostgreSQL (26 Tables)")]
    Redis[("Redis (Optional Locks, Rate Limits, Pub/Sub)")]
  end

  subgraph External["External APIs & Target Repos"]
    Google["Google OAuth2, Gmail, Drive, Calendar, Sheets, GA4, GSC"]
    Search["Serper, SerpAPI, Brave, Google CSE, DDG"]
    Verify["DNS MX/SMTP Probe, ZeroBounce, Reoon, EmailVerify.io"]
    Site["GitHub REST + Worktrees (xhashanu/toolbox24) + MariaDB"]
    Audit["Lychee CLI / SafeHttpClient + DataForSEO v3"]
  end

  Hermes -->|OAS_AGENT_KEY| MCP
  Owner -->|OAS_DASHBOARD_KEY / JWT| API
  Owner -->|Admin Chat ID| TG
  MCP --> Services
  API --> Services
  TG --> Services
  Services --> DB
  Services --> Redis
  Worker --> DB
  Worker --> Services
  Services --> Google
  Services --> Search
  Services --> Verify
  Services --> Site
  Services --> Audit
```

### Key Architectural Patterns

1. **Explicit Composition Root & Async UoW:** [build_container()](file:///c:/xampp/htdocs/oas/src/oas/container.py#L110-L301) wires adapters and services once per process. Every DB operation flows through [AsyncUnitOfWork](file:///c:/xampp/htdocs/oas/src/oas/db/uow.py) wrapping `23` typed repository classes across `26` tables with SQLite WAL pragmas (`busy_timeout=5000`, `foreign_keys=ON`, `synchronous=NORMAL`) or asyncpg PostgreSQL pooling ([engine.py](file:///c:/xampp/htdocs/oas/src/oas/db/engine.py)).
2. **Process Topology (`oas` CLI):** Single package supports `oas api` (`:8766`), `oas mcp --transport http|stdio` (`:8765`), `oas worker --concurrency 4`, `oas telegram`, `oas dev` (embedded API + worker), and `oas db upgrade|downgrade|seed-queries|keygen|migrate-v1`.
3. **26-Table Relational Model ([models.py](file:///c:/xampp/htdocs/oas/src/oas/db/models.py)):**
   - *Workspace & Auth:* `workspace_accounts`, `oauth_states`, `workspace_sync_bindings`
   - *Outreach & Deliverability:* `query_queue`, `prospects`, `domain_email_intel`, `drafts` (versioned + partial unique active-step index), `emails_sent`, `replies`, `suppression_list`
   - *Growth OS & Auditing:* `seo_daily_metrics`, `seo_page_metrics`, `growth_goals`, `codebase_prs`, `bug_reports`, `seo_audits`, `seo_audit_issues`
   - *Runtime, Caching & Governance:* `job_queue`, `job_logs`, `outbox_events`, `system_config`, `metrics_snapshots`, `audit_log`, `worker_heartbeats`, `sync_state`, `api_response_cache`
4. **Defense-in-Depth Security Boundaries:**
   - *RBAC Separation:* Constant-time SHA-256 key verification separating `agent` (`agent:mcp`, `prospects:write`, `drafts:create`, `jobs:enqueue`), `dashboard` (`dashboard:read`, `dashboard:write`, `outreach:approve`), and `master` (`admin:*`), plus single-use 30s WebSocket tickets.
   - *Role-Gated Google Scopes:* `outreach` accounts (`gmail.send/readonly/modify`) are blocked from Drive/Calendar/Sheets/GA4/GSC; `workspace_ops` accounts are blocked from `outreach.send` (`ACCOUNT_ROLE_FORBIDDEN`).
   - *Credential Vaulting:* OAuth tokens and DwD private keys are encrypted with `MultiFernet` key-rotation support (`VaultCrypto`).
   - *Network & Header Hygiene:* `SafeHttpClient` pins DNS-resolved IPs (`Host` + `sni_hostname`), blocks RFC1918/loopback/link-local/cloud metadata (`169.254.169.254`, `fd00:ec2::254`, `100.100.100.200`), caps redirects (`<=3`) and body size (`2 MiB`). Email senders enforce RFC 5322 display-name validation (`validate_display_name`) and CR/LF header injection checks.
   - *3-Phase Idempotent Send Pipeline:* Phase 0 stale verification -> Phase 1 atomic DB claim + `emails_sent` reservation -> Phase 2 network send outside DB transaction -> Phase 3 DB finalization + outbox event + cache busting.
   - *XSS-Safe Mailbox Rendering:* HTML emails render inside sandboxed `<iframe srcdoc>` with strict CSP (`default-src 'none'; style-src 'unsafe-inline'`) and external-image blocking by default.

---

## 4. All External APIs & Repositories Helping Our System

### 4.1 External APIs & Data Stores

| External Service / API | Primary Endpoint(s) | Purpose in OAS | Quota / Safety Controls | Local `.env` Status (2026-12-09) | Code Location |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Google OAuth 2.0 & Userinfo** | `accounts.google.com/o/oauth2/v2/auth`, `oauth2.googleapis.com/token`, `googleapis.com/oauth2/v2/userinfo` | Internal Web App PKCE flow + Service Account DwD RS256 token minting | Single-flight distributed refresh lock, `state` + `S256` PKCE, email match check | **`SET`** (`CLIENT_ID` & `SECRET`) | [workspace_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/workspace_service.py), [gmail_client.py](file:///c:/xampp/htdocs/oas/src/oas/infra/gmail_client.py) |
| **Gmail REST API v1** | `gmail.googleapis.com/gmail/v1/users/me/*` | Sending RFC 8058 emails, `history.list` delta sync, Mailbox thread list/read/unread | Role-gated (`outreach`/`both`), 45s list + 7d msg cache, 429 auto-pause | Active when OAuth/DwD connected | [gmail_client.py](file:///c:/xampp/htdocs/oas/src/oas/infra/gmail_client.py) |
| **Google Drive API v3** | `www.googleapis.com/drive/v3/files` | Search docs & discover spreadsheets for `workspace_ops` | `drive.readonly` scope gate | Active when `workspace_ops` connected | [gmail_client.py](file:///c:/xampp/htdocs/oas/src/oas/infra/gmail_client.py#L1076-L1091), [workspace_ops_sync.py](file:///c:/xampp/htdocs/oas/src/oas/infra/workspace_ops_sync.py#L82-L105) |
| **Google Calendar API v3** | `www.googleapis.com/calendar/v3/*` | Read events; create secondary calendars; upsert/delete Growth Goal all-day events | `SyncGuard` 24h + SHA-256 dirty hash; dedup via `privateExtendedProperty` | `OAS_GOOGLE_CALENDAR_ID` **missing from `.env`** | [workspace_ops_sync.py](file:///c:/xampp/htdocs/oas/src/oas/infra/workspace_ops_sync.py#L53-L269) |
| **Google Sheets API v4** | `sheets.googleapis.com/v4/spreadsheets/*` | Create & read sheets; 4-tab one-way Growth OS mirror | `SyncGuard` dirty hash; `valueInputOption="RAW"` prevents formula injection | `OAS_GOOGLE_SHEET_ID` **missing from `.env`** | [workspace_ops_sync.py](file:///c:/xampp/htdocs/oas/src/oas/infra/workspace_ops_sync.py#L132-L346) |
| **Google Analytics 4 (Data + Admin v1beta)** | `analyticsdata.googleapis.com/v1beta`, `analyticsadmin.googleapis.com/v1beta` | Discover properties; ingest daily site & query-stripped landing-page metrics | `SyncGuard` 24h cooldown; 24h property-discovery cache | `OAS_GA4_PROPERTY_ID` **missing from `.env`** | [ga4_client.py](file:///c:/xampp/htdocs/oas/src/oas/infra/ga4_client.py) |
| **Google Search Console API** | `googleapis.com/webmasters/v3`, `searchconsole.googleapis.com/v1/urlInspection/index:inspect` | Daily clicks/impressions/CTR/pos, top-query enrichment, URL indexation checks | `SyncGuard` 24h cooldown; `100/day` PT ceiling (`gsc_inspect_daily_limit`) | `OAS_GSC_SITE_URL` **missing from `.env`** | [gsc_client.py](file:///c:/xampp/htdocs/oas/src/oas/infra/gsc_client.py) |
| **Google Custom Search JSON API** | `www.googleapis.com/customsearch/v1` | Discovery fallback provider (#4 in router) | Atomic DB counter (`100/day` PT), `24h` result cache, `429`/`403` exhaust trip | **`EMPTY`** (`API_KEY` & `CX`) | [search_providers.py](file:///c:/xampp/htdocs/oas/src/oas/infra/search_providers.py#L169-L282) |
| **Serper.dev / SerpAPI / Brave Search** | `google.serper.dev/search`, `serpapi.com/search.json`, `api.search.brave.com/res/v1/web/search` | Primary/secondary/tertiary organic discovery search engines | Priority routing + `24h` `api_response_cache` | **`EMPTY`** (all 3 keys empty) | [search_providers.py](file:///c:/xampp/htdocs/oas/src/oas/infra/search_providers.py#L129-L357) |
| **DuckDuckGo HTML** | `html.duckduckgo.com/html/` | Zero-key fallback search scraper (#5 in router) | Retries on `202`/`429` + `uddg=` redirect unwrapping + `24h` cache | **Active** (default fallback) | [search_providers.py](file:///c:/xampp/htdocs/oas/src/oas/infra/search_providers.py#L359-L406) |
| **ZeroBounce v2 / Reoon v1 / EmailVerify.io v1** | `api.zerobounce.net/v2/validate`, `emailverifier.reoon.com/api/v1/verify`, `api.emailverify.io/v1/validate` | Tier 2 email verification waterfall (status, catch-all, disposable, trap) | MX-based routing, `100/day` PT credit cap, `30d` cache, transient error protection | **Missing from `.env`** (Tier 0 + Tier 1 MX only) | [email_verifier.py](file:///c:/xampp/htdocs/oas/src/oas/infra/email_verifier.py#L388-L699) |
| **DataForSEO API v3** | `api.dataforseo.com/v3/*` | Optional keyword volume/CPC, organic SERP competitors, backlink summaries | `NullSeoIntelProvider` when unset; `50/day` PT cap + `24h` cache when enabled | **Missing from `.env`** (`NullSeoIntelProvider` active) | [seo_intel_provider.py](file:///c:/xampp/htdocs/oas/src/oas/infra/seo_intel_provider.py) |
| **GitHub REST API** | `api.github.com/repos/{owner}/{repo}/*` | Conditional Issues/PR sync, issue creation, draft/open PR creation | `SyncGuard` 24h + ETag `If-None-Match` (`304`); `main`/`master` branch blocked | `REPO=SET` (`xhashanu/toolbox24`), `TOKEN=EMPTY` | [github_sync.py](file:///c:/xampp/htdocs/oas/src/oas/infra/github_sync.py), [git_updater.py](file:///c:/xampp/htdocs/oas/src/oas/infra/site_adapters/git_updater.py) |
| **Telegram Bot API** | `api.telegram.org/bot{token}/sendMessage` + polling | Critical/info alerts, inline draft Approve/Reject buttons, `/pause`/`/resume`/`/status` | Admin chat ID allowlist (`OAS_TELEGRAM_ADMIN_CHAT_IDS`), HTML escaping, retries | `ADMIN_CHAT_IDS=SET`, `BOT_TOKEN=EMPTY` | [telegram_client.py](file:///c:/xampp/htdocs/oas/src/oas/infra/telegram_client.py), [bot.py](file:///c:/xampp/htdocs/oas/src/oas/transport/telegram/bot.py) |
| **OpenAI-Compatible LLM API** | `{OAS_LLM_BASE_URL}/chat/completions` | Optional JSON classifier for ambiguous human replies (OpenAI or Gemini OpenAI-compat) | Left blank so Hermes Agent triages `unclassified` replies | **`EMPTY`** (`OAS_LLM_API_KEY`) | [inbox_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/inbox_service.py#L87-L124) |
| **MariaDB & Redis (Optional Stores)** | `OAS_PROD_DB_URL` (`aiomysql`), `OAS_REDIS_URL` (`redis.asyncio`) | Read-only `tools_registry` catalog & crawl-budget stats; distributed locks/pub-sub/cache | Falls back cleanly to `StaticJsonCatalogAdapter` (15 items) & in-process asyncio locks | **`EMPTY`** (both fallbacks active) | [mariadb_catalog.py](file:///c:/xampp/htdocs/oas/src/oas/infra/site_adapters/mariadb_catalog.py), [redis_client.py](file:///c:/xampp/htdocs/oas/src/oas/infra/redis_client.py) |

### 4.2 External Repositories, Plugins, CLIs & Design Systems Helping OAS

| External Repo / Tool | Role in Our Ecosystem | How OAS Integrates It | Local Status (2026-12-09) |
| :--- | :--- | :--- | :--- |
| **Hermes Agent** *(Control Plane)* | Autonomous AI reasoning, cron scheduling, personalization & reply triage | Connects via authenticated MCP (`:8765/mcp`, `/sse`, or `stdio`) using `OAS_AGENT_KEY`, guided by [AGENTS.md](file:///c:/xampp/htdocs/oas/hermes/AGENTS.md), [CONNECT.md](file:///c:/xampp/htdocs/oas/hermes/CONNECT.md), [cron.yaml](file:///c:/xampp/htdocs/oas/hermes/cron.yaml), and [hermes/skills/seo](file:///c:/xampp/htdocs/oas/hermes/skills/seo) | Blueprint complete; local `~/.hermes` directory absent on Windows host |
| **`xhashanu/toolbox24`** ([local checkout](file:///c:/xampp/htdocs/toolbox24)) | Target production web app (`toolbox24.org`, AltumCode 66toolkit PHP/MariaDB + SPA router, `118,300+` pages, `robots.txt`, `llms.txt`, `ai-catalog.json`) | OAS matches broken links against its catalog, audits its live URLs (`SeoAuditor`), honors its top-500 `is_indexable` boundary, and opens `PatchPlan` PRs against its repo | Sibling repo present at `c:\xampp\htdocs\toolbox24`; `OAS_REPO_PATH` & `OAS_PROD_DB_URL` currently `EMPTY` in `.env` |
| **`lycheeverse/lychee`** | High-speed Rust asynchronous link checker (`v0.15–v0.18+` JSON schemas) | [LycheeAdapter](file:///c:/xampp/htdocs/oas/src/oas/infra/lychee_adapter.py) generates SSRF-sanitized HTML stubs & invokes `lychee --format json --exclude-mail --exclude-all-private`; baked into [Dockerfile](file:///c:/xampp/htdocs/oas/Dockerfile) | `lychee` binary `NOT_FOUND` on Windows PATH; `SafeHttpClient` fallback active |
| **`AgriciDaniel/claude-seo` v2.5.0** | Comprehensive SEO/GEO methodology plugin ([claude-seo plugin](file:///C:/Users/sanan/.gemini/config/plugins/claude-seo/.claude-plugin/plugin.json)) | Technical, On-Page, Schema (`FAQPage`/`HowTo` May 2026 deprecation rules), Anti-Gaming, and 5-Pillar GEO scoring codified deterministically in [seo_auditor.py](file:///c:/xampp/htdocs/oas/src/oas/infra/seo_auditor.py) + `hermes/skills/seo/*.md` | Installed in Antigravity plugins & mirrored deterministically inside OAS |
| **Sellbird** | Deliverability-first email verification & obfuscation decoding architecture | Cloudflare XOR hex + `[at]/[dot]` decoders, 4-tier MX/probe/API waterfall, `domain_email_intel` pattern inference, and `EMAIL_NOT_VERIFIED` send gate in [email_verifier.py](file:///c:/xampp/htdocs/oas/src/oas/infra/email_verifier.py) | Implemented & tested inside OAS (`0007`) |
| **Astryx Design System (`@astryxdesign/*`)** | Component library & token theming (`core` v0.7.21, `theme-neutral`, `cli`, `@stylexjs/stylex`) | Powers all `13` dashboard views, `AppShell`, `CommandPalette`, `ThemeProvider`, `Sheet`, and `DataTable` ([frontend/AGENTS.md](file:///c:/xampp/htdocs/oas/frontend/AGENTS.md)) | Installed & built cleanly into `src/oas/transport/api/static/` |
| **Core Python & JS OSS Stack** | Runtime backbone | `FastAPI`, `Uvicorn`, `SQLAlchemy 2.0`, `Alembic`, `Pydantic v2`, `mcp`, `cryptography`, `PyJWT`, `httpx`, `dnspython`, `BeautifulSoup4`, `python-telegram-bot`, `structlog`, `prometheus-client`, `tenacity`, `Typer`, `Jinja2`, `React 19`, `TanStack Table`, `Recharts`, `Tailwind v4` | Installed in `.venv` and `frontend/node_modules` |

---

## 5. What Is Currently Lacking (Observed Gaps)

1. **No Live Autonomous Loop Locally:** Hermes Agent (`~/.hermes`) is not configured on this Windows host, `OAS_LLM_API_KEY` is empty, and OAS v2.0 intentionally removed `apscheduler`—meaning discovery, inbox sync, analytics, and goal rollovers will not run autonomously until an external Hermes runtime (or cron bridge) is started against `oas-mcp`.
2. **Large Uncommitted Working Tree & `.env` Key Drift:** `50+` modified/untracked files across Phases 3–6 sit uncommitted on `main`, while `30` configuration keys from [.env.example](file:///c:/xampp/htdocs/oas/.env.example) (GA4, GSC, Calendar, Sheets, DataForSEO, Reoon/ZeroBounce/EmailVerify, Lychee, Verify policy toggles, Sync cooldowns) are missing from `.env`.
3. **Default Verification Gate Deadlock:** `verify_require_verified_to_send` defaults to `True`, while all three Tier 2 verification API keys (`ZeroBounce`, `Reoon`, `EmailVerify.io`) are unset and `verify_smtp_control_probe` defaults to `False`. Newly discovered emails therefore stop at `guess` (`keyless_mx`) and are blocked (`EMAIL_NOT_VERIFIED`) from draft approval and sending.
4. **External Credentials & Target Site Connections Unconfigured Locally:** `OAS_SERPER_API_KEY`, `OAS_SERPAPI_KEY`, `OAS_BRAVE_API_KEY`, `OAS_GOOGLE_CSE_API_KEY`, `OAS_GITHUB_TOKEN`, `OAS_TELEGRAM_BOT_TOKEN`, `OAS_REDIS_URL`, `OAS_PROD_DB_URL`, and `OAS_REPO_PATH` are all empty in `.env`, keeping search on DDG scraping, catalog matching on 15 static items instead of 118,300+ `toolbox24` routes, and live PR creation disabled.
5. **Stubbed `reply_handle(action="invoke_updater")`:** [InboxService.handle_reply](file:///c:/xampp/htdocs/oas/src/oas/services/inbox_service.py#L414-L429) enqueues a `deploy_pr` job without `operations`, so [WorkerRuntime._execute_job](file:///c:/xampp/htdocs/oas/src/oas/runtime/worker.py#L331-L334) skips it (`"Manual patch operations required for reply suggestion"`).
6. **Orphaned Warmup Graduation Engine:** `OutreachService.evaluate_warmup_graduation()` ([outreach_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/outreach_service.py#L563-L610)) implements 7-day/14-day `<2%` bounce graduation logic, but nothing in `src/`, `mcp/server.py`, or `worker.py` ever invokes it.
7. **Missing Local Binaries (`lychee`, `php`) & `php -l` Validation Gap:** Neither `lychee` nor `php` is on local Windows `PATH`, disabling Rust link-checking acceleration and `php -l` syntax checks inside `GitUpdaterAdapter` during local `oas dev` runs.
8. **Static-HTML-Only SEO Auditing (`SeoAuditor` Blindspots):** [SeoAuditor](file:///c:/xampp/htdocs/oas/src/oas/infra/seo_auditor.py) parses raw server HTML via `BeautifulSoup`; it cannot execute client-side JS/SPA routes (even though `toolbox24` includes an SPA router), measure Core Web Vitals (LCP/INP/CLS via CrUX/PSI), or validate XML sitemaps, `hreflang`, and redirect chains.
9. **Advisory-Only AltumCode DB Content Fixes:** Because `MariaDBCatalogAdapter` is read-only and `toolbox24` tool prose lives in `tools_content_custom`, `SeoAuditService.generate_fix_pr()` emits advisory `remediation_proposals` JSON rather than executable DB/migration/CMS patches for per-tool content upgrades.
10. **No Post-Win Backlink Live-Check Loop:** Marking a prospect `won` via `reply_handle(action="log_win")` does not schedule periodic re-crawls of `target_url` to verify the replacement link was actually published and remains intact.
11. **Single-Binding Database Constraint & One-Way Workspace Sync:** `workspace_sync_bindings.binding_type` is `UNIQUE`, capping saved bindings at `1` calendar, `1` sheet, `1` GA4 property, and `1` GSC site (despite multi-property support in `seo_daily_metrics`), and edits made directly inside Google Sheets/Calendar never sync back into OAS.
12. **Static Outreach Copy & No Automated Follow-Up Worker:** `_STEP_TEMPLATES` in [draft_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/draft_service.py#L30-L67) uses `3` fixed Jinja2 templates without variant/A/B tracking or an automated follow-up drafting job, and `DiscoveryService.run_queries` strictly filters anchors by `_CONVERTER_KEYWORDS` (`require_converter_anchor=True`).
13. **UI Filter & Test Coverage Drift:**
    - [ProspectsView.tsx](file:///c:/xampp/htdocs/oas/frontend/src/views/ProspectsView.tsx#L37-L39) offers `"sent"` and `"bounced"` status filters while [ProspectStatus](file:///c:/xampp/htdocs/oas/src/oas/domain/enums.py#L38-L47) uses `"contacted"` (and has no `"sent"` or `"bounced"`).
    - Frontend (`10,503` LOC across `26` files) has **zero automated unit or E2E tests** and `npx astryx doctor --built` is not wired into [ci.yml](file:///c:/xampp/htdocs/oas/.github/workflows/ci.yml).
    - *(Note: [CONNECT.md](file:///c:/xampp/htdocs/oas/hermes/CONNECT.md#L161) was updated in this pass from `42` to all `46` MCP tools to match [server.py](file:///c:/xampp/htdocs/oas/src/oas/transport/mcp/server.py).)*

---

## 6. 20 Ways to Improve Our Autonomous System

### Tier A — Activate Autonomous Loops & Close Broken Links in the Chain

1. **Stand Up Hermes Agent & Add an In-App Leader-Elected Fallback Scheduler (`oas scheduler`)**
   - *Solves:* Local `.hermes` absence and zero background cadence when Hermes is offline.
   - *Action:* Configure `~/.hermes` against `http://127.0.0.1:8765/mcp` using [cron.yaml](file:///c:/xampp/htdocs/oas/hermes/cron.yaml), and add an optional Redis-leader-locked `oas scheduler` command dispatching idempotent `discovery_run`, `inbox_sync`, `analytics_sync`, `goals_evaluate`, and `seo_audit_batch` jobs into `job_queue`.
   - *Targets:* [cli.py](file:///c:/xampp/htdocs/oas/src/oas/cli.py), [worker.py](file:///c:/xampp/htdocs/oas/src/oas/runtime/worker.py), [cron.yaml](file:///c:/xampp/htdocs/oas/hermes/cron.yaml).

2. **Wire Automated `evaluate_warmup_graduation()` into Daily Maintenance & MCP**
   - *Solves:* Warmup caps stay stuck at `week_1` (`10/day`) forever unless manually patched.
   - *Action:* Run `evaluate_warmup_graduation()` across all active `outreach` / `both` accounts inside `metrics_snapshot` (or a dedicated `warmup_evaluate` job + MCP tool), emitting a WebSocket + Telegram alert when an account graduates (`week_1 -> week_2 -> week_3_plus`).
   - *Targets:* [outreach_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/outreach_service.py#L563-L610), [reporting_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/reporting_service.py), [server.py](file:///c:/xampp/htdocs/oas/src/oas/transport/mcp/server.py).

3. **Upgrade `reply_handle(invoke_updater)` from Stub to Validated `PatchPlan` Synthesis**
   - *Solves:* `invoke_updater` jobs currently skip with `"Manual patch operations required"`.
   - *Action:* Accept optional `operations` / `branch_name` on `reply_handle` or enqueue a Hermes/LLM synthesis step that inspects the thread (`workspace_gmail_read`), generates a `PatchPlan`, validates via `updater_dry_run`, and surfaces the unified diff for owner approval before PR push.
   - *Targets:* [inbox_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/inbox_service.py#L414-L429), [worker.py](file:///c:/xampp/htdocs/oas/src/oas/runtime/worker.py#L331-L341), [server.py](file:///c:/xampp/htdocs/oas/src/oas/transport/mcp/server.py#L283-L297).

4. **Add Post-Win Backlink Verification & Link-Loss Alerting (`link_verify` Job)**
   - *Solves:* No proof that a `won` partner actually added—or kept—the link to `toolbox24.org`.
   - *Action:* Schedule periodic `LycheeAdapter` scans on `won` prospects' `target_url` (e.g., `+3d`, `+14d`, `+30d`) verifying an active `<a href>` pointing to `OAS_SITE_DOMAIN`, tracking `link_verified_at` / `link_status` (`live`, `missing`, `nofollow`), and alerting Telegram on link loss.
   - *Targets:* [models.py](file:///c:/xampp/htdocs/oas/src/oas/db/models.py#L139-L195), [discovery_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/discovery_service.py), [worker.py](file:///c:/xampp/htdocs/oas/src/oas/runtime/worker.py).

---

### Tier B — Deliverability, Discovery & Outreach Intelligence

5. **Unblock Verification Deadlock with Multi-Signal Confidence & Catch-All Risk Policies**
   - *Solves:* `guess` deadlock when Tier 2 API keys are empty, plus wasted credits on low-probability targets.
   - *Action:* Configure Reoon/ZeroBounce keys, compute a composite deliverability score (extraction source confidence + MX provider + pattern confidence + catch-all flag), and allow `RuntimeConfig` policy rules for high-confidence `mailto` contacts on Google Workspace/M365 vs. `pattern_guess`.
   - *Targets:* [email_verifier.py](file:///c:/xampp/htdocs/oas/src/oas/infra/email_verifier.py), [email_verification_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/email_verification_service.py), [guardrails.py](file:///c:/xampp/htdocs/oas/src/oas/domain/guardrails.py).

6. **Implement Multi-Account Smart Sender Rotation & MX-Affinity Pacing**
   - *Solves:* Single-account bottlenecks when scaling beyond one `outreach-primary` mailbox.
   - *Action:* Update `outreach_send_approved` to accept `account_label="auto"` and balance batches across active `outreach` accounts based on remaining 24h capacity, lowest 7d bounce rate, and recipient MX affinity (pairing Workspace-to-Workspace / M365 cleanly).
   - *Targets:* [outreach_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/outreach_service.py#L113-L256), [server.py](file:///c:/xampp/htdocs/oas/src/oas/transport/mcp/server.py#L93-L107).

7. **Add Automated Follow-Up Drafting & Template Variant A/B Attribution**
   - *Solves:* Static 3-step copy and manual follow-up triggering.
   - *Action:* Track `template_variant` on `Draft` and `EmailSent`, automate step-2/3 candidate drafting within `daily_draft_cap` via a `followup_draft_batch` job (respecting `followup_wait_days` & suppression), and report reply/win rates per template variant in [reporting_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/reporting_service.py).
   - *Targets:* [draft_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/draft_service.py), [models.py](file:///c:/xampp/htdocs/oas/src/oas/db/models.py#L197-L300).

8. **Expand Discovery Beyond Exact Broken Converter Anchors**
   - *Solves:* Narrow discovery funnel limited to pages matching `_CONVERTER_KEYWORDS` in broken `<a>` text.
   - *Action:* Add three new discovery modes: (a) **Unlinked Brand Mentions** (`"toolbox24" -site:toolbox24.org`), (b) **Competitor Resource-Page Harvesting** (using `DataForSeoProvider.fetch_serp_competitors` + backlinks), and (c) **Context-Aware Topic Matching** using `page_title` + `page_section` + surrounding paragraph against the full 118k+ MariaDB catalog.
   - *Targets:* [discovery_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/discovery_service.py), [seo_intel_provider.py](file:///c:/xampp/htdocs/oas/src/oas/infra/seo_intel_provider.py).

---

### Tier C — Full-Stack SEO/GEO Auditing & Target-Site Remediation

9. **Add Headless Chromium SPA Auditing & Core Web Vitals (CrUX / PageSpeed v5)**
   - *Solves:* `SeoAuditor` currently sees pre-JS HTML only and lacks LCP/INP/CLS field telemetry.
   - *Action:* Add an optional Playwright (or PageSpeed Insights v5 / CrUX) client behind `SeoAuditor` to audit post-hydration DOM on `toolbox24` SPA routes, verify canonical/JSON-LD after JS execution, and store LCP/INP/CLS metrics alongside `seo_audits`.
   - *Targets:* [seo_auditor.py](file:///c:/xampp/htdocs/oas/src/oas/infra/seo_auditor.py), [seo_audit_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/seo_audit_service.py).

10. **Add Sitemap.xml, Hreflang, Redirect-Chain & Index-Parity Validation**
    - *Solves:* Top-500 `is_indexable` boundary is checked per-URL, not globally against `sitemap.xml` and canonical/redirect chains.
    - *Action:* Parse `{origin}/sitemap.xml` (and sitemap indexes), cross-check against `MariaDBCatalogAdapter.list_indexable_urls()`, flag any indexable tool missing from sitemap or returning 3xx/4xx/non-self-canonical, and detect accidental `noindex` leaks in bulk.
    - *Targets:* [seo_auditor.py](file:///c:/xampp/htdocs/oas/src/oas/infra/seo_auditor.py), [mariadb_catalog.py](file:///c:/xampp/htdocs/oas/src/oas/infra/site_adapters/mariadb_catalog.py).

11. **Convert Advisory `remediation_proposals` into Executable `toolbox24` SQL/JSON Seed PRs**
    - *Solves:* DB-driven AltumCode `tools_content_custom` recommendations currently stop at JSON suggestions.
    - *Action:* Teach `SeoAuditService.generate_fix_pr()` to emit deterministic, reviewed SQL/JSON migration files (or idempotent seed updates inside `toolbox24` repo's `migrations/` / `updates/` directory) validated in a `git worktree`, linking directly to `seo_audit_issues`.
    - *Targets:* [seo_audit_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/seo_audit_service.py#L295-L438), [git_updater.py](file:///c:/xampp/htdocs/oas/src/oas/infra/site_adapters/git_updater.py).

12. **Close the Autonomous SEO Opportunity -> Audit -> PR -> Post-Merge Lift Loop**
    - *Solves:* `seo_opportunities`, `seo_audits`, `growth_goals`, and `codebase_prs` are tracked side-by-side without closed-loop impact measurement.
    - *Action:* Auto-create `codebase_pr` goals when `seo_audit_propose_pr` opens a PR for a striking-distance (`pos 4–18`) page, capture a baseline GSC snapshot at PR merge (`merged_at`), and auto-evaluate +14d / +28d CTR and click delta in `GrowthSeoView`.
    - *Targets:* [analytics_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/analytics_service.py), [engineering_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/engineering_service.py), [goal_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/goal_service.py).

---

### Tier D — Workspace Sync, Politeness & Policy Autonomy

13. **Support Multi-Property Bindings & Bidirectional `Goals_Board` Google Sheet Sync**
    - *Solves:* `workspace_sync_bindings.binding_type` uniqueness limits saved bindings to 1 property/site, and Google Sheet edits don't flow back to OAS.
    - *Action:* Scope `workspace_sync_bindings` by `(binding_type, property_key)` for multi-site GA4/GSC management, and add an opt-in read-back reconciler on `Goals_Board` status/target columns with conflict audit logging.
    - *Targets:* [models.py](file:///c:/xampp/htdocs/oas/src/oas/db/models.py#L727-L748), [workspace_sync_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/workspace_sync_service.py).

14. **Proactive OAuth Token Health Sweeper & Google Token Revocation on Account Delete**
    - *Solves:* Expired or revoked tokens fail reactively mid-sync, and deleted accounts leave grants active on Google's side.
    - *Action:* Add a daily token health check refreshing tokens expiring soon or alerting Telegram before breakage, and call `https://oauth2.googleapis.com/revoke` (best-effort) during `WorkspaceService.delete_account()`.
    - *Targets:* [workspace_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/workspace_service.py#L446-L500), [gmail_client.py](file:///c:/xampp/htdocs/oas/src/oas/infra/gmail_client.py#L330-L470).

15. **Implement Policy-Gated Tier 2 / Tier 3 Autonomy Rules**
    - *Solves:* `AutonomyTier.TIER2` and `TIER3` currently only raise `TIER_MAX_PR_PAGES` (`250 -> 1000 -> 5000`); outreach drafts still strictly block on manual approval in all tiers.
    - *Action:* Add explicit, auditable auto-approval policies in `GuardrailPolicyEngine` for Tier 2/3 (e.g., auto-approve step-2/3 follow-ups for previously human-approved verified threads, or non-draft `robots.txt`/`llms.txt` PRs that pass validation) while keeping Tier 1 strict human-approval default intact.
    - *Targets:* [guardrails.py](file:///c:/xampp/htdocs/oas/src/oas/domain/guardrails.py), [draft_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/draft_service.py).

16. **Add Target-Domain `robots.txt` Politeness & Adaptive Crawl/Probe Throttling**
    - *Solves:* Fixed 2-second per-domain throttle in discovery ignores target server `Crawl-Delay` / `Retry-After` / `429` signals and SMTP port-25 greylisting.
    - *Action:* Respect `robots.txt` directives and `Retry-After` headers inside a `DomainPolitenessLimiter` backed by Redis/DB, and add per-MX-host backoff for optional SMTP control probing.
    - *Targets:* [http_safe.py](file:///c:/xampp/htdocs/oas/src/oas/infra/http_safe.py), [discovery_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/discovery_service.py), [email_verifier.py](file:///c:/xampp/htdocs/oas/src/oas/infra/email_verifier.py).

---

### Tier E — Content Hygiene, Observability, Drift Cleanup & CI/E2E Testing

17. **Add Pre-Approval Draft Quality, Spam-Score & Replacement-Link Pre-Flight Linting**
    - *Solves:* Drafts can reference a `suggested_tool_url` that temporarily errors, or contain spam-trigger phrasing / missing personalization placeholders.
    - *Action:* Before moving a draft to `pending` (or `approved`), run `LycheeAdapter` / `SafeHttpClient` HEAD check on `suggested_tool_url`, verify `{{UNSUBSCRIBE_URL}}` integrity, check word/link counts, and attach a `quality_warnings` summary to the Draft review UI & Telegram alert.
    - *Targets:* [draft_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/draft_service.py), [DraftsView.tsx](file:///c:/xampp/htdocs/oas/frontend/src/views/DraftsView.tsx).

18. **Unify URL Canonicalization, Prospect Deduplication & Contact Merging**
    - *Solves:* `utm_*` query params, `http`/`https`, or `www.` variations create duplicate prospect rows for the same page.
    - *Action:* Normalize `target_url` and `broken_url` at ingestion (`ProspectService` + `DiscoveryService`) using shared canonicalization, merge secondary contacts onto existing domain records, and enrich `domain_email_intel` across all contacts on a domain.
    - *Targets:* [prospect_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/prospect_service.py), [discovery_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/discovery_service.py).

19. **Expand Observability, Auth Rate Limiting & Cost/Quota Burn Telemetry**
    - *Solves:* `/api/v1/auth/login` lacks brute-force rate limiting, `/health/ready` doesn't report `lychee` or `git` repo readiness, and Prometheus metrics lack API quota burn gauges.
    - *Action:* Add sliding-window `allow_rate_limit` protection on `/api/v1/auth/login`, expose Prometheus gauges for `cse_quota`, `gsc_inspect`, `dataforseo`, `email_verify_api`, and `SyncGuard.calls_saved_count`, and include `lychee` + `OAS_REPO_PATH` checks in `HealthService.readiness()`.
    - *Targets:* [auth.py](file:///c:/xampp/htdocs/oas/src/oas/transport/api/routes/auth.py), [observability.py](file:///c:/xampp/htdocs/oas/src/oas/observability.py), [health_service.py](file:///c:/xampp/htdocs/oas/src/oas/services/health_service.py).

20. **Resolve Working-Tree Drift & Add Frontend Vitest / Playwright + `astryx doctor` CI Gates**
    - *Solves:* Uncommitted Growth OS tree, `.env` vs `.env.example` drift, `ProspectsView` filter mismatch (`"sent"`/`"bounced"` vs `"contacted"`), and `0` automated SPA tests.
    - *Action:* Sync `.env` keys, install `lychee` + `php` locally (or run via Docker Compose), fix `ProspectsView.tsx` status filters, commit the Phases 3–6 changes cleanly, and extend [.github/workflows/ci.yml](file:///c:/xampp/htdocs/oas/.github/workflows/ci.yml) with `npx astryx doctor --built` plus Vitest/Playwright smoke tests for Login, Draft Approval, Mailbox Send, and SEO Studio.
    - *Targets:* [ProspectsView.tsx](file:///c:/xampp/htdocs/oas/frontend/src/views/ProspectsView.tsx#L32-L41), [.env.example](file:///c:/xampp/htdocs/oas/.env.example), [ci.yml](file:///c:/xampp/htdocs/oas/.github/workflows/ci.yml).
