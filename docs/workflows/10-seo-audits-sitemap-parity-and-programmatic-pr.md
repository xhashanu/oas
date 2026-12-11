# Workflow 10: Claude-SEO v2.5.0 Audits, Sitemap Parity, Programmatic PRs & Lift

Runs multi-pillar page SEO/GEO audits (`SeoAuditService` + `SeoAuditor`) with optional Playwright SPA hydration comparison (`SpaRenderer`) and Google PageSpeed v5/CrUX CWV telemetry (`PageSpeedClient`), verifies `/sitemap.xml` parity against the live catalog, generates selective root AI files (`robots.txt`, `llms.txt`) and MySQL SQL+JSON remediation migrations via `GitUpdaterAdapter` PRs, and tracks closed-loop `+14d` / `+28d` CTR/click lift (`seo_pr_lift`).

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / Worker / Cron / UI |
| :--- | :--- | :--- | :--- |
| **List / View SEO Audits** | `GET /api/v1/seo-audits`, `/{audit_id}` | `dashboard:read` | Growth & SEO UI (`SeoAuditStudioView`) |
| **Run URL / Batch SEO+GEO Audit** | `POST /api/v1/seo-audits/run` | `dashboard:write` | MCP `seo_audit_run`; Worker `seo_audit_batch`; Cron `weekly_seo_audit_batch` (`0 4 * * 1`, both Hermes & Scheduler fallback) |
| **Run Sitemap Parity Audit** | `POST /api/v1/seo-audits/sitemap-parity` | `dashboard:write` | MCP `seo_sitemap_parity_audit` |
| **Generate Remediation GitHub PR** | `POST /api/v1/seo-audits/{audit_id}/propose-pr` | `dashboard:write` | MCP `seo_audit_propose_pr` |
| **View / Evaluate Post-Merge Lift** | `GET /api/v1/analytics/pr-lift`, `POST /analytics/pr-lift/evaluate` | `dashboard:read` / `write` | MCP `seo_pr_lift_report` (`evaluate=True|False`) |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Audit, SPA Hydration & CWV Pipeline (`SeoAuditor.audit_url` -> `SeoAuditService`)

```mermaid
flowchart TD
  Req["audit_url(url, check_internal_links, check_spa, fetch_cwv)"] --> Cooldown["SyncGuard cooldown check (seo_audit:{url}, OAS_SEO_AUDIT_COOLDOWN_HOURS=6h) unless force=true"]
  Cooldown --> Fetch["SafeHttpClient.get(url) + fetch /robots.txt & /llms.txt"]
  Fetch --> Links["Optional check_internal_links -> LycheeAdapter.scan_html()"]
  Links --> Static["SeoAuditor.analyze_html():\n1. Technical Score (25%) — HTTP 200, canonical, noindex, redirect hops, hreflang\n2. On-Page Score (25%) — title, meta desc, H1, word count, img alt\n3. Schema Score (20%) — JSON-LD parsing & schema types\n4. GEO 5-Pillar Score (30%) — Citability (25%), Structural Readability (20%), Authority/E-E-A-T (20%), Multi-Modal (15%), Technical AI Access (20%)\n+ Anti-Gaming Penalty (-50 citability & authority if flagged)"]
  Static --> SPA{"check_spa=true & SpaRenderer available?"}
  SPA -->|"Yes"| Play["Headless Playwright render (abort media/font, <=60 subrequests, SSRF IP route validation)"]
  Play --> Drift["Detect hydration drift:\n- canonical_drift (-20 tech)\n- noindex_drift (-35 tech)\n- schema_drift (-25 schema)\n- primary prose JS-only (-15 onpage)"]
  Drift --> CWV{"fetch_cwv=true?"}
  SPA -->|"No"| CWV
  CWV -->|"Yes"| PSI["PageSpeedClient (24h api_response_cache, PT daily quota, CrUX field preferred over PSI lab)\nPenalize poor LCP (>2500ms) / INP (>200ms) / CLS"]
  PSI --> Persist["Persist seo_audits + seo_audit_issues + audit_log + ws.broadcast"]
  CWV -->|"No"| Persist
```

1. **Sitemap Parity (`audit_sitemap_parity`):**
   - Parses `{origin}/sitemap.xml` (and child sitemap indexes up to `max_child_sitemaps=50`), compares discovered URLs against indexable catalog routes (`SiteCatalogAdapter`), probes sampled URLs up to `probe_limit` (`OAS_SITEMAP_PROBE_LIMIT`), and flags missing indexables, non-indexable sitemap leaks, redirects, or noindex mismatches.
2. **Batch Orchestration (`SeoAuditService.run_batch`):**
   - If explicit `urls` are omitted, automatically pulls high-impression / low-CTR `seo_opportunities` from Analytics, falling back to top catalog indexable URLs (bounded by `OAS_SEO_AUDIT_MAX_BATCH=20`).

---

### 2.2 Selective Remediation PR & Closed-Loop Lift (`generate_fix_pr` & `seo_pr_lift`)

```mermaid
flowchart TD
  Prop["generate_fix_pr(audit_id, patch_operations?, create_root_ai_files)"] --> Extract["Collect auto_fixable issues + remediation_proposals"]
  Extract --> Type{"Root AI Files OR Page/Sitemap Remediation?"}
  Type -->|"create_root_ai_files=true"| Root["Stage robots.txt (suggested AI crawler rules) & llms.txt into OAS_SITE_PUBLIC_DIR"]
  Type -->|"Selective Tool / Sitemap Issue"| SQL["Generate idempotent MySQL SQL + JSON seed migrations:\n- tools_registry (is_indexable updates)\n- tools_seo_content (structured SEO/JSON-LD upsert)"]
  Root --> Apply["UpdaterService.apply_patch_plan(dry_run)\n(Tier limits + GitUpdaterAdapter worktree + GitHub PR)"]
  SQL --> Apply
  Apply -->|"PR Created (non-dry-run)"| Lift["Persist seo_pr_lift baseline (7d GSC metrics) + auto-create 28d GrowthGoal if closed-loop target matches"]
  Lift --> Eval["Later: AnalyticsService.evaluate_seo_pr_lifts()\nBackfills baselines -> measures +14d & +28d CTR/click deltas vs baseline"]
```

- **Selective Patch Design:** Never overwrites unrelated files; tool-page metadata fixes target deterministic migration files under `OAS_SITE_MIGRATIONS_DIR` updating `tools_registry` and `tools_seo_content` cleanly.
- **Root AI File Auto-Open (`Tier 2`):** Under `autonomy_tier="tier2"` with `auto_approve_root_seo_prs=True`, PRs touching *only* `{robots.txt, llms.txt, ai-catalog.json}` bypass draft-only status and open as ready-for-review PRs.

---

## 3. Dependencies

- **Internal Code:** [seo_audit_service.py](../../src/oas/services/seo_audit_service.py), [seo_auditor.py](../../src/oas/infra/seo_auditor.py), [spa_renderer.py](../../src/oas/infra/spa_renderer.py), [pagespeed_client.py](../../src/oas/infra/pagespeed_client.py), [updater_service.py](../../src/oas/services/updater_service.py), [git_updater.py](../../src/oas/infra/site_adapters/git_updater.py), [sync_guard.py](../../src/oas/services/sync_guard.py).
- **Database Tables:** `seo_audits`, `seo_audit_issues`, `seo_pr_lift`, `seo_daily_metrics`, `seo_page_metrics`, `codebase_prs`, `growth_goals`, `sync_state`, `api_response_cache`, `system_config`.
- **External APIs:** Target site HTTP (`SafeHttpClient`), Google PageSpeed Insights v5 API (`googleapis.com/pagespeedonline/v5/runPagespeed`), GitHub REST API (`pulls`).
- **Python Packages & Binaries:** `beautifulsoup4`, `playwright` (Chromium for `SpaRenderer`), `git`, optional `lychee` / `php`.
- **Environment & `RuntimeConfig` Keys:**
  - `.env`: `OAS_SEO_AUDIT_COOLDOWN_HOURS` (`6`), `OAS_SEO_AUDIT_MAX_BATCH` (`20`), `OAS_SITEMAP_PROBE_LIMIT` (`50`), `OAS_PAGESPEED_API_KEY`, `OAS_PAGESPEED_ENABLED` (`true`), `OAS_PAGESPEED_DAILY_LIMIT` (`100`), `OAS_SITE_PUBLIC_DIR`, `OAS_SITE_MIGRATIONS_DIR`, `OAS_REPO_PATH`, `OAS_GITHUB_REPO`, `OAS_GITHUB_TOKEN`.
  - `RuntimeConfig`: `autonomy_tier`, `max_pages_per_pr`, `auto_approve_root_seo_prs`.

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `seo_audits` has **22** rows, `codebase_prs` has **1** row.
  - `playwright` is installed in `.venv` for `SpaRenderer` hydration audits; `OAS_REPO_PATH`, `OAS_SITE_PUBLIC_DIR`, and `OAS_GITHUB_*` are configured.
  - `OAS_PAGESPEED_API_KEY` and `OAS_SITE_MIGRATIONS_DIR` are **absent** from `.env` (PageSpeed works unauthenticated under lower Google limits / uses `OAS_PAGESPEED_ENABLED=true`, `100`/day cap; verify `OAS_SITE_MIGRATIONS_DIR` default matches target repo layout before generating SQL migration PRs).
- **What To Do Next:**
  1. **Add `OAS_PAGESPEED_API_KEY`** if running frequent `fetch_cwv=true` batch audits to prevent unauthenticated PSI v5 HTTP `429` throttling.
  2. **Connect GSC Property ([Workflow 11](./11-growth-analytics-goals-engineering-and-workspace-sync.md)):** Without synced `seo_page_metrics`, `run_batch()` cannot prioritize low-CTR ranking opportunities or compute `+14d`/`+28d` `seo_pr_lift` CTR deltas.
  3. **Audit Target Repo Migration Path:** Confirm the target repo's SQL/JSON migration directory aligns with `Settings.site_migrations_dir` before triggering `propose-pr` on non-root pages.
