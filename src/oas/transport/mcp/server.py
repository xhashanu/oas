"""MCPServer (mcp 2.3.0) tool, resource, prompt, and HTTP/SSE ASGI definitions."""

from __future__ import annotations

import functools
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, ParamSpec, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from oas.container import ServiceContainer
from oas.domain.enums import ReplyAction, SuppressionReason
from oas.domain.errors import NotFoundError, OASError
from oas.infra.site_adapters.git_updater import PatchPlan
from oas.transport.mcp.auth import MCPAuthMiddleware

_P = ParamSpec("_P")
_R = TypeVar("_R")


def _json_dumps(data: Any) -> str:
    return json.dumps(data, indent=2, default=str)


def build_mcp_server(container: ServiceContainer) -> MCPServer:
    """Create MCPServer wired to shared OAS application services."""
    mcp = MCPServer(
        name="oas",
        instructions=(
            "Outreach Agent System (OAS) v2.0 Execution Plane & Workspace Host. "
            "Use idempotency_key on scheduled Hermes cron calls."
        ),
    )

    def safe_tool() -> Callable[[Callable[_P, Awaitable[_R]]], Callable[_P, Awaitable[_R]]]:
        base = mcp.tool()

        def _decorator(fn: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
            @functools.wraps(fn)
            async def _wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _R:
                try:
                    return await fn(*args, **kwargs)
                except OASError as exc:
                    raise ToolError(str(exc)) from exc

            return base(_wrapped)

        return _decorator

    agent_actor = "mcp:hermes"
    agent_scope = "agent:mcp"

    def _corr(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:10]}"

    async def _resolve_account_id(account_label: str) -> int:
        async with container.uow_factory() as uow:
            acct = await uow.workspaces.get_by_label(account_label.strip())
            if acct is None:
                raise NotFoundError(f"Workspace account '{account_label}' not found")
            return acct.id

    # --- Hermes Cron-Friendly Idempotent Tools ---

    @safe_tool()
    async def workspace_inbox_sync(
        account_label: str,
        idempotency_key: str | None = None,
    ) -> str:
        """Run fast Gmail history.list delta sync for a Workspace account and auto-suppress opt-outs/bounces."""
        res = await container.inbox.sync_account(
            account_label=account_label,
            actor_id=agent_actor,
            correlation_id=idempotency_key or _corr("mcp-sync"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def outreach_send_approved(
        account_label: str,
        limit: int = 5,
        idempotency_key: str | None = None,
    ) -> str:
        """Enqueue staggered send_email jobs for owner-approved drafts within rolling 24h warmup caps."""
        res = await container.outreach.enqueue_approved_sends(
            account_label=account_label,
            limit=limit,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-send"),
            idempotency_prefix=idempotency_key,
        )
        return _json_dumps(res)

    @safe_tool()
    async def discovery_enqueue(
        query_ids: list[int] | None = None,
        max_queries: int = 3,
        idempotency_key: str | None = None,
    ) -> str:
        """Enqueue an async discovery_run job for broken-link crawling and contact qualification."""
        job, created = await container.jobs.enqueue(
            job_type="discovery_run",
            payload={"query_ids": query_ids, "max_queries": max_queries},
            priority=70,
            idempotency_key=idempotency_key,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-disc"),
        )
        return _json_dumps({"job": job, "created": created})

    @safe_tool()
    async def metrics_snapshot_run(idempotency_key: str | None = None) -> str:
        """Capture current funnel and site catalog crawl-budget snapshot."""
        _ = idempotency_key
        res = await container.reporting.capture_daily_snapshot()
        return _json_dumps(res)

    @safe_tool()
    async def drafts_prepare_followup_candidates(limit: int = 25) -> str:
        """Return contacted prospects eligible for follow-up drafts (no reply, wait window elapsed)."""
        items = await container.drafts.prepare_followup_candidates(limit=limit)
        return _json_dumps({"candidates": items, "count": len(items)})

    @safe_tool()
    async def reporting_generate_weekly() -> str:
        """Generate structured + Markdown weekly growth report."""
        return _json_dumps(await container.reporting.generate_weekly_brief())

    @safe_tool()
    async def weekly_report_generate() -> str:
        """Alias for reporting_generate_weekly (v1 compatibility)."""
        return await reporting_generate_weekly()

    # --- CRM, Drafts, Replies, Queries & Suppression Tools ---

    @safe_tool()
    async def prospects_list(
        status: str = "all",
        domain: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """Search and filter outreach prospects."""
        items, total = await container.prospects.list_prospects(
            status=status, domain=domain, search=search, limit=limit, offset=offset
        )
        return _json_dumps({"prospects": items, "total": total})

    @safe_tool()
    async def prospect_search(
        status: str = "all",
        domain: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """Alias for prospects_list (v1 compatibility)."""
        return await prospects_list(status=status, domain=domain, limit=limit, offset=offset)

    @safe_tool()
    async def prospects_create(
        target_url: str,
        contact_email: str | None = None,
        contact_name: str | None = None,
        broken_url: str | None = None,
        page_section: str | None = None,
        anchor_text: str | None = None,
        suggested_tool_url: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Create a new prospect manually (enforces suppression check)."""
        created = await container.prospects.create_prospect(
            target_url=target_url,
            contact_email=contact_email,
            contact_name=contact_name,
            broken_url=broken_url,
            page_section=page_section,
            anchor_text=anchor_text,
            suggested_tool_url=suggested_tool_url,
            notes=notes,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-pcreate"),
        )
        return _json_dumps(created)

    @safe_tool()
    async def drafts_list(status: str = "pending", limit: int = 50) -> str:
        """List active outreach drafts filtered by status."""
        items, total = await container.drafts.list_drafts(status=status, limit=limit)
        return _json_dumps({"drafts": items, "total": total})

    @safe_tool()
    async def drafts_create(
        prospect_id: int,
        step_number: int = 1,
        sender_domain: str | None = None,
        custom_subject: str | None = None,
        custom_body: str | None = None,
    ) -> str:
        """Create a versioned pending draft for owner approval (enforces daily cap, cooldown, suppression)."""
        draft = await container.drafts.create_draft(
            prospect_id=prospect_id,
            step_number=step_number,
            sender_domain=sender_domain,
            custom_subject=custom_subject,
            custom_body=custom_body,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-dcreate"),
        )
        return _json_dumps(draft)

    @safe_tool()
    async def replies_list(
        classification: str = "all",
        status: str = "new",
        limit: int = 50,
    ) -> str:
        """List inbound replies filtered by classification and status."""
        items, total = await container.inbox.list_replies(
            classification=classification, status=status, limit=limit
        )
        return _json_dumps({"replies": items, "total": total})

    @safe_tool()
    async def reply_handle(
        reply_id: int,
        action: str,
        notes: str | None = None,
    ) -> str:
        """Handle a classified reply: suppress, log_win, invoke_updater, draft_human_reply, or ignore."""
        res = await container.inbox.handle_reply(
            reply_id,
            action=ReplyAction(action),
            notes=notes,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-rhandle"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def suppression_check(email_or_domain: str) -> str:
        """Check whether an email or any parent domain in its chain is suppressed."""
        return _json_dumps(await container.suppression.check(email_or_domain))

    @safe_tool()
    async def suppression_add(
        value: str,
        reason: str = "manual",
        source_ref: str | None = None,
    ) -> str:
        """Add an email or domain to the normalized suppression list."""
        entry, created = await container.suppression.add_entry(
            value=value,
            reason=SuppressionReason(reason),
            source_ref=source_ref,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-supp"),
        )
        return _json_dumps({"entry": entry, "created": created})

    @safe_tool()
    async def queries_list() -> str:
        """List all configured discovery search queries."""
        return _json_dumps({"queries": await container.discovery.list_queries()})

    @safe_tool()
    async def queries_add(
        query_text: str,
        category: str = "broken_link",
        priority: int = 50,
        cadence_hours: int = 168,
    ) -> str:
        """Add a discovery search query to query_queue."""
        q = await container.discovery.create_query(
            query_text=query_text,
            category=category,
            priority=priority,
            cadence_hours=cadence_hours,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-qadd"),
        )
        return _json_dumps(q)

    @safe_tool()
    async def jobs_enqueue(
        job_type: str,
        payload: dict[str, Any] | None = None,
        priority: int = 50,
        scheduled_at: str | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Enqueue a background job with optional ISO scheduled_at and idempotency_key."""
        sched_dt = datetime.fromisoformat(scheduled_at) if scheduled_at else None
        job, created = await container.jobs.enqueue(
            job_type=job_type,
            payload=payload or {},
            priority=priority,
            scheduled_at=sched_dt,
            idempotency_key=idempotency_key,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-job"),
        )
        return _json_dumps({"job": job, "created": created})

    @safe_tool()
    async def jobs_status(
        job_id: int | None = None,
        status: str = "all",
        limit: int = 20,
    ) -> str:
        """Inspect background job queue status or a specific job with logs."""
        if job_id is not None:
            return _json_dumps(await container.jobs.get_job(job_id))
        items, total = await container.jobs.list_jobs(status=status, limit=limit)
        return _json_dumps({"jobs": items, "total": total})

    @safe_tool()
    async def system_status() -> str:
        """Return live DB, worker, pause, and Workspace account readiness summary."""
        _, payload = await container.health.readiness()
        return _json_dumps(payload)

    @safe_tool()
    async def warmup_status(account_label: str | None = None) -> str:
        """Get rolling 24h warmup cap usage and graduation evaluation."""
        accounts = await container.workspaces.list_accounts()
        if account_label:
            accounts = [a for a in accounts if a["label"] == account_label]
        return _json_dumps({"accounts": accounts})

    # --- Keyword Planner Tools ---

    @safe_tool()
    async def keyword_planner_research(
        seed_keyword: str,
        limit: int = 20,
        idempotency_key: str | None = None,
    ) -> str:
        """Generate keyword research ideas from a seed keyword using heuristic expansion."""
        result = await container.keyword_planner.research(
            seed_keyword=seed_keyword,
            limit=limit,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=idempotency_key or _corr("mcp-kpresearch"),
        )
        return _json_dumps(result.model_dump())

    @safe_tool()
    async def keyword_planner_list(
        status: str = "all",
        seed_keyword: str | None = None,
        category: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """List keyword research ideas with optional filtering."""
        items, total = await container.keyword_planner.list_ideas(
            status=status,
            seed_keyword=seed_keyword,
            category=category,
            search=search,
            limit=limit,
            offset=offset,
        )
        return _json_dumps({"ideas": items, "total": total})

    @safe_tool()
    async def keyword_planner_create(
        keyword: str,
        seed_keyword: str | None = None,
        category: str | None = None,
        intent: str | None = None,
        difficulty_score: int | None = None,
        suggested_tool_slug: str | None = None,
        suggested_tool_url: str | None = None,
        notes: str | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Create a keyword research idea (enforces duplicate detection)."""
        created = await container.keyword_planner.create_idea(
            keyword=keyword,
            seed_keyword=seed_keyword,
            category=category,
            intent=intent,
            difficulty_score=difficulty_score,
            suggested_tool_slug=suggested_tool_slug,
            suggested_tool_url=suggested_tool_url,
            notes=notes,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=idempotency_key or _corr("mcp-kpcreate"),
        )
        return _json_dumps(created)

    @safe_tool()
    async def keyword_planner_metrics(
        keyword: str,
        search_volume: int | None = None,
        cpc_usd: float | None = None,
        competition: str | None = None,
        competition_index: int | None = None,
        low_top_of_page_bid_usd: float | None = None,
        high_top_of_page_bid_usd: float | None = None,
        source: str = "manual",
        idempotency_key: str | None = None,
    ) -> str:
        """Upsert search-volume/CPC/competition metrics for a keyword idea."""
        result = await container.keyword_planner.upsert_metrics(
            keyword=keyword,
            search_volume=search_volume,
            cpc_usd=cpc_usd,
            competition=competition,
            competition_index=competition_index,
            low_top_of_page_bid_usd=low_top_of_page_bid_usd,
            high_top_of_page_bid_usd=high_top_of_page_bid_usd,
            source=source,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=idempotency_key or _corr("mcp-kpmetric"),
        )
        return _json_dumps(result)

    @safe_tool()
    async def keyword_planner_enqueue(
        idea_ids: list[int],
        idempotency_key: str | None = None,
    ) -> str:
        """Convert keyword ideas into discovery queries in query_queue."""
        result = await container.keyword_planner.enqueue_ideas_as_queries(
            idea_ids=idea_ids,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=idempotency_key or _corr("mcp-kpenqueue"),
        )
        return _json_dumps(result)

    # --- Programmatic Updater Tools ---

    @safe_tool()
    async def updater_dry_run(plan_json: str) -> str:
        """Preview unified diff and validation of a PatchPlan inside an isolated git worktree."""
        plan = PatchPlan.model_validate_json(plan_json)
        res = await container.updater.apply_patch_plan(
            plan,
            dry_run=True,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-dryrun"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def deploy_pr_create(plan_json: str) -> str:
        """Execute a validated PatchPlan in an isolated git worktree and open a GitHub PR."""
        plan = PatchPlan.model_validate_json(plan_json)
        res = await container.updater.apply_patch_plan(
            plan,
            dry_run=False,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-pr"),
        )
        return _json_dumps(res)

    # --- Role/Scope-Gated Read-Only Google Workspace Tools ---

    @safe_tool()
    async def workspace_accounts_list() -> str:
        """List connected Google Workspace accounts, roles, scopes, and 24h quotas (no secrets)."""
        return _json_dumps({"workspaces": await container.workspaces.list_accounts()})

    @safe_tool()
    async def workspace_gmail_read(account_label: str, thread_id: str) -> str:
        """Read full Gmail thread context using OAS's encrypted Workspace credentials."""
        acct_id = await _resolve_account_id(account_label)
        return _json_dumps(await container.gmail.gmail_read_thread(acct_id, thread_id))

    @safe_tool()
    async def workspace_drive_search(
        account_label: str, query: str, page_size: int = 10
    ) -> str:
        """Search Google Drive files on a Workspace account holding drive.readonly scope."""
        acct_id = await _resolve_account_id(account_label)
        return _json_dumps(await container.gmail.drive_search(acct_id, query, page_size=page_size))

    @safe_tool()
    async def workspace_calendar_list(
        account_label: str,
        time_min: str | None = None,
        time_max: str | None = None,
        max_results: int = 20,
    ) -> str:
        """List primary Google Calendar events on a Workspace account holding calendar.readonly scope."""
        acct_id = await _resolve_account_id(account_label)
        return _json_dumps(
            await container.gmail.calendar_list_events(
                acct_id, time_min=time_min, time_max=time_max, max_results=max_results
            )
        )

    @safe_tool()
    async def workspace_sheets_read(
        account_label: str, spreadsheet_id: str, range_a1: str
    ) -> str:
        """Read values from a Google Sheet on a Workspace account holding spreadsheets.readonly scope."""
        acct_id = await _resolve_account_id(account_label)
        return _json_dumps(
            await container.gmail.sheets_read_range(acct_id, spreadsheet_id, range_a1)
        )

    # --- 8 Read-Only MCP Resources ---

    @mcp.resource("oas://prospects/new", mime_type="application/json")
    async def res_new_prospects() -> str:
        items, _ = await container.prospects.list_prospects(status="qualified", limit=50)
        return _json_dumps(items)

    @mcp.resource("oas://drafts/pending", mime_type="application/json")
    async def res_pending_drafts() -> str:
        items, _ = await container.drafts.list_drafts(status="pending", limit=50)
        return _json_dumps(items)

    @mcp.resource("oas://replies/unhandled", mime_type="application/json")
    async def res_unhandled_replies() -> str:
        items, _ = await container.inbox.list_replies(status="new", limit=50)
        return _json_dumps(items)

    @mcp.resource("oas://metrics/current", mime_type="application/json")
    async def res_metrics_current() -> str:
        return _json_dumps(await container.reporting.get_overview_metrics(period_days=7))

    @mcp.resource("oas://warmup/status", mime_type="application/json")
    async def res_warmup_status() -> str:
        return _json_dumps(await container.workspaces.list_accounts())

    @mcp.resource("oas://jobs/active", mime_type="application/json")
    async def res_jobs_active() -> str:
        queued, _ = await container.jobs.list_jobs(status="queued", limit=50)
        running, _ = await container.jobs.list_jobs(status="running", limit=50)
        return _json_dumps(running + queued)

    @mcp.resource("oas://config/guardrails", mime_type="application/json")
    async def res_config_guardrails() -> str:
        cfg = await container.config.get_runtime_config()
        return _json_dumps(cfg.model_dump(mode="json"))

    @mcp.resource("oas://workspaces/accounts", mime_type="application/json")
    async def res_workspace_accounts() -> str:
        return _json_dumps(await container.workspaces.list_accounts())

    # --- 4 Workflow Prompts ---

    @mcp.prompt()
    async def daily_outreach_cycle(account_label: str = "outreach-primary", max_drafts: int = 10) -> str:
        """Orchestrate daily discovery, draft creation, owner-approval check, and staggered sending."""
        return (
            f"Run daily OAS outreach cycle for '{account_label}':\n"
            f"1. Call discovery_enqueue(max_queries=2) if qualified prospects < {max_drafts}.\n"
            "2. Read oas://prospects/new and author personalized drafts via drafts_create.\n"
            "3. Wait for owner approval on Telegram/Dashboard; never attempt self-approval.\n"
            f"4. Call outreach_send_approved(account_label='{account_label}', limit=5) for approved drafts."
        )

    @mcp.prompt()
    async def reply_processing_workflow(account_label: str = "outreach-primary") -> str:
        """Sync Gmail inbox delta and triage unclassified human replies."""
        return (
            f"Process replies for '{account_label}':\n"
            f"1. Call workspace_inbox_sync(account_label='{account_label}').\n"
            "2. Call replies_list(status='new') for non-bounce/non-opt-out messages.\n"
            "3. Optionally inspect full thread context via workspace_gmail_read.\n"
            "4. Call reply_handle with suppress, log_win, invoke_updater, draft_human_reply, or ignore."
        )

    @mcp.prompt()
    async def weekly_sprint_workflow() -> str:
        """Generate weekly brief and enqueue top-priority discovery or updater work."""
        return (
            "Run weekly OAS growth sprint:\n"
            "1. Call reporting_generate_weekly() and metrics_snapshot_run().\n"
            "2. Inspect workspace_sheets_read or workspace_drive_search if strategic notes exist.\n"
            "3. Summarize top 3 priorities and queue follow-up candidates via drafts_prepare_followup_candidates."
        )

    @mcp.prompt()
    async def prospect_qualification(email_or_domain: str) -> str:
        """Check suppression status and domain cooldown eligibility before drafting."""
        return (
            f"Qualify target '{email_or_domain}':\n"
            f"1. Call suppression_check(email_or_domain='{email_or_domain}').\n"
            f"2. Call prospects_list(domain='{email_or_domain}') to inspect existing contacts.\n"
            "3. Report eligibility and recommended next action."
        )

    return mcp


def build_mcp_http_app(
    container: ServiceContainer,
    *,
    close_container_on_shutdown: bool = False,
) -> tuple[MCPAuthMiddleware, MCPServer]:
    """Build authenticated Starlette ASGI app serving /mcp (Streamable HTTP) and /sse + /messages/."""
    mcp = build_mcp_server(container)
    sec = TransportSecuritySettings(enable_dns_rebinding_protection=False)

    streamable_app = mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=sec)
    sse_app = mcp.sse_app(sse_path="/sse", message_path="/messages/", transport_security=sec)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            try:
                yield
            finally:
                if close_container_on_shutdown:
                    await container.close()

    inner = Starlette(
        lifespan=lifespan,
        routes=[
            *streamable_app.routes,
            *sse_app.routes,
        ],
    )
    return MCPAuthMiddleware(inner, container.auth), mcp
