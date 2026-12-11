# Workflow 07: Inbox Delta Sync, DSN/OOO Triage & Site Updater PRs

Synchronizes Gmail replies incrementally via `users.history.list`, correlates inbound messages across 3 tiers to outbound threads/prospects, classifies bounces/OOOs/opt-outs/positive/question/feature replies deterministically (+ optional LLM), trips the 7d bounce breaker, handles reply dispositions (`suppress`, `log_win`, `invoke_updater`, `draft_human_reply`, `ignore`), and manages owner-approved GitHub PR creation (`UpdaterService` + `GitUpdaterAdapter`).

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / Telegram / Worker / Cron |
| :--- | :--- | :--- | :--- |
| **Sync Gmail Inbox Delta** | `POST /api/v1/workspaces/{account_id}/sync` | `dashboard:write` | MCP `workspace_inbox_sync`; Worker `inbox_sync`; Cron `inbox_delta_sync` (`*/10 * * * *`, both Hermes & Scheduler fallback) |
| **List Inbox Threads / Read Message** | `GET /api/v1/workspaces/{id}/threads`, `/{thread_id}` | `dashboard:read` | MCP `workspace_gmail_read`; UI Mailbox view |
| **Mark Thread Read** | `POST /api/v1/workspaces/{id}/threads/{thread_id}/read` | `dashboard:write` | UI Mailbox view |
| **List Replies** | `GET /api/v1/replies` | `dashboard:read` | MCP `replies_list`, `oas://replies/unhandled`; UI Replies view |
| **Handle Reply Disposition** | `POST /api/v1/replies/{reply_id}/handle` | `dashboard:write` | MCP `reply_handle` |
| **Dry-Run / Apply Direct Site PR** | — | MCP / Worker | MCP `updater_dry_run`, `deploy_pr_create`; Worker `deploy_pr` |
| **Approve / Reject Synthesized Patch Job** | `POST /api/v1/jobs/{job_id}/approve-pr`, `/reject-pr` | `dashboard:write` (not `agent`!) | Telegram callback `approve_pr:{job_id}` / `reject_pr:{job_id}` |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Incremental Delta Sync & Classification (`InboxService.sync_account` & `WorkspaceApiClient.sync_inbox_delta`)

```mermaid
flowchart TD
  Start["sync_account(account_id)"] --> LoadCursor["Load sync_state historyId for mailbox"]
  LoadCursor --> NoCursor{"No stored historyId?"}
  NoCursor -->|"Yes"| Seed["users/me/profile -> seed historyId into sync_state (0 emails parsed)"]
  NoCursor -->|"No"| Delta["GET gmail/v1/users/me/history?startHistoryId=...&historyTypes=messageAdded\n(Skip SENT/DRAFT labels; paginate nextPageToken)"]
  Delta -->|"HTTP 404 (expired historyId)"| Fallback["GET messages?q=newer_than:7d -in:sent -in:drafts (maxResults=50)\n+ refresh historyId"]
  Delta -->|"Messages found"| Parse["Fetch format=raw per message -> parse_gmail_raw_message()\n(Ignore self-sent from owner_email; parse RFC 3464 DSN bounce report)"]
  Fallback --> Parse
  Parse --> Corr["3-Tier Thread Correlation (find_for_reply_correlation):\n1. gmail_thread_id\n2. In-Reply-To / References / DSN Original-Message-ID\n3. Fallback sender address"]
  Corr --> Classify["classify_message_deterministic():\n1. DSN -> hard_bounce (1.0) / soft_bounce (0.95)\n2. Auto-Submitted / X-Autoreply / OOO regex -> ooo (0.95)\n3. Opt-out regex -> opt_out (0.95)\n4. Optional LLM JSON chat completion (positive|question|feature_request|other)"]
  Classify --> AutoSide["Auto Side-Effects:\n- hard_bounce: mark email bounced, suppress recipient, increment domain_email_intel.bounce_count, check >= bounce_rate_breaker_pct -> pause outbound\n- opt_out: upsert suppression_list, cancel pending/queued drafts & jobs, prospect -> suppressed\n- positive/question/feature_request: telegram.alert\n- Persist replies row (idempotent by gmail_message_id)"]
```

---

### 2.2 Reply Triage & Synthesized Fix PR Flow (`InboxService.handle_reply` + `UpdaterService`)

```mermaid
flowchart TD
  Handle["handle_reply(reply_id, action)"] --> Branch{"action"}
  Branch -->|"suppress"| Sup["Add email to suppression_list -> cancel drafts & queued send_email jobs -> prospect='suppressed'"]
  Branch -->|"log_win"| Win["Prospect -> 'won' -> recompute target_domains link counts\nSchedule +3d, +14d, +30d link_verify jobs\nEvaluate & roll over Goals if recurring"]
  Branch -->|"draft_human_reply"| DraftR["Persist reply disposition='draft_human_reply' for Mailbox 1:1 thread compose"]
  Branch -->|"ignore"| Ign["Persist reply disposition='ignore'"]
  Branch -->|"invoke_updater"| Upd["Updater Pipeline (explicit operations OR LLM synthesis from thread context)"]

  Upd --> Mode{"explicit operations OR LLM synthesis?"}
  Mode -->|"Explicit PatchPlan operations"| Validate["validate_reply_patch_paths() (block sensitive core paths: config/.env/auth/db)"]
  Mode -->|"No operations & LLM key set"| Synth["Read full Gmail thread + sample repo files -> LLM synthesizes PatchPlan"]
  Mode -->|"No operations & synthesis failed/unavailable"| Bug["Create BugReport ('needs_hermes_operations') + outbox 'patch_plan.synthesis_needed' + critical telegram.alert"]
  Validate --> DryRun["UpdaterService.apply_patch_plan(dry_run=True)\n(Ephemeral git worktree + validators + diff preview)"]
  Synth --> Validate
  DryRun --> WorkerOrDirect{"Queued via job_queue?"}
  WorkerOrDirect -->|"Yes (job_type='deploy_pr')"| OwnerGate["Store pending_owner_approval JSON in job_queue.result_json + telegram.alert (Approve PR / Reject PR)"]
  OwnerGate -->|"POST /jobs/{id}/approve-pr or Telegram callback"| CAS["CAS claim pending_owner_approval -> approving -> apply_patch_plan(dry_run=False)\nPush branch + GitHub PR -> codebase_prs row + telegram.alert"]
```

#### Security & Validation inside `UpdaterService` & `GitUpdaterAdapter`
- **Sensitive Path Protection (`validate_reply_patch_paths`):** Reply-driven and LLM-synthesized patches are blocked with `PolicyDeniedError("UNSAFE_SYNTHESIZED_PATH")` if any `PatchOperation.relative_path` targets protected configuration, secrets, auth, DB, or runtime code outside allowed content/frontend/route files.
- **Branch & Page Caps (`GuardrailPolicyEngine` `"deploy.pr_create"`):**
  - Direct commits to `main` or `master` are strictly blocked (`FORBIDDEN_BRANCH`).
  - Changed page count is capped by `min(cfg.max_pages_per_pr, TIER_MAX_PR_PAGES[autonomy_tier])` (`tier1=250`, `tier2=1000`, `tier3=5000`).
  - **`tier1`:** Always creates GitHub PRs in `draft=True`.
  - **`tier2`:** Opens non-draft PRs only when `auto_approve_root_seo_prs=True`, `pr_validation_passed=True`, and all touched files belong to root SEO paths (`robots.txt`, `llms.txt`, `ai-catalog.json` inside `.` or `OAS_SITE_PUBLIC_DIR`).
  - **`tier3`:** Opens non-draft PRs whenever validation passes.
- **Worktree Isolation (`GitUpdaterAdapter`):** Creates an isolated temporary `git worktree`, applies `PatchOperation` changes (`replace_text`, `write_file`, etc.), runs file validators (HTML/XML, JSON, SQL, and `php -l` when `php` is on PATH), captures unified diffs for dry-runs, pushes branches via GitHub HTTPS token (`x-access-token`), and opens PRs via GitHub REST API.

---

## 3. Dependencies

- **Internal Code:** [inbox_service.py](../../src/oas/services/inbox_service.py), [updater_service.py](../../src/oas/services/updater_service.py), [gmail_client.py](../../src/oas/infra/gmail_client.py) (`sync_inbox_delta`, `parse_dsn_bounce`, `gmail_get_thread_formatted`), [git_updater.py](../../src/oas/infra/site_adapters/git_updater.py), [guardrails.py](../../src/oas/domain/guardrails.py).
- **Database Tables:** `replies`, `emails_sent`, `prospects`, `drafts`, `suppression_list`, `domain_email_intel`, `sync_state`, `api_response_cache`, `job_queue`, `codebase_prs`, `bug_reports`, `target_domains`, `audit_log`, `outbox_events`.
- **External APIs:** Gmail API (`users/me/profile`, `users/me/history`, `users/me/messages`, `users/me/threads`), GitHub REST API (`repos/{repo}/pulls`), OpenAI-compatible LLM endpoint (`OAS_LLM_*`) for unclassified reply classification & patch synthesis.
- **Local Binaries & Python Packages:** `git` (required for worktree patching), optional `php` (for `php -l` syntax checks on PHP site files), `httpx`, `pydantic`.
- **Environment & `RuntimeConfig` Keys:**
  - `.env`: `OAS_REPO_PATH`, `OAS_GITHUB_REPO`, `OAS_GITHUB_TOKEN`, `OAS_SITE_PUBLIC_DIR`, `OAS_LLM_API_KEY`, `OAS_LLM_BASE_URL`, `OAS_LLM_MODEL`, `OAS_GMAIL_MSG_CACHE_TTL_DAYS` (`7`).
  - `RuntimeConfig`: `bounce_rate_breaker_pct`, `autonomy_tier`, `max_pages_per_pr`, `auto_approve_root_seo_prs`.

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `replies` has **2** rows, `codebase_prs` has **1** row, `bug_reports` has **3** rows, `sync_state` has **14** rows.
  - `OAS_REPO_PATH`, `OAS_GITHUB_REPO`, `OAS_GITHUB_TOKEN`, and `OAS_LLM_*` are **set** in `.env`; `git` is present on PATH.
  - `php` is **not installed on Windows PATH** (`GitUpdaterAdapter` skips `php -l` syntax verification locally when modifying PHP templates).
- **What To Do Next:**
  1. Ensure at least one initial sync has seeded `historyId` in `sync_state` for active outreach mailboxes (`POST /api/v1/workspaces/{id}/sync`).
  2. Install PHP CLI on Windows (or rely on Linux VPS / CI runners) if modifying PHP pages via `invoke_updater`, so syntax errors are caught before PR creation.
  3. Set `OAS_TELEGRAM_BOT_TOKEN` if you want real-time push alerts + inline `Approve PR` / `Reject PR` buttons for synthesized fix jobs.
