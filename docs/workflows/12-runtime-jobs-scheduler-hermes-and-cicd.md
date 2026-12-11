# Workflow 12: Background Worker, Outbox Relay, Scheduler, Hermes Integration & CI/CD

Covers the asynchronous execution runtime (`WorkerRuntime`), idempotent `job_queue` leasing & reaping, reliable transactional `outbox_events` fan-out (WebSockets & Telegram), dual-scheduler arbitration (`SchedulerRuntime` vs Hermes `cron.yaml`), Hermes workspace provisioning (`oas hermes sync`), service health probes (`HealthService`), and CI-gated bare-metal deployment (`.github/workflows/` + `deploy/`).

---

## 1. Initiation Surfaces

| Component | Command / Endpoint | Notes |
| :--- | :--- | :--- |
| **Combined Dev Server** | `oas dev` (`--api-port 8766 --mcp-port 8765`) | Runs FastAPI + embedded Worker/Scheduler + FastMCP in one process; optional Telegram |
| **Dedicated Production Processes** | `oas api`, `oas mcp`, `oas worker`, `oas scheduler`, `oas telegram` | Individual systemd units in `deploy/systemd/oas-*.service` |
| **Job Queue API & MCP** | `GET/POST /api/v1/jobs`, `POST /{id}/retry`, `POST /{id}/cancel` | MCP `jobs_enqueue`, `jobs_status`, `oas://jobs/active`; Telegram `/jobs` |
| **Hermes Provisioning** | `oas hermes sync`, `oas hermes status` | Renders `~/.hermes/` MCP endpoint, bearer key, AGENTS context, and 15 crons |
| **Health & Metrics Endpoints** | `GET /health/live`, `/health/ready`, `/metrics` (public) | DB + optional Redis/Catalog/Worker liveness checks + Prometheus exposition |
| **CI/CD Pipelines** | Push to `main`/`production`, tags `deploy-*`/`v*`, `.\deploy\push-to-deploy.ps1` | `.github/workflows/ci.yml` + `deploy-release.yml`; VPS `oas-deploy.timer` (2 min) or webhook `:9000` |

---

## 2. How It Is Handled in the Pipeline

### 2.1 `WorkerRuntime`, Job Leasing & Transactional Outbox Fan-Out

```mermaid
flowchart TD
  Enqueue["Idempotent uow.jobs.enqueue(job_type, payload, scheduled_at, idempotency_key)"] --> DBQ["job_queue (status='queued')"]
  DBQ -->|"Atomic claim (poll every 2.0s)"| Claim["WorkerRuntime claims next due job (lease=120s)"]
  Claim --> LeaseKeep["Background _lease_keeper extends lease every 30.0s"]
  Claim --> Exec{"Dispatch across 15 job_type handlers"}
  Exec -->|"Success"| Done["Mark completed (result_json) + outbox 'ws.broadcast' (job.updated)"]
  Exec -->|"DeferredJobError / quiet hours / BROWSER_BUSY / PROXY_UNREACHABLE"| Defer["Penalty-free reschedule to next_eligible_at (no attempt burn)"]
  Exec -->|"ExternalRateLimitError"| RateBackoff["Requeue with retry_after backoff"]
  Exec -->|"Transient Error (attempts < max_attempts)"| ExpBackoff["Exponential backoff: min(2^attempts * 60, 3600)s"]
  Exec -->|"Crash / lease expires"| Reaper["_reaper_loop (every 60.0s) re-queues or dead-letters + telegram.alert"]

  Tx["Any Service DB Tx"] --> Outbox["Insert into outbox_events (same ACID transaction)"]
  Outbox --> Drain["_outbox_loop (every 1.0s, batch=50)"]
  Drain --> Route{"event_type"}
  Route -->|"ws.broadcast / config.changed / workspace.needs_reauth"| Bus["EventBus ('oas:events') -> WebSocketManager -> Connected Dashboard SPA"]
  Route -->|"telegram.alert"| TG["TelegramHttpClient (HTML escaped + inline buttons -> Bot API with retries)"]
```

#### All 15 Registered `WorkerRuntime` Job Handlers (`src/oas/runtime/worker.py`)
1. `send_email` — `OutreachService.execute_send_job` (supports quiet-hours penalty-free defer)
2. `discovery_run` — `DiscoveryService.run_queued_discovery`
3. `inbox_sync` — `InboxService.sync_all_active`
4. `metrics_snapshot` — `ReportingService.capture_daily_snapshot` + `OutreachService.evaluate_warmup_all`
5. `token_health_check` — `WorkspaceService.sweep_token_health`
6. `warmup_evaluate` — `OutreachService.evaluate_warmup_all`
7. `analytics_sync` — `AnalyticsService.sync`
8. `goals_evaluate` — `GoalService.evaluate_and_rollover`
9. `link_verify` — single `BacklinkFunnelService.verify_action_link` (`backlink_action_id`), single `DiscoveryService.verify_won_prospect_link` (`prospect_id`), or overdue batch sweep (`verify_due_backlink_actions` + `verify_due_won_links`)
10. `deploy_pr` — `InboxService.synthesize_and_dry_run_reply_patch` (when `reply_id` supplied) OR direct `UpdaterService.apply_patch_plan`
11. `followup_draft_batch` — `DraftService.run_followup_batch`
12. `backlink_discover_funnel` — `BacklinkFunnelService.discover_funnel`
13. `backlink_run_automation` — `BacklinkFunnelService.run_automation_cycle` (**hardcodes `approve_eligible=False`**)
14. `backlink_execute_action` — `BacklinkFunnelService.execute_action` (defers penalty-free for `BROWSER_BUSY` `60s` or `BROWSER_PROXY_UNREACHABLE` `90s`)
15. `seo_audit_batch` — `SeoAuditService.run_batch`

---

### 2.2 Dual-Scheduler Arbitration (`Hermes` vs `SchedulerRuntime`) & Sync

- **Hermes Sync (`src/oas/runtime/hermes_sync.py`):** Writes `~/.hermes/` MCP URL (`http://{OAS_MCP_HOST}:{OAS_MCP_PORT}/mcp`), bearer token (`OAS_AGENT_KEY`), instructions (`hermes/AGENTS.md` + `hermes/CONNECT.md`), and the **15** schedules from `hermes/cron.yaml` (`timeout=120s`).
- **Leader Election & Heartbeat Arbitration (`SchedulerRuntime`, polls every `30.0s`):**
  1. Acquires distributed Redis lock (`oas:scheduler:leader`) or single-process lease.
  2. Checks `worker_heartbeats` for `worker_type="hermes"`: if Hermes checked in via authenticated MCP within `OAS_SCHEDULER_HERMES_GRACE_MINUTES` (`45` min default), `SchedulerRuntime` **stands down cleanly** so crons aren't double-enqueued.
  3. If Hermes is silent >45 min (or down), `SchedulerRuntime` enqueues idempotent `job_queue` items for its **8 fallback specs** (`inbox_delta_sync`, `analytics_daily_sync`, `metrics_snapshot`, `goals_daily_evaluate_and_rollover`, `discovery_crawl`, `post_win_link_verify`, `weekly_seo_audit_batch`, and `backlinks_funnel_automation` if `funnel_auto_discover_enabled=True`).

---

### 2.3 Readiness Probes & Pull-Based CI/CD Release Architecture

1. **`HealthService.readiness()` (`GET /health/ready`):** Checks DB connectivity (critical), catalog ping, Redis ping (critical only if `OAS_REDIS_URL` is configured), and lists active `worker_heartbeats` (`stale_after_seconds=90`); returns degraded/non-ready if required backends fail.
2. **CI Pipeline (`.github/workflows/ci.yml` + `deploy-release.yml`):**
   - Validates shell/webhook scripts, runs `ruff`, `mypy --strict`, `pytest`, builds the React + Astryx SPA (`tsc` + `vite build` + `npx astryx doctor`), packages `oas-frontend-static.tar.gz` + `deploy-manifest.json` + `SHA256SUMS.txt`, and publishes a GitHub Release on `production` / `deploy-*` tags.
3. **VPS Pull-Based Bare-Metal CD (`deploy/server-deploy.sh` + `oas-deploy.timer`):**
   - Polls GitHub Releases every 2 minutes via `gh release view` (or instant trigger via HMAC-verified `deploy/webhook-listener.py` on `/hooks/oas-deploy`), backs up SQLite + static assets, verifies SHA-256 checksums, updates locked Python deps + `oas db upgrade`, restarts `systemd` units cleanly, checks `/health/live` & `/health/ready`, and rolls back automatically on failure.

---

## 3. Dependencies

- **Internal Code:** [worker.py](../../src/oas/runtime/worker.py), [scheduler.py](../../src/oas/runtime/scheduler.py), [hermes_sync.py](../../src/oas/runtime/hermes_sync.py), [health_service.py](../../src/oas/services/health_service.py), [cli.py](../../src/oas/cli.py), [server.py](../../src/oas/transport/mcp/server.py), [telegram/bot.py](../../src/oas/transport/telegram/bot.py).
- **CI/CD & Deployment Config:** [ci.yml](../../.github/workflows/ci.yml), [deploy-release.yml](../../.github/workflows/deploy-release.yml), [CICD_GUIDE.md](../../deploy/CICD_GUIDE.md), [hermes/cron.yaml](../../hermes/cron.yaml), [deploy/systemd/](../../deploy/systemd).
- **Database Tables:** `job_queue`, `job_logs`, `outbox_events`, `worker_heartbeats`, `system_config`.
- **Environment Variables:** `OAS_DATABASE_URL`, `OAS_REDIS_URL`, `OAS_SCHEDULER_HERMES_GRACE_MINUTES` (`45`), `OAS_MCP_HOST`, `OAS_MCP_PORT`, `OAS_AGENT_KEY`, `OAS_TELEGRAM_BOT_TOKEN`, `OAS_TELEGRAM_ADMIN_CHAT_IDS`, `OAS_API_HOST`, `OAS_API_PORT`.

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `job_queue` has **23** rows; `alembic_version` is at head (`0015_prune_browser_runtime_settings`, 33 SQLite tables).
  - `~/.hermes` is synced (`has_oas_mcp: true`, `15` cron jobs, `has_agent_key: true`).
  - `OAS_TELEGRAM_BOT_TOKEN` and `OAS_REDIS_URL` are **empty**; therefore Telegram alerts queue in `outbox_events` / skip delivery when disabled, and multi-worker deployments should add Redis.
- **What To Do Next:**
  1. **Add Missing Fallback Specs If Needed Without Hermes:** Because `outreach_send_approved_batch`, `followup_candidates_check`, `weekly_growth_brief`, `github_daily_sync`, `workspace_ops_daily_mirror`, `workspace_token_health_daily`, and `weekly_seo_opportunities_scan` exist **only** in `hermes/cron.yaml`, ensure Hermes stays running against `:8765/mcp` (check `oas hermes status`) or add the missing jobs to `SchedulerRuntime.DEFAULT_FALLBACK_SPECS` if Hermes will be retired.
  2. **Re-Sync Hermes Whenever Cron/MCP Changes:** Run `.venv\Scripts\oas.exe hermes sync` after updating `OAS_AGENT_KEY`, MCP port, or `hermes/cron.yaml`.
  3. **Verify Telegram & Redis Before VPS Production Rollout:** Populate `OAS_TELEGRAM_BOT_TOKEN` (enabling `oas-telegram.service`) and `OAS_REDIS_URL=redis://127.0.0.1:6379/1`, then follow [deploy/CICD_GUIDE.md](../../deploy/CICD_GUIDE.md) and `.\deploy\push-to-deploy.ps1` for release-gated deployment.
