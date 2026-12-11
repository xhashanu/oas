# Workflow 09: 3-Driver Browser Automation, Live Browser Handoff & Proxy Relay

Provides SSRF-hardened browser automation with three complementary drivers (`BrowserUseAdapter` scrubbed `.env` LLM subprocess, `HermesBrowserDriver` step-by-step CDP, and `SharedBrowserService` human-in-the-loop persistent Chromium), scoped Workspace Gmail OTP/magic-link retrieval (`WorkspaceOtpBroker`), multi-tab queue handoff, and a fail-closed HTTP/SOCKS5 upstream proxy relay (`BrowserProxyRelay`).

---

## 1. Initiation Surfaces

| Operation | HTTP REST / WebSocket | Scope | MCP / Internal |
| :--- | :--- | :--- | :--- |
| **Shared Browser Status & Context** | `GET /api/v1/browser/status`, `/context` | Owner `dashboard:write` (**`agent:mcp` blocked: `OWNER_BROWSER_FORBIDDEN`**) | `LiveBrowserView` UI |
| **Take / Release Owner Control** | `POST /api/v1/browser/take-control`, `/release` | Owner `dashboard:write` | Cancels running bot subprocess immediately on owner takeover |
| **Load Multi-Tab Human Queue** | `POST /api/v1/browser/load-human-queue` | Owner `dashboard:write` | Opens pending `needs_human_action` actions as named Chrome tabs |
| **Navigate & Complete Tab Handoff** | `POST /api/v1/browser/navigate`, `/tabs/{tab_id}/complete-handoff` | Owner `dashboard:write` | Captures cookies/storage state + re-enqueues execution |
| **Save Current Login to Vault** | `POST /api/v1/browser/save-to-vault` | Owner `dashboard:write` | Saves active portal credentials into `portal_credentials` |
| **Live Browser Visual Stream** | `WS /ws/browser/live?ticket=...` | Owner `dashboard:write` (not `agent:mcp`) | Streams noVNC (`:6080`/`:6081`) or `CdpScreencastBridge` PNG frames |
| **Configure / Test Proxy Relay** | `GET/PUT /api/v1/browser/proxy`, `POST /proxy/test` | Owner `dashboard:write` | Hot-reloads `BrowserProxyRelay` (`:8888`) via control port (`:8889`) |
| **Interactive Per-Action Handoff** | `POST /api/v1/backlinks/actions/{id}/handoff-browser`, `/handoff-complete` | `outreach:approve` | Backlink Studio inline handoff |
| **Hermes Direct CDP Browser** | — | MCP (`agent:mcp`) | MCP `browser_session_open`, `browser_session_inspect`, `browser_session_act`, `browser_session_fetch_otp`, `browser_session_close` |
| **Automated Subprocess Agent** | — | Internal service | Called by `BacklinkFunnelService` when executing `browser_use` / `hybrid` tasks |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Three-Driver Architecture & Control Arbitration

```mermaid
flowchart LR
  Task["Backlink / Discovery Browser Request"] --> Driver{"Driver Selection (browser_use_driver)"}

  Driver -->|"env_llm (auto if LLM key set)"| BU["BrowserUseAdapter\n(Scrubbed subprocess: zero OAS_* secrets,\nallowed_domains + SafeHttp target check)"]
  Driver -->|"hermes (step-by-step CDP)"| HBD["HermesBrowserDriver\n(open -> inspect -> act -> fetch_otp -> close)"]
  Driver -->|"shared browser active\n(OAS_SHARED_BROWSER_ENABLED)"| SB["SharedBrowserService + SharedBrowserManager\n(Persistent Chrome :9222 + shared_browser_lease)"]

  SB --> Lease{"shared_browser_lease state"}
  Lease -->|"human_control (takes precedence)"| Human["Owner interacts via noVNC (:6080) or CDP Screencast WS\n(bot turns defer penalty-free: BROWSER_BUSY)"]
  Lease -->|"idle / expired idle timeout"| Bot["Bot acquires lease -> opens/reuses domain tab -> executes -> exports storageState -> releases lease"]
```

### 2.2 Driver & Safety Mechanics
1. **`BrowserUseAdapter` (Isolated Subprocess Sandbox):**
   - Calls `build_scrubbed_subprocess_env()` to strip **all** `OAS_*` secrets/DB/vault vars before spawning `_browser_use_runner.py`, passing only safe OS env vars, writable `browser_runtime` XDG/harness dirs, and the single active provider API key (`GOOGLE_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `OLLAMA_HOST`).
   - Polls `cancel_check()` (e.g., if owner clicks **Take Control** in Live Browser) and gracefully aborts with `human_reason="owner_takeover"`.
2. **`HermesBrowserDriver` (Interactive MCP CDP Control):**
   - Opens isolated ephemeral Chrome (or attaches a tab on the shared browser), enforces target SSRF checks + allowed domain bounds + step limits.
   - `act()` supports `click` (CSS selector or X/Y), `fill`/`type`, `select`, `press`, `scroll`, `goto`, `wait`.
   - After every action/inspect, injects JS detectors (`_CAPTCHA_TEXT_RE`, `.g-recaptcha`, `.h-captcha`, `.cf-turnstile`, `#cf-challenge-running`) and enforces hard CAPTCHA refusal (`human_reason="captcha"`).
3. **`SharedBrowserService` & `SharedBrowserManager`:**
   - Serializes access via DB table `shared_browser_lease` (`idle`, `human_control`, `bot_running`), auto-reclaiming expired human leases after `shared_browser_human_idle_minutes` (`15` min default).
   - **Lease Change Socket Cutover (`WebSocketManager.on_browser_lease_changed`):** Immediately closes mismatched interactive (`:6080`) or read-only (`:6081`) WebSocket streams with code `1012` whenever the lease transitions so the owner never keeps stale input control.
   - **Multi-Tab Queue Handoff:** `load_human_queue` opens batches of `needs_human_action` URLs; after the owner solves a CAPTCHA or signs in, `complete_tab_handoff` exports encrypted cookies (`storage_state_json`) to `backlink_browser_sessions` + `BacklinkAction` and can re-enqueue `backlink_execute_action`.
4. **Scoped Workspace OTP & Magic-Link Broker (`WorkspaceOtpBroker`):**
   - Resolves an `active` `outreach`/`both` Workspace account with `gmail.readonly` (prefers `browser_use_otp_account_label` -> BrandKit `support_email` -> first eligible account).
   - Polls `in:anywhere newer_than:1d` (including Spam/Trash), enforces recipient/plus-address match & domain/auth-provider (`DEFAULT_AUTH_ALLOWED_DOMAINS`: Auth0, Clerk, Supabase, Google, Okta, etc.) match, extracts 4–8 char OTP codes (`extract_otp_code`), or validates verification URLs against SSRF before allowing follow-through (`off_domain_verify_url` blocks unrecognized external links).
5. **Fail-Closed Proxy Relay (`BrowserProxyRelay` + `ProxyRelayControlServer`):**
   - Chromium always points at `127.0.0.1:8888` (`shared_browser_proxy_relay_port`).
   - Upstream credentials never sit in Chromium launch flags or profile prefs; they are pushed dynamically to `127.0.0.1:8889` (`Authorization: Bearer <OAS_BROWSER_RELAY_TOKEN>`) via `sync_proxy_to_relay()`.
   - When `fail_closed=True` (default) and the upstream proxy or relay config is unreachable (e.g., `require_sync=True` prior to sync), outbound tunnels abort rather than leaking the host IP—and worker jobs defer cleanly (`BROWSER_PROXY_UNREACHABLE`).

---

## 3. Dependencies

- **Internal Code:** [shared_browser_service.py](../../src/oas/services/shared_browser_service.py), [shared_browser_manager.py](../../src/oas/infra/shared_browser_manager.py), [browser_use_adapter.py](../../src/oas/infra/browser_use_adapter.py), [hermes_browser_driver.py](../../src/oas/infra/hermes_browser_driver.py), [browser_runtime.py](../../src/oas/infra/browser_runtime.py), [browser_proxy_relay.py](../../src/oas/infra/browser_proxy_relay.py), [workspace_otp_broker.py](../../src/oas/infra/workspace_otp_broker.py), [ws.py](../../src/oas/transport/api/ws.py), [routes/browser.py](../../src/oas/transport/api/routes/browser.py).
- **Database Tables:** `shared_browser_lease`, `backlink_browser_sessions`, `backlink_actions`, `portal_credentials`, `workspace_accounts`, `system_config`, `audit_log`.
- **Docker / Sidecar Deployment:** [deploy/browser/docker-compose.yml](../../deploy/browser/docker-compose.yml) (exposes Chromium `:9222`, noVNC `:6080`/`:6081`, proxy relay `:8889`).
- **Python Packages:** `browser_use` (`1.0.12` vendored / installed), `playwright`, `cdp_use`, `websockets`, `python_socks`, `beautifulsoup4`.
- **Environment & `RuntimeConfig` Keys:**
  - `.env`: `OAS_BROWSER_USE_ENABLED` (`true`), `OAS_BROWSER_USE_DRIVER` (`auto`), `OAS_BROWSER_USE_LLM_PROVIDER` (`auto` inheriting `OAS_LLM_*`), `OAS_BROWSER_USE_HEADLESS`, `OAS_BROWSER_USE_DAILY_LIMIT`, `OAS_SHARED_BROWSER_ENABLED` (`false` default), `OAS_SHARED_BROWSER_MODE` (`cdp_screencast` | `novnc_proxy`), `OAS_SHARED_BROWSER_CDP_URL` (`http://127.0.0.1:9222`), `OAS_SHARED_BROWSER_VNC_WS_URL`, `OAS_SHARED_BROWSER_VNC_READONLY_WS_URL`, `OAS_SHARED_BROWSER_PROXY_RELAY_PORT` (`8888`), `OAS_SHARED_BROWSER_RELAY_CONTROL_URL` (`http://127.0.0.1:8889`), `OAS_BROWSER_RELAY_TOKEN`, `OAS_BROWSER_RELAY_REQUIRE_SYNC` (`true`), `OAS_BROWSER_PROXY_ALLOW_LOCAL_UPSTREAM`.

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `browser_use`, `playwright`, `cdp_use`, and `python_socks` are all **installed** in `.venv`.
  - `OAS_BROWSER_USE_ENABLED=true`, `OAS_BROWSER_USE_DRIVER=auto` (resolves LLM credentials from `OAS_LLM_API_KEY`/`BASE_URL`/`MODEL`).
  - `OAS_SHARED_BROWSER_ENABLED=false` (shared persistent Chrome & Live Browser WS streaming off by default); `OAS_BROWSER_RELAY_TOKEN` is **empty** (auto-ephemeral fallback if `shared_browser_enabled=false`, validated `>= 24` chars if `shared_browser_enabled=true`).
  - `chromium`/`google-chrome` is not on Windows PATH (`browser_runtime.resolve_chromium_executable` searches Playwright / `OAS_PLAYWRIGHT_EXECUTABLE_PATH` locations).
- **What To Do Next:**
  1. **To Enable Live Browser Interactive Handoffs:** Either set `OAS_SHARED_BROWSER_ENABLED=true` + `OAS_SHARED_BROWSER_MODE=cdp_screencast` (with local Playwright/Chrome) OR launch the sidecar container (`docker compose -f deploy/browser/docker-compose.yml up -d`) with `OAS_SHARED_BROWSER_MODE=novnc_proxy` and a strong `OAS_BROWSER_RELAY_TOKEN`.
  2. **Verify Chromium Executable Locally:** Run `.venv\Scripts\python.exe -m playwright install chromium` if Playwright's bundled browser has not been downloaded yet.
  3. **Verify Upstream Proxy Before Enabling:** If configuring an HTTP/SOCKS5 upstream proxy in Settings, always click **Test Proxy** (`POST /api/v1/browser/proxy/test`) before enabling `fail_closed=true` to avoid pausing all browser jobs on an unreachable proxy.
