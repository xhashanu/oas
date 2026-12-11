# Workflow 03: Prospect Discovery, Catalog Matching & Domain 360°

Handles search-driven broken-link and non-broken outreach opportunity discovery (`broken_link`, `brand_mention`, `competitor_resource`, `topic_match`), SSRF-safe crawling under `robots.txt`/politeness controls, contact & email extraction (including Cloudflare & obfuscation decoders), BM25 catalog matching against the target site (`toolbox24.org`), and unified domain-centric 360° management.

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / CLI / Cron |
| :--- | :--- | :--- | :--- |
| **List/Create/Edit Search Queries** | `GET/POST/PATCH/DELETE /api/v1/queries` | `dashboard:read` / `write` | MCP `queries_list`, `queries_add`; Settings UI -> Discovery tile |
| **Seed Initial Search Queries** | — | Local shell | CLI `oas db seed-queries` |
| **Enqueue Discovery Batch** | `POST /api/v1/queries/{id}/run` | `jobs:enqueue` | MCP `discovery_enqueue`; Worker `discovery_run`; Cron `discovery_crawl` (`0 2 * * *`, both Hermes & Scheduler fallback) |
| **Check Search Provider Quota** | `GET /api/v1/queries/search-status` | `dashboard:read` | `SearchRouter` status (Serper/SerpAPI/Brave/Google CSE) |
| **Ad-Hoc Search / Mode Scan** | `POST /api/v1/queries/test-search`, `POST /api/v1/queries/discover-mode` | `dashboard:write` | MCP `discovery_scan_url_lychee`, `discovery_run_mode` (`broken_link`, `brand_mention`, `competitor_resource`, `topic_match`) |
| **Manual Prospect CRUD & Contact Promote** | `GET/POST/PATCH/DELETE /api/v1/prospects`, `POST /api/v1/prospects/{id}/promote-contact` | `dashboard:read` / `prospects:write` / `dashboard:write` | MCP `prospects_list`, `prospect_search`, `prospects_create`; Domains UI |
| **Browse / Sync Site Catalog** | `GET /api/v1/catalog/summary`, `/routes`, `POST /catalog/match`, `POST /catalog/sync` | `dashboard:read` / `write` | CLI `oas db sync-catalog`; SEO & Catalog UI |
| **Domain 360° Hub & Next Plays** | `GET /api/v1/domains`, `POST /domains`, `GET /domains/{id}`, `PATCH /domains/{id}` | `dashboard:read` / `write` / `prospects:write` | MCP `domains_list`, `domain_360`; `DomainsView` & `Domain360Sheet` |
| **Verify Domain Backlinks Now** | `POST /api/v1/domains/{id}/verify-links` | `dashboard:write` | Domain 360° drawer (`DomainProspectService.verify_domain_links`) |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Search & Discovery Pipeline (`DiscoveryService`)

```mermaid
flowchart TD
  Trig["discovery_run job (max_queries) or MCP discovery_run_mode"] --> QPick["Pick due enabled queries from query_queue (cadence_hours)"]
  QPick --> Search["SearchRouter: cache (24h api_response_cache) -> Serper -> SerpAPI -> Brave -> Google CSE (daily cap)"]
  Search --> Fetch["Acquire DomainPolitenessLimiter (robots.txt + Crawl-Delay + 429/503 Retry-After)"]
  Fetch --> SafeHTTP["SafeHttpClient.get(url) (DNS pinning, no private/metadata IPs, max 2 MiB, <=3 redirects)"]

  SafeHTTP --> Mode{"discovery_mode?"}
  Mode -->|"broken_link"| Lychee["LycheeAdapter.scan_html (sanitized HTML stub -> lychee binary or SafeHttpClient)"]
  Lychee --> VerifyBroken["Soft-404 check + live HTTP verify + optional Wayback CDX check"]
  Mode -->|"brand_mention / competitor_resource / topic_match"| NonBroken["Check non-linked brand mentions, competitor pages, or topical articles"]

  VerifyBroken --> Match["SiteCatalogAdapter.search (BM25 over StaticJson or MariaDB catalog)"]
  NonBroken --> Match
  Match --> Extract["Contact Extractor: HTML mailto/text + decode_cloudflare_email + [at]/[dot] deobfuscator + author/role + domain_email_intel pattern inference"]
  Extract --> Guard["GuardrailPolicyEngine('prospect.create') -> suppression_list check + canonical_key dedupe"]
  Guard --> Save["Ensure target_domains row + upsert prospects (+ secondary_contacts_json) + audit_log + ws.broadcast"]
```

1. **Politeness & SSRF Safety (`DomainPolitenessLimiter`, `SafeHttpClient`, `LycheeAdapter`):**
   - `DomainPolitenessLimiter` fetches and caches `{origin}/robots.txt` for 24h in `api_response_cache` (`robots_txt:{origin}`), enforces `Crawl-Delay`, and raises `RobotsDisallowedError` when disallowed. On `429`/`503`, applies exponential backoff (or `Retry-After` clamped `[5s, 900s]`), shared across workers via Redis when configured.
   - `SafeHttpClient` validates scheme (`http`/`https`), rejects embedded URL credentials, resolves DNS and blocks loopback/private/link-local/cloud-metadata IPs (`169.254.169.254`, etc.), and pins the validated IP with explicit TLS SNI.
   - `LycheeAdapter.sanitize_html_for_lychee()` strips `mailto:`/`javascript:`/`file:`/private URLs into a safe minimal HTML stub before running `lychee` CLI (if `OAS_LYCHEE_BIN` resolves on PATH) or falls back transparently to concurrent `SafeHttpClient` link probing.
2. **Contact Extraction & Secondary Contact Storage (`email_verifier.py` helpers + `DiscoveryService`):**
   - Scans page & `/contact` / `/about` pages (if linked) for raw emails, Cloudflare `/cdn-cgi/l/email-protection#` & `data-cfemail` hex obfuscation (`decode_cloudflare_email`), and `[at]`/`(at)`/`[dot]`/`(dot)` obfuscation (`deobfuscate_emails_from_html`).
   - Infers pattern formats (e.g. `first.last`, `flast`) via `infer_email_pattern()` and persists high-confidence patterns into `domain_email_intel`. If no email is extracted directly but `contact_name` + a learned pattern exist, generates pattern candidates (`contact_source="pattern_guess"`).
   - Stores additional discovered contacts in `prospects.secondary_contacts_json`; operators can promote any secondary contact to primary via `ProspectService.promote_secondary_contact()`.
3. **Catalog Matching & Live Catalog Sync:**
   - `SiteCatalogAdapter` uses `MariaDBCatalogAdapter` (when `OAS_PROD_DB_URL` is configured, caching in RAM for 45 min) or `StaticJsonCatalogAdapter` (`OAS_CATALOG_JSON_PATH`, currently active) indexed with a pure-Python BM25 engine (`_CatalogBM25Index`).
   - `POST /api/v1/catalog/sync` or `oas db sync-catalog` executes `scrape_live_catalog` (`live_scraper.py`), pulling `{site_base_url}/sitemap*.xml`, `/ai-catalog.json`, and converter JS bundles to overwrite `data/catalog.json` and hot-reload the in-memory BM25 index.

### 2.2 Domain 360° Aggregation & `compute_next_plays` (`DomainProspectService`)

- Every discovered or manually added prospect, backlink action, or portal credential automatically calls `ensure_target_domain_in_uow()` to link to `target_domains`.
- `get_domain_360(domain_id)` returns:
  - Domain profile + `domain_email_intel` + `robots_txt_status` + `saved_profiles_count`.
  - Achieved counters (`live_links`, `verified_profiles`, `merged_prs`, `positive_replies`).
  - Related `opportunities` (`prospects` + `backlink_actions`), `contacts`, `drafts`, `emails_sent`, `replies`, `portal_credentials`, `backlink_browser_sessions`, and a merged chronological `timeline[:150]`.
  - Deterministic **`compute_next_plays()`** recommendations (e.g., verify due live links, promote secondary contact, verify guessed email, approve pending draft, resume `needs_human_action` browser session, review pending approval backlink action).
- **Post-Win Link Verification:** Transitioning a prospect to `won` (`ProspectService.update_prospect`, `InboxService.handle_reply("log_win")`) schedules idempotent `+3d`, `+14d`, and `+30d` `link_verify` jobs (`schedule_won_link_checks_in_uow`). Running `verify_domain_links` forces live HTTP link verification across all submitted/live backlinks, won prospects, and saved portal profiles.

---

## 3. Dependencies

- **Internal Code:**
  - [src/oas/services/discovery_service.py](../../src/oas/services/discovery_service.py), [prospect_service.py](../../src/oas/services/prospect_service.py), [domain_prospect_service.py](../../src/oas/services/domain_prospect_service.py)
  - [src/oas/infra/search_providers.py](../../src/oas/infra/search_providers.py) (`SearchRouter`), [lychee_adapter.py](../../src/oas/infra/lychee_adapter.py), [http_safe.py](../../src/oas/infra/http_safe.py), [politeness.py](../../src/oas/infra/politeness.py)
  - [src/oas/infra/site_adapters/static_catalog.py](../../src/oas/infra/site_adapters/static_catalog.py), [mariadb_catalog.py](../../src/oas/infra/site_adapters/mariadb_catalog.py), [live_scraper.py](../../src/oas/infra/site_adapters/live_scraper.py)
- **Database Tables:** `query_queue`, `target_domains`, `prospects`, `domain_email_intel`, `api_response_cache`, `suppression_list`, `job_queue`, `audit_log`, `outbox_events`.
- **External APIs:** Serper (`google.serper.dev`), SerpAPI (`serpapi.com`), Brave Search, Google Custom Search JSON API, Wayback Machine CDX API (optional dead-link history), target crawl URLs.
- **Python Packages & Binaries:** `beautifulsoup4`, `httpx`, `dnspython`, `aiomysql` (optional MariaDB), optional `lychee` binary (`OAS_LYCHEE_BIN`).
- **Environment Variables:** `OAS_SERPER_API_KEY`, `OAS_SERPAPI_KEY`, `OAS_BRAVE_API_KEY`, `OAS_GOOGLE_CSE_API_KEY`, `OAS_GOOGLE_CSE_CX`, `OAS_GOOGLE_CSE_DAILY_LIMIT` (`100`), `OAS_SEARCH_CACHE_TTL_HOURS` (`24`), `OAS_CATALOG_JSON_PATH`, `OAS_PROD_DB_URL`, `OAS_LYCHEE_BIN`, `OAS_LYCHEE_CACHE_DIR`, `OAS_LYCHEE_MAX_LINKS_PER_PAGE` (`200`), `OAS_BRAND_MENTION_EXCLUDE_DOMAINS`.

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `target_domains` has **18** domains (from backlink/domain work), `prospects` has **0** rows, and `query_queue` has **0** rows (`oas db seed-queries` has not been run).
  - All 4 search API keys (`OAS_SERPER_API_KEY`, `OAS_SERPAPI_KEY`, `OAS_BRAVE_API_KEY`, `OAS_GOOGLE_CSE_API_KEY`) are **empty**, so automated search discovery (`discovery_crawl`) cannot fetch SERP results yet (direct URL scans via `discovery_scan_url_lychee` still work!).
  - `lychee` binary is **not installed on PATH**, so `LycheeAdapter` runs via `SafeHttpClient` fallback.
  - `OAS_PROD_DB_URL` is empty; catalog matching uses `OAS_CATALOG_JSON_PATH` (`StaticJsonCatalogAdapter`).
- **What To Do Next:**
  1. Run `.venv\Scripts\oas.exe db seed-queries` (or add targeted niche queries in Settings -> Discovery) to populate `query_queue`.
  2. Set at least one search provider key in `.env` (recommended: `OAS_SERPER_API_KEY` or `OAS_BRAVE_API_KEY`, optionally `OAS_GOOGLE_CSE_API_KEY` + `OAS_GOOGLE_CSE_CX` for 100/day free tier).
  3. Install `lychee` (mandatory recommended binary in production VPS setup via `deploy/CICD_GUIDE.md`) if high-volume concurrent link checking is needed.
  4. Run `POST /api/v1/catalog/sync` periodically so `data/catalog.json` stays aligned with live converter pages on `OAS_SITE_BASE_URL` (currently `https://toolbox24.org`).
