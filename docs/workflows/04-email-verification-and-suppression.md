# Workflow 04: 4-Tier Email Verification, Suppression & RFC 8058 Unsubscribe

Runs the Sellbird-inspired 4-tier email verification waterfall (`EmailVerificationService` + `EmailVerifier`), enforces domain-chain suppression checks across all outreach actions, and provides public scanner-safe RFC 8058 one-click opt-out handling (`/u/{token}`).

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / Background / Public |
| :--- | :--- | :--- | :--- |
| **Verify Batch of Prospects** | `POST /api/v1/prospects/verify-batch` | `dashboard:write` | MCP `prospects_verify_batch` |
| **Verify Single Prospect** | `POST /api/v1/prospects/{prospect_id}/verify` | `dashboard:write` | Domains / Prospects UI verify button |
| **Verify Ad-Hoc Email** | `POST /api/v1/prospects/verify-email` | `dashboard:write` | Pre-outreach email check |
| **Pre-Send Stale Re-Verify** | — | Automatic internal call | Invoked in `OutreachService.execute_send_job` (Phase 0) when missing or older than `verify_cache_ttl_days` |
| **Inspect Verifier & Quota Status** | `GET /api/v1/system/verifier-status` | `dashboard:read` | Settings / System diagnostics |
| **List / Check / Add / Remove Suppression** | `GET/POST/DELETE /api/v1/suppression`, `GET /suppression/check` | `dashboard:read` / `write` | MCP `suppression_check`, `suppression_add`; Auto-added on opt-outs & hard bounces |
| **Unsubscribe Confirmation Page** | `GET /u/{token}` | Public (no auth) | Email unsubscribe link opened in browser (read-only masked target) |
| **RFC 8058 One-Click Unsubscribe** | `POST /u/{token}` | Public (no auth) | Gmail / Apple Mail `List-Unsubscribe-Post: List-Unsubscribe=One-Click` POST or form button |

---

## 2. How It Is Handled in the Pipeline

### 2.1 4-Tier Verification Waterfall (`EmailVerificationService.verify_email`)

```mermaid
flowchart TD
  Start["verify_email(email, force=False)"] --> T0["Tier 0: Local Hygiene (check_local_hygiene)"]
  T0 -->|"Bad syntax / DISPOSABLE_DOMAINS / TRAP_ROLE_PREFIXES"| Invalid0["Return INVALID (cached 30d)"]
  T0 -->|"Passes Tier 0"| Sup["Check suppression_list (extract_domain_chain)"]
  Sup --> Cache{"Fresh cache in api_response_cache (< 30d)?"}
  Cache -->|"Hit & !force"| ScoreCached["Score with compute_deliverability_score() -> Return Cached"]
  Cache -->|"Miss or force"| T1["Tier 1: Keyless DNS/MX + Optional Probe (check_mx_and_probe)"]
  T1 -->|"No MX & no A/AAAA (mx_provider='none')"| InvalidMX["Return INVALID (cached 30d)"]
  T1 -->|"SMTP control probe active & conclusive"| Score1["Score + cache + update domain_email_intel"]
  T1 -->|"Inconclusive / major provider"| PreGate{"force OR pre_score >= verify_api_min_pre_score (0.35)?"}
  PreGate -->|"No"| GuessOut["Return GUESS (skipped_low_pre_score)"]
  PreGate -->|"Yes"| Quota{"email_verify_api_quota:{pt_day} < verify_api_daily_limit (100)?"}
  Quota -->|"Exhausted"| GuessQuota["Return GUESS (daily_api_quota_reached)"]
  Quota -->|"Allowed"| T2["Tier 2: External API Waterfall (ZeroBounce <-> Reoon -> EmailVerify.io)"]
  T2 -->|"Verified / Risky / Invalid"| T3["Tier 3: compute_deliverability_score() + domain_email_intel + cache"]
```

#### Waterfall Mechanics by Tier
1. **Tier 0 — Local Hygiene (`EmailVerifier.check_local_hygiene`):** Runs free before quota or cache checks. Rejects malformed RFC syntax, disposable domains (`DISPOSABLE_DOMAINS`), and role/trap prefixes (`TRAP_ROLE_PREFIXES`: `noreply`, `mailer-daemon`, `abuse`, `postmaster`, `bounce`, etc.) as `invalid`.
2. **Tier 1 — Keyless MX & Optional SMTP Control Probe (`check_mx_and_probe`):**
   - Queries `MX` records via `dnspython` (fallback `A`/`AAAA` = `implicit_a`). Empty results fail immediately as `invalid` (`mx_provider="none"`).
   - `classify_mx_provider()` tags `google_workspace`, `microsoft_365`, `proofpoint_mimecast`, `zoho`, `fastmail`, `custom`, or `none`.
   - When `OAS_VERIFY_SMTP_CONTROL_PROBE=true`, `probe_smtp_control()` runs on port 25 for custom/zoho/fastmail hosts (explicitly skipping `google_workspace`, `microsoft_365`, `proofpoint_mimecast`, and `implicit_a`), rate-limited and backoff-protected by `MxProbeLimiter` (reacts to `421`/`450`/`451`/`452` transient SMTP codes). It compares a random fake control address `oas-ctrl-<hex>@domain` vs the target address to detect catch-all servers.
3. **Tier 2 — Pluggable External API Waterfall (`verify_external_api`):**
   - Requires `force=True` or `pre_score >= OAS_VERIFY_API_MIN_PRE_SCORE` (`0.35`).
   - Enforces daily API credit limit (`OAS_VERIFY_API_DAILY_LIMIT=100` PT date) via `system_config` atomic counter `email_verify_api_quota:{YYYY-MM-DD}`.
   - Routes provider order dynamically by `mx_provider`:
     - **`google_workspace` / `microsoft_365`:** `ZeroBounceAdapter` -> `ReoonAdapter` -> `EmailVerifyIoAdapter`
     - **All other MX providers:** `ReoonAdapter` -> `ZeroBounceAdapter` -> `EmailVerifyIoAdapter`
   - Automatic failover occurs on `TransientVerificationError` (`429` or `5xx`); transient outages are **not** cached so retries stay accurate.
4. **Tier 3 — Deliverability Scoring & Caching (`compute_deliverability_score`):**
   - Produces a normalized score in `[0.0, 1.0]` combining `contact_source`, `contact_confidence`, `mx_provider`, inferred pattern confidence, generic-role penalty (`-0.10`), and catch-all adjustments (`+0.04` / `-0.08`).
   - Stores intrinsic results in `api_response_cache` (`email_verify:{email}`) for `verify_cache_ttl_days` (`30` days), updates `domain_email_intel` (`mx_provider`, `is_catch_all`, `verified_count`, `learned_pattern`), and updates `prospects.email_verification_*` columns.
   - Note: `guess` results are only cached when **no** Tier 2 API provider is configured, so adding an API key later takes effect immediately without stale cache collisions.

---

### 2.2 Suppression Domain-Chain & RFC 8058 One-Click Unsubscribe

```mermaid
sequenceDiagram
  participant User as "Recipient / Mail Client"
  participant Pub as "Public Route (/u/{token})"
  participant Sup as "SuppressionService"
  participant DB as "PostgreSQL / SQLite (Atomic Tx)"

  alt Link Scanner / Browser Prefetch (GET /u/{token})
    User->>Pub: "GET /u/{token}"
    Pub->>Sup: "get_masked_unsubscribe_target(token)"
    Sup-->>Pub: "{masked_email: 'a***z@domain.com', already_unsubscribed}"
    Note over Pub,DB: "GET NEVER mutates DB state (scanner-safe)"
  else RFC 8058 One-Click POST or Confirmation Submit (POST /u/{token})
    User->>Pub: "POST /u/{token}"
    Pub->>Sup: "suppress_by_unsubscribe_token(token)"
    Sup->>DB: "upsert suppression_list (entry_type='email', reason='opt_out', source_ref='rfc8058_one_click')"
    Sup->>DB: "drafts.cancel_for_prospect(prospect_id) -> cancelled"
    Sup->>DB: "jobs.cancel_queued_send_jobs_for_drafts(cancelled_draft_ids)"
    Sup->>DB: "prospect.status = 'suppressed'"
    Sup->>DB: "audit_log + outbox_events('ws.broadcast', suppression.added)"
    Pub-->>User: "200 HTML Confirmation"
  end
```

- **Hierarchical Matching (`extract_domain_chain`):** Checking `alice@blog.example.co.uk` evaluates the full chain (`alice@blog.example.co.uk`, `blog.example.co.uk`, `example.co.uk`), ensuring domain-level opt-outs or hard bounces block all subdomains and mailboxes under that domain across `prospect.create`, `draft.create`, `draft.approve`, and `outreach.send`.

---

## 3. Dependencies

- **Internal Code:** [email_verification_service.py](../../src/oas/services/email_verification_service.py), [email_verifier.py](../../src/oas/infra/email_verifier.py), [suppression_service.py](../../src/oas/services/suppression_service.py), [guardrails.py](../../src/oas/domain/guardrails.py), [routes/prospects.py](../../src/oas/transport/api/routes/prospects.py), [routes/suppression.py](../../src/oas/transport/api/routes/suppression.py), [routes/unsubscribe.py](../../src/oas/transport/api/routes/unsubscribe.py).
- **Database Tables:** `prospects`, `domain_email_intel`, `api_response_cache`, `suppression_list`, `emails_sent`, `drafts`, `job_queue`, `system_config` (daily quota counter), `audit_log`, `outbox_events`.
- **External APIs:** ZeroBounce (`api.zerobounce.net/v2/validate`), Reoon (`emailverifier.reoon.com/api/v1/verify`), EmailVerify.io, DNS (`dnspython`), SMTP port `25` (if probe enabled).
- **Python Packages:** `dnspython`, `httpx`, `pydantic`.
- **Environment & `RuntimeConfig` Keys:**
  - `.env`: `OAS_ZEROBOUNCE_API_KEY`, `OAS_REOON_API_KEY`, `OAS_EMAILVERIFY_API_KEY`, `OAS_VERIFY_API_DAILY_LIMIT` (`100`), `OAS_VERIFY_API_MIN_PRE_SCORE` (`0.35`), `OAS_VERIFY_CACHE_TTL_DAYS` (`30`), `OAS_VERIFY_SMTP_CONTROL_PROBE` (`false`), `OAS_PUBLIC_BASE_URL`, `OAS_UNSUBSCRIBE_EMAIL`.
  - `RuntimeConfig`: `require_verified_to_send` (`true`), `allow_risky_catchall` (`false`), `allow_high_confidence_mailto_guess` (`false`), `min_guess_deliverability_score` (`0.75`), `allow_pattern_guess_send` (`false`).

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `OAS_REOON_API_KEY`, `OAS_ZEROBOUNCE_API_KEY`, and `OAS_EMAILVERIFY_API_KEY` are **all empty**.
  - `OAS_VERIFY_REQUIRE_VERIFIED_TO_SEND=true`, `OAS_VERIFY_ALLOW_HIGH_CONFIDENCE_MAILTO_GUESS=false`, `OAS_VERIFY_SMTP_CONTROL_PROBE=false`.
  - `OAS_UNSUBSCRIBE_EMAIL` is **empty** (manual sends fallback to sender email if `public_base_url` is set; automated outreach expects configured opt-out headers).
- **What To Do Next:**
  1. **Add At Least One Tier 2 Verifier Key:** Set `OAS_ZEROBOUNCE_API_KEY` (preferred for Google Workspace / M365 prospects) and/or `OAS_REOON_API_KEY` (preferred for custom/cPanel domains).
  2. **Alternatively, Configure Mailto Policy Explicitly (If Sending Without API Credits):** Only if operating deliberately without paid verifiers, inspect enabling `verify_allow_high_confidence_mailto_guess=true` in `PATCH /api/v1/config` (allows `mailto`-scraped contacts on Google/M365 with score `>= 0.75`, never pattern guesses).
  3. **Populate `OAS_UNSUBSCRIBE_EMAIL`:** Set a valid `unsubscribe@...` address in `.env` so RFC 8058 `List-Unsubscribe` headers include both the HTTPS `/u/{token}` endpoint and fallback `mailto:` URI.
