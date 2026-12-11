"""MCPServer (mcp 2.3.0) tool, resource, prompt, and HTTP/SSE ASGI definitions."""

from __future__ import annotations

import functools
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any, ParamSpec, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from oas.container import ServiceContainer
from oas.db.models import utcnow
from oas.domain.enums import (
    BugSeverity,
    BugSource,
    GoalCadence,
    GoalType,
    ReplyAction,
    SuppressionReason,
)
from oas.domain.errors import NotFoundError, OASError, ValidationError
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

    async def _record_hermes_heartbeat(actor: str = "mcp:hermes") -> None:
        now = utcnow()
        try:
            await container.bus.set_hermes_last_seen(now.isoformat())
        except Exception:
            pass
        try:
            async with container.uow_factory() as uow:
                await uow.config.touch_hermes_last_seen(
                    now=now, throttle_seconds=60, actor_id=actor
                )
        except Exception:
            pass

    def safe_tool() -> Callable[[Callable[_P, Awaitable[_R]]], Callable[_P, Awaitable[_R]]]:
        base = mcp.tool()

        def _decorator(fn: Callable[_P, Awaitable[_R]]) -> Callable[_P, Awaitable[_R]]:
            @functools.wraps(fn)
            async def _wrapped(*args: _P.args, **kwargs: _P.kwargs) -> _R:
                await _record_hermes_heartbeat(agent_actor)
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
        account_label: str = "auto",
        limit: int = 5,
        idempotency_key: str | None = None,
    ) -> str:
        """Enqueue staggered send_email jobs for owner-approved drafts within rolling 24h warmup caps.

        Pass account_label='auto' (default) for smart multi-account rotation by MX affinity,
        lowest 7d bounce rate, and remaining 24h capacity.
        """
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
    async def metrics_snapshot_run(
        idempotency_key: str | None = None,
        force: bool = False,
    ) -> str:
        """Capture current funnel and site catalog crawl-budget snapshot (24h cooldown; returns skipped_fresh if cached)."""
        _ = idempotency_key
        res = await container.reporting.capture_daily_snapshot(
            force=force,
            actor_id=agent_actor,
            actor_scope=agent_scope,
        )
        return _json_dumps(res)

    @safe_tool()
    async def drafts_prepare_followup_candidates(limit: int = 25) -> str:
        """Return contacted prospects eligible for follow-up drafts (no reply, wait window elapsed)."""
        items = await container.drafts.prepare_followup_candidates(limit=limit)
        return _json_dumps({"candidates": items, "count": len(items)})

    @safe_tool()
    async def drafts_followup_batch(
        limit: int = 25,
        template_variant: str = "auto",
    ) -> str:
        """Automatically draft eligible Step 2/3 follow-ups within daily_draft_cap."""
        res = await container.drafts.run_followup_draft_batch(
            limit=max(1, min(limit, 100)),
            template_variant=template_variant,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-followup"),
        )
        return _json_dumps(res)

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
    async def prospects_verify_batch(
        limit: int = 50,
        prospect_ids: list[int] | None = None,
        force: bool = False,
    ) -> str:
        """Run Sellbird 4-tier email verification waterfall on unverified prospects; auto-suppresses invalid."""
        res = await container.email_verification.verify_batch(
            prospect_ids=prospect_ids,
            limit=max(1, min(limit, 200)),
            force=force,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-pverify"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def discovery_scan_url_lychee(
        url: str,
        persist: bool = True,
        require_converter_anchor: bool = False,
        discovery_mode: str = "broken_link",
    ) -> str:
        """Fetch URL via SSRF-hardened SafeHttpClient, verify outbound links via lychee, extract & verify contacts."""
        res = await container.discovery.scan_url_lychee(
            url,
            persist=persist,
            require_converter_anchor=require_converter_anchor,
            discovery_mode=discovery_mode,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-lychee"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def discovery_run_mode(
        mode: str,
        target: str | None = None,
        limit: int = 10,
        persist: bool = True,
    ) -> str:
        """Run expanded discovery: brand_mention, competitor_resource, or topic_match (on target URL)."""
        clean_mode = mode.strip().lower()
        if clean_mode == "brand_mention":
            res = await container.discovery.discover_unlinked_brand_mentions(
                query=target,
                limit=max(1, min(limit, 25)),
                persist=persist,
                actor_id=agent_actor,
                actor_scope=agent_scope,
                correlation_id=_corr("mcp-brand"),
            )
            return _json_dumps(res)
        if clean_mode == "competitor_resource":
            if not target or not target.strip():
                raise ToolError("target keyword or domain is required for competitor_resource mode")
            res = await container.discovery.discover_competitor_resources(
                keyword_or_domain=target.strip(),
                limit=max(1, min(limit, 25)),
                persist=persist,
                actor_id=agent_actor,
                actor_scope=agent_scope,
                correlation_id=_corr("mcp-comp"),
            )
            return _json_dumps(res)
        if clean_mode == "topic_match":
            if not target or not target.strip():
                raise ToolError("target URL is required for topic_match mode")
            res = await container.discovery.scan_url_lychee(
                target.strip(),
                persist=persist,
                require_converter_anchor=False,
                discovery_mode="topic_match",
                actor_id=agent_actor,
                actor_scope=agent_scope,
                correlation_id=_corr("mcp-topic"),
            )
            return _json_dumps(res)
        raise ToolError(f"Unsupported discovery mode '{mode}' (expected brand_mention, competitor_resource, topic_match)")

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
        template_variant: str | None = None,
        custom_subject: str | None = None,
        custom_body: str | None = None,
    ) -> str:
        """Create a versioned pending draft for owner approval (enforces daily cap, cooldown, suppression)."""
        draft = await container.drafts.create_draft(
            prospect_id=prospect_id,
            step_number=step_number,
            sender_domain=sender_domain,
            template_variant=template_variant,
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
        operations: list[dict[str, Any]] | None = None,
        branch_name: str | None = None,
    ) -> str:
        """Handle a classified reply: suppress, log_win, invoke_updater (always dry-run), draft_human_reply, or ignore."""
        res = await container.inbox.handle_reply(
            reply_id,
            action=ReplyAction(action),
            notes=notes,
            operations=operations,
            branch_name=branch_name,
            dry_run=True,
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

    @safe_tool()
    async def warmup_evaluate(account_label: str | None = None) -> str:
        """Evaluate phase-scoped warmup graduation across active outreach/both accounts."""
        res = await container.outreach.evaluate_warmup_all(account_label=account_label)
        return _json_dumps(res)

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
        """Read values from a Google Sheet on a Workspace account holding spreadsheets.readonly or spreadsheets scope."""
        acct_id = await _resolve_account_id(account_label)
        return _json_dumps(
            await container.gmail.sheets_read_range(acct_id, spreadsheet_id, range_a1)
        )

    # --- Growth OS Tools (GA4/GSC Analytics, Goals, Bugs, PRs, Workspace Sync) ---

    @safe_tool()
    async def analytics_sync(
        days_back: int = 5,
        inspect_limit: int = 20,
        inspect_urls: list[str] | None = None,
        account_label: str | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
        sync_all_in_account: bool = False,
        force: bool = False,
        idempotency_key: str | None = None,
    ) -> str:
        """Pull GA4 + GSC metrics (24h cooldown; returns skipped_fresh when fresh). Agents cannot force-bypass."""
        res = await container.analytics.sync(
            account_label=account_label,
            ga4_property_id=ga4_property_id,
            gsc_site_url=gsc_site_url,
            sync_all_in_account=sync_all_in_account,
            days_back=days_back,
            inspect_limit=inspect_limit,
            inspect_urls=inspect_urls,
            force=force,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=idempotency_key or _corr("mcp-analytics"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def seo_opportunities(
        min_impressions: int = 300,
        max_ctr: float = 0.025,
        pos_min: float = 4.0,
        pos_max: float = 18.0,
        filter_mode: str = "all",
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
        limit: int = 50,
    ) -> str:
        """Return striking-distance, low-CTR, and index-issue pages for SEO optimization PRs."""
        items, total = await container.analytics.list_opportunities(
            min_impressions=min_impressions,
            max_ctr=max_ctr,
            pos_min=pos_min,
            pos_max=pos_max,
            filter_mode=filter_mode,
            ga4_property_id=ga4_property_id,
            gsc_site_url=gsc_site_url,
            limit=limit,
        )
        return _json_dumps({"opportunities": items, "total": total})

    @safe_tool()
    async def seo_intel_status() -> str:
        """Inspect pluggable DataForSEO intelligence provider configuration and daily request quota."""
        return _json_dumps(await container.analytics.intel_status())

    @safe_tool()
    async def goals_list(
        cadence: str = "all",
        status: str = "all",
        limit: int = 50,
    ) -> str:
        """List daily, weekly, and milestone Growth OS goals."""
        items, total = await container.goals.list_goals(
            cadence=cadence, status=status, limit=limit
        )
        return _json_dumps({"goals": items, "total": total})

    @safe_tool()
    async def goals_create(
        title: str,
        cadence: str = "weekly",
        goal_type: str = "manual",
        target_value: float = 1.0,
        metric_key: str | None = None,
        unit: str = "count",
        is_recurring: bool = False,
        description: str | None = None,
        period_start: str | None = None,
        period_end: str | None = None,
        linked_entity_type: str | None = None,
        linked_entity_id: int | None = None,
    ) -> str:
        """Create a daily, weekly, or milestone goal (automated_metric, codebase_pr, bug_fix, outreach, manual)."""
        created = await container.goals.create_goal(
            title=title,
            description=description,
            cadence=GoalCadence(cadence),
            goal_type=GoalType(goal_type),
            metric_key=metric_key,
            target_value=target_value,
            unit=unit,
            is_recurring=is_recurring,
            period_start=date.fromisoformat(period_start) if period_start else None,
            period_end=date.fromisoformat(period_end) if period_end else None,
            linked_entity_type=linked_entity_type,
            linked_entity_id=linked_entity_id,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-gcreate"),
        )
        return _json_dumps(created)

    @safe_tool()
    async def goals_update(
        goal_id: int,
        current_value: float | None = None,
        target_value: float | None = None,
        status: str | None = None,
        title: str | None = None,
        description: str | None = None,
    ) -> str:
        """Update progress, target, or status on a Growth OS goal."""
        updates: dict[str, Any] = {}
        if current_value is not None:
            updates["current_value"] = current_value
        if target_value is not None:
            updates["target_value"] = target_value
        if status is not None:
            updates["status"] = status
        if title is not None:
            updates["title"] = title
        if description is not None:
            updates["description"] = description
        res = await container.goals.update_goal(
            goal_id,
            updates,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-gupdate"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def goals_evaluate_and_rollover(
        sync_workspace: bool = False,
        idempotency_key: str | None = None,
    ) -> str:
        """Evaluate automated metric goals, finalize expired periods, rollover recurring goals, and optionally sync Calendar/Sheets."""
        corr = idempotency_key or _corr("mcp-geval")
        eval_res = await container.goals.evaluate_and_rollover(
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=corr,
        )
        ws_res: dict[str, Any] | None = None
        if sync_workspace:
            ws_res = await container.workspace_sync.sync_ops(
                calendar=True,
                sheets=True,
                actor_id=agent_actor,
                actor_scope=agent_scope,
                correlation_id=corr,
            )
        return _json_dumps({**eval_res, "workspace_sync": ws_res})

    @safe_tool()
    async def bugs_list(
        source: str = "all",
        severity: str = "all",
        status: str = "all",
        limit: int = 50,
    ) -> str:
        """List bug reports and SEO anomalies across manual, GitHub, and GSC/GA4 sources."""
        items, total = await container.engineering.list_bugs(
            source=source, severity=severity, status=status, limit=limit
        )
        return _json_dumps({"bugs": items, "total": total})

    @safe_tool()
    async def bugs_create(
        title: str,
        description: str,
        severity: str = "medium",
        source: str = "hermes",
        affected_url: str | None = None,
        push_to_github: bool = False,
    ) -> str:
        """Create a bug report or SEO task, optionally opening a matching GitHub Issue."""
        res = await container.engineering.create_bug(
            title=title,
            description=description,
            severity=BugSeverity(severity),
            source=BugSource(source),
            affected_url=affected_url,
            push_to_github=push_to_github,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-bcreate"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def bugs_update(
        bug_id: int,
        status: str | None = None,
        severity: str | None = None,
        description: str | None = None,
        linked_pr_id: int | None = None,
    ) -> str:
        """Update status, severity, description, or linked PR on a bug report."""
        updates: dict[str, Any] = {}
        if status is not None:
            updates["status"] = status
        if severity is not None:
            updates["severity"] = severity
        if description is not None:
            updates["description"] = description
        if linked_pr_id is not None:
            updates["linked_pr_id"] = linked_pr_id
        res = await container.engineering.update_bug(
            bug_id,
            updates,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-bupdate"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def github_sync(
        labels: list[str] | None = None,
        force: bool = False,
        idempotency_key: str | None = None,
    ) -> str:
        """Sync GitHub Issues and PRs (24h cooldown + ETag 304; returns skipped_fresh if fresh)."""
        res = await container.engineering.sync_github(
            labels=labels,
            force=force,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=idempotency_key or _corr("mcp-ghsync"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def prs_list(
        status: str = "all",
        source: str = "all",
        limit: int = 50,
    ) -> str:
        """List tracked OAS Updater and GitHub Pull Requests."""
        items, total = await container.engineering.list_prs(
            status=status, source=source, limit=limit
        )
        return _json_dumps({"prs": items, "total": total})

    @safe_tool()
    async def workspace_sync_ops(
        calendar: bool = True,
        sheets: bool = True,
        reconcile_goals: bool = False,
        property_key: str | None = None,
        account_label: str | None = None,
        force: bool = False,
        idempotency_key: str | None = None,
    ) -> str:
        """Mirror goals/KPIs/bugs/PRs to Calendar & Sheets (optionally reconcile Goals_Board edits)."""
        res = await container.workspace_sync.sync_ops(
            calendar=calendar,
            sheets=sheets,
            reconcile_goals=reconcile_goals,
            property_key=property_key,
            force=force,
            account_label=account_label,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=idempotency_key or _corr("mcp-wssync"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def workspace_token_health_check(
        refresh_window_minutes: int = 30,
        idempotency_key: str | None = None,
    ) -> str:
        """Proactively refresh expiring Google Workspace OAuth tokens and check account health."""
        res = await container.workspaces.sweep_token_health(
            refresh_window_minutes=refresh_window_minutes,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=idempotency_key or _corr("mcp-toksweep"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def seo_audit_run(
        url: str | None = None,
        urls: list[str] | None = None,
        limit: int = 5,
        check_internal_links: bool = False,
        force: bool = False,
    ) -> str:
        """Run claude-seo v2.5.0 Technical, On-Page, Schema & 5-Pillar GEO audit on one URL or GSC batch."""
        corr = _corr("mcp-seo-audit")
        if url:
            out = await container.seo_audits.audit_single_url(
                url,
                force=force,
                check_internal_links=check_internal_links,
                actor_id=agent_actor,
                actor_scope=agent_scope,
                correlation_id=corr,
            )
            return _json_dumps({"audit": out})
        batch = await container.seo_audits.run_batch(
            urls=urls,
            limit=limit,
            force=force,
            check_internal_links=check_internal_links,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=corr,
        )
        return _json_dumps(batch)

    @safe_tool()
    async def seo_audit_propose_pr(
        audit_id: int,
        patch_operations: list[dict[str, Any]] | None = None,
        create_root_ai_files: bool = True,
        branch_name: str | None = None,
        dry_run: bool = True,
    ) -> str:
        """Prepare a git worktree SEO/GEO fix PR or structured AltumCode PHP/DB remediation payload."""
        res = await container.seo_audits.generate_fix_pr(
            audit_id,
            patch_operations=patch_operations,
            create_root_ai_files=create_root_ai_files,
            branch_name=branch_name,
            dry_run=dry_run,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-seo-pr"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def seo_sitemap_parity_audit(
        origin: str | None = None,
        probe_limit: int | None = None,
        force: bool = False,
    ) -> str:
        """Audit live XML sitemap URLs against the Site Catalog for leaks, redirects, and errors."""
        res = await container.seo_audits.audit_sitemap_parity(
            origin=origin,
            probe_limit=probe_limit,
            force=force,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-sitemap-parity"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def seo_pr_lift_report(
        evaluate: bool = False,
        status: str = "all",
        limit: int = 50,
    ) -> str:
        """Optionally evaluate merged SEO PR +14d/+28d GSC click/CTR lift, and list lift rows."""
        eval_res: dict[str, Any] | None = None
        if evaluate:
            eval_res = await container.analytics.evaluate_post_merge_lift(
                actor_id=agent_actor,
                actor_scope=agent_scope,
                correlation_id=_corr("mcp-pr-lift"),
            )
        items, total = await container.analytics.list_pr_lift(
            status=status, limit=limit, offset=0
        )
        return _json_dumps({"evaluation": eval_res, "items": items, "total": total})

    @safe_tool()
    async def backlinks_discover_funnel(
        funnel: str = "directory_launchpad",
        seed_topic: str = "online converter utilities",
        limit: int = 8,
        tool_slug: str | None = None,
        discovery_source: str = "auto",
    ) -> str:
        """Discover non-email backlink opportunities across all 11 funnels via search & free browser-use."""
        res = await container.backlinks.discover_funnel(
            funnel=funnel,
            seed_topic=seed_topic,
            limit=limit,
            tool_slug=tool_slug,
            discovery_source=discovery_source,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-backlinks-discover"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def backlinks_actions_list(
        funnel: str = "all",
        status: str = "all",
        limit: int = 50,
    ) -> str:
        """List multi-funnel backlink actions filtered by funnel or status."""
        items, total = await container.backlinks.list_actions(
            funnel=funnel, status=status, limit=limit, offset=0
        )
        return _json_dumps({"actions": items, "total": total})

    @safe_tool()
    async def backlinks_action_prepare(
        funnel: str,
        action_type: str,
        target_url: str,
        payload_json: dict[str, Any] | str = "{}",
        prospect_id: int | None = None,
        tool_slug: str | None = None,
        site_type: str | None = None,
        post_content_json: dict[str, Any] | str | None = None,
    ) -> str:
        """Propose a multi-funnel backlink action in pending_approval (agent cannot self-approve)."""
        parsed_payload = (
            dict(payload_json)
            if isinstance(payload_json, dict)
            else json.loads(payload_json or "{}")
        )
        if not isinstance(parsed_payload, dict):
            raise ValidationError("payload_json must decode to a JSON object")
        if site_type:
            parsed_payload["site_type"] = site_type
        if post_content_json:
            parsed_post = (
                dict(post_content_json)
                if isinstance(post_content_json, dict)
                else json.loads(post_content_json)
            )
            if not isinstance(parsed_post, dict):
                raise ValidationError("post_content_json must decode to a JSON object")
            raw_content = parsed_payload.get("content")
            content_block = dict(raw_content) if isinstance(raw_content, dict) else {}
            content_block["post_content"] = parsed_post
            parsed_payload["content"] = content_block
        res = await container.backlinks.create_manual_action(
            funnel=funnel,
            action_type=action_type,
            target_url=target_url,
            payload=parsed_payload,
            prospect_id=prospect_id,
            tool_slug=tool_slug,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-backlinks-prepare"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def backlinks_action_refresh_payload(
        action_id: int,
        regenerate: bool = True,
        site_type: str | None = None,
    ) -> str:
        """Rebuild or upgrade ActionPayloadV2 from live BrandKit/Catalog/Workspace and save to DB."""
        res = await container.backlinks.refresh_action_payload(
            action_id,
            regenerate=regenerate,
            site_type=site_type,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-backlinks-refresh-payload"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def backlinks_actions_refresh_old_payloads(
        funnel: str | None = None,
        only_legacy_v1: bool = False,
        regenerate: bool = False,
        limit: int = 200,
    ) -> str:
        """Refresh legacy/stale BacklinkAction payloads in SQLite into clean v2 payloads."""
        res = await container.backlinks.refresh_old_payloads(
            funnel=funnel,
            only_legacy_v1=only_legacy_v1,
            regenerate=regenerate,
            limit=limit,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-backlinks-refresh-old-payloads"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def backlinks_action_start_over(
        action_id: int,
        regenerate_payload: bool = True,
        clear_domain_session: bool = False,
        site_type: str | None = None,
    ) -> str:
        """Reset any backlink action pipeline back to pending_approval with a clean v2 payload."""
        res = await container.backlinks.start_over_action(
            action_id,
            target_status="pending_approval",
            regenerate_payload=regenerate_payload,
            clear_domain_session=clear_domain_session,
            enqueue_execution=False,
            site_type=site_type,
            actor_id=agent_actor,
            actor_scopes={agent_scope},
            correlation_id=_corr("mcp-backlinks-start-over"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def backlinks_funnel_stats() -> str:
        """Return 11-funnel backlink counts, automation flags, daily caps, and browser-use quota."""
        return _json_dumps(await container.backlinks.get_stats())

    @safe_tool()
    async def backlinks_run_automation(
        funnels_csv: str | None = None,
        seed_topic: str = "online converter utilities",
        tool_slug: str | None = None,
        limit_per_funnel: int = 4,
        discovery_source: str = "auto",
        retry_failed: bool = False,
    ) -> str:
        """Run funnel discovery -> free browser preview -> policy-gated execution (agent cannot approve in Tier 1)."""
        funnel_list = (
            [item.strip() for item in funnels_csv.split(",") if item.strip()]
            if funnels_csv
            else None
        )
        res = await container.backlinks.run_automation_cycle(
            funnels=funnel_list,
            seed_topic=seed_topic,
            tool_slug=tool_slug,
            limit_per_funnel=limit_per_funnel,
            discovery_source=discovery_source,
            approve_eligible=False,
            retry_failed=retry_failed,
            actor_id=agent_actor,
            actor_scopes={agent_scope},
            correlation_id=_corr("mcp-backlinks-automate"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def browser_use_browse(
        queries_csv: str | None = None,
        seed_urls_csv: str | None = None,
        target_url: str | None = None,
        task_prompt: str | None = None,
        limit: int = 10,
    ) -> str:
        """Run browser-use LLM agent for web discovery or live page/form inspection."""
        queries = (
            [q.strip() for q in queries_csv.split(",") if q.strip()]
            if queries_csv
            else None
        )
        seed_urls = (
            [u.strip() for u in seed_urls_csv.split(",") if u.strip()]
            if seed_urls_csv
            else None
        )
        res = await container.backlinks.browse_free(
            queries=queries,
            seed_urls=seed_urls,
            target_url=target_url,
            task_prompt=task_prompt,
            limit=limit,
        )
        return _json_dumps(res)

    @safe_tool()
    async def backlinks_action_preview(action_id: int) -> str:
        """Run .env LLM browser-use dry-run preview on a browser action (pending_approval/needs_human)."""
        res = await container.backlinks.prepare_browser_preview(
            action_id,
            actor_id=agent_actor,
            actor_scope=agent_scope,
            correlation_id=_corr("mcp-backlinks-preview"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def backlinks_action_execute(action_id: int) -> str:
        """Execute an owner-approved backlink action (enforces GuardrailPolicyEngine / Tier 1 RBAC)."""
        res = await container.backlinks.execute_action(
            action_id,
            actor_id=agent_actor,
            actor_scopes={agent_scope},
            correlation_id=_corr("mcp-backlinks-execute"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def browser_session_open(
        url: str | None = None,
        action_id: int | None = None,
    ) -> str:
        """Open a direct SSRF-guarded CDP browser session so Hermes drives with its own reasoning (zero extra LLM cost)."""
        res = await container.backlinks.hermes_browser_open(
            url=url,
            action_id=action_id,
            actor_id=agent_actor,
        )
        return _json_dumps(res)

    @safe_tool()
    async def browser_session_inspect(
        session_id: str,
        capture_screenshot: bool = False,
    ) -> str:
        """Inspect URL, title, visible text, form controls/selectors, and CAPTCHA signals in an active Hermes browser session."""
        res = await container.backlinks.hermes_browser_inspect(
            session_id,
            capture_screenshot=capture_screenshot,
        )
        return _json_dumps(res)

    @safe_tool()
    async def browser_session_act(
        session_id: str,
        action: str,
        selector: str | None = None,
        value: str | None = None,
        x: int | None = None,
        y: int | None = None,
        key: str | None = None,
        url: str | None = None,
        wait_seconds: float = 1.0,
    ) -> str:
        """Perform one guarded browser action (goto, fill, select, click, press, scroll, wait); blocks CAPTCHA clicks."""
        res = await container.backlinks.hermes_browser_act(
            session_id,
            action=action,
            selector=selector,
            value=value,
            x=x,
            y=y,
            key=key,
            url=url,
            wait_seconds=wait_seconds,
        )
        return _json_dumps(res)

    @safe_tool()
    async def browser_session_fetch_otp(
        session_id: str,
        hint: str = "",
    ) -> str:
        """Poll Workspace Gmail OTP code or allowed-domain verification link via scoped WorkspaceOtpBroker."""
        res = await container.backlinks.hermes_browser_fetch_otp(
            session_id,
            hint=hint,
        )
        return _json_dumps(res)

    @safe_tool()
    async def browser_session_close(
        session_id: str,
        outcome: str = "completed",
        result_url: str | None = None,
        needs_human_reason: str | None = None,
        summary: str | None = None,
        detected_fields: list[str] | None = None,
    ) -> str:
        """Close Hermes browser session, persist encrypted cookies & screenshot, and update action status within Tier 1 RBAC."""
        res = await container.backlinks.hermes_browser_finish(
            session_id,
            outcome=outcome,
            result_url=result_url,
            needs_human_reason=needs_human_reason,
            summary=summary,
            detected_fields=detected_fields,
            actor_id=agent_actor,
            actor_scopes={agent_scope},
            correlation_id=_corr("mcp-browser-close"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def domains_list(
        status: str = "all",
        site_type: str = "all",
        auth_state: str = "all",
        include_blocked: bool = False,
        search: str | None = None,
        preset: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """List canonical target_domains with auth_state, multi-funnel stats, live link counts, and saved profile counts."""
        res = await container.domains.list_domains(
            status=status,
            site_type=site_type,
            auth_state=auth_state,
            include_blocked=include_blocked,
            search=search,
            preset=preset,
            limit=max(1, min(limit, 200)),
            offset=max(0, offset),
        )
        return _json_dumps(res)

    @safe_tool()
    async def domain_360(domain_id: int) -> str:
        """Read full Domain 360° intelligence: achieved wins, Next Best Plays, opportunities, contacts, and timeline (no plaintext secrets)."""
        return _json_dumps(await container.domains.get_domain_360(domain_id))

    @safe_tool()
    async def domain_classify(
        domain_id: int,
        auth_state: str | None = None,
        site_type: str | None = None,
        notes: str | None = None,
    ) -> str:
        """Flag/downgrade a domain's auth_state ('login_required' or 'unclassified'); owner approval required to enable auto-run or logged_in."""
        res = await container.domains.classify_domain(
            domain_id,
            auth_state=auth_state,
            auto_run_supported=None,
            site_type=site_type,
            notes=notes,
            actor_id=agent_actor,
            actor_scopes={agent_scope},
            correlation_id=_corr("mcp-domain-classify"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def domain_omit(
        domain_or_url: str,
        reason: str = "ip_blocked",
        notes: str | None = None,
    ) -> str:
        """Omit & discard an IP-blocked, broken, or unwanted domain across suppression, queues, and browser tabs."""
        res = await container.domains.omit_and_discard_domain(
            domain_or_url=domain_or_url,
            reason=reason,
            notes=notes,
            actor_id=agent_actor,
            actor_scopes={agent_scope},
            correlation_id=_corr("mcp-domain-omit"),
        )
        return _json_dumps(res)

    @safe_tool()
    async def credentials_list(
        verification_status: str = "all",
        domain: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> str:
        """List saved portal profiles & verification states (strictly non-secret; never returns plaintext passwords)."""
        res = await container.credentials.list_credentials(
            verification_status=verification_status,
            domain=domain,
            search=search,
            limit=max(1, min(limit, 200)),
            offset=max(0, offset),
        )
        return _json_dumps(res)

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
    async def _on_http_auth(principal: Any) -> None:
        now = utcnow()
        try:
            await container.bus.set_hermes_last_seen(now.isoformat())
        except Exception:
            pass
        try:
            async with container.uow_factory() as uow:
                await uow.config.touch_hermes_last_seen(
                    now=now, throttle_seconds=60, actor_id=str(getattr(principal, "sub", "mcp:http"))
                )
        except Exception:
            pass

    return MCPAuthMiddleware(inner, container.auth, on_authenticated=_on_http_auth), mcp
