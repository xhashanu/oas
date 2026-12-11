# Workflow 06: Outbound Send Engine & Warmup Graduation

Orchestrates approved outreach delivery through staggered mailbox-pinned scheduling (`outreach_send_approved`), 3-phase idempotent `send_email` execution with rolling 24h warmup caps, quiet-hours deferral, 7d bounce circuit breaking, RFC 8058 compliance headers, manual 1:1 / reply sends, and automatic domain warmup graduation (`week_1` -> `week_2` -> `week_3_plus`).

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / Worker / Cron |
| :--- | :--- | :--- | :--- |
| **Queue Staggered Approved Batch** | `POST /api/v1/drafts/send-batch` | `outreach:approve` | MCP `outreach_send_approved`; Hermes cron `outreach_send_approved_batch` (`*/15 9-18 * * 1-5`, **no Scheduler fallback**) |
| **Send Single Draft Immediately** | `POST /api/v1/drafts/{draft_id}/send` | `outreach:approve` | Backlink Studio -> Drafts "Send Now" button |
| **Send Manual 1:1 Email / Reply** | `POST /api/v1/workspaces/{account_id}/messages/send` | `outreach:approve` | Inbox / Mailbox compose & thread reply |
| **Execute Queued Send Job** | — | Worker runtime | `WorkerRuntime` handling `job_queue` (`job_type="send_email"`) |
| **Check Warmup Progress** | `GET /api/v1/workspaces` | `dashboard:read` | MCP `warmup_status` & `oas://warmup/status` |
| **Evaluate Warmup Graduation** | — | Background / MCP | MCP `warmup_evaluate`; Worker `warmup_evaluate` (also called automatically after `metrics_snapshot`) |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Batch Scheduling, MX-Affinity Selection & Step > 1 Pinning (`outreach_send_approved`)

```mermaid
flowchart TD
  Start["send_approved_batch(account_label, limit)"] --> Pool["Build active sender pool (role in {'outreach', 'both'}, status='active', valid gmail.send scope)\nCompute remaining_24h = max(0, min(daily_cap, ceiling) - sent_24h)"]
  Pool --> Fetch["Over-fetch approved drafts (limit * 3, max 200) ordered by priority & domain"]
  Fetch --> CheckStep{"draft.step_number > 1?"}
  CheckStep -->|"Yes"| Pin["Lookup step 1 workspace_account_id -> MUST use same mailbox for thread continuity"]
  CheckStep -->|"No (Step 1)"| Mode{"account_label == 'auto'?"}
  Mode -->|"Specific label"| Explicit["Assign requested workspace account (fail/skip if full)"]
  Mode -->|"auto"| MX["MX-Affinity Rotation: prefer @google/Workspace sender for google_workspace MX targets if available; else lowest 24h utilization under remaining_24h"]
  Pin --> Cursor["Advance cursor_by_acct[account_id] += random(min_send_gap_seconds=90, max_send_gap_seconds=180)"]
  Explicit --> Cursor
  MX --> Cursor
  Cursor --> Tx["Transition draft: approved -> queued_send\nEnqueue job_type='send_email' (scheduled_at=cursor, idempotency_key='send_draft:{id}')"]
```

---

### 2.2 Three-Phase Idempotent `send_email` Execution (`OutreachService.execute_send_job`)

```mermaid
sequenceDiagram
  participant Worker as "WorkerRuntime"
  participant OS as "OutreachService"
  participant Verif as "EmailVerificationService"
  participant Guard as "GuardrailPolicyEngine"
  participant Gmail as "WorkspaceApiClient"
  participant DB as "SQLite / Postgres"

  Worker->>OS: "execute_send_job(draft_id, workspace_account_id)"
  Note over OS,Verif: "Phase 0 (Pre-Tx): Re-verify stale emails (> verify_cache_ttl_days=30d)"
  OS->>Verif: "verify_email(contact_email, force=False)"

  Note over OS,DB: "Phase 1 (Short DB Transaction): Guardrails + Atomic Claim"
  OS->>DB: "Load draft, prospect, workspace_account, domain_email_intel, suppression_list, sent_24h, bounce_7d"
  OS->>Guard: "evaluate('outreach.send', PolicyContext, RuntimeConfig)"
  alt Quiet Hours Active
    Guard-->>OS: "QUIET_HOURS_ACTIVE"
    OS-->>Worker: "ExternalRateLimitError -> penalty-free defer until quiet hours end"
  else Bounce Rate >= bounce_rate_breaker_pct
    OS->>DB: "Trip outbound_paused=True ('system:circuit_breaker') + telegram.alert"
  else Allowed
    OS->>DB: "CAS transition draft: queued_send -> sending\nInsert/reserve emails_sent row (idempotent message_id, unsubscribe_token)"
  end

  Note over OS,Gmail: "Phase 2 (External Network Dispatch, No DB Lock Held)"
  OS->>OS: "Inject /u/{unsubscribe_token} into body + build RFC 5322 & RFC 8058 MIME\n(thread step > 1 via In-Reply-To, References, gmail_thread_id)"
  OS->>Gmail: "send_message(account_id, raw_b64, threadId)"

  Note over OS,DB: "Phase 3 (Short Finalization Transaction)"
  alt Send Succeeded
    OS->>DB: "draft -> sent; emails_sent -> sent (gmail_message_id, gmail_thread_id)\nprospect -> contacted; next_followup_at = now + followup_wait_days\naudit_log + ws.broadcast + invalidate gmail_list cache"
  else Network Error / Rate Limit
    OS->>DB: "draft -> failed (or error logged); emails_sent -> failed"
  end
```

#### Key Protections in Sending
- **No Double-Send Under Worker Crashes:** Because `draft` transitions `queued_send -> sending` before calling Gmail API, expired leases reaped by `WorkerRuntime` will not re-execute an already-claimed send unless reset cleanly; `idempotency_key="send_draft:{draft_id}"` deduplicates queue entries.
- **Role Safety (`ACCOUNT_ROLE_FORBIDDEN`):** Accounts with `account_role="workspace_ops"` are strictly refused for both batch outreach and `send_manual_email`.
- **Hard Ceilings:** Individual accounts are constrained by `min(acct.daily_cap, hard_ceiling)` where `hard_ceiling` is `500` for `is_trial_account=True` and `2000` otherwise. (`override_warmup=True` only bypasses `daily_cap` when caller possesses `admin:*` master scope.)
- **Manual 1:1 & Thread Replies (`send_manual_email`):** Supports free-form emails and thread replies (`gmail_thread_id`, `in_reply_to`, `references`). Automatically links replies to existing `prospect_id` via `find_for_reply_correlation()` and marks matching unhandled `replies` rows in that thread as `action_taken="manual_reply"` upon success.

---

### 2.3 Warmup Graduation State Machine (`evaluate_warmup_graduation`)

```mermaid
stateDiagram-v2
  [*] --> week_1: "New Workspace Account (daily_cap = 10)"
  week_1 --> week_2: "active_days >= 7 AND delivered_in_phase >= 25 AND 7d bounce < 2.0%\n(daily_cap -> 25, phase_started_at reset)"
  week_2 --> week_3_plus: "active_days >= 14 AND delivered_in_phase >= 100 AND 7d bounce < 2.0%\n(daily_cap -> 50, phase_started_at reset)"
```

- **Pause/Health Guard:** Skips graduation checks cleanly when `cfg.outbound_paused=True` or `acct.status != "active"`.
- **Automatic Trigger:** `WorkerRuntime._exec_metrics_snapshot()` calls `evaluate_warmup_all()` after every daily metrics snapshot, emitting `workspace.updated` (`warmup_graduated=True`) and an informational `telegram.alert` when promoted.

---

## 3. Dependencies

- **Internal Code:** [outreach_service.py](../../src/oas/services/outreach_service.py), [guardrails.py](../../src/oas/domain/guardrails.py), [enums.py](../../src/oas/domain/enums.py) (`WARMUP_CAPS`), [gmail_client.py](../../src/oas/infra/gmail_client.py) (`build_mime_raw`, `send_message`), [worker.py](../../src/oas/runtime/worker.py).
- **Database Tables:** `drafts`, `emails_sent`, `prospects`, `workspace_accounts`, `suppression_list`, `domain_email_intel`, `job_queue`, `system_config`, `audit_log`, `outbox_events`, `api_response_cache`.
- **External APIs:** Gmail API (`users.messages.send`).
- **Python Packages:** `httpx`, standard library `email.mime` / `email.utils`.
- **Environment & `RuntimeConfig` Keys:**
  - `.env`: `OAS_PUBLIC_BASE_URL`, `OAS_UNSUBSCRIBE_EMAIL`, `OAS_VERIFY_CACHE_TTL_DAYS`.
  - `RuntimeConfig`: `outbound_paused`, `min_send_gap_seconds` (`90`), `max_send_gap_seconds` (`180`), `followup_wait_days`, `bounce_rate_breaker_pct` (`3.0`), `quiet_hours_enabled`, `quiet_hours_start_hour`, `quiet_hours_end_hour`, `require_verified_to_send`, `allow_risky_catchall`, `allow_high_confidence_mailto_guess`, `min_guess_deliverability_score`, `allow_pattern_guess_send`.

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `workspace_accounts` has 1 active sender (`id=1`, `outreach-primary`, `account_role="both"`, `warmup_phase="week_1"`, `daily_cap=10`).
  - `emails_sent` has **0** rows.
  - Hermes cron `outreach_send_approved_batch` (`*/15 9-18 * * 1-5`) has **no fallback** in `SchedulerRuntime`.
- **What To Do Next:**
  1. Keep `OAS_UNSUBSCRIBE_EMAIL` set and `OAS_PUBLIC_BASE_URL` reachable before sending live campaigns so RFC 8058 unsubscribe URLs resolve cleanly.
  2. Confirm whether `WorkerRuntime` + Hermes daemon are running during business hours (`9-18 Mon-Fri`), or trigger `POST /api/v1/drafts/send-batch` manually when operating without Hermes.
  3. After accumulating 7 active sending days and 25 delivered emails at `< 2.0%` bounce rate, verify graduation triggers automatically via `metrics_snapshot` or run `warmup_evaluate` via MCP.
