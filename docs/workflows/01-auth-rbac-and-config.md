# Workflow 01: Auth, RBAC, WebSockets & Dynamic Runtime Config

Covers caller authentication (API keys, HS256 JWTs, MCP Bearer middleware), IP-based login rate limiting, single-use WebSocket tickets, RBAC scope enforcement, dynamic `system_config` mutations, and the global outbound kill switch.

---

## 1. Initiation Surfaces

| Operation | HTTP REST Endpoint | Scope | MCP / Telegram / CLI / UI |
| :--- | :--- | :--- | :--- |
| **Issue Dashboard/API JWT** | `POST /api/v1/auth/login` | Public (Key + IP rate-limited) | UI Login view (`LoginView.tsx`); authenticates `OAS_API_KEY`, `OAS_DASHBOARD_KEY`, or `OAS_AGENT_KEY` |
| **Inspect Caller Identity** | `GET /api/v1/auth/me` | Authenticated caller | Dashboard session bootstrap |
| **Mint WebSocket Ticket** | `POST /api/v1/auth/ws-ticket` | `dashboard:read` (or `admin:*`) | Used prior to opening `WS /ws/dashboard` or `WS /ws/browser/live` |
| **Read Runtime Config** | `GET /api/v1/config` | `dashboard:read` | MCP `res_config_guardrails` (`oas://config/guardrails`); Telegram `/config`; `system_status` |
| **Update Runtime Config** | `PATCH /api/v1/config` | `dashboard:write` | Settings UI -> Guardrails / Autonomy / Browser toggles; Telegram `/config <key> <value>` (subset) |
| **Global Pause Outbound** | `POST /api/v1/control/pause` | `dashboard:write` | Telegram `/pause [reason]`; Overview Pause control |
| **Global Resume Outbound** | `POST /api/v1/control/resume` | `dashboard:write` | Telegram `/resume`; Overview Resume control |
| **MCP Request Auth** | `POST /mcp`, `/sse` (`:8765`) | `agent:mcp` or `admin:*` | Hermes Agent (`MCPAuthMiddleware`) |
| **Generate Fresh Keys** | — | Local shell | `oas db keygen` |

---

## 2. How It Is Handled in the Pipeline

### 2.1 Authentication, Login Rate Limiting & RBAC Flow

```mermaid
sequenceDiagram
  participant Client as "Caller / Dashboard SPA"
  participant RL as "LoginRateLimiter"
  participant Auth as "AuthService"
  participant Deps as "FastAPI deps.py"
  participant Route as "Protected Route"

  Client->>RL: "POST /api/v1/auth/login (X-OAS-API-Key or body.api_key)"
  RL->>RL: "Resolve client IP (only trust X-Forwarded-For if OAS_TRUSTED_PROXIES matched)"
  alt Rate limit exceeded
    RL-->>Client: "HTTP 429 + Retry-After"
  else Within window
    RL->>Auth: "authenticate_api_key(secret)"
    Auth->>Auth: "hmac.compare_digest vs api_key / dashboard_key / agent_key"
    alt Valid key
      Auth->>Auth: "create_jwt(sub, role, ROLE_SCOPES[role]) (HS256, exp=now+jwt_ttl_seconds)"
      Auth-->>Client: "200 {access_token, token_type='bearer', expires_in, role, scopes}"
    else Invalid key
      Auth-->>Client: "HTTP 401"
    end
  end

  Client->>Deps: "API Request (Authorization Bearer JWT/key OR X-OAS-API-Key / X-API-Key)"
  Deps->>Auth: "decode_jwt() else fallback authenticate_api_key()"
  Deps->>Auth: "require_scope(required_scope)"
  alt Missing scope and no admin:*
    Auth-->>Client: "HTTP 403 PolicyDeniedError(INSUFFICIENT_SCOPE)"
  else Authorized
    Deps->>Route: "Inject Principal(sub, role, scopes) + X-Correlation-ID"
  end
```

#### Role-to-Scope Mapping (`src/oas/services/auth_service.py`)

| Key Setting | Assigned Role | Granted Scopes (`ROLE_SCOPES`) | Capabilities |
| :--- | :--- | :--- | :--- |
| `OAS_API_KEY` | `master` | `admin:*`, `dashboard:read`, `dashboard:write`, `outreach:approve`, `agent:mcp`, `prospects:write`, `drafts:create`, `jobs:enqueue` | Full REST, MCP, DwD creation (`admin:*`), Live Browser owner routes, warmup override |
| `OAS_DASHBOARD_KEY` | `dashboard` | `dashboard:read`, `dashboard:write`, `outreach:approve` | Dashboard SPA reads/writes, draft/backlink approvals, Live Browser owner routes, PR approvals; cannot call DwD (`admin:*`) |
| `OAS_AGENT_KEY` | `agent` | `agent:mcp`, `prospects:write`, `drafts:create`, `jobs:enqueue` | MCP transport (`:8765`), prospect creation, draft creation, job enqueue; explicitly blocked from `outreach:approve`, owner `/api/v1/browser/*` (`OWNER_BROWSER_FORBIDDEN`), and `config` writes |

#### MCP Authentication & Hermes Heartbeat (`src/oas/transport/mcp/auth.py`, `server.py`)
1. Every HTTP/SSE request to the FastMCP server passes through `MCPAuthMiddleware`.
2. Extracts Bearer token or `X-OAS-API-Key` / `X-API-Key` and calls `AuthService.authenticate_api_key()`.
3. Rejects callers lacking `admin:*` or `agent:mcp` with HTTP `401` JSON-RPC error `-32001`.
4. Executes `on_authenticated(principal)` callback inside `create_mcp_server()`, recording a throttled (minimum 30s interval) heartbeat into `worker_heartbeats` (`worker_type="hermes"`).

#### One-Time WebSocket Ticket Handshake
1. Client authenticates over HTTP and calls `POST /api/v1/auth/ws-ticket` (requires `dashboard:read`).
2. `AuthService.create_ws_ticket(principal)` generates a 30-second single-use ticket stored in Redis (`oas:ws_ticket:{ticket}` if `OAS_REDIS_URL` is configured) or process memory (`dict`).
3. Client connects to `/ws/dashboard?ticket=...` or `/ws/browser/live?ticket=...`.
4. `WebSocketManager` calls `consume_ws_ticket(ticket)` (atomic delete-after-read). `/ws/browser/live` additionally rejects principals missing `admin:*` or containing `agent:mcp` with WebSocket close code `4403`.

#### Request Observability (`src/oas/transport/api/middleware.py`)
- `CorrelationAndMetricsMiddleware` binds incoming `X-Correlation-ID` (or generates `uuid4().hex`), propagates it into `structlog` context vars, echoes `X-Correlation-ID` on the response header, and increments `HTTP_REQUESTS_TOTAL` (`prometheus_client`).

---

### 2.2 Dynamic `RuntimeConfig` & Global Outbound Kill Switch

```mermaid
flowchart TD
  Write["PATCH /config or POST /control/pause|resume or Telegram /pause|/resume"] --> CS["ConfigService.update_config(updates)"]
  CS --> Load["Load current rows + version from system_config"]
  Load --> Validate["Merge + RuntimeConfig.model_validate(merged) (Pydantic bounds)"]
  Validate --> Persist["uow.config.set_keys(updates, actor_id) -> version++"]
  Persist --> Audit["audit_log('config.updated')"]
  Persist --> Outbox["outbox_events('config.changed') + optional telegram.alert"]
  Persist --> Cache["DynamicConfigStore.invalidate() + set_cached(after_cfg, TTL=5s)"]
  Cache --> Bus["EventBus.publish('oas:config', config.invalidated)"]
  Bus --> Workers["All Worker/API/MCP replicas clear local 5s cache immediately"]
```

1. **Bootstrap Defaults (`ConfigService.get_runtime_config`):** Reads `system_config` rows; for keys not yet persisted in DB (such as email verification policy toggles, `browser_use_*`, and `funnel_auto_*`), overlays values from `.env` (`Settings`) before instantiating `RuntimeConfig`.
2. **5s TTL + Active Invalidation (`DynamicConfigStore`):** Serves hot reads from in-process memory for 5 seconds; if Redis (`OAS_REDIS_URL`) is active, updates broadcast `config.invalidated` over `oas:config` Pub/Sub so other worker/API processes drop their local cache immediately.
3. **Kill Switch Semantics (`pause_outbound` / `resume_outbound`):**
   - Sets `outbound_paused=True` (with `pause_reason`) or `outbound_paused=False` in `system_config`.
   - Emits a `telegram.alert` (`warning` on pause, `info` on resume) via `outbox_events`.
   - Immediately blocks `OutreachService.execute_send_job`, `OutreachService.send_draft_now`, `OutreachService.send_manual_email` (Wait: `OutreachService._eval_outreach_send` blocks automated outreach; also pauses `evaluate_warmup_graduation`), and auto-trips automatically whenever the 7d bounce circuit breaker triggers (`bounce_rate_breaker_pct`, default `3.0%`).

---

## 3. Dependencies

- **Internal Code:**
  - [src/oas/services/auth_service.py](../../src/oas/services/auth_service.py) (`AuthService`, `Principal`, `ROLE_SCOPES`)
  - [src/oas/services/config_service.py](../../src/oas/services/config_service.py) (`ConfigService`)
  - [src/oas/config.py](../../src/oas/config.py) (`Settings`, `DynamicConfigStore`)
  - [src/oas/domain/models.py](../../src/oas/domain/models.py) (`RuntimeConfig` — 36 validated fields)
  - [src/oas/transport/api/deps.py](../../src/oas/transport/api/deps.py), [middleware.py](../../src/oas/transport/api/middleware.py), [ws.py](../../src/oas/transport/api/ws.py), [routes/auth.py](../../src/oas/transport/api/routes/auth.py), `routes/config.py`
  - [src/oas/transport/mcp/auth.py](../../src/oas/transport/mcp/auth.py)
- **Database Tables:**
  - `system_config` (versioned key/value JSON store for `RuntimeConfig` + daily quota counters)
  - `audit_log` (immutable before/after diffs with actor & correlation ID)
  - `outbox_events` (`config.changed`, `telegram.alert`, `ws.broadcast`)
  - `worker_heartbeats` (`hermes` MCP heartbeat timestamps)
- **Python Packages:** `PyJWT` (`jwt` HS256), `pydantic`, `pydantic-settings`, `fastapi`, `prometheus-client`, `structlog`, `redis` (optional).
- **Environment Variables:**
  - `OAS_API_KEY`, `OAS_AGENT_KEY`, `OAS_DASHBOARD_KEY`, `OAS_JWT_SECRET`, `OAS_JWT_TTL_SECONDS` (`86400`), `OAS_VAULT_KEY`
  - `OAS_AUTH_LOGIN_RATE_LIMIT` (`10`), `OAS_AUTH_LOGIN_WINDOW_SECONDS` (`60`), `OAS_TRUSTED_PROXIES`
  - `OAS_REDIS_URL` (optional cross-process cache/WS ticket/PubSub store)
- **`RuntimeConfig` Fields:** `outbound_paused`, `pause_reason`, `autonomy_tier` (`tier1`|`tier2`|`tier3`), `daily_draft_cap`, `max_pages_per_pr`, `domain_cooldown_days`, `max_contacts_per_domain`, `bounce_rate_breaker_pct`, `min_send_gap_seconds`, `max_send_gap_seconds`, `followup_wait_days`, plus verification, template, auto-approval, quiet-hours, browser-use, and funnel automation toggles.

---

## 4. Current Local Readiness & What To Do Next

- **Observed Local State (2026-12-10):**
  - `OAS_API_KEY`, `OAS_AGENT_KEY`, `OAS_DASHBOARD_KEY`, `OAS_JWT_SECRET`, and `OAS_VAULT_KEY` are all populated in `.env`.
  - `OAS_REDIS_URL` is **empty**, so WebSocket one-time tickets and `DynamicConfigStore` invalidation run strictly **in-process** (safe when `oas dev` or single-process `oas api` runs locally, but separate processes won't share live `config.invalidated` Pub/Sub push—workers fall back to the 5s DB polling TTL).
  - `OAS_TRUSTED_PROXIES`, `OAS_AUTH_LOGIN_RATE_LIMIT`, and `OAS_AUTH_LOGIN_WINDOW_SECONDS` are absent from `.env` (using safe defaults `10` req / `60s`, no proxied `X-Forwarded-For` trust).
- **What To Do Next:**
  1. **When Deploying Multi-Process (API + Worker + Scheduler + MCP):** Configure `OAS_REDIS_URL=redis://127.0.0.1:6379/1` in `.env` so WS tickets, config cache invalidations, and outbox broadcasts operate cross-process with zero delay.
  2. **Behind Nginx Reverse Proxy:** Set `OAS_TRUSTED_PROXIES=127.0.0.1,::1` so login IP rate limiting evaluates the real client IP from `X-Forwarded-For` instead of pooling all users under `127.0.0.1`.
  3. **Production Secret Hygiene:** Never reuse dev `.env` keys in prod; generate independent prod secrets via `oas db keygen` and enforce HTTPS on `OAS_PUBLIC_BASE_URL`.
