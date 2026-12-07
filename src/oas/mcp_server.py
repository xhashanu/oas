#!/usr/bin/env python3
"""
OAS MCP Server - Model Context Protocol Implementation
Exposes tools, resources, and prompts for AI agents.
"""

import json
import asyncio
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.server.sse import SseServerTransport
from mcp.types import (
    Tool,
    Resource,
    Prompt,
    TextContent,
    EmbeddedResource,
    CallToolResult,
    ListToolsResult,
    ListResourcesResult,
    ListPromptsResult,
    ReadResourceResult,
    GetPromptResult,
)
from starlette.applications import Starlette
from starlette.routing import Route, Mount
from starlette.responses import Response
from sqlalchemy import text

from oas.config import settings
from oas.db import get_db, execute_raw, execute_scalar
from oas.guardrails import enforce_tier, get_warmup_status, TIER_LIMITS
from oas.skills.outreach_engine import OutreachEngineSkill
from oas.skills.programmatic_updater import ProgrammaticUpdaterSkill
from oas.skills.executive_reporting import ExecutiveReportingSkill
from oas.utils.email import check_mx, verify_smtp
from oas.utils.web_search import search_web


# Initialize skills
ops_dir = settings.OPS_DIR
outreach_skill = OutreachEngineSkill(ops_dir)
updater_skill = ProgrammaticUpdaterSkill()
reporting_skill = ExecutiveReportingSkill(ops_dir)


# MCP Server instance
mcp_server = Server("oas-outreach-agent")


# ============================================================================
# TOOLS (18 tools)
# ============================================================================

@mcp_server.list_tools()
async def list_tools() -> ListToolsResult:
    """List all available MCP tools."""
    tools = [
        Tool(
            name="prospect_search",
            description="Search prospects by status, domain, source, or date range",
            inputSchema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["new", "drafted", "approved", "sent", "replied", "won", "suppressed", "all"], "default": "all"},
                    "domain": {"type": "string"},
                    "source": {"type": "string", "enum": ["libguide", "broken_link", "resource_page", "unlinked_mention", "newsletter", "all"], "default": "all"},
                    "limit": {"type": "integer", "default": 50},
                    "offset": {"type": "integer", "default": 0},
                },
            },
        ),
        Tool(
            name="prospect_create",
            description="Add a new prospect manually (e.g., from partner reply)",
            inputSchema={
                "type": "object",
                "properties": {
                    "domain": {"type": "string"},
                    "contact_email": {"type": "string", "format": "email"},
                    "contact_name": {"type": "string"},
                    "source": {"type": "string", "enum": ["libguide", "broken_link", "resource_page", "unlinked_mention", "newsletter", "manual"]},
                    "source_url": {"type": "string", "format": "uri"},
                    "broken_url": {"type": "string", "format": "uri"},
                    "target_toolbox_url": {"type": "string", "format": "uri"},
                    "anchor_text": {"type": "string"},
                    "page_section": {"type": "string"},
                    "priority": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
                },
                "required": ["domain", "contact_email", "source", "source_url", "target_toolbox_url"],
            },
        ),
        Tool(
            name="draft_create",
            description="Generate personalized outreach draft for a prospect (Tier 1 autonomous)",
            inputSchema={
                "type": "object",
                "properties": {
                    "prospect_id": {"type": "integer"},
                    "step_number": {"type": "integer", "enum": [1, 2, 3]},
                    "custom_subject": {"type": "string"},
                    "custom_body": {"type": "string"},
                },
                "required": ["prospect_id", "step_number"],
            },
        ),
        Tool(
            name="draft_list",
            description="List drafts by status (pending approval, approved, rejected)",
            inputSchema={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["pending", "approved", "rejected", "all"], "default": "pending"},
                    "limit": {"type": "integer", "default": 50},
                },
            },
        ),
        Tool(
            name="draft_approve",
            description="Approve a draft for sending (Owner or Tier 1 auto-approve)",
            inputSchema={
                "type": "object",
                "properties": {
                    "draft_id": {"type": "integer"},
                    "actor": {"type": "string", "enum": ["owner", "auto-tier1"]},
                },
                "required": ["draft_id", "actor"],
            },
        ),
        Tool(
            name="draft_reject",
            description="Reject a draft with reason",
            inputSchema={
                "type": "object",
                "properties": {
                    "draft_id": {"type": "integer"},
                    "reason": {"type": "string"},
                },
                "required": ["draft_id", "reason"],
            },
        ),
        Tool(
            name="outreach_send",
            description="Send approved emails (requires owner approval in Phase 1)",
            inputSchema={
                "type": "object",
                "properties": {
                    "draft_ids": {"type": "array", "items": {"type": "integer"}},
                    "dry_run": {"type": "boolean", "default": True},
                },
                "required": ["draft_ids"],
            },
        ),
        Tool(
            name="inbox_triage",
            description="Run reply classification on unprocessed emails (cron job)",
            inputSchema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 100},
                },
            },
        ),
        Tool(
            name="reply_handle",
            description="Process a classified reply (suppress, log win, invoke updater, draft human reply)",
            inputSchema={
                "type": "object",
                "properties": {
                    "reply_id": {"type": "integer"},
                    "action": {"type": "string", "enum": ["suppress", "log_win", "invoke_updater", "draft_human_reply"]},
                    "notes": {"type": "string"},
                },
                "required": ["reply_id", "action"],
            },
        ),
        Tool(
            name="libguide_pipeline_run",
            description="Execute the daily libguide broken-link discovery pipeline",
            inputSchema={
                "type": "object",
                "properties": {
                    "queries_to_process": {"type": "integer", "default": 2},
                    "max_drafts": {"type": "integer", "default": 10},
                },
            },
        ),
        Tool(
            name="weekly_report_generate",
            description="Generate weekly growth brief per toolbox24-executive-reporting skill",
            inputSchema={
                "type": "object",
                "properties": {
                    "week_start": {"type": "string", "format": "date"},
                    "include_alerts": {"type": "boolean", "default": True},
                },
            },
        ),
        Tool(
            name="metrics_get",
            description="Get current outreach metrics (sent, replied, won, bounce rate, opt-outs)",
            inputSchema={
                "type": "object",
                "properties": {
                    "period_days": {"type": "integer", "default": 7},
                },
            },
        ),
        Tool(
            name="job_queue_add",
            description="Enqueue a background job",
            inputSchema={
                "type": "object",
                "properties": {
                    "job_type": {"type": "string", "enum": ["libguide_pipeline", "inbox_triage", "weekly_report", "deploy_pr", "cache_purge", "custom"]},
                    "payload": {"type": "object"},
                    "priority": {"type": "integer", "default": 50},
                    "scheduled_at": {"type": "string", "format": "date-time"},
                },
                "required": ["job_type", "payload"],
            },
        ),
        Tool(
            name="job_status",
            description="Get status of queued/running jobs",
            inputSchema={
                "type": "object",
                "properties": {
                    "job_id": {"type": "integer"},
                    "status": {"type": "string", "enum": ["pending", "running", "completed", "failed", "all"], "default": "all"},
                    "limit": {"type": "integer", "default": 20},
                },
            },
        ),
        Tool(
            name="suppression_check",
            description="Check if email/domain is suppressed",
            inputSchema={
                "type": "object",
                "properties": {
                    "email_or_domain": {"type": "string"},
                },
                "required": ["email_or_domain"],
            },
        ),
        Tool(
            name="suppression_add",
            description="Manually add to suppression list",
            inputSchema={
                "type": "object",
                "properties": {
                    "email_or_domain": {"type": "string"},
                    "reason": {"type": "string", "enum": ["opt_out", "hard_bounce", "policy", "manual"]},
                    "source": {"type": "string"},
                },
                "required": ["email_or_domain", "reason"],
            },
        ),
        Tool(
            name="warmup_status",
            description="Get current warmup phase and daily send cap",
            inputSchema={},
        ),
        Tool(
            name="deploy_pr_create",
            description="Create GitHub PR for programmatic updates (invokes toolbox24-programmatic-updater)",
            inputSchema={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "branch_name": {"type": "string"},
                    "affected_urls": {"type": "array", "items": {"type": "string"}},
                    "change_type": {"type": "string", "enum": ["meta", "schema", "internal_links", "content", "calculator", "iso_constant"]},
                },
                "required": ["title", "description", "branch_name", "change_type"],
            },
        ),
    ]
    return ListToolsResult(tools=tools)


@mcp_server.call_tool()
async def call_tool(name: str, arguments: Dict[str, Any]) -> CallToolResult:
    """Execute an MCP tool."""
    try:
        if name == "prospect_search":
            return await tool_prospect_search(arguments)
        elif name == "prospect_create":
            return await tool_prospect_create(arguments)
        elif name == "draft_create":
            return await tool_draft_create(arguments)
        elif name == "draft_list":
            return await tool_draft_list(arguments)
        elif name == "draft_approve":
            return await tool_draft_approve(arguments)
        elif name == "draft_reject":
            return await tool_draft_reject(arguments)
        elif name == "outreach_send":
            return await tool_outreach_send(arguments)
        elif name == "inbox_triage":
            return await tool_inbox_triage(arguments)
        elif name == "reply_handle":
            return await tool_reply_handle(arguments)
        elif name == "libguide_pipeline_run":
            return await tool_libguide_pipeline_run(arguments)
        elif name == "weekly_report_generate":
            return await tool_weekly_report_generate(arguments)
        elif name == "metrics_get":
            return await tool_metrics_get(arguments)
        elif name == "job_queue_add":
            return await tool_job_queue_add(arguments)
        elif name == "job_status":
            return await tool_job_status(arguments)
        elif name == "suppression_check":
            return await tool_suppression_check(arguments)
        elif name == "suppression_add":
            return await tool_suppression_add(arguments)
        elif name == "warmup_status":
            return await tool_warmup_status(arguments)
        elif name == "deploy_pr_create":
            return await tool_deploy_pr_create(arguments)
        else:
            return CallToolResult(
                content=[TextContent(type="text", text=f"Unknown tool: {name}")],
                isError=True,
            )
    except Exception as e:
        return CallToolResult(
            content=[TextContent(type="text", text=f"Error executing {name}: {str(e)}")],
            isError=True,
        )


# ============================================================================
# TOOL IMPLEMENTATIONS
# ============================================================================

async def tool_prospect_search(args: dict) -> CallToolResult:
    status_filter = args.get("status", "all")
    domain = args.get("domain")
    source = args.get("source", "all")
    limit = args.get("limit", 50)
    offset = args.get("offset", 0)
    
    where_clauses = []
    params = {}
    
    if status_filter != "all":
        where_clauses.append("status = :status")
        params["status"] = status_filter
    if domain:
        where_clauses.append("domain LIKE :domain")
        params["domain"] = f"%{domain}%"
    if source != "all":
        where_clauses.append("source = :source")
        params["source"] = source
    
    where_sql = "WHERE " + " AND ".join(where_clauses) if where_clauses else ""
    
    sql = f"""
        SELECT * FROM prospects
        {where_sql}
        ORDER BY priority DESC, created_at DESC
        LIMIT :limit OFFSET :offset
    """
    params["limit"] = limit
    params["offset"] = offset
    
    rows = await execute_raw(sql, params)
    return CallToolResult(content=[TextContent(type="text", text=json.dumps([dict(r) for r in rows], default=str))])


async def tool_prospect_create(args: dict) -> CallToolResult:
    sql = """
        INSERT INTO prospects (domain, contact_email, contact_name, source, source_url, 
                              broken_url, target_toolbox_url, anchor_text, page_section, priority)
        VALUES (:domain, :contact_email, :contact_name, :source, :source_url,
                :broken_url, :target_toolbox_url, :anchor_text, :page_section, :priority)
    """
    async with get_db() as session:
        result = await session.execute(text(sql), args)
        prospect_id = result.lastrowid
        await session.commit()
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({"prospect_id": prospect_id, "status": "created"}))])


async def tool_draft_create(args: dict) -> CallToolResult:
    # Enforce Tier 1 guardrails
    enforce_tier("create_draft", "tier1")
    
    prospect_id = args["prospect_id"]
    step_number = args["step_number"]
    
    # Get prospect details
    prospect = await execute_raw("SELECT * FROM prospects WHERE id = :id", {"id": prospect_id})
    if not prospect:
        return CallToolResult(content=[TextContent(type="text", text="Prospect not found")], isError=True)
    p = dict(prospect[0])
    
    # Check suppression
    suppressed = await execute_raw(
        "SELECT 1 FROM suppression_list WHERE email_or_domain IN (:email, :domain)",
        {"email": p["contact_email"], "domain": p["domain"]}
    )
    if suppressed:
        return CallToolResult(content=[TextContent(type="text", text="Prospect is suppressed")], isError=True)
    
    # Check domain dedup (90 days)
    recent = await execute_raw("""
        SELECT COUNT(*) as cnt FROM prospects 
        WHERE domain = :domain AND created_at > datetime('now', '-90 days')
    """, {"domain": p["domain"]})
    if recent[0]["cnt"] >= 3:  # Max 3 contacts per domain per 90 days
        return CallToolResult(content=[TextContent(type="text", text="Domain contact limit reached (90 days)")], isError=True)
    
    # Generate draft using skill template
    custom_subject = args.get("custom_subject")
    custom_body = args.get("custom_body")
    
    if custom_subject and custom_body:
        subject = custom_subject
        body = custom_body
    else:
        # Use skill template
        subject, body = generate_draft_template(p, step_number)
    
    # Hash for dedupe
    import hashlib
    body_hash = hashlib.sha256(body.encode()).hexdigest()
    
    # Check duplicate
    existing = await execute_raw(
        "SELECT id FROM drafts WHERE prospect_id = :pid AND step_number = :step AND body_hash = :hash",
        {"pid": prospect_id, "step": step_number, "hash": body_hash}
    )
    if existing:
        return CallToolResult(content=[TextContent(type="text", text=json.dumps({"draft_id": existing[0]["id"], "status": "duplicate"}))])
    
    # Insert draft
    sender_domain = settings.sender_domains_list[0]  # toolbox24.me for Tier 1
    sql = """
        INSERT INTO drafts (prospect_id, step_number, subject, body, body_hash, 
                           recipient_email, sender_domain, status)
        VALUES (:prospect_id, :step_number, :subject, :body, :body_hash,
                :recipient_email, :sender_domain, 'pending')
    """
    async with get_db() as session:
        result = await session.execute(text(sql), {
            "prospect_id": prospect_id,
            "step_number": step_number,
            "subject": subject,
            "body": body,
            "body_hash": body_hash,
            "recipient_email": p["contact_email"],
            "sender_domain": sender_domain,
        })
        draft_id = result.lastrowid
        await session.commit()
    
    # Update prospect status
    await execute_raw("UPDATE prospects SET status = 'drafted' WHERE id = :id", {"id": prospect_id})
    
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({
        "draft_id": draft_id,
        "subject": subject,
        "body": body,
        "status": "pending"
    }))])


async def tool_draft_list(args: dict) -> CallToolResult:
    status_filter = args.get("status", "pending")
    limit = args.get("limit", 50)
    
    where = "WHERE d.status = :status" if status_filter != "all" else ""
    params = {"status": status_filter, "limit": limit} if status_filter != "all" else {"limit": limit}
    
    sql = f"""
        SELECT d.*, p.domain, p.contact_email, p.target_toolbox_url, p.source
        FROM drafts d
        JOIN prospects p ON d.prospect_id = p.id
        {where}
        ORDER BY d.created_at DESC
        LIMIT :limit
    """
    rows = await execute_raw(sql, params)
    return CallToolResult(content=[TextContent(type="text", text=json.dumps([dict(r) for r in rows], default=str))])


async def tool_draft_approve(args: dict) -> CallToolResult:
    draft_id = args["draft_id"]
    actor = args["actor"]
    
    # Check if draft exists and is pending
    draft = await execute_raw("SELECT * FROM drafts WHERE id = :id", {"id": draft_id})
    if not draft:
        return CallToolResult(content=[TextContent(type="text", text="Draft not found")], isError=True)
    d = dict(draft[0])
    if d["status"] != "pending":
        return CallToolResult(content=[TextContent(type="text", text=f"Draft status is {d['status']}, not pending")], isError=True)
    
    # Enforce approval rules
    if actor == "auto-tier1":
        enforce_tier("approve_draft", "tier1")
        # Check warmup cap
        warmup = await get_warmup_status()
        sent_today = await execute_scalar("""
            SELECT COUNT(*) FROM emails_sent 
            WHERE date(sent_at) = date('now') AND sender_domain = :domain
        """, {"domain": d["sender_domain"]})
        if sent_today >= warmup["daily_cap"]:
            return CallToolResult(content=[TextContent(type="text", text="Daily warmup cap reached")], isError=True)
    
    # Approve
    await execute_raw("""
        UPDATE drafts SET status = 'approved', approved_at = CURRENT_TIMESTAMP, approved_by = :actor
        WHERE id = :id
    """, {"id": draft_id, "actor": actor})
    
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({"draft_id": draft_id, "status": "approved"}))])


async def tool_draft_reject(args: dict) -> CallToolResult:
    draft_id = args["draft_id"]
    reason = args["reason"]
    
    await execute_raw("""
        UPDATE drafts SET status = 'rejected' WHERE id = :id
    """, {"id": draft_id})
    
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({"draft_id": draft_id, "status": "rejected", "reason": reason}))])


async def tool_outreach_send(args: dict) -> CallToolResult:
    draft_ids = args["draft_ids"]
    dry_run = args.get("dry_run", True)
    
    if not dry_run:
        enforce_tier("send_email", "tier1")
    
    results = []
    for draft_id in draft_ids:
        draft = await execute_raw("SELECT * FROM drafts WHERE id = :id", {"id": draft_id})
        if not draft or dict(draft[0])["status"] != "approved":
            results.append({"draft_id": draft_id, "status": "skipped", "reason": "not approved"})
            continue
        
        d = dict(draft[0])
        
        if dry_run:
            results.append({"draft_id": draft_id, "status": "dry_run", "would_send_to": d["recipient_email"]})
        else:
            # TODO: Actual email send via SMTP (Phase 2)
            # For now, simulate
            await execute_raw("""
                UPDATE drafts SET status = 'sent' WHERE id = :id
            """, {"id": draft_id})
            
            await execute_raw("""
                INSERT INTO emails_sent (draft_id, prospect_id, message_id, sender_domain)
                VALUES (:draft_id, :prospect_id, :message_id, :sender_domain)
            """, {
                "draft_id": draft_id,
                "prospect_id": d["prospect_id"],
                "message_id": f"<{draft_id}.{int(asyncio.get_event_loop().time())}@oas>",
                "sender_domain": d["sender_domain"],
            })
            
            await execute_raw("UPDATE prospects SET status = 'sent' WHERE id = :id", {"id": d["prospect_id"]})
            results.append({"draft_id": draft_id, "status": "sent"})
    
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(results))])


async def tool_inbox_triage(args: dict) -> CallToolResult:
    # This would connect to IMAP and process emails
    # For now, return placeholder
    limit = args.get("limit", 100)
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({
        "processed": 0,
        "classified": 0,
        "note": "IMAP integration pending (Phase 2)"
    }))])


async def tool_reply_handle(args: dict) -> CallToolResult:
    reply_id = args["reply_id"]
    action = args["action"]
    notes = args.get("notes", "")
    
    reply = await execute_raw("SELECT * FROM replies WHERE id = :id", {"id": reply_id})
    if not reply:
        return CallToolResult(content=[TextContent(type="text", text="Reply not found")], isError=True)
    r = dict(reply[0])
    
    if action == "suppress":
        await execute_raw("""
            INSERT OR IGNORE INTO suppression_list (email_or_domain, reason, source)
            VALUES (:email, 'opt_out', 'reply')
        """, {"email": r["from_email"]})
        await execute_raw("UPDATE replies SET handled = 1, handled_at = CURRENT_TIMESTAMP, handled_by = 'auto' WHERE id = :id", {"id": reply_id})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps({"status": "suppressed"}))])
    
    elif action == "log_win":
        await execute_raw("UPDATE replies SET handled = 1, handled_at = CURRENT_TIMESTAMP, handled_by = 'auto' WHERE id = :id", {"id": reply_id})
        await execute_raw("UPDATE prospects SET status = 'won' WHERE id = :id", {"id": r["prospect_id"]})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps({"status": "logged_win"}))])
    
    elif action == "invoke_updater":
        suggestion = r["suggested_site_change"] or notes
        # Create PR via programmatic updater
        pr_result = await updater_skill.create_pr_from_suggestion(
            prospect_id=r["prospect_id"],
            suggestion=suggestion,
        )
        await execute_raw("UPDATE replies SET handled = 1, handled_at = CURRENT_TIMESTAMP, handled_by = 'auto' WHERE id = :id", {"id": reply_id})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps({"status": "updater_invoked", "pr": pr_result}))])
    
    elif action == "draft_human_reply":
        # Log for manual review
        await execute_raw("UPDATE replies SET handled = 1, handled_at = CURRENT_TIMESTAMP, handled_by = 'human_review' WHERE id = :id", {"id": reply_id})
        return CallToolResult(content=[TextContent(type="text", text=json.dumps({"status": "queued_for_human_reply"}))])
    
    return CallToolResult(content=[TextContent(type="text", text="Unknown action")], isError=True)


async def tool_libguide_pipeline_run(args: dict) -> CallToolResult:
    queries = args.get("queries_to_process", 2)
    max_drafts = args.get("max_drafts", 10)
    
    result = await outreach_skill.run_pipeline(queries_to_process=queries, max_drafts=max_drafts)
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(result, default=str))])


async def tool_weekly_report_generate(args: dict) -> CallToolResult:
    week_start = args.get("week_start")
    include_alerts = args.get("include_alerts", True)
    
    report = await reporting_skill.generate_weekly_brief(week_start, include_alerts)
    return CallToolResult(content=[TextContent(type="text", text=report)])


async def tool_metrics_get(args: dict) -> CallToolResult:
    period_days = args.get("period_days", 7)
    
    sql = """
        SELECT 
            (SELECT COUNT(*) FROM drafts WHERE created_at > datetime('now', :period)) as drafts_created,
            (SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', :period)) as emails_sent,
            (SELECT COUNT(*) FROM replies WHERE received_at > datetime('now', :period)) as replies_received,
            (SELECT COUNT(*) FROM replies WHERE sentiment = 'positive' AND received_at > datetime('now', :period)) as links_won,
            (SELECT COUNT(*) FROM emails_sent WHERE bounced = 1 AND sent_at > datetime('now', :period)) * 1.0 / 
                NULLIF((SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', :period)), 0) as bounce_rate,
            (SELECT COUNT(*) FROM suppression_list WHERE reason = 'opt_out' AND created_at > datetime('now', :period)) as opt_outs
    """
    period = f"-{period_days} days"
    row = await execute_raw(sql, {"period": period})
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(dict(row[0]) if row else {}))])


async def tool_job_queue_add(args: dict) -> CallToolResult:
    import json as json_lib
    job_type = args["job_type"]
    payload = json_lib.dumps(args["payload"])
    priority = args.get("priority", 50)
    scheduled_at = args.get("scheduled_at")
    
    sql = """
        INSERT INTO job_queue (job_type, payload_json, priority, scheduled_at)
        VALUES (:job_type, :payload, :priority, :scheduled_at)
    """
    params = {"job_type": job_type, "payload": payload, "priority": priority}
    if scheduled_at:
        params["scheduled_at"] = scheduled_at
    
    async with get_db() as session:
        result = await session.execute(text(sql), params)
        job_id = result.lastrowid
        await session.commit()
    
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({"job_id": job_id, "status": "queued"}))])


async def tool_job_status(args: dict) -> CallToolResult:
    job_id = args.get("job_id")
    status_filter = args.get("status", "all")
    limit = args.get("limit", 20)
    
    where = ""
    params = {"limit": limit}
    if job_id:
        where = "WHERE id = :job_id"
        params["job_id"] = job_id
    elif status_filter != "all":
        where = "WHERE status = :status"
        params["status"] = status_filter
    
    sql = f"""
        SELECT * FROM job_queue
        {where}
        ORDER BY priority DESC, scheduled_at ASC
        LIMIT :limit
    """
    rows = await execute_raw(sql, params)
    return CallToolResult(content=[TextContent(type="text", text=json.dumps([dict(r) for r in rows], default=str))])


async def tool_suppression_check(args: dict) -> CallToolResult:
    email_or_domain = args["email_or_domain"]
    row = await execute_raw(
        "SELECT * FROM suppression_list WHERE email_or_domain = :val",
        {"val": email_or_domain}
    )
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({
        "suppressed": len(row) > 0,
        "details": dict(row[0]) if row else None
    }))])


async def tool_suppression_add(args: dict) -> CallToolResult:
    email_or_domain = args["email_or_domain"]
    reason = args["reason"]
    source = args.get("source", "manual")
    
    await execute_raw("""
        INSERT OR REPLACE INTO suppression_list (email_or_domain, reason, source)
        VALUES (:email, :reason, :source)
    """, {"email": email_or_domain, "reason": reason, "source": source})
    
    return CallToolResult(content=[TextContent(type="text", text=json.dumps({"status": "added"}))])


async def tool_warmup_status(args: dict) -> CallToolResult:
    status = await get_warmup_status()
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(status))])


async def tool_deploy_pr_create(args: dict) -> CallToolResult:
    result = await updater_skill.create_pr(
        title=args["title"],
        description=args["description"],
        branch_name=args["branch_name"],
        affected_urls=args.get("affected_urls", []),
        change_type=args["change_type"],
    )
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(result))])


# ============================================================================
# RESOURCES
# ============================================================================

@mcp_server.list_resources()
async def list_resources() -> ListResourcesResult:
    resources = [
        Resource(uri="oas://prospects/new", name="New Prospects", description="List of new prospects awaiting action", mimeType="application/json"),
        Resource(uri="oas://drafts/pending", name="Pending Drafts", description="Drafts awaiting approval", mimeType="application/json"),
        Resource(uri="oas://replies/unhandled", name="Unhandled Replies", description="Replies needing triage", mimeType="application/json"),
        Resource(uri="oas://metrics/current", name="Current Metrics", description="Current week outreach metrics", mimeType="application/json"),
        Resource(uri="oas://warmup/status", name="Warmup Status", description="Current warmup phase and caps", mimeType="application/json"),
        Resource(uri="oas://jobs/active", name="Active Jobs", description="Running and pending background jobs", mimeType="application/json"),
        Resource(uri="oas://config/guardrails", name="Guardrails Config", description="Current Tier 1/2/3 limits", mimeType="application/json"),
        Resource(uri="oas://changelog/recent", name="Recent Changes", description="Recent deployments and changes", mimeType="application/json"),
    ]
    return ListResourcesResult(resources=resources)


@mcp_server.read_resource()
async def read_resource(uri: str) -> ReadResourceResult:
    if uri == "oas://prospects/new":
        rows = await execute_raw("SELECT * FROM prospects WHERE status = 'new' ORDER BY priority DESC LIMIT 50")
        return ReadResourceResult(contents=[TextContent(type="text", text=json.dumps([dict(r) for r in rows], default=str))])
    
    elif uri == "oas://drafts/pending":
        rows = await execute_raw("""
            SELECT d.*, p.domain, p.target_toolbox_url 
            FROM drafts d JOIN prospects p ON d.prospect_id = p.id
            WHERE d.status = 'pending' ORDER BY d.created_at DESC LIMIT 50
        """)
        return ReadResourceResult(contents=[TextContent(type="text", text=json.dumps([dict(r) for r in rows], default=str))])
    
    elif uri == "oas://replies/unhandled":
        rows = await execute_raw("SELECT * FROM replies WHERE handled = 0 ORDER BY received_at DESC LIMIT 50")
        return ReadResourceResult(contents=[TextContent(type="text", text=json.dumps([dict(r) for r in rows], default=str))])
    
    elif uri == "oas://metrics/current":
        row = await execute_raw("""
            SELECT 
                (SELECT COUNT(*) FROM drafts WHERE created_at > datetime('now', '-7 days')) as drafts_7d,
                (SELECT COUNT(*) FROM emails_sent WHERE sent_at > datetime('now', '-7 days')) as sent_7d,
                (SELECT COUNT(*) FROM replies WHERE received_at > datetime('now', '-7 days')) as replies_7d,
                (SELECT COUNT(*) FROM replies WHERE sentiment = 'positive' AND received_at > datetime('now', '-7 days')) as won_7d
        """)
        return ReadResourceResult(contents=[TextContent(type="text", text=json.dumps(dict(row[0]) if row else {}))])
    
    elif uri == "oas://warmup/status":
        status = await get_warmup_status()
        return ReadResourceResult(contents=[TextContent(type="text", text=json.dumps(status))])
    
    elif uri == "oas://jobs/active":
        rows = await execute_raw("SELECT * FROM job_queue WHERE status IN ('pending', 'running') ORDER BY priority DESC")
        return ReadResourceResult(contents=[TextContent(type="text", text=json.dumps([dict(r) for r in rows], default=str))])
    
    elif uri == "oas://config/guardrails":
        return ReadResourceResult(contents=[TextContent(type="text", text=json.dumps(TIER_LIMITS))])
    
    elif uri == "oas://changelog/recent":
        # Read from changelog.md
        changelog_path = settings.OPS_DIR / "changelog.md"
        if changelog_path.exists():
            content = changelog_path.read_text()[:5000]
        else:
            content = "No changelog found"
        return ReadResourceResult(contents=[TextContent(type="text", text=content)])
    
    return ReadResourceResult(contents=[TextContent(type="text", text=f"Unknown resource: {uri}")])


# ============================================================================
# PROMPTS
# ============================================================================

@mcp_server.list_prompts()
async def list_prompts() -> ListPromptsResult:
    prompts = [
        Prompt(
            name="daily_outreach_cycle",
            description="Run full daily cycle: libguide pipeline → draft creation → approval check → send (if approved)",
            arguments=[
                {"name": "max_drafts", "description": "Maximum drafts to create", "required": False},
                {"name": "auto_approve_tier1", "description": "Auto-approve Tier 1 drafts", "required": False},
            ],
        ),
        Prompt(
            name="reply_processing_workflow",
            description="Triage inbox → classify replies → execute actions (suppress, log win, invoke updater)",
            arguments=[],
        ),
        Prompt(
            name="weekly_sprint_workflow",
            description="Generate report → identify top 3 priorities → create jobs → notify owner",
            arguments=[
                {"name": "week_start", "description": "Week start date (YYYY-MM-DD)", "required": False},
            ],
        ),
        Prompt(
            name="prospect_qualification",
            description="Validate prospect against guardrails (suppression, domain dedup, MX check, warmup cap)",
            arguments=[
                {"name": "prospect_id", "description": "Prospect ID to qualify", "required": True},
            ],
        ),
    ]
    return ListPromptsResult(prompts=prompts)


@mcp_server.get_prompt()
async def get_prompt(name: str, arguments: Dict[str, str]) -> GetPromptResult:
    if name == "daily_outreach_cycle":
        max_drafts = int(arguments.get("max_drafts", "10"))
        auto_approve = arguments.get("auto_approve_tier1", "false").lower() == "true"
        return GetPromptResult(
            description="Daily outreach cycle",
            messages=[
                {"role": "user", "content": {
                    "type": "text",
                    "text": f"Run the daily outreach cycle:\n1. Execute libguide_pipeline_run with max_drafts={max_drafts}\n2. List pending drafts\n3. {'Auto-approve Tier 1 eligible drafts' if auto_approve else 'Review drafts for approval'}\n4. If approved and not dry-run, send emails"
                }}
            ]
        )
    
    elif name == "reply_processing_workflow":
        return GetPromptResult(
            description="Reply processing workflow",
            messages=[
                {"role": "user", "content": {
                    "type": "text",
                    "text": "Process all unhandled replies:\n1. Run inbox_triage to fetch and classify new emails\n2. For each unhandled reply:\n   - If opt_out → suppression_add\n   - If positive → reply_handle with log_win\n   - If feature_request → reply_handle with invoke_updater\n   - If question → reply_handle with draft_human_reply\n3. Summarize actions taken"
                }}
            ]
        )
    
    elif name == "weekly_sprint_workflow":
        week_start = arguments.get("week_start", "auto")
        return GetPromptResult(
            description="Weekly sprint workflow",
            messages=[
                {"role": "user", "content": {
                    "type": "text",
                    "text": f"Run weekly sprint ({week_start}):\n1. Generate weekly_report_generate\n2. Review metrics and identify top 3 priorities\n3. Create job_queue_add entries for each priority\n4. Send Telegram summary to owner"
                }}
            ]
        )
    
    elif name == "prospect_qualification":
        prospect_id = arguments.get("prospect_id")
        return GetPromptResult(
            description="Prospect qualification",
            messages=[
                {"role": "user", "content": {
                    "type": "text",
                    "text": f"Qualify prospect {prospect_id}:\n1. Check suppression_check for email and domain\n2. Check domain contact count in last 90 days\n3. Run MX/Deliverability check on domain\n4. Check warmup_status for daily cap\n5. Return qualification result with pass/fail and reasons"
                }}
            ]
        )
    
    return GetPromptResult(
        description="Unknown prompt",
        messages=[{"role": "user", "content": {"type": "text", "text": f"Unknown prompt: {name}"}}]
    )


# ============================================================================
# HELPER FUNCTIONS
# ============================================================================

def generate_draft_template(prospect: dict, step: int) -> tuple[str, str]:
    """Generate outreach draft using skill template."""
    templates = {
        1: {
            "subject": "{page_title} — broken converter link / resource suggestion",
            "body": """Hi {contact_name},

Saw your {page_section} — the {anchor_text} link to {broken_url} returns 404.

toolbox24.org has a drop-in replacement: {target_url}. ISO 80000-accurate, no ads, loads in <200ms. Happy to add a "Powered by toolbox24" badge if useful.

If not a fit, no worries — just thought it'd help your readers.

— Ashanul
toolbox24.org
Unsubscribe: reply "remove\"""",
        },
        2: {
            "subject": "Re: {page_title} — broken converter link / resource suggestion",
            "body": """Hi {contact_name},

Circling back — any thoughts on the {anchor_text} link replacement?

toolbox24.org/{target_slug} is the ISO 80000-accurate alternative. No pressure either way.

— Ashanul
toolbox24.org
Unsubscribe: reply "remove\"""",
        },
        3: {
            "subject": "Re: {page_title} — broken converter link / resource suggestion",
            "body": """Hi {contact_name},

Won't email again. Link here if useful later: {target_url}

— Ashanul
toolbox24.org
Unsubscribe: reply "remove\"""",
        },
    }
    
    t = templates.get(step, templates[1])
    
    # Extract slug from target URL
    target_slug = prospect["target_toolbox_url"].replace("https://toolbox24.org/", "").rstrip("/")
    page_title = prospect.get("page_section", "Your resource page").split(">")[-1].strip()
    
    subject = t["subject"].format(
        page_title=page_title,
        target_slug=target_slug,
    )
    
    body = t["body"].format(
        contact_name=prospect.get("contact_name", "there"),
        page_section=prospect.get("page_section", "your page"),
        anchor_text=prospect.get("anchor_text", "the converter link"),
        broken_url=prospect.get("broken_url", "[dead link]"),
        target_url=prospect["target_toolbox_url"],
        target_slug=target_slug,
    )
    
    return subject, body


# Import text for SQL
from sqlalchemy import text


# ============================================================================
# LIFESPAN
# ============================================================================

@asynccontextmanager
async def lifespan(app):
    """MCP server lifespan."""
    # Startup
    yield
    # Shutdown
    pass


# ============================================================================
# HTTP/SSE TRANSPORT
# ============================================================================

def create_mcp_http_app() -> Starlette:
    """Create Starlette app for MCP HTTP/SSE transport."""
    sse = SseServerTransport("/mcp/sse")
    
    async def handle_sse(request):
        async with sse.connect_sse(request.scope, request.receive, request._send) as streams:
            await mcp_server.run(streams[0], streams[1], mcp_server.create_initialization_options())
    
    async def handle_post(request):
        # Handle JSON-RPC over HTTP
        body = await request.body()
        # Simplified - would need proper JSON-RPC handling
        return Response(content='{"jsonrpc":"2.0","error":{"code":-32601,"message":"Use SSE transport"}}', media_type="application/json")
    
    routes = [
        Route("/mcp/sse", handle_sse, methods=["GET"]),
        Route("/mcp", handle_post, methods=["POST"]),
    ]
    
    return Starlette(routes=routes)


# Export for main.py
mcp_server.http_app = create_mcp_http_app