# Outreach Agent System (OAS) v2.0

OAS is an execution plane and workspace host for operating a guarded outreach,
growth, SEO, and backlink workflow. It separates strategy and ambiguous
reasoning from deterministic execution: the React dashboard is the human
control surface, the FastAPI and MCP servers expose guarded operations, and
background workers execute jobs with persistent state and policy checks.

[Hermes Agent](https://github.com/NousResearch/hermes-agent) can act as the
control plane: it owns campaign reasoning and cron orchestration, while OAS
owns execution, data, authentication, approvals, and enforcement.

## Highlights

- **Outreach lifecycle:** search-driven prospect discovery, broken-link
  qualification, contact extraction, email verification, draft linting,
  owner approval, Gmail delivery, reply triage, and follow-up sequences.
- **Backlink acquisition:** 11 specialized acquisition funnels plus a
  separate broken-link replacement path, managed as durable, reviewable
  actions with discovery, preview, approval, execution, handoff, and
  verification stages.
- **Google Workspace operations:** OAuth 2.0 and domain-wide delegation,
  Gmail sending and delta sync, Calendar/Sheets mirroring, token-health
  monitoring, OTP assistance, and mailbox management.
- **Growth and engineering:** GA4 and Search Console reporting, goals,
  snapshots, SEO/GEO audits, sitemap parity, target-site route catalog,
  GitHub sync, bug tracking, and guarded PR workflows.
- **Browser and credential tooling:** persistent shared browser, human/bot
  control handoffs, encrypted credential vault, browser-use discovery,
  screenshots, and domain-session management.
- **Hermes integration:** authenticated Streamable HTTP MCP and stdio MCP
  transports, with a sample cron schedule and operator setup runbook.
- **Reliable execution and operations:** SQLite WAL or PostgreSQL, Alembic
  migrations, Redis-backed coordination, atomic worker leases, outbox
  delivery, idempotency keys, WebSockets, Prometheus metrics, health checks,
  audit logs, and Telegram approvals.

## Architecture

```mermaid
flowchart LR
  Owner["Owner / Dashboard"] --> API["FastAPI API + SPA"]
  Hermes["Hermes Agent"] -->|HTTP or stdio MCP| MCP["MCP Server"]
  API --> Services["Guarded Services"]
  MCP --> Services
  Services --> DB["SQLite WAL / PostgreSQL"]
  Services --> Redis["Redis Locks & Fan-out"]
  Services --> Workers["Job Workers"]
  Workers --> Gmail["Gmail API"]
  Workers --> Workspace["Google Workspace"]
  Workers --> Telegram["Telegram Bot"]
  Workers --> Browser["Shared Browser"]
  Scheduler["Scheduler"] --> Workers
```

| Process | Default endpoint | Responsibility |
| --- | --- | --- |
| `oas-api` | `127.0.0.1:8766` | REST API, React SPA, OAuth callbacks, WebSockets, RFC 8058 unsubscribe, health and metrics |
| `oas-mcp` | `127.0.0.1:8765` | Streamable HTTP or stdio MCP operations for Hermes |
| `oas-worker` | Background | Jobs, atomic leases, heartbeats, retries, sending, sync, and SEO work |
| `oas-scheduler` | Background | Fallback cron-style scheduling when Hermes is unavailable |
| `oas-telegram` | Background | Owner status commands and draft approval/rejection actions |
| `oas-browser` | Docker only | Shared Chromium, CDP/NoVNC, proxy relay, and persistent browser profile |

## What the Dashboard Can Do

The authenticated React dashboard is the human control plane for the
capabilities below. Its top-level areas and subviews are implemented in
`frontend/src/App.tsx`; actions use the same backend services and policies as
MCP and background jobs.

### Dashboard and monitoring

- View a daily growth briefing with outreach, reply, backlink, domain, profile,
  and deliverability metrics.
- Track funnel pipeline stages and counts for pending review, human handoff,
  submitted, and verified-live work.
- See attention queues for browser handoffs, unverified profiles, pending
  backlink actions, and email drafts.
- Inspect component health, workspace status, and recent activity; refresh data
  in the UI through authenticated WebSockets.

### Domains and prospecting

- Search, inspect, and update target domains and their prospect/backlink
  history, including a domain-level 360 view.
- Discover prospects through broken-link replacement, `.edu` LibGuides,
  unlinked brand mentions, competitor resource lists, and topic/context matches.
- Run saved discovery queries immediately, track prior query results, and
  manage the recurring query queue.
- Extract contact details and contact-form URLs from discovered pages; promote
  suitable prospects into the contact-form backlink workflow.
- Check email deliverability, review verification evidence, and control
  whether only verified recipients can be contacted.
- Add and inspect email/domain suppression entries used to block outreach.

### Inbox and outreach

- Connect authorized Workspace accounts, browse and refresh Gmail threads,
  inspect messages, mark threads read, and compose manual messages.
- Create, edit, lint, approve, reject, queue, and send outreach drafts.
- Prepare follow-up candidates and batch follow-ups subject to policy.
- Classify and handle replies; opt-outs and bounce signals feed suppression and
  account safety controls.
- Pause/resume outbound sending, review send limits and quiet hours, and
  monitor bounce-rate circuit breakers.

### SEO, analytics, goals, and engineering

- Review GA4 and Search Console trends, page opportunities, and delayed
  post-change / PR-lift comparisons.
- Run on-page SEO and GEO audits, sitemap parity checks, and route-catalog
  matching/synchronization.
- Create and evaluate daily/weekly growth goals and mirror selected goals to
  Workspace Calendar or Sheets.
- Sync GitHub issues and pull requests, track engineering bugs, and prepare
  guarded code or SEO fix PRs for review.

### Workspace, profiles, and settings

- Connect Google accounts with OAuth or service-account domain-wide delegation,
  test access, bind sync resources, inspect sync status, and reconcile goals.
- Manage stored portal profiles and encrypted credentials, inspect verification
  status, and reveal credentials only through owner-authorized actions.
- Configure autonomy tier, approvals, deliverability, browser/LLM behavior,
  discovery sources, brand assets, sync bindings, and system/audit settings.
- Inspect background jobs, logs, retries, and cancellation controls.

## Complete Backlink and Link-Acquisition Workflows

The **Backlink Studio** combines the action pipeline, a persistent live browser,
outreach drafts, and discovery runners. The implementation has **11 named
specialized funnels** in `FUNNEL_CATALOG`, plus the core `broken_link`
prospecting/outreach workflow. The `broken_link` enum value is not one of those
11 catalog cards; it is tracked through the prospect and outreach lifecycle.
Together, they cover 12 distinct acquisition paths:

| Workflow | What OAS prepares or does | Typical action type |
| --- | --- | --- |
| **Broken-link replacement** | Finds relevant pages with dead outbound links, checks that the target link is broken, matches a relevant site utility, extracts contact options, and prepares contextual replacement outreach. | Email draft or contact-form action |
| **Brand profile and claiming** | Seeds established profile destinations and discovers additional profile/claim portals; prepares brand, founder, category, and media details from the Brand Kit. | `profile_create` |
| **Directories and launchpads** | Seeds product directories and launch platforms, discovers more submission targets, and prepares site- or individual-tool listings. | `directory_submit` |
| **Contact forms and resource pages** | Searches for resource/“useful links” pages, checks accessible pages for contact forms, selects a relevant target tool, and prepares a contextual suggestion. | `browser_form` |
| **GitHub Awesome lists and OSS PRs** | Finds relevant `awesome-*` repositories, inspects repository contribution guidance and target README, prepares an entry, and opens a draft PR after approval. | `github_pr` |
| **Listicles and alternatives roundups** | Finds “best”, “top”, and “alternatives” articles, verifies whether the site is already linked, extracts editorial contact options, and prepares a tailored pitch. | `email_outreach` or `browser_form` |
| **Embeddable widgets and badges** | Generates a simple attribution embed using `rel="nofollow noopener"` and prepares partner outreach around a useful widget. | `widget_embed` |
| **Digital PR and journalist requests** | Seeds expert-source portals and searches for relevant journalist requests; prepares founder expertise and pitch content for editorial review. | `browser_form` |
| **Attribution and canonical syndication** | Prepares canonical article targets on publishing platforms and discovers off-site brand mentions for possible attribution reclamation. | `api_syndicate` or `browser_form` |
| **Developer marketplaces and registries** | Prepares publisher/profile listings for browser extension stores, VS Code, npm, PyPI, and similar developer registries. | `profile_create` |
| **Wikipedia and Wikidata citations** | Finds candidate dead-link/reference opportunities and creates a neutral-research checklist, including source-quality and conflict-of-interest review. | `human_checklist` |
| **Public datasets and DOI assets** | Prepares reproducible utility/precision benchmark dataset listings for repositories such as Zenodo, Hugging Face, and Kaggle. | `dataset_publish` |

### Discovery inputs and execution modes

- Choose a funnel, a seed topic, and optionally a specific tool slug to focus
  the target URL on an individual site tool.
- Select `auto`, search providers only, or browser-use LLM discovery. Search
  providers use configured credentials when present and fall back according to
  the search router.
- Run a generic browser-use discovery query or inspect one supplied URL in
  dry-run mode to review form fields and submission requirements.
- Use saved prospect discovery modes and queries separately from the named
  backlink funnel catalog.
- The action is deduplicated by normalized destination URL and funnel, and
  stored with its payload, status, timestamps, and execution log.

### Review-to-proof lifecycle

1. **Discover and prepare:** candidates become durable actions with their
   target, funnel, suggested payload, and any linked prospect.
2. **Preview:** browser-capable actions can be inspected in dry-run mode before
   submitting. A preview is not a submission.
3. **Review and approve:** inspect or edit the action payload, then approve or
   reject it. Approval requires the appropriate owner scope and policy checks.
4. **Execute or hand off:** approved work can be queued for a worker or
   executed directly. Browser actions can pause for a CAPTCHA, login, OTP,
   account creation, or other human-only step.
5. **Resume and record:** continue after a human handoff, save a portal login
   to the encrypted vault, or mark a manual submission complete with its result
   URL, link relation, and notes.
6. **Verify:** re-check submitted URLs and record the result as live,
   nofollow, canonical, missing, or unreachable as supported by the verification
   result.

The pipeline supports filtering by funnel/status/action type/link relation and
search text; batch approve, reject, retry, and verify; failed-action retries;
screenshots and execution timelines; per-funnel statistics; and quick views
for pending approval, human action, verified-live, and failed/lost links.

### Browser handoff and evidence

The Live Browser workspace can navigate to an action, load the human-action
queue, let an owner take or release control, and return a browser session to
automation. It supports browser sessions bound to backlink actions, live
screenshots, OTP assistance from a connected Workspace account when configured,
portal credential capture into the vault, and explicit completion/resume of a
handoff. A domain session can be cleared from the action inspector.

The action inspector exposes the editable payload, proof/screenshot, handoff
controls, and audit timeline. This gives operators a review trail, but it does
not make every remote platform submission automatically verifiable or
guarantee that a target accepts a listing.

### Automation boundaries and responsible use

The automation cycle can run discovery, optional dry-run preview, policy-gated
approval, execution of approved actions, and retries. Settings independently
control discovery, preview, execute-approved behavior, browser-use enablement,
driver selection, OTP, and browser-use daily quota. Not every funnel is a
fully automated browser submission:

- GitHub PRs use repository inspection and an explicitly gated PR workflow.
- Wiki opportunities create a human research checklist, not an automated edit.
- Dataset and syndication actions are prepared for their specific handlers and
  may require account credentials, connected integrations, or owner review.
- CAPTCHA, login, OTP, ambiguous pages, and platform-specific acceptance are
  handed to the owner rather than treated as success.

Use the system for relevant, truthful submissions and useful editorial
contributions. Review platform rules and policies before submitting; do not
automate spam, fabricate editorial claims, bypass CAPTCHAs or opt-outs, or
misrepresent links. OAS does not promise a placement, link attribute, ranking
improvement, or acceptance by any third-party site.

### Core Modules

- `src/oas/domain`: policy engine, domain models, draft linting, and enums.
- `src/oas/services`: discovery, drafts, outreach, inbox, analytics, goals,
  SEO, backlinks, credentials, and shared-browser orchestration.
- `src/oas/db`: SQLAlchemy models, repositories, unit of work, and Alembic
  migrations.
- `src/oas/runtime`: worker and scheduler implementations.
- `src/oas/transport`: REST API, WebSockets, MCP, and Telegram transports.
- `src/oas/infra`: Gmail, Google Workspace, search, email verification,
  browser, GitHub, telemetry, and encryption integrations.
- `frontend/src`: React dashboard views and API client.

## Requirements

### Local development

- Python 3.11+
- Node.js 22+
- `pip` and a virtual environment
- Optional: Redis, Lychee, PostgreSQL or MariaDB

### Docker

- Docker Engine with Compose
- Ports `8765`, `8766`, `6379`, and browser ports as needed

## Quick Start

### 1. Clone and install

```bash
git clone https://github.com/xhashanu/oas.git
cd oas

python3.11 -m venv .venv
source .venv/bin/activate       # Linux/macOS
# .venv\Scripts\Activate.ps1    # Windows PowerShell

python -m pip install --upgrade pip
pip install -e ".[dev]"
```

The Python package provides the `oas` CLI. Frontend dependencies are separate:

```bash
npm --prefix frontend ci
npm --prefix frontend run build
```

### 2. Configure secrets

```bash
cp .env.example .env
oas db keygen
```

Copy the generated values into `.env`:

| Variable | Purpose |
| --- | --- |
| `OAS_API_KEY` | Master REST/MCP/Dashboard key |
| `OAS_AGENT_KEY` | Hermes-only key; it must not have owner approval scope |
| `OAS_DASHBOARD_KEY` | Human Dashboard login key |
| `OAS_JWT_SECRET` | Signs short-lived Dashboard browser JWTs |
| `OAS_VAULT_KEY` | Fernet key protecting OAuth and credential vault data |

Review `.env.example` for optional search providers, Google APIs, Telegram,
analytics, SEO, browser automation, and database integrations.

### 3. Initialize the database

```bash
oas db upgrade
oas db seed-queries
```

For an existing v1 SQLite database:

```bash
oas db migrate-v1 /path/to/outreach.db
```

### 4. Start local development

```bash
oas dev
```

Open `http://127.0.0.1:8766`. Sign in with `OAS_DASHBOARD_KEY`, then connect a
Google Workspace account from **Workspaces & Agents**.

To run services separately:

```bash
oas api --host 127.0.0.1 --port 8766
oas mcp --transport http --host 127.0.0.1 --port 8765
oas worker --concurrency 4
oas scheduler
oas telegram
```

## Configuration

All settings use `OAS_*` environment variables and `.env` is loaded automatically.
The canonical startup settings are implemented in `src/oas/config.py`; the
complete, documented template is `.env.example`.

### Core configuration

```dotenv
OAS_ENV=dev
OAS_PUBLIC_BASE_URL=http://127.0.0.1:8766
OAS_DATABASE_URL=sqlite+aiosqlite:///./data/oas.db
OAS_REDIS_URL=

OAS_API_HOST=127.0.0.1
OAS_API_PORT=8766
OAS_MCP_HOST=127.0.0.1
OAS_MCP_PORT=8765
OAS_CORS_ORIGINS=["http://127.0.0.1:8766","http://localhost:8766"]
```

Use PostgreSQL for production:

```dotenv
OAS_DATABASE_URL=postgresql+asyncpg://oas:password@127.0.0.1:5432/oas
OAS_REDIS_URL=redis://127.0.0.1:6379/1
```

Production startup requires strong auth secrets, a valid vault key, and HTTPS:

```dotenv
OAS_ENV=prod
OAS_PUBLIC_BASE_URL=https://oas.example.com
```

### Google Workspace

1. In Google Cloud Console, enable Gmail, Google Drive, Google Calendar, and
   Google Sheets APIs.
2. Use an Internal OAuth consent screen for a Google Workspace organization.
3. Create a Web application OAuth client.
4. Add this authorized redirect URI:

   - Local: `http://127.0.0.1:8766/api/v1/workspaces/oauth/callback`
   - Production: `https://oas.example.com/api/v1/workspaces/oauth/callback`

```dotenv
OAS_GOOGLE_OAUTH_CLIENT_ID=
OAS_GOOGLE_OAUTH_CLIENT_SECRET=
OAS_GOOGLE_OAUTH_REDIRECT_URI=
```

An explicit redirect URI is optional; OAS derives it from
`OAS_PUBLIC_BASE_URL` when it is blank.

Workspace roles separate privileges:

- `outreach`: Gmail send/read/modify scopes for eligible sending accounts.
- `workspace_ops`: read-oriented Workspace sync scopes and no cold-outreach
  send role.
- `both`: combined scopes, subject to explicit configuration.

For RFC 8058 one-click unsubscribe, configure the public HTTPS URL and
suppression handling before sending to external recipients.

### Search and verification

Discovery providers are evaluated in priority order:

1. Serper
2. SerpAPI
3. Brave Search
4. Google Custom Search
5. DuckDuckGo HTML fallback

Email verification supports Reoon, ZeroBounce, EmailVerify, or SMTP controls.
Sending is fail-closed when `OAS_VERIFY_REQUIRE_VERIFIED_TO_SEND=true` unless
the policy and account state satisfy the configured rules.

### Telegram approvals

```dotenv
OAS_TELEGRAM_BOT_TOKEN=
OAS_TELEGRAM_ADMIN_CHAT_IDS=[]
```

The Telegram process supports owner `/pause`, `/resume`, and `/status`
commands plus inline draft approval/rejection actions. Dashboard approval is
also available and remains subject to the same policy engine.

### Growth and SEO integrations

Optional settings in `.env.example` include GA4, Google Search Console,
DataForSEO, Google Calendar/Sheets, GitHub, Lychee, PageSpeed, and the Claude-SEO
audit workflow.

## Hermes and MCP

Hermes is a control-plane peer, not a bypass around OAS guardrails. The MCP
transport authenticates with `OAS_AGENT_KEY`, and mutation policies are
enforced by OAS services independently of the caller.

```bash
oas mcp --transport http --host 127.0.0.1 --port 8765
oas mcp --transport stdio
```

The HTTP MCP endpoint is mounted at `/mcp`. In production, terminate TLS and
proxy WebSockets and MCP traffic through the same public hostname or a dedicated
internal path.

See:

- [hermes/AGENTS.md](hermes/AGENTS.md)
- [hermes/CONNECT.md](hermes/CONNECT.md)
- [hermes/cron.yaml](hermes/cron.yaml)
- [OAS.md](OAS.md)

The sample Hermes cron schedule covers inbox sync, approved sends, discovery,
follow-ups, reporting, analytics, token health, SEO audits, and backlink
automation.

## Guardrails

The policy engine evaluates every mutation boundary. The exact rules are in
`src/oas/domain/guardrails.py`, including:

- suppression of emails and parent domains;
- draft state and owner approval requirements;
- rolling daily draft and outbound limits;
- per-domain cooldown and contact limits;
- verified-recipient requirements;
- workspace role restrictions;
- tier-gated PR creation;
- backlink action approval and execution rules;
- forbidden operations such as PBN, scraped spam, secret exposure,
  opt-out bypasses, and direct or force pushes to main.

Automation tiers are stored as runtime configuration and can be changed only
through the owner control surface. Step 1 cold outreach remains human-approved;
verified follow-ups may qualify for limited auto-approval according to policy.

## REST API

The API is versioned below `/api/v1`. Selected route groups include:

| Route group | Purpose |
| --- | --- |
| `/api/v1/auth` | Login, WebSocket tickets, and current principal |
| `/api/v1/prospects` | Prospect discovery and contact promotion |
| `/api/v1/drafts` | Draft creation, linting, editing, approval, and sending |
| `/api/v1/outreach` | Outreach operations and guardrail enforcement |
| `/api/v1/replies` | Inbox reply triage and handling |
| `/api/v1/workspaces` | OAuth/DwD connection and Gmail/Workspace sync |
| `/api/v1/backlinks` | Funnel discovery, previews, approvals, and execution |
| `/api/v1/goals` | Growth goals and evaluation |
| `/api/v1/analytics` | GA4, Search Console, sources, and PR/lift reporting |
| `/api/v1/seo-audits` | On-page audits and fix PR preparation |
| `/api/v1/jobs` | Job status, retry, cancellation, and PR gates |
| `/api/v1/credentials` | Credential vault operations |
| `/api/v1/browser` | Shared browser status and control |
| `/api/v1/overview` | Dashboard overview, snapshots, reports, and audit log |

Interactive OpenAPI documentation is available at:

- `http://127.0.0.1:8766/docs`
- `http://127.0.0.1:8766/redoc`

Health and operational endpoints:

- `GET /health/live`
- `GET /health/ready`
- `GET /metrics`
- `GET /ws/dashboard`

## Frontend

The dashboard is a Vite/React/TypeScript application built with Tailwind and
Astryx UI packages. Source files are under `frontend/src`.

```bash
npm --prefix frontend ci
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

The production build is copied to
`src/oas/transport/api/static/`, which FastAPI serves as the SPA fallback.

## Docker Compose

The Compose stack runs Redis, the API, MCP server, workers, Telegram process,
scheduler, and a shared browser container.

```bash
cp .env.example .env
oas db keygen
# Add generated secrets to .env

docker compose up -d --build
docker compose ps
docker compose logs -f oas-api
```

The API initializes the database on startup and mounts persistent SQLite data
at `/app/data` through the `oas_data` volume. Stop and start the stack with:

```bash
docker compose down
docker compose up -d
```

## Bare-Metal and VPS Deployment

The recommended Linux VPS deployment is native systemd plus pull-based GitHub
releases. A deploy timer polls releases, verifies checksums, backs up data,
migrates the database, updates the frontend bundle, restarts services, checks
health, and rolls back on failure.

For the complete procedure, use:

- [QUICKSTART.md](QUICKSTART.md)
- [deploy/CICD_GUIDE.md](deploy/CICD_GUIDE.md)

The repository also includes setup and deployment helpers:

```text
deploy/setup.sh
deploy/setup.ps1
deploy/install-server.sh
deploy/server-deploy.sh
deploy/push-to-deploy.sh
deploy/push-to-deploy.ps1
```

After installation, the primary systemd units are:

```text
oas-api.service
oas-mcp.service
oas-worker@1.service
oas-worker@2.service
oas-scheduler.service
oas-telegram.service
oas-deploy.timer
```

Verify a running deployment:

```bash
curl -fsS http://127.0.0.1:8766/health/live
curl -fsS http://127.0.0.1:8766/health/ready
systemctl status oas-api oas-mcp oas-worker@1 oas-scheduler oas-deploy.timer
```

## Testing and Quality Checks

Backend:

```bash
ruff check src tests migrations
mypy --strict src/oas
pytest tests/ -v --cov=oas
```

Frontend:

```bash
npm --prefix frontend run typecheck
npm --prefix frontend run build
cd frontend
npx astryx doctor --built ../src/oas/transport/api/static
```

CI runs the backend and frontend checks in
[.github/workflows/ci.yml](.github/workflows/ci.yml). Release builds are
defined in [.github/workflows/deploy-release.yml](.github/workflows/deploy-release.yml).

## First-Send Verification

Before a cold outreach campaign:

1. Connect an account assigned the `outreach` role.
2. Create a prospect and draft.
3. Confirm email verification and suppression checks pass.
4. Approve the draft in the Dashboard or Telegram.
5. Trigger the send and inspect the received message source.
6. Confirm SPF, DKIM, and DMARC pass.
7. Confirm `List-Unsubscribe` and `List-Unsubscribe-Post` are present and
   point to the public `/u/{token}` endpoint.

Run small test sends before raising limits or enabling automated follow-ups.

## Troubleshooting

### API refuses to start

- Confirm required production variables are set.
- Generate and copy secrets from `oas db keygen`.
- Confirm `OAS_PUBLIC_BASE_URL` uses HTTPS in `OAS_ENV=prod`.
- Confirm the vault key contains a valid Fernet key.

### Database migration fails

```bash
oas db upgrade
```

Inspect Alembic state and back up SQLite/PostgreSQL before any downgrade:

```bash
oas db downgrade base
```

### Dashboard assets are missing

Build the frontend and restart the API:

```bash
npm --prefix frontend ci
npm --prefix frontend run build
```

### MCP connection fails

- Verify the caller sends `Authorization: Bearer <OAS_AGENT_KEY>`.
- Check port `8765` and `/mcp`.
- For stdio, confirm the `oas` executable or virtual environment is available
  to the Hermes process.

### Gmail sync or sending fails

- Check the workspace OAuth status and refresh-token health.
- Confirm the account role has the required Gmail scopes.
- Confirm the Google Cloud project has Gmail API enabled.
- Reauthorize the account after adding or changing scopes.

## Repository Docs

- [QUICKSTART.md](QUICKSTART.md): setup and operations.
- [OAS.md](OAS.md): system reference.
- [OAS_ACHIEVEMENTS_AND_ROADMAP.md](OAS_ACHIEVEMENTS_AND_ROADMAP.md): architecture,
  gap analysis, and improvement roadmap.
- [deploy/CICD_GUIDE.md](deploy/CICD_GUIDE.md): CI/CD and VPS deployment.
- [hermes/AGENTS.md](hermes/AGENTS.md): Hermes operator setup.
- [hermes/CONNECT.md](hermes/CONNECT.md): MCP connection details.
