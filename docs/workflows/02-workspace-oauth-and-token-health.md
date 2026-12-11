# Workflow 02: Google Workspace OAuth 2.0, DwD & Token Health

Manages Gmail & Google Workspace account onboarding (OAuth 2.0 PKCE internal flow or Service Account Domain-Wide Delegation), MultiFernet encrypted credential storage, role/scope presets (`outreach`, `workspace_ops`, `both`), automatic token refresh with distributed locking, proactive health sweeps, and token revocation on deletion.

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / Hermes / CLI |
| :--- | :--- | :--- | :--- |
| **List Workspace Accounts** | `GET /api/v1/workspaces` | `dashboard:read` | MCP `workspace_accounts_list` & `oas://workspaces/accounts` |
| **Create OAuth2 Account Shell** | `POST /api/v1/workspaces` | `dashboard:write` | Settings UI -> Workspaces tile |
| **Generate OAuth2 PKCE URL** | `POST /api/v1/workspaces/{account_id}/oauth/authorize-url` | `dashboard:write` | Settings UI "Connect Google" button |
| **Google OAuth Callback** | `GET /api/v1/workspaces/oauth/callback` | Public browser redirect (PKCE + DB state-verified) | Google OAuth consent redirect |
| **Onboard Service Account (DwD)** | `POST /api/v1/workspaces/dwd` | `admin:*` (`OAS_API_KEY` master only) | Direct API / onboarding script |
| **Test Workspace Connection** | `POST /api/v1/workspaces/{account_id}/test` | `dashboard:read` | Settings UI "Test Connection" |
| **Update Role/Status/Sender Info** | `PATCH /api/v1/workspaces/{account_id}` | `dashboard:write` | Settings UI |
| **Delete & Revoke Account** | `DELETE /api/v1/workspaces/{account_id}` | `dashboard:write` | Settings UI |
| **Proactive Token Health Sweep** | `POST /api/v1/workspaces/health-sweep` | `dashboard:write` | MCP `workspace_token_health_check`; Worker `token_health_check`; Hermes cron `workspace_token_health_daily` (`15 2 * * *`) |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Onboarding Flows (`OAuth 2.0 PKCE` vs `Service Account DwD`)

```mermaid
flowchart TD
  subgraph PKCE["Flow A: OAuth 2.0 Internal (PKCE S256)"]
    A1["POST /workspaces (label, email, from_name, account_role)"] --> A2["Resolve ROLE_SCOPE_PRESETS[role] + save WorkspaceAccount(status='needs_reauth')"]
    A2 --> A3["POST /workspaces/{id}/oauth/authorize-url"]
    A3 --> A4["Generate random code_verifier (S256 code_challenge) + state -> persist oauth_states (10m TTL)"]
    A4 --> A5["User grants consent at accounts.google.com (access_type='offline', prompt='consent', login_hint)"]
    A5 --> A6["GET /workspaces/oauth/callback?code=...&state=..."]
    A6 --> A7["Atomic consume_valid(state) in oauth_states"]
    A7 --> A8["Exchange code + code_verifier at oauth2.googleapis.com/token"]
    A8 --> A9["Verify email matches users/me/profile (if set), encrypt tokens via VaultCrypto (MultiFernet)"]
    A9 --> A10["Update WorkspaceAccount(status='active') + HTML popup close page"]
  end

  subgraph DwD["Flow B: Service Account DwD (Master Key admin:* Only)"]
    B1["POST /workspaces/dwd (label, email, from_name, service_account_json, account_role)"] --> B2["Validate client_email + private_key from JSON"]
    B2 --> B3["Persist WorkspaceAccount(auth_type='service_account_dwd') with VaultCrypto encrypted SA JSON"]
    B3 --> B4["Mint RS256 JWT assertion(sub=email) & test profile/scopes -> status='active' or raise error"]
  end
```

### 2.2 Role & Scope Separation (`ROLE_SCOPE_PRESETS`)

| Role (`AccountRole`) | Default Google Scopes | Cold Outreach Sending Allowed? | Purpose |
| :--- | :--- | :--- | :--- |
| `outreach` | `gmail.send`, `gmail.readonly`, `gmail.modify` | Yes | Dedicated cold email & OTP inbox polling |
| `workspace_ops` | `gmail.readonly`, `drive.readonly`, `calendar`, `spreadsheets`, `analytics.readonly`, `webmasters.readonly` | **No** (`ACCOUNT_ROLE_FORBIDDEN` on cold outreach) | GA4/GSC analytics, Calendar/Sheets ops sync, read-only Drive/Gmail |
| `both` | Union of `outreach` + `workspace_ops` | Yes | Single-account local/MVP setups |

> Notice `GuardrailPolicyEngine.evaluate("workspace.tool_call", ...)` enforces `account.status == "active"` and checks `required_google_scope` / `accepted_google_scopes` before every Gmail/Drive/Calendar/Sheets/GA4/GSC call.

### 2.3 Token Refresh Lock, 401 Retry & Rate-Limit Protection (`WorkspaceApiClient`)

1. **`_ensure_access_token(account_id)`:**
   - Decrypts `encrypted_creds` using `VaultCrypto` (`MultiFernet` backed by `OAS_VAULT_KEY`).
   - If `access_token` exists and `token_expires_at > now + 60s`, returns cached token immediately.
   - Otherwise acquires a distributed lock (`oas:lock:token:{account_id}`, TTL `15s` via Redis or per-process `asyncio.Lock`), reloads DB to double-check another worker didn't just refresh, then runs `_refresh_google_token`.
2. **`_refresh_google_token`:**
   - For `oauth2_internal`: posts `grant_type=refresh_token` while preserving existing `refresh_token` if Google omits it.
   - For `service_account_dwd`: signs an RS256 JWT assertion (`sub=acct.email_address`, `aud=https://oauth2.googleapis.com/token`, 1h expiry).
   - If Google returns `400 invalid_grant` or `401`, calls `_mark_needs_reauth`: sets `WorkspaceAccount.status="needs_reauth"`, emits `"workspace.needs_reauth"`, and queues a critical `"telegram.alert"`.
3. **Request Retry & Rate Limit Auto-Pause (`WorkspaceApiClient._request`):**
   - On HTTP `401` from a Google API, performs a single `force_refresh=True` retry.
   - On HTTP `429` or `403` containing `rateLimitExceeded` / `userRateLimitExceeded` / `dailyLimitExceeded` (when `pause_on_rate_limit=True`), sets `WorkspaceAccount.status="paused"`, emits a critical `"telegram.alert"`, and raises `ExternalRateLimitError`.

### 2.4 Proactive Token Health Sweep & Safe Deletion
- **`WorkspaceService.sweep_token_health`:** Scans all non-`revoked` accounts; skips `needs_reauth` / `paused`; refreshes tokens expiring within `refresh_window_minutes` (`240` min default in sweep / `1440` min in daily job); verifies DwD / Gmail profile for active accounts; marks broken credentials `needs_reauth` before scheduled sends fail.
- **`WorkspaceService.delete_account`:** Refuses deletion with `ConflictError` if any non-terminal `drafts` (`approved`, `queued_send`, `sending`) or active `job_queue` items reference that account. Performs best-effort `POST https://oauth2.googleapis.com/revoke` on `refresh_token`/`access_token`, clears cached mailbox entries (`gmail_list:{id}:`), and deletes the row.

---

## 3. Dependencies

- **Internal Code:**
  - [src/oas/services/workspace_service.py](../../src/oas/services/workspace_service.py)
  - [src/oas/infra/gmail_client.py](../../src/oas/infra/gmail_client.py) (`WorkspaceApiClient`)
  - [src/oas/infra/vault.py](../../src/oas/infra/vault.py) (`VaultCrypto`)
  - [src/oas/domain/enums.py](../../src/oas/domain/enums.py) (`ROLE_SCOPE_PRESETS`, `AccountRole`, `AccountAuthType`, `AccountStatus`)
  - [src/oas/transport/api/routes/workspaces.py](../../src/oas/transport/api/routes/workspaces.py)
- **Database Tables:** `workspace_accounts`, `oauth_states`, `drafts`, `emails_sent`, `job_queue`, `api_response_cache`, `audit_log`, `outbox_events`.
- **External APIs:** `accounts.google.com/o/oauth2/v2/auth`, `oauth2.googleapis.com/token`, `oauth2.googleapis.com/revoke`, `gmail.googleapis.com/gmail/v1/users/me/profile`.
- **Python Packages:** `cryptography` (`MultiFernet`), `PyJWT` (RS256 for DwD), `httpx`.
- **Environment Variables:** `OAS_VAULT_KEY`, `OAS_GOOGLE_OAUTH_CLIENT_ID`, `OAS_GOOGLE_OAUTH_CLIENT_SECRET`, `OAS_GOOGLE_OAUTH_REDIRECT_URI` (defaults cleanly to `{OAS_PUBLIC_BASE_URL}/api/v1/workspaces/oauth/callback`), `OAS_PUBLIC_BASE_URL`, `OAS_REDIS_URL` (optional distributed token lock).

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `OAS_VAULT_KEY`, `OAS_GOOGLE_OAUTH_CLIENT_ID`, and `OAS_GOOGLE_OAUTH_CLIENT_SECRET` are set in `.env`.
  - `OAS_GOOGLE_OAUTH_REDIRECT_URI` is empty (falls back to `{OAS_PUBLIC_BASE_URL}/api/v1/workspaces/oauth/callback`, i.e., `http://127.0.0.1:8766/api/v1/workspaces/oauth/callback`).
  - `workspace_accounts` contains **1 active account**: `id=1`, `label="outreach-primary"`, `auth_type="oauth2_internal"`, `account_role="both"`, `status="active"`, `warmup_phase="week_1"`, `daily_cap=10`.
- **What To Do Next:**
  1. **Register Redirect URI in Google Cloud Console:** Confirm `{OAS_PUBLIC_BASE_URL}/api/v1/workspaces/oauth/callback` is whitelisted in the OAuth 2.0 Client ID's Authorized Redirect URIs (especially when switching `OAS_PUBLIC_BASE_URL` to HTTPS in production).
  2. **Role Separation at Scale:** When adding dedicated sending mailboxes in production, keep `account_role="outreach"` on cold mailboxes and create a separate `account_role="workspace_ops"` account for GA4/GSC/Calendar/Sheets so ops credentials are never used for cold sending.
  3. **Ensure Proactive Health Sweeps Run:** Note that `workspace_token_health_daily` (`15 2 * * *`) exists in `hermes/cron.yaml` **without** a `SchedulerRuntime` fallback—keep Hermes running or trigger `POST /api/v1/workspaces/health-sweep` periodically if tokens sit idle >6 months.
