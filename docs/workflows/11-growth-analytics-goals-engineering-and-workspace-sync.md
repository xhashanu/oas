# Workflow 11: Growth Analytics, Goals, GitHub Engineering, Workspace Sync & Reporting

Unifies Growth OS execution across four interconnected pipelines:
1. **Analytics & Anomaly Detection (`AnalyticsService`):** Syncs GA4 + GSC daily/page metrics + URL Inspection (`inspect_limit`, daily cap), detects WoW `-30%` click drops & `PASS -> FAIL/NEUTRAL` index regressions, mines low-CTR ranking opportunities (+ optional DataForSEO enrichment), and evaluates `seo_pr_lift` (`+14d`/`+28d`).
2. **Automated Goals (`GoalService`):** Evaluates 11 live `AUTOMATED_METRIC_KEYS` and handles `Asia/Kolkata` recurring daily/weekly/monthly/quarterly goal rollovers.
3. **GitHub Engineering Loop (`EngineeringService`):** ETag-conditional bi-directional sync of GitHub Issues & PRs, links commits/PRs (`Fixes #N` / `OAS Bug ID: #N`) to auto-resolve `bug_reports`, and dispatches autofix briefs.
4. **Workspace Mirror & Reports (`WorkspaceSyncService`, `ReportingService`):** Mirrors goals to Google Calendar + 4-tab Master Google Sheet (`Daily_KPIs`, `Goals_Board`, `Bug_Reports`, `Codebase_PRs`) across multi-property bindings, optionally reconciles goal targets/statuses from the Sheet, and snapshots daily KPIs / weekly founder briefs.

---

## 1. Initiation Surfaces

| Workflow Area | HTTP REST Endpoints | Scope | MCP / Telegram / Cron |
| :--- | :--- | :--- | :--- |
| **Analytics & Sources** | `GET /analytics/summary`, `/pages`, `/intel/status`, `/sources`, `PUT /analytics/sources`, `POST /analytics/sync`, `GET/POST /analytics/pr-lift*` | `dashboard:read` / `write` | MCP `analytics_sync`, `seo_opportunities`, `seo_intel_status`, `seo_pr_lift_report`; Worker `analytics_sync`; Cron `analytics_daily_sync` (`30 1 * * *`), `weekly_seo_opportunities_scan` (`30 3 * * 1`, Hermes only) |
| **Growth Goals** | `GET/POST/PATCH/DELETE /goals`, `POST /goals/evaluate` | `dashboard:read` / `write` | MCP `goals_list`, `goals_create`, `goals_update`, `goals_evaluate_and_rollover`; Worker `goals_evaluate`; Cron `goals_daily_evaluate_and_rollover` (`50 1 * * *`) |
| **GitHub Bugs & PRs** | `GET/POST/PATCH /bugs`, `POST /bugs/push-github-batch`, `/bugs/{id}/push-github`, `/trigger-autofix`, `/link-goal`, `GET /prs`, `POST /prs/sync-github` | `dashboard:read` / `write` | MCP `bugs_list`, `bugs_create`, `bugs_update`, `github_sync`, `prs_list`; Cron `github_daily_sync` (`45 1 * * *`, **no Scheduler fallback**) |
| **Workspace Sync Bindings** | `GET /workspaces/sync/status`, `/discover`, `PUT /sync/bindings`, `DELETE /sync/bindings/{id}`, `POST /sync/create-calendar`, `/create-sheet`, `/sync/run`, `/sync/reconcile-goals` | `dashboard:read` / `write` | MCP `workspace_sync_ops`, `workspace_drive_search`, `workspace_calendar_list`, `workspace_sheets_read`; Cron `workspace_ops_daily_mirror` (`0 2 * * *`, **no Scheduler fallback**) |
| **Snapshots & Weekly Brief** | `GET /overview`, `/reports/weekly`, `POST /reports/snapshot`, `GET /audit` | `dashboard:read` / `write` | MCP `metrics_snapshot_run`, `reporting_generate_weekly`, `weekly_report_generate`; Telegram `/report`; Worker `metrics_snapshot`; Cron `metrics_snapshot` (`35 1 * * *`), `weekly_growth_brief` (`0 8 * * 1`, Hermes only) |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Analytics Sync, Cooldowns & Anomaly Auto-Bug Pipeline

```mermaid
flowchart TD
  Sync["AnalyticsService.sync(days_back=5, inspect_limit=20, force=False)"] --> Guard{"SyncGuard cooldown check (OAS_SYNC_COOLDOWN_ANALYTICS_HOURS=6h)"}
  Guard -->|"Fresh & !force"| Skip["Return cached cooldown summary"]
  Guard -->|"Due or force"| Resolve["Resolve workspace_sync_bindings (GSC + GA4 property_key list) OR .env fallback"]
  Resolve --> GSC["GscClient: fetch_daily_rollup + fetch_page_metrics -> upsert seo_daily_metrics & seo_page_metrics\n+ inspect top URLs under OAS_GSC_INSPECT_DAILY_LIMIT (100/day PT)"]
  Resolve --> GA4["Ga4Client: fetch_site_daily_report + fetch_landing_page_metrics (normalize_page_url)"]
  GSC --> Regress{"Inspect PASS -> FAIL / NEUTRAL OR 7d clicks drop >= 30% WoW (min_prev_clicks >= 10)?"}
  GA4 --> Lift["evaluate_seo_pr_lifts() (+14d / +28d CTR delta vs baseline)"]
  Regress -->|"Anomaly detected & no open anomaly bug for URL"| Bug["Create BugReport (source='gsc_anomaly', severity='high') + critical telegram.alert"]
  GSC --> State["Update sync_state + audit_log('analytics.synced')"]
```

- **Low-CTR Opportunities (`list_seo_opportunities`):** Queries pages matching `min_impressions=300`, `max_ctr=0.025`, `pos_min=4.0`, optional `pos_max`, and enriches with `SeoIntelProvider` (quota-capped `DataForSeoProvider` if configured, else `NullSeoIntelProvider`).
- **`seo_pr_lift` Tracking:** Populates 7d pre-PR baselines, then computes `+14d` and `+28d` post-merge click/CTR deltas whenever `AnalyticsService.sync()` or `evaluate_seo_pr_lifts()` runs.

---

### 2.2 Automated Goal Evaluation & `Asia/Kolkata` Rollovers (`GoalService`)

Supported automated metrics in `AUTOMATED_METRIC_KEYS` (`src/oas/services/goal_service.py`):
- **SEO / Traffic:** `gsc.clicks_daily`, `gsc.clicks_7d`, `gsc.impressions_7d`, `gsc.indexed_pages`, `ga4.sessions_daily`, `ga4.engaged_sessions_7d`
- **Outreach:** `outreach.sent_24h`, `outreach.replies_7d`, `outreach.wins_30d`
- **Engineering:** `engineering.bugs_resolved_7d`, `engineering.prs_merged_7d`

**Evaluation & Rollover Cycle (`evaluate_and_rollover`):**
1. Uses `OAS_GOAL_TIMEZONE` (default `"Asia/Kolkata"`) to compute local date boundaries.
2. Refreshes `current_value` on all active `automated_metric` goals via SQL aggregations, auto-marking `achieved` when `current_value >= target_value`.
3. Any active goal with `period_end < today_local` is finalized as `achieved` or `missed`; if `is_recurring=True`, idempotently creates the next cadence period (`daily`, `weekly`, `monthly`, `quarterly`) and immediately evaluates its baseline metric.

---

### 2.3 Bi-Directional GitHub Sync & Workspace Mirror (`EngineeringService` + `WorkspaceSyncService`)

1. **`EngineeringService.sync_github`:** Uses conditional HTTP `If-None-Match` ETags (`sync_state`) against `repos/{OAS_GITHUB_REPO}/issues` and `/pulls` to save GitHub API quota (`304 Not Modified` short-circuit). Matches merged PRs referencing `Fixes #N` or `OAS Bug ID: #N`, automatically resolving linked open `bug_reports` and optionally auto-evaluating engineering goals. `trigger_bug_autofix(bug_id)` dispatches a fix brief / PR task.
2. **`WorkspaceSyncService.sync_ops`:**
   - Acquires Calendar + Sheet bindings from `workspace_sync_bindings` (preferred) or `.env` (`OAS_GOOGLE_CALENDAR_ID`, `OAS_GOOGLE_SHEET_ID`).
   - Optionally runs **`reconcile_goals_from_sheet`** (guarded by 3-way conflict protection: `reconcile_goals=True` pulls manual Sheet target/status/title edits only when unchanged or newer, avoiding blind overwrites).
   - Upserts all goals into Google Calendar keyed cleanly by `extendedProperties.private.oas_goal_id` (preventing duplicates across runs).
   - Clears and mirrors 4 tabs in the Master Google Sheet using `valueInputOption='RAW'` (formula-injection safe): `Daily_KPIs`, `Goals_Board`, `Bug_Reports`, `Codebase_PRs`.
3. **`ReportingService`:** `capture_daily_snapshot` (cooldown `OAS_SYNC_COOLDOWN_SNAPSHOT_HOURS=1`) aggregates outreach + Growth KPIs into `metrics_snapshots`; `generate_weekly_brief` builds 7d outreach/funnel/variant A/B attribution, SEO, goals, bug/PR velocity, and external quota telemetry (Google CSE, GSC inspect, PSI v5, Email Verify API, DataForSEO) for Telegram `/report` & UI.

---

## 3. Dependencies

- **Internal Code:** [analytics_service.py](../../src/oas/services/analytics_service.py), [goal_service.py](../../src/oas/services/goal_service.py), [engineering_service.py](../../src/oas/services/engineering_service.py), [workspace_sync_service.py](../../src/oas/services/workspace_sync_service.py), [reporting_service.py](../../src/oas/services/reporting_service.py), [sync_guard.py](../../src/oas/services/sync_guard.py), [ga4_client.py](../../src/oas/infra/ga4_client.py), [gsc_client.py](../../src/oas/infra/gsc_client.py), [github_sync.py](../../src/oas/infra/github_sync.py), [workspace_ops_sync.py](../../src/oas/infra/workspace_ops_sync.py), [seo_intel_provider.py](../../src/oas/infra/seo_intel_provider.py).
- **Database Tables:** `seo_daily_metrics`, `seo_page_metrics`, `seo_pr_lift`, `growth_goals`, `bug_reports`, `codebase_prs`, `workspace_sync_bindings`, `sync_state`, `metrics_snapshots`, `api_response_cache`, `audit_log`, `outbox_events`.
- **External APIs:** Google Analytics Data/Admin API (`analytics.readonly`), Google Search Console & URL Inspection API (`webmasters.readonly`), Google Calendar API (`calendar`/`calendar.events`), Google Sheets & Drive API (`spreadsheets`, `drive.readonly`), GitHub REST API, DataForSEO API (optional).
- **Environment Variables:** `OAS_GA4_PROPERTY_ID`, `OAS_GSC_SITE_URL`, `OAS_GSC_INSPECT_DAILY_LIMIT` (`100`), `OAS_GOAL_TIMEZONE` (`Asia/Kolkata`), `OAS_GOOGLE_CALENDAR_ID`, `OAS_GOOGLE_SHEET_ID`, `OAS_GITHUB_REPO`, `OAS_GITHUB_TOKEN`, `OAS_DATAFORSEO_LOGIN`, `OAS_DATAFORSEO_PASSWORD`, `OAS_DATAFORSEO_DAILY_REQUEST_LIMIT` (`20`), `OAS_SYNC_COOLDOWN_*` (`analytics=6h`, `snapshot=1h`, `github=6h`, `workspace_ops=6h`).

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `OAS_GITHUB_REPO` and `OAS_GITHUB_TOKEN` are **set** (`bug_reports`: 3 rows, `codebase_prs`: 1 row).
  - `workspace_sync_bindings`: **0 rows**, `growth_goals`: **0 rows**.
  - `OAS_GA4_PROPERTY_ID`, `OAS_GSC_SITE_URL`, `OAS_GOOGLE_CALENDAR_ID`, `OAS_GOOGLE_SHEET_ID`, `OAS_DATAFORSEO_LOGIN`, and `OAS_DATAFORSEO_PASSWORD` are all **empty** in `.env`.
  - Current `outreach-primary` workspace account has `account_role="both"`, meaning it includes `analytics.readonly`, `webmasters.readonly`, `calendar`, `spreadsheets`, and `drive.readonly` scopes if granted during OAuth consent.
- **What To Do Next:**
  1. **Bind GA4 & GSC Properties:** Open Settings -> Workspace & Sync (`GET /api/v1/workspaces/sync/discover`) to discover connected GA4/GSC properties and save them to `workspace_sync_bindings` (or populate `OAS_GA4_PROPERTY_ID` and `OAS_GSC_SITE_URL` in `.env`).
  2. **Provision Calendar & Master Sheet:** Click **Create Calendar** / **Create Sheet** (`POST /api/v1/workspaces/sync/create-calendar`, `/create-sheet`) or bind existing IDs, then test `POST /api/v1/analytics/sync` and `POST /api/v1/workspaces/sync/run`.
  3. **Seed Initial Automated Goals:** Create recurring `weekly`/`monthly` `automated_metric` goals using keys from `AUTOMATED_METRIC_KEYS` (e.g. `outreach.wins_30d`, `gsc.clicks_7d`, `engineering.prs_merged_7d`).
  4. **Ensure Hermes Cron Runs or Trigger Syncs Manually:** `github_daily_sync` (`45 1 * * *`), `workspace_ops_daily_mirror` (`0 2 * * *`), `weekly_seo_opportunities_scan` (`30 3 * * 1`), and `weekly_growth_brief` (`0 8 * * 1`) exist in `hermes/cron.yaml` with **no** `SchedulerRuntime` fallback.
