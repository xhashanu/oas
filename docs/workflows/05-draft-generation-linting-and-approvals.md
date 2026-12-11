# Workflow 05: Draft Generation, Quality Linting & Approvals

Manages versioned outreach draft generation via null-safe Jinja2 templates (`default`, `value_first`, `concise_nudge`, `auto` + non-broken modes `brand_mention` & `topic_match`), deterministic quality/spam/link linting (`DraftLinter`), follow-up batch candidate detection, and owner approval gates (Dashboard UI, Telegram inline callbacks, and Tier 2/3 policy-gated follow-up auto-approval).

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / Telegram / Worker / Cron |
| :--- | :--- | :--- | :--- |
| **List Drafts** | `GET /api/v1/drafts` | `dashboard:read` | MCP `drafts_list` & `oas://drafts/pending`; Telegram `/drafts` |
| **Generate / Create Versioned Draft** | `POST /api/v1/drafts` | `drafts:create` | MCP `drafts_create` |
| **Edit Pending/Approved Draft** | `PATCH /api/v1/drafts/{draft_id}` | `dashboard:write` | Backlink Studio -> Drafts UI |
| **Run Preflight Quality & Link Lint** | `POST /api/v1/drafts/{draft_id}/lint` | `dashboard:write` | Automatic on `create_draft` and `edit_draft` |
| **Approve / Reject Draft** | `POST /api/v1/drafts/{draft_id}/approve`, `/reject` | `outreach:approve` | Telegram `/approve <id>`, `/reject <id>`, or inline buttons (`approve:<id>` / `reject:<id>`) — **`agent` keys blocked (`INSUFFICIENT_SCOPE`)** |
| **List Follow-Up Candidates** | `GET /api/v1/drafts/followup-candidates` | `dashboard:read` | MCP `drafts_prepare_followup_candidates` |
| **Run Follow-Up Draft Batch** | `POST /api/v1/drafts/followup-batch` | `dashboard:write` | MCP `drafts_followup_batch`; Worker `followup_draft_batch`; Hermes cron `followup_candidates_check` (`0 9 * * 1-5`, **no Scheduler fallback**) |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Draft Generation, Versioning & Linting Pipeline (`DraftService` + `lint_draft_content`)

```mermaid
flowchart TD
  Req["create_draft(prospect_id, step_number, variant, custom?)"] --> Fetch["Load Prospect, active Draft (if any), domain_outbound_count_window, suppression"]
  Fetch --> Gen["Select template: custom OR _NON_BROKEN_STEP1_TEMPLATES (brand_mention/topic_match step=1) OR _TEMPLATE_VARIANTS (default | value_first | concise_nudge)"]
  Gen --> Render["Null-safe Jinja2 SandboxedEnvironment render (fallback defaults if anchor/title missing, strip CR/LF in subject)"]
  Render --> Lint["lint_draft_content() + optional SafeHttpClient preflight on suggested_tool_url & broken_url"]
  Lint --> Guard{"GuardrailPolicyEngine('draft.create')"}
  Guard -->|"Blocked (daily_draft_cap / email not verified / domain cooldown / suppressed)"| Deny["Raise PolicyDeniedError (403)"]
  Guard -->|"Allowed"| Tx["Supersede previous active draft for (prospect_id, step) -> Insert new Draft(status='pending', is_active=True, quality_warnings_json)"]
  Tx --> Notify["audit_log + outbox 'ws.broadcast' (draft.created) + 'telegram.alert' with Approve/Reject inline buttons"]
```

1. **Template Variants & Deterministic `auto` Split (`DraftService`):**
   - Supported variants: `"default"`, `"value_first"`, `"concise_nudge"`, or `"auto"` (mapped deterministically by `(prospect_id + step_number) % len(variants)` so downstream A/B reply & conversion tracking stays reproducible).
   - For `discovery_mode` in `{"brand_mention", "topic_match"}` when `step_number == 1` and `template_variant == "default"`, uses `_NON_BROKEN_STEP1_TEMPLATES[discovery_mode]` rather than broken-link copy.
2. **Quality & Link Preflight Linter (`src/oas/domain/draft_linter.py`):**
   - **Blocking errors (`severity="error"`, block Tier 2/3 auto-approval):**
     - `EMPTY_SUBJECT`: Subject is blank.
     - `MALFORMED_UNSUBSCRIBE_PLACEHOLDER`: Mentions `UNSUBSCRIBE_URL` without exact `{{UNSUBSCRIBE_URL}}` braces.
     - `UNRENDERED_PLACEHOLDER`: Residual `{{...}}` or `{%...%}` tokens anywhere in subject or body.
     - `BROKEN_REPLACEMENT_LINK`: `suggested_tool_url` failed live HTTP preflight check.
   - **Non-blocking warnings (`severity="warning"`):**
     - `SUBJECT_TOO_LONG` (> 140 chars), `DUPLICATE_UNSUBSCRIBE_PLACEHOLDER` (> 1 copy), `BODY_TOO_SHORT` (< 20 words) / `BODY_TOO_LONG` (> 220 words), `EXCESSIVE_LINKS` (> 4 URLs), `URL_SHORTENER_DETECTED` (`bit.ly`, `tinyurl.com`, `t.co`, etc.), `SPAM_TRIGGER_PHRASES` (`100% free`, `guaranteed`, `act now`, etc.), `EXCESSIVE_PUNCTUATION`, `ALL_CAPS_SUBJECT`.

---

### 2.2 Owner Approval vs. Policy-Gated Follow-Up Auto-Approval

```mermaid
flowchart TD
  Approve["approve_draft(draft_id) or follow-up auto_approve check"] --> TierCheck{"Actor has outreach:approve / admin:*?"}
  TierCheck -->|"Yes (Owner / Dashboard / Telegram / Master Key)"| SupVerif["Evaluate GuardrailPolicyEngine('draft.approve'): suppression + verification + domain cooldown"]
  TierCheck -->|"No (Worker / Agent Tier >= 2 + auto_approve)"| AutoRules{"Check All Auto-Approval Gates:\n1. autonomy_tier in {tier2, tier3}\n2. auto_approve_verified_followups=true\n3. step_number in {2, 3}\n4. prior_step_human_approved=true\n5. email_verification_status == 'verified'\n6. blocking_errors == 0\n7. suppression + domain cooldown ok"}
  AutoRules -->|"Fails any condition"| RejectAuto["Deny (OWNER_APPROVAL_REQUIRED / DRAFT_QUALITY_BLOCKED / EMAIL_NOT_VERIFIED)"]
  AutoRules -->|"All pass"| Commit["Transition Draft: pending -> approved (approved_by='policy:tier2_auto' or actor)"]
  SupVerif --> Commit
  Commit --> SideFx["Mark prospect status='drafted' + audit_log + ws.broadcast('draft.approved')"]
```

- **Strict Human-in-the-Loop Guarantee on Step 1:** Even in `autonomy_tier="tier3"`, `GuardrailPolicyEngine._eval_draft_approve` **never** auto-approves `step_number == 1` (`OWNER_APPROVAL_REQUIRED`).
- **Follow-Up Batch (`run_followup_batch`):** Queries `uow.outreach.list_followup_candidates()` (sent step 1/2 threads past `followup_wait_days` without replies/bounces/unsubscribes), generates the next step draft via `create_draft`, and when `cfg.autonomy_tier` is Tier 2/3 with `cfg.auto_approve_verified_followups=True`, automatically promotes verified step 2/3 drafts carrying zero blocking lint errors to `approved`.

---

## 3. Dependencies

- **Internal Code:** [draft_service.py](../../src/oas/services/draft_service.py), [draft_linter.py](../../src/oas/domain/draft_linter.py), [guardrails.py](../../src/oas/domain/guardrails.py), [routes/drafts.py](../../src/oas/transport/api/routes/drafts.py), [transport/telegram/bot.py](../../src/oas/transport/telegram/bot.py).
- **Database Tables:** `drafts`, `prospects`, `emails_sent`, `suppression_list`, `audit_log`, `outbox_events`.
- **External Network (Optional Preflight):** `SafeHttpClient` GET/HEAD verification of `suggested_tool_url` and `broken_url`.
- **Python Packages:** `jinja2` (`SandboxedEnvironment`), `httpx`.
- **Environment & `RuntimeConfig` Keys:** `daily_draft_cap`, `domain_cooldown_days`, `max_contacts_per_domain`, `followup_wait_days`, `default_template_variant` (`default`|`value_first`|`concise_nudge`|`auto`), `autonomy_tier`, `auto_approve_verified_followups`, and verification toggles from [Workflow 04](./04-email-verification-and-suppression.md).

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `drafts` currently has **0** rows (blocked downstream until `query_queue` is seeded / prospects are discovered or added).
  - `OAS_TELEGRAM_BOT_TOKEN` is **empty**, so draft approval notifications written to `outbox_events` (`telegram.alert` with inline `Approve`/`Reject` buttons) will sit in `outbox_events` or fail Telegram delivery until a bot token is supplied; Dashboard (`Backlinks -> Drafts`) and API `/approve` remain usable.
  - Hermes cron `followup_candidates_check` (`0 9 * * 1-5`) has **no fallback** in `SchedulerRuntime`.
- **What To Do Next:**
  1. Supply `OAS_TELEGRAM_BOT_TOKEN` in `.env` and start `oas telegram` if mobile one-tap draft approvals are desired.
  2. Review `default_template_variant` (`auto` enables deterministic multi-variant A/B testing across `default`, `value_first`, and `concise_nudge` tracked in weekly reports).
  3. Keep Hermes active on `0 9 * * 1-5` or enqueue `followup_draft_batch` manually / via API `POST /api/v1/drafts/followup-batch` if operating standalone without Hermes.
