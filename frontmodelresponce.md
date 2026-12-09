## 1. Product & Architecture Redesign

### 1.1 Domain-Driven Package Layout

OAS v2.0 enforces a strict unidirectional dependency graph: **Transport layers** (REST API, MCP Server, Telegram Bot, CLI) and **Execution daemons** (Worker, Scheduler) never call each other directly. All business rules, database writes, guardrail checks, and audit logging live inside shared **Application Services** (`oas.services.*`).

```text
oas/
├── pyproject.toml
├── alembic.ini
├── migrations/
│   ├── env.py
│   └── versions/
├── frontend/                       # Vite + React + TypeScript SPA (built into static bundle)
│   ├── package.json
│   └── src/
├── src/oas/
│   ├── __init__.py
│   ├── cli.py                      # Unified Typer CLI (api, mcp, worker, scheduler, bot, db, dev)
│   ├── config.py                   # Single Pydantic v2 Settings (OAS_ prefix) + DynamicConfigStore
│   ├── observability.py            # structlog JSON setup, correlation_id contextvars, Prometheus
│   ├── domain/                     # Pure dataclasses, enums, state machines, exceptions (zero I/O)
│   │   ├── enums.py
│   │   ├── models.py
│   │   ├── guardrails.py           # Pure GuardrailPolicyEngine (inputs -> PolicyDecision)
│   │   └── errors.py
│   ├── db/                         # Persistence layer (SQLAlchemy 2.0 async)
│   │   ├── engine.py               # Async engine factory (SQLite WAL / PostgreSQL)
│   │   ├── models.py               # ORM / Core table metadata (single source of truth for Alembic)
│   │   ├── uow.py                  # Async UnitOfWork (atomic commit + audit + outbox)
│   │   └── repositories/           # Typed repos (.mappings() / ORM only; no raw tuple returns)
│   │       ├── prospects.py
│   │       ├── drafts.py
│   │       ├── outreach.py
│   │       ├── replies.py
│   │       ├── suppression.py
│   │       ├── queries.py
│   │       ├── jobs.py
│   │       ├── config.py
│   │       ├── audit.py
│   │       └── outbox.py
│   ├── infra/                      # External I/O adapters
│   │   ├── redis_client.py         # Rate limits, distributed locks, pub/sub, cache invalidation
│   │   ├── http_safe.py            # SSRF-hardened httpx client (DNS pinning, size/timeout caps)
│   │   ├── email_smtp.py           # Async EmailTransport (aiosmtplib + SES/SendGrid adapters)
│   │   ├── email_imap.py           # Async IMAP fetcher + RFC 3464 DSN bounce parser
│   │   ├── search_providers.py     # Multi-provider search (SerpAPI, Brave, fixed DDG)
│   │   ├── telegram_client.py      # Stateless Bot API HTTP dispatcher (replaces oas.utils.telegram)
│   │   └── site_adapters/          # Decoupled target-site integration (generalizes toolbox24.org)
│   │       ├── base.py             # SiteCatalogAdapter & SiteRepoAdapter protocols
│   │       ├── mariadb_catalog.py  # Optional MariaDB tools_registry & crawl-budget adapter
│   │       ├── static_catalog.py   # JSON/SQLite local catalog fallback for dev/testing
│   │       └── git_updater.py      # Isolated git worktree, validators, GitHub PR adapter
│   ├── services/                   # Transactional use cases (the ONLY mutators of state)
│   │   ├── auth_service.py
│   │   ├── config_service.py
│   │   ├── prospect_service.py
│   │   ├── discovery_service.py
│   │   ├── draft_service.py
│   │   ├── outreach_service.py
│   │   ├── inbox_service.py
│   │   ├── updater_service.py
│   │   ├── reporting_service.py
│   │   ├── job_service.py
│   │   └── health_service.py
│   ├── transport/                  # Thin interface adapters
│   │   ├── api/                    # FastAPI app, routers (/api/v1/*), WebSocket, static SPA
│   │   │   ├── app.py
│   │   │   ├── deps.py
│   │   │   ├── middleware.py
│   │   │   ├── ws.py
│   │   │   └── routes/
│   │   ├── mcp/                    # Official MCP SDK server (stdio + authenticated HTTP/SSE)
│   │   │   ├── server.py
│   │   │   ├── auth.py
│   │   │   └── __main__.py
│   │   └── telegram/               # Interactive bot daemon (commands + inline callbacks)
│   │       ├── bot.py
│   │       └── __main__.py
│   └── runtime/                    # Background daemons
│       ├── worker.py               # Atomic lease-claiming job worker + heartbeat + outbox drainer
│       ├── scheduler.py            # Cron scheduler (enqueues jobs only; never runs heavy I/O)
│       ├── worker_main.py
│       └── scheduler_main.py
└── tests/

```

**Dependency Invariant:** `transport/*` and `runtime/*` depend on `services/*`. `services/*` depend on `domain/*`, `db/*`, and `infra/*` protocols. `domain/*` depends on nothing outside the Python standard library and Pydantic. Circular imports between `mcp_server`, `scheduler`, `worker`, and `dashboard` become structurally impossible.

### 1.2 Packaging & CLI Entrypoints (`pyproject.toml`)

Resolves audit items **#3** and **#4**: removes unused bloat, adds missing runtime packages (`dnspython`, `beautifulsoup4`, `aiosmtplib`, `aioimaplib`, `alembic`, `typer`, `jinja2`), wires `structlog`, `prometheus-client`, and `tenacity` into active code, and exposes deterministic package discovery and CLI entrypoints.

```toml
[build-system]
requires = ["setuptools>=70", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "oas"
version = "2.0.0"
requires-python = ">=3.12"
dependencies = [
    "fastapi>=0.115",
    "uvicorn[standard]>=0.32",
    "pydantic>=2.9",
    "pydantic-settings>=2.6",
    "sqlalchemy[asyncio]>=2.0.36",
    "aiosqlite>=0.20",
    "alembic>=1.14",
    "redis>=5.2",
    "httpx>=0.28",
    "beautifulsoup4>=4.12",
    "dnspython>=2.7",
    "aiosmtplib>=3.0",
    "aioimaplib>=2.0",
    "mcp>=1.3",
    "python-telegram-bot>=21.7",
    "apscheduler>=3.10",
    "pyjwt>=2.10",
    "jinja2>=3.1",
    "structlog>=24.4",
    "prometheus-client>=0.21",
    "tenacity>=9.0",
    "typer>=0.13",
]

[project.optional-dependencies]
postgres = ["asyncpg>=0.30"]
mariadb = ["aiomysql>=0.2"]
dev = [
    "pytest>=8.3",
    "pytest-asyncio>=0.24",
    "respx>=0.21",
    "aiosmtpd>=1.4",
    "ruff>=0.8",
    "mypy>=1.13",
]

[project.scripts]
oas = "oas.cli:app"

[tool.setuptools.packages.find]
where = ["src"]

```

Module runners (`python -m oas.mcp`, `python -m oas.worker`, `python -m oas.scheduler`, `python -m oas.telegram`) are thin shims delegating to `oas.cli`, so existing systemd units and new `oas <subcommand>` invocations behave identically.

### 1.3 Process Topology & Cross-Process Communication

Resolves audit items **#4**, **#5**, and **#14**: eliminates duplicate scheduler execution and in-memory Telegram coupling.

| Process / Unit | Command | Responsibility | Scaling |
| --- | --- | --- | --- |
| **API + UI** (`oas-api`) | `oas api --host 0.0.0.0 --port 8000` | REST `/api/v1/*`, `/ws/dashboard`, `/health/*`, `/metrics`, static SPA, optional mounted `/mcp` | 1–N workers |
| **MCP Server** (`oas-mcp`) | `oas mcp --transport http --port 8765` or `--transport stdio` | Dedicated authenticated MCP endpoint on port `8765` (or stdio for local CLI agents) | 1+ |
| **Workers** (`oas-worker@N`) | `oas worker --concurrency 4` | Claims jobs from `job_queue`, runs pipelines, drains `outbox_events` to Telegram HTTP API | 1–N processes |
| **Scheduler** (`oas-scheduler`) | `oas scheduler` | Acquires Redis leader lock; enqueues idempotent cron jobs into `job_queue` | Strictly 1 active |
| **Telegram Bot** (`oas-telegram`) | `oas telegram` | Inbound commands (`/pause`, `/drafts`, inline approve/reject) calling `services/*` | Strictly 1 |
| **Local Dev Mode** | `oas dev` | Single-process convenience runner starting API + 1 in-process worker + scheduler (explicitly opt-in via `--embedded`; **never** enabled inside `oas api`) | Dev only |

**Cross-Process Event Flow (Transactional Outbox + Redis Pub/Sub):**

1. Any service mutation writes domain state, an `audit_log` row, and an `outbox_events` row in **one database transaction**.
2. A lightweight outbox relay (running in `oas-worker` or a dedicated task) claims pending `outbox_events` and dispatches:
* **Real-time UI updates:** publishes JSON event to Redis channel `oas:events` (subscribed by `oas-api` WebSocket manager to fan out to authenticated dashboard clients). When Redis is disabled in local SQLite dev mode, an in-process `asyncio.Queue` bus handles single-process fan-out.
* **Outbound Telegram alerts:** calls the stateless `TelegramHttpClient` (`POST [https://api.telegram.org/bot](https://api.telegram.org/bot){token}/sendMessage`) directly over HTTPS with `tenacity` retries. No process ever touches `telegram_bot.application`.



### 1.4 Target Site Generalization (`SiteProfile` & Adapters)

Resolves audit item **#2**: replaces hardcoded `toolbox24.org`, `Ashanul`, and `/home/hermes/...` paths with a configured `SiteProfile`:

* `OAS_SITE_NAME` (e.g., `"Toolbox24"`), `OAS_SITE_DOMAIN` (`"toolbox24.org"`), `OAS_SITE_BASE_URL` (`"[https://toolbox24.org](https://toolbox24.org)"`), `OAS_OWNER_NAME`, `OAS_OWNER_EMAIL`, `OAS_SENDER_NAME`, `OAS_REPO_PATH`, `OAS_GITHUB_REPO`.
* **Catalog Adapter (`SiteCatalogAdapter`)**: `MariaDBCatalogAdapter` queries `tools_registry` and `tools_content_custom` when `OAS_PROD_DB_URL` is configured; `StaticJsonCatalogAdapter` loads a local catalog JSON file for tests, staging, or non-MariaDB deployments.

---

## 2. Configuration, Auth, Security & Policy Guardrails

### 2.1 Unified Configuration (`src/oas/config.py`)

Resolves audit items **#1**, **#2**, and **#13**: removes the duplicate `Settings` in `main.py`, sets `env_prefix="OAS_"`, and separates **static startup config** from **dynamic runtime config**.

```python
from pathlib import Path
from typing import Literal
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OAS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = "sqlite+aiosqlite:///./data/oas.db"
    redis_url: str | None = None
    prod_db_url: str | None = None  # Optional MariaDB tools_registry connection

    # Auth secrets (validated strictly in prod; ephemeral random defaults in dev/test)
    api_key: SecretStr | None = None
    agent_key: SecretStr | None = None
    dashboard_key: SecretStr | None = None
    jwt_secret: SecretStr | None = None
    jwt_ttl_seconds: int = 3600

    # Network & CORS
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    mcp_port: int = 8765
    cors_origins: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:8000"])

    # Site & Owner Profile
    site_name: str = "ExampleSite"
    site_domain: str = "example.org"
    site_base_url: str = "https://example.org"
    owner_name: str = "Site Owner"
    owner_email: str = "owner@example.org"
    repo_path: Path | None = None
    github_repo: str | None = None

    # Telegram
    telegram_bot_token: SecretStr | None = None
    telegram_admin_chat_ids: list[int] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_secrets(self) -> "Settings":
        if self.env == "prod":
            for field_name in ("api_key", "agent_key", "dashboard_key", "jwt_secret"):
                val = getattr(self, field_name)
                if val is None or len(val.get_secret_value()) < 32:
                    raise ValueError(f"OAS_{field_name.upper()} must be at least 32 chars in prod")
        else:
            # Generate deterministic-length ephemeral secrets for dev/test if omitted
            import secrets
            for field_name in ("api_key", "agent_key", "dashboard_key", "jwt_secret"):
                if getattr(self, field_name) is None:
                    setattr(self, field_name, SecretStr(secrets.token_urlsafe(32)))
        return self

```

**DB-Backed Dynamic Configuration (`system_config`):**
Mutable operational settings live in the `system_config` table (never mutated on the in-memory `Settings` singleton):

* Keys: `outbound_paused` (`bool`), `autonomy_tier` (`1|2|3`), `warmup_phase` (`week_1|week_2|week_3_plus`), `daily_send_cap_per_domain` (`int`), `daily_draft_cap` (`int`), `max_pages_per_pr` (`int`), `domain_cooldown_days` (`int`, default `90`), `max_contacts_per_domain` (`int`, default `2`), `bounce_rate_breaker_pct` (`float`, default `3.0`).
* **Propagation:** `ConfigService.update()` validates bounds via Pydantic, increments `version` in `system_config`, writes an `audit_log` diff, and publishes `{"type": "config.invalidated", "version": N}` on Redis `oas:config`. Every process caches `RuntimeConfig` with a 5-second TTL or immediate invalidation on Redis message—eliminating stale import-time `TIER_LIMITS` copies across workers.

### 2.2 Authentication & RBAC

Resolves audit item **#12**:

| Credential / Mechanism | Scopes Granted | Accepted On | Verification |
| --- | --- | --- | --- |
| `OAS_API_KEY` (`master`) | `admin:*`, `dashboard:*`, `agent:*` | REST `/auth/login`, REST API, MCP HTTP/SSE | `hmac.compare_digest(sha256(provided), sha256(expected))` |
| `OAS_DASHBOARD_KEY` (`dashboard`) | `dashboard:read`, `dashboard:write`, `outreach:approve` | REST `/auth/login` (exchanged for JWT) | Constant-time HMAC/SHA-256 compare |
| `OAS_AGENT_KEY` (`agent`) | `agent:mcp`, `prospects:write`, `drafts:create`, `jobs:enqueue` (NO `outreach:approve` in Tier 1) | MCP HTTP/SSE (`/mcp`), agent REST subset | Constant-time HMAC/SHA-256 compare |
| **JWT Access Token** (HS256, 60m TTL) | Scopes of authenticating key + `sub`, `jti`, `iat`, `exp` | All `/api/v1/*` dashboard routes | `PyJWT` strict algorithm allowlist `["HS256"]` |
| **WebSocket One-Time Ticket** (30s TTL) | Bound to user scope + single use in Redis/DB | `WS /ws/dashboard?ticket=<token>` | `POST /api/v1/auth/ws-ticket` (authenticated by JWT) issues a 30s single-use nonce; WS handshake consumes and deletes it immediately. Rejects missing/expired tickets with code `4401`. |

* **Key Hierarchy Fix:** `require_scope("dashboard:write")` accepts any principal possessing `dashboard:write` OR `admin:*`, so the master `OAS_API_KEY` works seamlessly on dashboard endpoints.
* **MCP Auth Middleware:** ASGI middleware wraps the MCP HTTP/SSE mount and standalone `:8765` server, requiring `Authorization: Bearer <agent_or_master_key>` or `X-API-Key`. Unauthenticated requests receive `401` JSON-RPC error before reaching the MCP transport.
* **CORS:** Explicit `allow_origins=settings.cors_origins`, `allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"]`, `allow_headers=["Authorization", "Content-Type", "X-Correlation-ID"]`.

### 2.3 Declarative Guardrail Policy Engine

Resolves audit item **#13**: replaces `pass` stubs with a pure, deterministic `GuardrailPolicyEngine.evaluate(action, ctx, runtime_cfg) -> PolicyDecision(allowed: bool, code: str, reason: str)` called inside `services/*` before every state transition.

| Action Boundary | Enforced Invariants |
| --- | --- |
| `prospect.create` | Normalized email/domain not on `suppression_list` (checks exact email, exact domain, and every parent domain up to eTLD+1 via `extract_domain_chain("sub.mit.edu") -> ["sub.mit.edu", "mit.edu"]`). |
| `draft.create` | Not globally paused (optional allow in review-only mode) AND `drafts_created_today < runtime_cfg.daily_draft_cap` (Tier 1 default: 25) AND prospect not suppressed AND domain outbound contact count within `domain_cooldown_days` (90d) is below `max_contacts_per_domain` (counted from `emails_sent` where `status IN ('sending', 'sent')`, NOT `prospects` creation rows). |
| `draft.approve` | In Tier 1 & Tier 2, actor MUST hold `outreach:approve` (`master` or `dashboard` or verified Telegram Admin ID; `agent` scope is **rejected** with `403 OWNER_APPROVAL_REQUIRED`). Re-verifies suppression and domain dedup. |
| `outreach.send` | **Atomic pre-send gate** inside DB transaction: (1) `outbound_paused == False`; (2) Draft status is `approved` (owner-approved unless Tier 3 auto-approved); (3) Live suppression check on exact email + domain chain; (4) Warmup daily cap for `sender_domain` not exceeded (even for owner-approved batches, unless explicit `override_warmup=True` with `admin:*` scope and logged reason); (5) Rolling 7-day bounce rate for `sender_domain` is strictly less than `bounce_rate_breaker_pct` (3.0%)—if tripped, automatically sets `outbound_paused=True` and emits critical alert. |
| `deploy.pr_create` | `changed_pages_count <= runtime_cfg.max_pages_per_pr` (Tier 1: 250, Tier 2: 1,000, Tier 3: 5,000); forbidden actions (direct push to `main`, deleting files outside allowed globs) always blocked; Tier 1 requires human review label and `draft=True` PR. |

**Warmup State Machine:**

* `week_1` (cap: 10/day/domain) → `week_2` (cap: 25/day/domain) → `week_3_plus` (cap: 50/day/domain).
* Graduation is **never** a hardcoded string: `WarmupService.evaluate_graduation(sender_domain)` checks minimum active sending days (7+ days), total delivered volume, and bounce rate less than 2.0%, proposing or recording an audited state transition in `sender_domains`.

**Transactional Audit Logging:**
Every service write runs inside `async with uow:` and calls `uow.audit.record(actor_id, actor_scope, action, entity_type, entity_id, before_json, after_json, correlation_id)`. If the transaction rolls back, the audit row rolls back; no state change can ever commit without an audit record.

### 2.4 SSRF, Injection & Output Hardening

Resolves audit items **#15** and **#17**:

* **SSRF-Safe HTTP Client (`infra/http_safe.py`):**
1. Allow only `http` and `https` schemes; reject embedded credentials (`user:pass@host`).
2. Resolve hostname via `socket.getaddrinfo` before connecting; reject any IP matching `is_private`, `is_loopback`, `is_link_local`, `is_multicast`, `is_reserved`, or cloud metadata `169.254.169.254` / `fd00:ec2::254`.
3. Pin the validated IP on connection (preventing DNS rebinding) while preserving TLS SNI and `Host` header.
4. Disable automatic redirects; validate every `3xx` `Location` target through steps 1–3 (max 3 hops).
5. Enforce connect timeout `5s`, read timeout `10s`, and streaming response cap `2 MiB` (abort immediately if exceeded).


* **Output Escaping:** All dynamic values interpolated into Telegram `HTML` messages pass through `html.escape(..., quote=True)`. React escapes dashboard strings by default; no `dangerouslySetInnerHTML`.
* **Git/Subprocess Safety:** Zero `shell=True` calls anywhere. Branch names pass `^[a-z0-9][a-z0-9/_-]{2,60}$` with `..` rejected; all external arguments passed as `list[str]` arrays after `--` separator where applicable.

---

## 3. Data Model, Migrations & Concurrency

### 3.1 Normalized SQL Schema (Alembic-Managed)

Resolves audit items **#8**, **#9**, and **#14**. SQLAlchemy 2.0 `MetaData` is the single source of truth; Alembic manages all schema upgrades (`oas db upgrade`). All repositories return typed Pydantic/domain models or `.mappings().all()` dicts—never raw SQLAlchemy `Row` tuples.

```sql
-- 1. Core CRM & Discovery
CREATE TABLE prospects (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    domain              TEXT NOT NULL,
    target_url          TEXT NOT NULL,
    broken_url          TEXT,
    broken_http_status  INTEGER,
    page_title          TEXT,
    page_section        TEXT,
    anchor_text         TEXT,
    suggested_tool_slug TEXT,
    suggested_tool_url  TEXT,
    contact_email       TEXT,
    contact_name        TEXT,
    contact_role        TEXT,
    contact_source      TEXT NOT NULL DEFAULT 'unknown', -- mailto|contact_page|whois|manual|role_fallback
    contact_confidence  REAL NOT NULL DEFAULT 0.0,       -- 0.0..1.0
    mx_valid            BOOLEAN,
    status              TEXT NOT NULL DEFAULT 'discovered',
        -- discovered|needs_review|qualified|drafted|contacted|replied|won|suppressed|disqualified
    source_query_id     INTEGER REFERENCES query_queue(id) ON DELETE SET NULL,
    notes               TEXT,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(target_url, broken_url)
);
CREATE INDEX idx_prospects_domain_status ON prospects(domain, status);
CREATE INDEX idx_prospects_email ON prospects(contact_email);

-- 2. Versioned Drafts (fixes UNIQUE(prospect_id, step_number) regeneration crash & missing rejection_reason)
CREATE TABLE drafts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    prospect_id         INTEGER NOT NULL REFERENCES prospects(id) ON DELETE CASCADE,
    step_number         INTEGER NOT NULL DEFAULT 1,
    version             INTEGER NOT NULL DEFAULT 1,
    is_active           BOOLEAN NOT NULL DEFAULT 1,
    sender_domain       TEXT NOT NULL,
    subject             TEXT NOT NULL,
    body_text           TEXT NOT NULL,
    body_html           TEXT,
    body_hash           TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'pending',
        -- pending|approved|rejected|sending|sent|failed|superseded
    rejection_reason    TEXT,
    approved_by         TEXT,
    approved_at         TIMESTAMP,
    created_by          TEXT NOT NULL DEFAULT 'system',
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(prospect_id, step_number, version)
);
-- Partial unique index: at most ONE active draft per (prospect, step)
CREATE UNIQUE INDEX uq_drafts_active_step
    ON drafts(prospect_id, step_number) WHERE is_active = 1;
CREATE INDEX idx_drafts_status ON drafts(status);

-- 3. Outbound Emails & Warmup Tracking (fixes missing sender_domain & message_id)
CREATE TABLE sender_domains (
    domain              TEXT PRIMARY KEY,
    from_email          TEXT NOT NULL,
    from_name           TEXT NOT NULL,
    warmup_phase        TEXT NOT NULL DEFAULT 'week_1', -- week_1|week_2|week_3_plus
    daily_cap           INTEGER NOT NULL DEFAULT 10,
    phase_started_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_active           BOOLEAN NOT NULL DEFAULT 1
);

CREATE TABLE emails_sent (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id            INTEGER NOT NULL UNIQUE REFERENCES drafts(id), -- 1:1 idempotency lock
    prospect_id         INTEGER NOT NULL REFERENCES prospects(id),
    step_number         INTEGER NOT NULL,
    sender_domain       TEXT NOT NULL REFERENCES sender_domains(domain),
    from_email          TEXT NOT NULL,
    to_email            TEXT NOT NULL,
    recipient_domain    TEXT NOT NULL,
    subject             TEXT NOT NULL,
    message_id          TEXT NOT NULL UNIQUE,           -- RFC 5322 make_msgid()
    provider_message_id TEXT,
    thread_id           TEXT NOT NULL,                  -- Root Message-ID of step 1
    status              TEXT NOT NULL DEFAULT 'sending',-- sending|sent|bounced_soft|bounced_hard|failed
    error_message       TEXT,
    sent_at             TIMESTAMP,
    bounced_at          TIMESTAMP,
    bounce_type         TEXT,                           -- hard|soft|complaint
    bounce_diagnostic   TEXT,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_emails_sender_date ON emails_sent(sender_domain, sent_at);
CREATE INDEX idx_emails_recipient_domain ON emails_sent(recipient_domain, sent_at);
CREATE INDEX idx_emails_thread ON emails_sent(thread_id);

-- 4. Inbound Replies (with IMAP deduplication)
CREATE TABLE replies (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    email_sent_id       INTEGER REFERENCES emails_sent(id) ON DELETE SET NULL,
    prospect_id         INTEGER REFERENCES prospects(id) ON DELETE SET NULL,
    imap_uid            TEXT NOT NULL UNIQUE,
    message_id          TEXT NOT NULL UNIQUE,
    in_reply_to         TEXT,
    references_header   TEXT,
    from_email          TEXT NOT NULL,
    subject             TEXT,
    body_text           TEXT NOT NULL,
    classification      TEXT NOT NULL DEFAULT 'unclassified',
        -- opt_out|hard_bounce|soft_bounce|positive|question|feature_request|ooo|other
    confidence          REAL NOT NULL DEFAULT 0.0,
    status              TEXT NOT NULL DEFAULT 'new',    -- new|triaged|handled|ignored
    handled_by          TEXT,
    handled_at          TIMESTAMP,
    action_taken        TEXT,
    received_at         TIMESTAMP NOT NULL,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 5. Suppression List (normalized lowercase; queried via domain chain)
CREATE TABLE suppression_list (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_type          TEXT NOT NULL,                  -- email|domain
    value               TEXT NOT NULL UNIQUE,           -- normalized lowercase
    reason              TEXT NOT NULL,                  -- opt_out|hard_bounce|manual|complaint
    source_ref          TEXT,                           -- e.g. reply_id or actor
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_suppression_type_val ON suppression_list(entry_type, value);

-- 6. Search Query Queue (seedable + CRUD + run stats)
CREATE TABLE query_queue (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    query_text          TEXT NOT NULL UNIQUE,
    category            TEXT NOT NULL DEFAULT 'broken_link',
    provider_hint       TEXT,                           -- auto|serpapi|brave|ddg
    priority            INTEGER NOT NULL DEFAULT 50,
    enabled             BOOLEAN NOT NULL DEFAULT 1,
    cadence_hours       INTEGER NOT NULL DEFAULT 168,
    last_run_at         TIMESTAMP,
    next_run_at         TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    total_runs          INTEGER NOT NULL DEFAULT 0,
    prospects_found     INTEGER NOT NULL DEFAULT 0,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 7. Concurrency-Safe Job Queue (atomic lease + heartbeat + DLQ)
CREATE TABLE job_queue (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type            TEXT NOT NULL,
    idempotency_key     TEXT UNIQUE,                    -- prevents duplicate scheduled runs
    payload_json        TEXT NOT NULL DEFAULT '{}',
    status              TEXT NOT NULL DEFAULT 'queued',
        -- queued|running|completed|failed|dead_letter|cancelled
    priority            INTEGER NOT NULL DEFAULT 50,
    attempts            INTEGER NOT NULL DEFAULT 0,
    max_attempts        INTEGER NOT NULL DEFAULT 3,
    scheduled_at        TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    claimed_by          TEXT,
    lease_expires_at    TIMESTAMP,
    started_at          TIMESTAMP,
    completed_at        TIMESTAMP,
    result_json         TEXT,
    error_message       TEXT,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_jobs_claim ON job_queue(status, scheduled_at, priority);
CREATE INDEX idx_jobs_lease ON job_queue(status, lease_expires_at);

CREATE TABLE job_logs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id              INTEGER NOT NULL REFERENCES job_queue(id) ON DELETE CASCADE,
    level               TEXT NOT NULL,
    message             TEXT NOT NULL,
    meta_json           TEXT,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_job_logs_job ON job_logs(job_id, id);

-- 8. Transactional Outbox, Dynamic Config, Snapshots & Audit Log
CREATE TABLE outbox_events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type          TEXT NOT NULL,                  -- ws.broadcast|telegram.alert|config.changed
    payload_json        TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'pending',-- pending|dispatched|failed
    attempts            INTEGER NOT NULL DEFAULT 0,
    next_attempt_at     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE system_config (
    key                 TEXT PRIMARY KEY,
    value_json          TEXT NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1,
    updated_by          TEXT NOT NULL,
    updated_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE metrics_snapshots (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_date       DATE NOT NULL UNIQUE,
    metrics_json        TEXT NOT NULL,                  -- crawl budget, indexed pages, outreach funnel
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE audit_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    correlation_id      TEXT NOT NULL,
    actor_id            TEXT NOT NULL,
    actor_scope         TEXT NOT NULL,
    action              TEXT NOT NULL,
    entity_type         TEXT NOT NULL,
    entity_id           TEXT NOT NULL,
    before_json         TEXT,
    after_json          TEXT,
    created_at          TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_audit_entity ON audit_log(entity_type, entity_id);
CREATE INDEX idx_audit_created ON audit_log(created_at);

```

### 3.2 Atomic Worker Claiming & Lease Recovery

Resolves audit item **#14** (dual-worker race condition on SQLite and Postgres):

* **SQLite Configuration:** Enable `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000; PRAGMA foreign_keys=ON;` on every connection via SQLAlchemy `connect` event.
* **Atomic Claim Query (SQLite 3.35+):** Uses a single atomic `UPDATE ... RETURNING` inside `BEGIN IMMEDIATE`, eliminating the `SELECT` + `UPDATE` race window completely:

```sql
UPDATE job_queue
SET status = 'running',
    claimed_by = :worker_id,
    attempts = attempts + 1,
    started_at = CURRENT_TIMESTAMP,
    lease_expires_at = datetime('now', '+120 seconds')
WHERE id = (
    SELECT id FROM job_queue
    WHERE status = 'queued'
      AND scheduled_at <= CURRENT_TIMESTAMP
    ORDER BY priority DESC, scheduled_at ASC, id ASC
    LIMIT 1
)
RETURNING *;

```

* **PostgreSQL Equivalent:** Same interface, using `SELECT id FROM job_queue ... FOR UPDATE SKIP LOCKED LIMIT 1` inside a CTE feeding `UPDATE ... RETURNING *`.
* **Heartbeat & Stale-Lease Reaper:** While executing a job, the worker runs a background task extending `lease_expires_at` every 30 seconds. Every 60 seconds, a reaper query resets jobs where `status = 'running' AND lease_expires_at < CURRENT_TIMESTAMP`: if `attempts < max_attempts`, transition back to `queued` with exponential backoff (`scheduled_at = now + 2^attempts * 60s`); otherwise mark `dead_letter` and emit a Telegram alert.

### 3.3 Real Redis & MariaDB Integration

* **Redis (`infra/redis_client.py`):**
1. **Per-domain crawl & search rate limiting:** Sliding-window token bucket (`INCR` + `PEXPIRE`) ensuring max 1 req/2s per external domain and provider QPS compliance.
2. **Scheduler leader election:** `SET oas:scheduler:leader <instance_id> NX EX 30` renewed every 10s so misconfigured double-started schedulers never enqueue duplicate cron jobs.
3. **Real-time event fan-out:** Pub/Sub channels `oas:events` (dashboard WebSockets, live job logs) and `oas:config` (instant dynamic config cache invalidation).
4. **Optional site cache purge:** Called by `UpdaterService` post-merge when `OAS_SITE_CACHE_PREFIX` is configured.


* **MariaDB (`infra/site_adapters/mariadb_catalog.py`):**
1. Read-only async pool (`aiomysql`) querying `tools_registry` and `tools_content_custom` to build an in-memory/Redis-cached keyword + tag index for replacement URL matching.
2. Queries real page/indexable/canonical counts for `ReportingService` and `metrics_snapshots`—eliminating hardcoded `118,415` and `788` numbers. If `OAS_PROD_DB_URL` is unset, degrades cleanly to `StaticJsonCatalogAdapter` and marks prod-DB health as `disabled` rather than crashing.



---

## 4. End-to-End Core Workflows (No Stubs)

### 4.1 Discovery & Contact Qualification Pipeline

Resolves audit item **#15**:

1. **Multi-Provider Search (`infra/search_providers.py`):**
* Unified `SearchProvider` protocol returning `list[SearchResult(url, title, snippet, rank)]`.
* Implementations: `SerpApiProvider`, `BraveSearchProvider`, and `DuckDuckGoHtmlProvider` (updated selectors for `div.result`, `a.result__a`, URL unwrapping for `uddg=` redirect parameter, exponential backoff on 202/429 challenges).
* `SearchRouter` selects primary provider from `query.provider_hint` or configured priority, falling back on quota exhaustion.


2. **SSRF-Safe Page Crawl & Broken Link Detection:**
* Fetches candidate resource page via `SafeHttpClient` (rate-limited per host via Redis).
* Extracts outbound links (`<a href>`) with surrounding `page_section` (nearest `<h1>`–`<h3>` heading) and `anchor_text`.
* Checks candidate broken links with `HEAD` (5s timeout), automatically falling back to streaming `GET` (first 8 KiB) on `405`/`403`/`501` or empty status. Detects soft-404s (status `200` with title matching `404|not found|page removed|domain for sale`). Retries transient `5xx`/timeouts up to 2 times before classifying as broken (`404`, `410`, `DNS_NXDOMAIN`, `SOFT_404`).


3. **Real Contact Discovery (No Fake `librarian@` Fabrication):**
* Tiered extractor on the target page and linked `/contact`, `/about`, `/team` pages (max 2 secondary fetches per domain):
* Priority 1 (`confidence=0.95`, `source=mailto`): `<a href="mailto:...">` matching page author/webmaster/editor.
* Priority 2 (`confidence=0.80`, `source=contact_page`): Visible regex-extracted email on contact/about page (filtering noreply/image-filename false positives and de-obfuscating `[at]`/`(at)`).
* Priority 3 (`confidence=0.25`, `source=role_fallback`): If no real email is found, **do not fabricate `librarian@domain` as qualified**. Store `contact_email=None`, set `status='needs_review'`, and attach candidate contact-form URL in `notes` for manual review.


* **Safe Deliverability Check:** Verify MX records via `dnspython` (`dns.asyncresolver.resolve(domain, "MX")`, fallback to `A` record). Do **not** open unauthenticated SMTP `RCPT TO` probes by default (avoids IP blocklisting and leaked sockets); if explicit SMTP probe is enabled, use `async with aiosmtplib.SMTP(...)` with strict `10s` timeout and configured `OAS_BOUNCE_FROM_EMAIL`.


4. **Catalog URL Matching:**
* Queries `SiteCatalogAdapter.search(anchor_text, page_section, broken_url_slug)` using weighted BM25/TF-IDF token matching over `tools_registry` titles, slugs, tags, and categories (replacing the hardcoded 14-branch `if/elif`). Requires minimum relevance score `>= 0.35`, else marks `needs_review`.


5. **Null-Safe Versioned Draft Generation:**
* Renders Jinja2 templates with `StrictUndefined` and explicit fallbacks: greeting defaults to `"Hi there,"` when `contact_name` is `None`; section reference omits the clause when `page_section` is `None`; anchor fallback uses `"a broken link"`.
* **Regeneration:** Creating a new draft for `(prospect_id, step_number)` marks the previous active draft `is_active=0, status='superseded'` and inserts `version = prev_version + 1` inside one transaction—eliminating the `UNIQUE(prospect_id, step_number)` collision.



### 4.2 Outbound Email & Bounce Pipeline

Resolves audit items **#13** and **#16**:

**State Machine (`drafts.status` & `emails_sent.status`):**
`pending` → `approved` → `sending` → `sent` (or `failed` → retryable back to `approved`).

**Idempotent Send Algorithm (`OutreachService.send_draft(draft_id, actor)`):**

1. **Phase 1 (Atomic Reservation Transaction):**
* Lock and load `draft`, `prospect`, `sender_domain`, and `runtime_cfg`.
* Run `GuardrailPolicyEngine.evaluate("outreach.send", ...)`: verifies not paused, draft is `approved`, suppression chain clear, warmup daily cap not exceeded, and 7-day bounce rate less than 3.0%.
* Atomically `UPDATE drafts SET status='sending' WHERE id=:id AND status='approved'`. If `rowcount == 0`, raise `ConflictError` (prevents concurrent double-sends from UI + worker + Telegram).
* Generate `message_id = email.utils.make_msgid(domain=sender_domain.domain)`. Determine `thread_id` (step 1's `message_id` for follow-ups, else self).
* Insert `emails_sent` row with `status='sending'` (`UNIQUE(draft_id)` enforces DB-level idempotency). Commit Phase 1.


2. **Phase 2 (Network Dispatch outside DB lock):**
* Build MIME message (`multipart/alternative` with plain + optional HTML) including `Message-ID`, `In-Reply-To`/`References` (for follow-ups), `List-Unsubscribe: <mailto:unsubscribe@domain?subject=unsubscribe>`, and `List-Unsubscribe-Post: List-Unsubscribe=One-Click`.
* Dispatch via `EmailTransport` (`AioSmtpTransport` using `async with aiosmtplib.SMTP(...)` ensuring zero socket leaks, or `SesHttpTransport` / `SendGridTransport`).


3. **Phase 3 (Finalization Transaction):**
* On success: update `emails_sent.status='sent'`, `sent_at=now`, `provider_message_id`, `drafts.status='sent'`, `prospects.status='contacted'`, write `audit_log` + `outbox_events`.
* On permanent 5xx SMTP error (`550 5.1.1` user unknown): mark `emails_sent.status='bounced_hard'`, insert `to_email` into `suppression_list(reason='hard_bounce')`, mark `prospects.status='suppressed'`.
* On transient network/4xx error: mark `emails_sent.status='failed'`, `drafts.status='failed'` with error diagnostics.



### 4.3 Inbox Triage & Reply Loop

Resolves audit item **#16**:

1. **IMAP Ingestion (`infra/email_imap.py`):**
* Scheduled `inbox_poll` job runs every 5 minutes via `aioimaplib` using persisted `last_seen_uid` watermark in `system_config` (plus `UNIQUE(imap_uid)` and `UNIQUE(message_id)` for idempotency).
* Parses RFC 5322 headers (`Message-ID`, `In-Reply-To`, `References`, `From`, `Subject`, `Auto-Submitted`) and extracts plain-text body (stripping quoted reply history).


2. **Thread Correlation (3-tier match):**
* Match 1: `In-Reply-To` or any ID in `References` matches `emails_sent.message_id`.
* Match 2: RFC 3464 `multipart/report` (`delivery-status`) DSN part extracts `Original-Message-ID` or `Final-Recipient` to correlate asynchronous mailer-daemon bounces.
* Match 3: Normalized `From` email matches an active `emails_sent.to_email` sent within the last 60 days.


3. **Classification & Safe Side Effects (`InboxService`):**
* **Deterministic Rules First (High Precision):**
* `multipart/report` with `Action: failed` and `Status: 5.x.x` → `hard_bounce` (confidence `1.0`).
* `Status: 4.x.x` → `soft_bounce` (`0.95`).
* `Auto-Submitted: auto-replied` or `X-Autoreply` or OOO subject regex → `ooo` (`0.95`).
* Explicit opt-out phrases (`unsubscribe`, `remove me`, `do not contact`, `stop emailing`) → `opt_out` (`0.95`).


* **Optional LLM Classifier Fallback:** For ambiguous human replies (when `OAS_LLM_API_KEY` is configured), classifies into `positive | question | feature_request | opt_out | other` with strict JSON schema; otherwise leaves as `unclassified` for dashboard triage.
* **Automated Side Effects (inside transaction):**
* `opt_out`: Immediately inserts `from_email` into `suppression_list(reason='opt_out')`, cancels all pending/approved follow-up drafts for that prospect, sets `prospect.status='suppressed'`.
* `hard_bounce`: Updates `emails_sent.status='bounced_hard'`, adds to `suppression_list(reason='hard_bounce')`, triggers bounce-rate circuit breaker evaluation.
* `positive` / `question` / `feature_request`: Cancels scheduled automated follow-ups, updates `prospect.status='replied'`, emits high-priority Telegram + WebSocket notification.





### 4.4 Programmatic Updater Pipeline

Resolves audit item **#17**: replaces the mock `_apply_changes()` and Linux-only `find ... php -l` validator.

1. **Structured Patch Plans (`PatchPlan`):**
* A job payload supplies typed operations (`UpdateJsonMetaOp`, `ReplaceFileSectionOp`, `UpdateTemplateBlockOp`) targeting relative paths constrained within `settings.repo_path` (`Path.resolve().is_relative_to(repo_root)` blocks path traversal).
* Enforces `GuardrailPolicyEngine.evaluate("deploy.pr_create", changed_pages_count=len(plan.files))` before touching disk.


2. **Isolated Git Worktree Lifecycle (`infra/site_adapters/git_updater.py`):**
* Sanitizes branch name (`oas/update-<slug>-<short_sha>` validated against strict regex).
* Creates an ephemeral `git worktree add -b <branch> <tmp_dir> origin/main` so the main working tree is never dirtied and concurrent jobs cannot collide.
* Applies patchers cleanly inside the worktree; supports `dry_run=True` returning a unified diff preview without committing.


3. **Cross-Platform Validator Registry:**
* Runs file-type-appropriate validators using Python/cross-platform tools: JSON schema validation, HTML/XML structure checks, Markdown frontmatter checks, and optional PHP syntax linting (`shutil.which("php")` called per-file via `asyncio.create_subprocess_exec("php", "-l", str(file))`—no `find` shell pipeline).


4. **Atomic Cleanup & PR Creation:**
* Wrapped in `try / finally`: any validation, commit, or push error deletes the temporary worktree and local branch (`git worktree remove --force` + `git branch -D`).
* Opens Pull Request via GitHub REST API (`httpx` + `OAS_GITHUB_TOKEN`, no shell dependency on `gh`), attaches diff summary and page count, and writes an `audit_log` entry.



### 4.5 Executive Reporting, Observability & Real Health Probes

Resolves audit items **#9**, **#17**, and **#18**:

* **Structured Logging (`observability.py`):** Configures `structlog` with JSON output in `prod` and colored console output in `dev`, binding `correlation_id`, `job_id`, `worker_id`, and `actor_id` via `structlog.contextvars`. Zero `print()` calls remain in `src/oas/`.
* **Prometheus Metrics (`/metrics`):** Exposes real counters/gauges/histograms: `oas_http_requests_total`, `oas_jobs_processed_total{job_type,status}`, `oas_job_duration_seconds`, `oas_emails_sent_total{sender_domain,status}`, `oas_guardrail_denials_total{action,code}`, `oas_queue_depth{status}`.
* **Real Health Probes:**
* `GET /health/live`: Fast `200 OK` process liveness check (no external I/O).
* `GET /health/ready`: Actively probes Primary DB (`SELECT 1`), Redis (`PING` if enabled), MariaDB (`SELECT 1` if enabled), active worker count (workers with heartbeat within 90s), queue depth, active warmup phase per sender domain, and `outbound_paused` state. Returns `503` if Primary DB is down.


* **Data-Driven Executive Reporting (`ReportingService`):**
* Replaces broken trailing-comma SQL queries with tested SQLAlchemy aggregate queries across `prospects`, `drafts`, `emails_sent`, `replies`, and `metrics_snapshots`.
* Daily snapshot job records actual MariaDB `tools_registry` / crawl-budget metrics into `metrics_snapshots` (falling back to `"prod_db_unavailable"` explicitly—never fabricating static `118,415` / `788` figures).



---

## 5. Protocol & User Interfaces (Unified Contracts)

### 5.1 MCP Server (`src/oas/transport/mcp/`)

Resolves audit item **#7**:

* Built on the official Python `mcp` SDK (`FastMCP("oas")`), supporting two transports from a single tool registry:
1. `oas mcp --transport stdio` (local agent invocation; runs with `agent` scope).
2. `oas mcp --transport http --port 8765` (standalone Streamable HTTP + SSE server) AND optionally mounted at `/mcp` inside `oas-api` via proper FastAPI lifespan integration (`async with mcp_app.lifespan(app):`—never calling `.__aenter__(None)`).


* **Path Fix:** Standalone server serves `/mcp` (Streamable HTTP) and `/sse` + `/messages` (SSE); mounted inside FastAPI at `/mcp` with internal relative paths so there is zero `/mcp/mcp/sse` doubling.
* **Auth:** `MCPAuthMiddleware` validates `Authorization: Bearer <OAS_AGENT_KEY OAS_API_KEY |>` on every HTTP/SSE handshake and POST message.
* **Tool Contract:** Every MCP tool accepts a strict Pydantic model, delegates directly to `services/*`, enforces `GuardrailPolicyEngine`, and returns typed JSON:
`prospects_list`, `prospects_create`, `discovery_run`, `drafts_list`, `drafts_create`, `drafts_submit_for_approval`, `outreach_send` (gated by Tier/approval), `replies_list`, `suppression_check`, `queries_list`, `queries_add`, `jobs_enqueue` (handles `scheduled_at: datetime | None` safely), `jobs_status`, `system_status`, `updater_dry_run`.

### 5.2 REST + WebSocket Dashboard API (`src/oas/transport/api/`)

Resolves audit items **#6**, **#10**, and **#12**. Every sub-router defines relative paths (`/prospects`, `/drafts`, etc.) and is mounted **once** under `/api/v1`. All mutating endpoints accept typed JSON Pydantic bodies—zero query-param `422` mismatches.

| Domain | Endpoints | Auth Scope |
| --- | --- | --- |
| **Auth** | `POST /api/v1/auth/login` (`{"api_key": "..."}` → `{access_token, expires_in, scopes}`), `POST /api/v1/auth/ws-ticket` | Public (login) / JWT |
| **Overview & Reports** | `GET /api/v1/overview`, `GET /api/v1/reports/weekly`, `GET /api/v1/audit` | `dashboard:read` |
| **Prospects** | `GET /api/v1/prospects`, `POST /api/v1/prospects`, `GET /api/v1/prospects/{id}`, `PATCH /api/v1/prospects/{id}`, `DELETE /api/v1/prospects/{id}` | `dashboard:read` / `write` |
| **Drafts** | `GET /api/v1/drafts`, `POST /api/v1/drafts` (generate/create), `PATCH /api/v1/drafts/{id}` (edit subject/body), `POST /api/v1/drafts/{id}/approve`, `POST /api/v1/drafts/{id}/reject` (`{"reason": "..."}`), `POST /api/v1/drafts/{id}/send` | `dashboard:write` / `outreach:approve` |
| **Replies** | `GET /api/v1/replies`, `POST /api/v1/replies/{id}/handle` (`{"action": "suppress | won |
| **Query Queue** | `GET /api/v1/queries`, `POST /api/v1/queries`, `PATCH /api/v1/queries/{id}`, `DELETE /api/v1/queries/{id}`, `POST /api/v1/queries/{id}/run` | `dashboard:write` |
| **Suppression** | `GET /api/v1/suppression`, `POST /api/v1/suppression`, `DELETE /api/v1/suppression/{id}` | `dashboard:write` |
| **Jobs & Logs** | `GET /api/v1/jobs`, `GET /api/v1/jobs/{id}`, `GET /api/v1/jobs/{id}/logs`, `POST /api/v1/jobs/{id}/retry`, `POST /api/v1/jobs/{id}/cancel` | `dashboard:read` / `write` |
| **Config & Control** | `GET /api/v1/config`, `PATCH /api/v1/config`, `POST /api/v1/control/pause`, `POST /api/v1/control/resume` | `dashboard:write` / `admin:*` |
| **Realtime** | `WS /ws/dashboard?ticket=<one_time_ticket>` (pushes `job.updated`, `job.log`, `draft.updated`, `reply.received`, `config.changed`, `alert.critical`) | Ticket (from JWT) |

### 5.3 Dashboard UI Choice & Architecture

Resolves audit item **#11**:

**Architectural Decision: Minimal Vite + React + TypeScript + Tailwind v4 SPA, built into `src/oas/transport/api/static/` and served directly by FastAPI.**

* **Why this beats single-file Alpine + CDN Tailwind:**
1. Eliminates the exact failure modes from v1.0: JSX + TypeScript catches unclosed tags, out-of-scope loop variables, and API payload mismatches at build time instead of runtime.
2. Tailwind compiles ahead of time (full `@apply`, purged CSS, zero CDN runtime dependency or CSP violations).
3. OpenAPI-generated TypeScript types (`openapi-typescript`) guarantee 1:1 frontend/backend contract alignment in CI.
4. **Zero deployment penalty:** `npm run build` outputs static assets bundled into the Python wheel / systemd directory, so production still runs a single FastAPI service with zero Node.js runtime on the server.



**Key UI Fixes & Capabilities:**

* **Auth Flow:** Dedicated Login screen exchanging `OAS_DASHBOARD_KEY` (or `OAS_API_KEY`) via `POST /api/v1/auth/login`. Stores the short-lived JWT in `sessionStorage` (never storing the raw static API key in `localStorage`). Single-flight `401` interceptor clears session and redirects cleanly to Login—zero concurrent `prompt()` storms.
* **Complete Operational Views:**
1. *Overview:* KPI cards (live DB metrics), warmup phase progress bar, bounce-rate gauge, global Pause/Resume kill-switch banner.
2. *Drafts Workbench:* Split-pane queue + editable subject/body editor, explicit action lifecycle (`Pending` → Approve / Reject-with-reason modal; `Approved` → **Send Now** button with guardrail preview; `Failed` → Retry).
3. *Prospects CRM:* Filterable table, manual Prospect Create modal, contact confidence badge (`needs_review` filter), quick "Generate Draft" action.
4. *Replies Inbox:* Thread view showing original outbound email + reply classification badge + one-click `Suppress`, `Mark Won`, `Ignore`.
5. *Query Queue & Suppression:* Full CRUD tables + "Run Now" button enqueuing a discovery job.
6. *Jobs & Live Logs:* Real-time status table with drawer streaming `job_logs` via `/ws/dashboard`, plus Retry and Cancel controls.
7. *Settings & Audit Log:* Schema-validated dynamic config form persisted via `PATCH /api/v1/config` + searchable `audit_log` timeline.



### 5.4 Telegram Bot (`src/oas/transport/telegram/` & `infra/telegram_client.py`)

Resolves audit items **#5** and **#13**:

* **Outbound (Any Process):** Services emit `outbox_events` (`telegram.alert`); workers deliver via stateless `TelegramHttpClient` with HTML-escaped content and inline keyboard markup (`approve:<draft_id>`, `reject:<draft_id>`).
* **Inbound (`oas telegram`):** Dedicated long-polling (or webhook) bot validating `update.effective_chat.id in settings.telegram_admin_chat_ids` before every handler:
* `/status`: Live DB/worker/warmup/pause status from `HealthService`.
* `/pause [reason]` & `/resume`: Persists `outbound_paused` via `ConfigService` (immediately enforced across API, workers, and MCP) with audit trail.
* `/drafts`: Lists up to 5 pending drafts with inline **Approve**, **Reject**, and **Approve & Send** buttons (callback queries invoke `DraftService` / `OutreachService`, enforcing all guardrails and updating the message in place).
* `/jobs`: Active, queued, and dead-letter job summary.
* `/report`: On-demand weekly funnel & crawl snapshot from `ReportingService`.



---

## 6. Testing, Verification & Phased Rebuild Plan

### 6.1 Testing & CI Architecture

Resolves audit item **#18**:

```text
tests/
├── conftest.py                 # Temp WAL SQLite + Alembic upgrade fixture, FakeRedis, MockSMTP/IMAP
├── unit/
│   ├── test_config.py          # OAS_ prefix loading, dev defaults, prod secret validation errors
│   ├── test_guardrails.py      # Every tier, domain-chain suppression, bounce breaker, warmup caps
│   ├── test_ssrf_client.py     # Private/loopback/metadata IPs, DNS rebinding, redirect bypass, size cap
│   ├── test_draft_templates.py # Null contact_name/page_section/anchor_text safety
│   └── test_dsn_parser.py      # RFC 3464 hard/soft bounce & opt-out classification
├── integration/
│   ├── test_worker_concurrency.py  # 2 concurrent workers claiming 50 jobs -> zero duplicates, lease recovery
│   ├── test_outreach_idempotency.py# Concurrent send_draft calls -> exactly 1 SMTP message via aiosmtpd
│   ├── test_inbox_triage.py        # Mock IMAP -> reply thread match -> auto-suppression + cancel follow-ups
│   ├── test_git_updater.py         # Real temp git repo worktree apply, validator failure cleanup, PR page cap
│   └── test_migrations.py          # Alembic upgrade head -> downgrade base -> upgrade head clean check
└── contract/
    ├── test_api_auth_rbac.py       # Key hierarchy, JWT login, WS ticket rejection (4401), CORS
    ├── test_api_contracts.py       # Every REST endpoint status code, JSON body schema, /api/v1/* paths
    └── test_mcp_server.py          # Authenticated vs unauthenticated MCP HTTP/SSE + stdio tool execution

```

**CI Pipeline (`.github/workflows/ci.yml`):**

1. **Python Lint & Typecheck:** `ruff check src tests`, `ruff format --check`, `mypy --strict src/oas`.
2. **Backend Tests:** `pytest -v --cov=oas --cov-fail-under=85` (includes concurrency & `aiosmtpd` tests).
3. **Frontend & OpenAPI Contract Sync:** Export OpenAPI JSON from FastAPI, run `openapi-typescript`, verify `npm run typecheck && npm run build` passes with zero drift.

### 6.2 Phased Rebuild Roadmap

| Milestone | Scope & Deliverables | Concrete Acceptance Criteria |
| --- | --- | --- |
| **M1: Foundation, Config & Migrations** | `pyproject.toml`, Typer CLI + module shims, unified `Settings` (`OAS_`), `structlog`, SQLAlchemy 2.0 schema + initial Alembic migration, async `UnitOfWork`, typed repositories, `query_queue` seed CLI. | `oas db upgrade` succeeds on fresh SQLite & Postgres; `OAS_*` env vars bind cleanly; `OAS_ENV=prod` rejects short secrets; zero `Row` tuple `TypeError`s in repo tests. |
| **M2: Auth, Dynamic Config & Guardrail Engine** | Constant-time key verification, JWT `/auth/login`, WS ticket issuer, `system_config` + Redis invalidation, pure `GuardrailPolicyEngine`, transactional `audit_log` + `outbox_events`. | 100% unit test coverage on `GuardrailPolicyEngine`; `user@sub.mit.edu` blocked when `mit.edu` suppressed; master key accepted on dashboard; agent key blocked from Tier 1 approvals; every mutation writes an `audit_log` row. |
| **M3: Safe I/O & Core Pipelines** | `SafeHttpClient` (SSRF guard), multi-provider search + fixed DDG, real contact extractor (`needs_review`), `SiteCatalogAdapter` (MariaDB + static), null-safe Jinja2 drafts, `aiosmtplib` sender with `make_msgid()`, `aioimaplib` + DSN bounce triage, git worktree `UpdaterService`. | SSRF test suite blocks `127.0.0.1`, `169.254.169.254`, and redirects to private IPs; concurrent `send_draft` dispatches exactly 1 email to local `aiosmtpd`; hard bounce auto-suppresses and trips circuit breaker at 3%+; failed updater cleans up worktree & branch. |
| **M4: Workers, Scheduler & Notification Bus** | Atomic `UPDATE ... RETURNING` worker loop, lease heartbeat + reaper, Redis-locked `oas scheduler`, stateless `TelegramHttpClient` outbox relay, interactive `oas telegram` bot (`/pause`, `/resume`, inline approvals). | Dual-worker concurrency test executes 50 queued jobs with 0 duplicates and recovers a killed worker's lease; `/pause` via Telegram immediately blocks outbound sends in API & worker processes. |
| **M5: REST API, WebSocket & MCP Server** | Complete `/api/v1/*` OpenAPI routes, authenticated `/ws/dashboard`, real `/health/live`, `/health/ready`, `/metrics`, modern `FastMCP` server (`stdio` + authenticated HTTP/SSE on `:8765` and optional `/mcp`). | OpenAPI schema validates cleanly; zero `/api/v1/api/v1` or `/mcp/mcp/sse` paths; unauthenticated WS and MCP requests fail with `4401`/`401`; MCP tools execute end-to-end against shared services. |
| **M6: Dashboard UI (Vite + React + TS)** | Login + JWT session management, Overview + Pause toggle, Drafts split-pane editor with Approve/Reject/Send, Prospects CRM, Replies triage, Queries & Suppression CRUD, live WS Job Log viewer, Config & Audit views. | `npm run typecheck && npm run build` passes cleanly; built static bundle served by `oas api` at `/`; E2E walkthrough creates prospect, generates/edits/approves/sends draft, and inspects live job logs with zero console errors. |
| **M7: Hardening, Deployment & Cutover** | Updated `deploy/systemd/*.service` units (using `oas <subcommand>`), Docker Compose stack (API, MCP, Worker x2, Scheduler, Telegram, Redis), v1.0-to-v2.0 data migration script, GitHub Actions CI. | Fresh `docker compose up` and systemd deployment pass smoke tests across all 5 processes; CI green on `ruff`, `mypy --strict`, `pytest`, and frontend build; v1.0 SQLite backup migrates losslessly to v2.0 schema. |