# Workflow 08: 11-Funnel Backlink Studio, Brand Kit & Portal Vault

Orchestrates 11 diversified white-hat link acquisition and brand distribution funnels (`BacklinkFunnelService`), manages canonical brand profiles and assets (`BrandKitModel`), automates discovery/preview/execution under strict tier policies and daily browser limits, tracks manual/human-assisted submissions (`+3d`/`+14d`/`+30d` link checks), and vaults portal credentials (`CredentialService` + `VaultCrypto`).

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / Worker / Cron / UI |
| :--- | :--- | :--- | :--- |
| **Stats & Funnel Catalog** | `GET /api/v1/backlinks/stats` | `dashboard:read` | MCP `backlinks_funnel_stats`; Backlink Studio UI |
| **List / Inspect Actions** | `GET /api/v1/backlinks/actions`, `/{id}` | `dashboard:read` | MCP `backlinks_actions_list`; UI Backlinks pipeline |
| **Discover Funnel Opportunities** | `POST /api/v1/backlinks/discover` | `dashboard:write` | MCP `backlinks_discover_funnel`; Worker `backlink_discover_funnel` |
| **Free-Form Browser Discovery** | `POST /api/v1/backlinks/browse` | `dashboard:write` | MCP `browser_use_browse` |
| **Prepare / Preview Action (Dry-Run)** | `POST /api/v1/backlinks/actions`, `/{id}/preview` | `prospects:write` / `dashboard:write` | MCP `backlinks_action_prepare`, `backlinks_action_preview` |
| **Approve / Reject / Bulk / Retry** | `POST /backlinks/actions/{id}/approve`, `/reject`, `/bulk`, `/retry-failed` | `outreach:approve` | Backlink Studio UI (`agent` keys denied) |
| **Execute Action / Browser Handoff** | `POST /backlinks/actions/{id}/execute`, `/handoff-browser`, `/handoff-complete`, `/resume` | `outreach:approve` | MCP `backlinks_action_execute`; Worker `backlink_execute_action` |
| **Complete Manual Submission** | `POST /api/v1/backlinks/actions/{id}/complete-manual` | `outreach:approve` | UI Manual Submit modal |
| **Verify Action Link Live** | `POST /api/v1/backlinks/actions/{id}/verify` | `dashboard:write` | Scheduled automatically at `+3d`, `+14d`, `+30d` via `link_verify` |
| **Run Automated Multi-Funnel Sweep** | `POST /api/v1/backlinks/automate` | `outreach:approve` | MCP `backlinks_run_automation`; Worker `backlink_run_automation` (`approve_eligible=False` hardcoded!); Cron `backlinks_funnel_automation` (`30 */6 * * *`) |
| **Brand Kit & Uploaded Assets** | `GET/PUT /api/v1/backlinks/brand-kit`, `POST/GET /brand-kit/assets*` | `dashboard:read` / `write` | `BrandKitModal`, `BrandKitTile` |
| **Portal Credential Vault** | `GET/POST/PATCH/DELETE /api/v1/credentials`, `/{id}/reveal`, `/{id}/verify` | `dashboard:read` / `write` | MCP `credentials_list`; Profiles & Vault UI (`ProfilesVaultView`) |

---

## 2. How It Is Handled in the Pipeline

### 2.1 The 11 Non-Broken Funnels (`FUNNEL_CATALOG`)

| Phase | Funnel Enum (`BacklinkFunnel`) | Execution Mode | Primary Pipeline Handling |
| :--- | :--- | :--- | :--- |
| **1** | `brand_profile` | `browser_use` | Browser agent / Live Browser profile creation on Crunchbase, G2, Dev.to, SaaSHub & portals + vaults login into `portal_credentials` |
| **1** | `directory_launchpad` | `browser_use` | High-DR software directory & launchpad submission + screenshot proof (`backlink_screenshots_dir`) |
| **1** | `contact_form` | `browser_use` | Resource page web-form submission (can convert from Prospects via `POST /prospects/{id}/to-contact-form`) |
| **1** | `github_awesome` | `github_api` | Inspects `CONTRIBUTING` rules on `awesome-*` GitHub repos and opens fork PRs via `OAS_GITHUB_TOKEN` (auto-open option under `tier3` / `auto_execute_awesome_draft_prs`) |
| **1** | `listicle_roundup` | `hybrid` | Finds "Best free" / "Alternatives to" roundups missing target brand |
| **2** | `embed_widget` | `widget_plg` | Generates embeddable converter widgets/SVG badges enforcing mandatory **`rel="nofollow"`** (`EMBED_REQUIRES_NOFOLLOW`) |
| **2** | `digital_pr` | `browser_use` | Journalist quote & founder pitch submission via browser automation |
| **2** | `syndication_reclaim` | `api_syndicate` | GSC-gated Dev.to/Hashnode `rel=canonical` syndication & unlinked attribution |
| **3** | `dev_marketplace` | `browser_use` | Chrome Web Store, Firefox AMO, VS Code, npm, and PyPI publisher listings |
| **3** | `wiki_citation` | `human_checklist` | Surfaces Wikipedia `{{dead link}}` & Wikidata citation opportunities for human editorial review |
| **3** | `dataset_magnet` | `dataset_publish` | Prepares benchmark dataset manifests for Zenodo (DOI), Kaggle, and Hugging Face |

---

### 2.2 Action Lifecycle, Safety Guardrails & Automation Pipeline

```mermaid
stateDiagram-v2
  [*] --> discovered: "discover_funnel / browse / prepare"
  discovered --> pending_approval: "preview() dry-run or prepare step"
  discovered --> approved: "Policy auto-approve (owner + Tier>=2safe dir or awesome PR)"
  pending_approval --> approved: "Owner POST /approve or bulk approve"
  pending_approval --> rejected: "Owner POST /reject"
  approved --> needs_human_action: "CAPTCHA / Login / Off-domain verify / Non-browser ready payload"
  approved --> submitted: "Browser submit OR GitHub PR OR complete_manual"
  needs_human_action --> submitted: "resume() after Live Browser handoff OR complete_manual"
  approved --> failed: "Browser / GitHub error"
  failed --> pending_approval: "retry-failed"
  submitted --> verified_live: "link_verify confirms live href on target page"
```

#### Key Pipeline Rules & Boundaries
1. **Policy Enforcement (`GuardrailPolicyEngine`):**
   - Rejects suppressed target domains (`suppressed_values`).
   - Strictly forbids directories demanding forced reciprocal footer links (`RECIPROCAL_LINK_FARM_REJECTED`).
   - Enforces `rel="nofollow"` on `embed_widget` outputs (`EMBED_REQUIRES_NOFOLLOW`).
   - Enforces `cfg.browser_use_daily_limit` across browser-based actions (`browser_form`, `directory_submit`, `profile_create`).
2. **Owner Approval Separation in Background Workers:** `WorkerRuntime._exec_backlink_run_automation` hardcodes `approve_eligible=False`, preventing autonomous cron loops from bypassing owner approval rules unless explicitly triggered through owner-scoped endpoints with policy flags (`funnel_auto_approve_safe_directories` / `auto_execute_awesome_draft_prs` / `auto_execute_canonical_syndication_drafts`).
3. **Non-Browser Phase 2/3 Execution Boundary (Important Observed Behavior):** In `BacklinkFunnelService.execute_action`, non-browser action types (`EMAIL_OUTREACH`, `WIDGET_EMBED`, `API_SYNDICATE`, `DATASET_PUBLISH`, `HUMAN_CHECKLIST`) transition cleanly to `needs_human_action` with prepared payloads/instructions (`email_outreach_ready`, etc.) rather than automatically calling `DraftService`/`OutreachService` or posting directly to third-party publishing APIs.
4. **Post-Submission Verification:** Every submission (`submitted`) automatically calls `schedule_backlink_action_checks_in_uow`, queueing idempotent `+3d`, `+14d`, and `+30d` `link_verify` jobs and updating `target_domains.live_links`.
5. **Portal Credential Vault (`CredentialService`):**
   - Stores login emails/usernames/passwords/notes in `portal_credentials.encrypted_secret` using `VaultCrypto` (`MultiFernet`), tracks `profile_url` & verification status, binds to `target_domains`, and logs all plaintext reveals (`POST /credentials/{id}/reveal` & `GET /backlinks/actions/{id}/credentials`) to `audit_log`.

---

## 3. Dependencies

- **Internal Code:** [backlink_funnel_service.py](../../src/oas/services/backlink_funnel_service.py), [credential_service.py](../../src/oas/services/credential_service.py), [domain_prospect_service.py](../../src/oas/services/domain_prospect_service.py), [browser_use_adapter.py](../../src/oas/infra/browser_use_adapter.py), [hermes_browser_driver.py](../../src/oas/infra/hermes_browser_driver.py), [shared_browser_service.py](../../src/oas/services/shared_browser_service.py), [guardrails.py](../../src/oas/domain/guardrails.py), [vault.py](../../src/oas/infra/vault.py).
- **Database Tables:** `backlink_actions`, `backlink_browser_sessions`, `portal_credentials`, `target_domains`, `shared_browser_lease`, `api_response_cache`, `job_queue`, `audit_log`, `outbox_events`.
- **External APIs:** GitHub REST API (fork & PR creation for `github_awesome`), Search providers (`SearchRouter`), target portals/directories via Browser automation, optional Google Workspace Gmail for OTP verification.
- **Environment & `RuntimeConfig` Keys:**
  - `.env`: `OAS_BRAND_KIT_SEED_PATH`, `OAS_BRAND_KIT_ASSETS_DIR`, `OAS_BACKLINK_SCREENSHOTS_DIR`, `OAS_VAULT_KEY`, `OAS_GITHUB_TOKEN`, `OAS_BROWSER_USE_*`.
  - `RuntimeConfig`: `funnel_auto_discover_enabled`, `funnel_auto_preview_enabled`, `funnel_auto_execute_approved`, `funnel_auto_approve_safe_directories`, `auto_execute_awesome_draft_prs`, `auto_execute_canonical_syndication_drafts`, `browser_use_enabled`, `browser_use_daily_limit`.

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `backlink_actions` has **18** rows, `target_domains` has **18** domains, and `portal_credentials` has **0** rows.
  - `OAS_BROWSER_USE_ENABLED=true`, `OAS_FUNNEL_AUTO_DISCOVER_ENABLED=true`, `OAS_FUNNEL_AUTO_PREVIEW_ENABLED=true`, `OAS_FUNNEL_AUTO_EXECUTE_APPROVED=true`, and `OAS_LLM_*` keys are populated.
  - Search keys (`OAS_SERPER_API_KEY` etc.) are **empty**, limiting automated search discovery across funnels unless using `browser_use_browse` with explicit `seed_urls_csv` / `target_url` or adding a search API key.
- **What To Do Next:**
  1. **Populate Brand Kit & Assets:** Review/edit Brand Kit (`Settings` / Backlink Studio -> Brand Kit) and upload logo/avatar assets (`POST /api/v1/backlinks/brand-kit/assets`) so directory & profile submissions use canonical copy and artwork.
  2. **Add a Search API Key for Discovery Sweeps:** Configure `OAS_SERPER_API_KEY` or `OAS_BRAVE_API_KEY` before letting `backlinks_funnel_automation` (`30 */6 * * *`) run wide discovery sweeps.
  3. **Review Existing 18 Backlink Actions:** Inspect `needs_human_action` / `pending_approval` actions in Backlink Studio, complete any interactive CAPTCHAs via [Workflow 09](./09-browser-automation-live-handoff-and-proxy.md), and save credentials to `portal_credentials`.
