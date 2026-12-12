"""Strict per-agent scoped tool registries (code-enforced, never overridable from soul_md)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ScopedToolDef:
    """Minimal token-efficient tool schema for a single agent capability."""

    name: str
    description: str
    parameters: dict[str, Any]


def _tool(name: str, description: str, props: dict[str, Any], required: list[str] | None = None) -> ScopedToolDef:
    return ScopedToolDef(
        name=name,
        description=description,
        parameters={
            "type": "object",
            "properties": props,
            "required": required or [],
        },
    )


AGENT_TOOL_REGISTRY: dict[str, tuple[ScopedToolDef, ...]] = {
    "atlas": (
        _tool(
            "get_authority_digest",
            "Fetch compact authority KPIs, queue depths, and goal progress.",
            {},
        ),
        _tool(
            "delegate_agent_task",
            "Delegate a task to a specific employee subagent.",
            {
                "agent_slug": {"type": "string", "enum": ["scout", "quill", "navigator", "sentinel", "sage", "pulse"]},
                "title": {"type": "string"},
                "objective": {"type": "string"},
                "priority": {"type": "integer"},
                "input_data": {"type": "object"},
            },
            ["agent_slug", "title", "objective"],
        ),
        _tool(
            "convene_meeting",
            "Call a focused strategy meeting with 2-4 relevant employees.",
            {
                "topic": {"type": "string"},
                "participants": {"type": "array", "items": {"type": "string"}},
            },
            ["topic", "participants"],
        ),
        _tool(
            "read_shared_context",
            "Read recent Shared Context entries filtered by category.",
            {"category": {"type": "string"}, "limit": {"type": "integer"}},
        ),
        _tool(
            "publish_context",
            "Publish a strategic decision or priority update to Shared Context.",
            {"summary": {"type": "string"}, "importance": {"type": "integer"}},
            ["summary"],
        ),
        _tool(
            "flag_owner_blocker",
            "Flag a high-priority blocker requiring owner decision.",
            {"summary": {"type": "string"}, "action_url": {"type": "string"}},
            ["summary"],
        ),
        _tool(
            "tb24_apply_orchestration_batch",
            "Execute a validated batch of tool/hub/discipline updates via ToolBox24 Admin API.",
            {
                "items": {"type": "array", "items": {"type": "object"}},
                "dry_run": {"type": "boolean"},
                "ping_indexnow": {"type": "boolean"},
                "owner_approved": {"type": "boolean"},
            },
            ["items"],
        ),
    ),
    "scout": (
        _tool(
            "search_google_serp",
            "Run a Google Custom Search (GCP) query to inspect live SERP results.",
            {"query": {"type": "string"}, "limit": {"type": "integer"}},
            ["query"],
        ),
        _tool(
            "run_discovery_query",
            "Run queued search discovery queries.",
            {"max_queries": {"type": "integer"}},
        ),
        _tool(
            "run_discovery_mode",
            "Run targeted discovery mode (broken_link, brand_mention, libguide, tool_listing).",
            {"mode": {"type": "string"}, "seed_topic": {"type": "string"}, "limit": {"type": "integer"}},
            ["mode"],
        ),
        _tool(
            "discover_backlink_funnel",
            "Discover new directory/profile/community backlink targets.",
            {"funnel": {"type": "string"}, "seed_topic": {"type": "string"}, "limit": {"type": "integer"}},
            ["funnel"],
        ),
        _tool(
            "verify_prospects_batch",
            "Verify email deliverability for newly discovered prospects.",
            {"limit": {"type": "integer"}},
        ),
        _tool(
            "read_shared_context",
            "Read recent keyword_opportunity or authority_metric entries from Shared Context.",
            {"category": {"type": "string"}, "limit": {"type": "integer"}},
        ),
        _tool(
            "publish_context",
            "Share discovered page/domain context with Quill and Sentinel.",
            {"summary": {"type": "string"}, "entity_type": {"type": "string"}, "entity_id": {"type": "integer"}, "payload": {"type": "object"}},
            ["summary"],
        ),
    ),
    "quill": (
        _tool(
            "get_prospect_page_context",
            "Fetch prospect page title, section heading, broken URL, and target URL.",
            {"prospect_id": {"type": "integer"}},
            ["prospect_id"],
        ),
        _tool(
            "get_brand_kit",
            "Fetch Brand Kit name, tagline, value prop, and target URLs.",
            {},
        ),
        _tool(
            "tb24_propose_tool_content",
            "Validate and propose tool page SEO/FAQ/editorial updates via ToolBox24 dry-run.",
            {
                "identifier": {"type": "string"},
                "language": {"type": "string"},
                "payload": {"type": "object"},
            },
            ["identifier", "payload"],
        ),
        _tool(
            "create_email_draft",
            "Persist a complete pending_approval email draft for a prospect.",
            {"prospect_id": {"type": "integer"}, "subject": {"type": "string"}, "body_text": {"type": "string"}},
            ["prospect_id", "subject", "body_text"],
        ),
        _tool(
            "lint_draft",
            "Check draft completeness, placeholders, word count, and link reachability.",
            {"draft_id": {"type": "integer"}},
            ["draft_id"],
        ),
        _tool(
            "publish_context",
            "Publish drafting notes to Shared Context.",
            {"summary": {"type": "string"}, "entity_type": {"type": "string"}, "entity_id": {"type": "integer"}},
            ["summary"],
        ),
    ),
    "navigator": (
        _tool(
            "browser_fill_or_act",
            "Execute a guarded browser-use submission on an approved BacklinkAction.",
            {"action_id": {"type": "integer"}, "dry_run": {"type": "boolean"}},
            ["action_id"],
        ),
        _tool(
            "fetch_workspace_otp_or_link",
            "Retrieve OTP code or verification link from Workspace Gmail.",
            {"hint": {"type": "string"}},
        ),
        _tool(
            "record_progress",
            "Record auth/submission milestone.",
            {"stage": {"type": "string"}, "auth_method": {"type": "string"}},
            ["stage"],
        ),
        _tool(
            "complete_task",
            "Complete browser run with verified result_url or moderation confirmation.",
            {"result_url": {"type": "string"}, "summary": {"type": "string"}},
            ["summary"],
        ),
        _tool(
            "pause_for_human",
            "Pause cleanly when CAPTCHA, 2FA, or missing credentials block progress.",
            {"reason": {"type": "string"}},
            ["reason"],
        ),
    ),
    "sentinel": (
        _tool(
            "check_funnel_preflight",
            "Deterministic pre-flight check (HTTP 200, soft-404, CAPTCHA, login wall) before Navigator runs.",
            {"action_id": {"type": "integer"}},
            ["action_id"],
        ),
        _tool(
            "verify_live_backlink_dom",
            "Fetch result_url/profile_url and verify target link, rel, anchor, and noindex in DOM.",
            {"action_id": {"type": "integer"}},
            ["action_id"],
        ),
        _tool(
            "update_funnel_check_status",
            "Persist funnel_check_status and DOM evidence on BacklinkAction.",
            {"action_id": {"type": "integer"}, "status": {"type": "string"}, "evidence": {"type": "object"}},
            ["action_id", "status"],
        ),
        _tool(
            "classify_domain_downgrade",
            "Mark dead or permanently blocked funnel domains.",
            {"domain": {"type": "string"}, "reason": {"type": "string"}},
            ["domain", "reason"],
        ),
        _tool(
            "publish_context",
            "Publish funnel audit verdict to Shared Context.",
            {"summary": {"type": "string"}, "entity_type": {"type": "string"}, "entity_id": {"type": "integer"}},
            ["summary"],
        ),
    ),
    "sage": (
        _tool(
            "research_keywords",
            "Query Google Keyword Planner for high-volume and low-hanging-fruit keyword ideas.",
            {"seed_keywords": {"type": "array", "items": {"type": "string"}}, "page_url": {"type": "string"}, "include_serp": {"type": "boolean"}, "limit": {"type": "integer"}},
        ),
        _tool(
            "get_seo_opportunities",
            "Read GSC/GA4 high-impression low-CTR opportunities.",
            {"limit": {"type": "integer"}},
        ),
        _tool(
            "inspect_and_index_urls",
            "Inspect URL index status via GSC and submit canonical indexable URLs via Google Indexing API v3.",
            {"urls": {"type": "array", "items": {"type": "string"}}, "request_indexing": {"type": "boolean"}},
            ["urls"],
        ),
        _tool(
            "run_seo_audit",
            "Run on-page + GEO SEO audit for a site page.",
            {"url": {"type": "string"}},
            ["url"],
        ),
        _tool(
            "propose_seo_fix_pr",
            "Generate a dry-run SEO fix patch proposal for owner review.",
            {"url": {"type": "string"}, "issue_summary": {"type": "string"}},
            ["url", "issue_summary"],
        ),
        _tool(
            "publish_context",
            "Publish verified keyword/SEO findings to Shared Context for Scout and Atlas.",
            {"summary": {"type": "string"}, "category": {"type": "string"}, "payload": {"type": "object"}},
            ["summary"],
        ),
        _tool(
            "tb24_inspect_tool",
            "Inspect a ToolBox24 tool page (registry flags, SEO, FAQs, display modules).",
            {"identifier": {"type": "string"}, "language": {"type": "string"}},
            ["identifier"],
        ),
        _tool(
            "tb24_inspect_discipline",
            "Inspect a ToolBox24 Scientific Discipline (axioms, benchmarks, FAQs, categories).",
            {"slug": {"type": "string"}, "language": {"type": "string"}},
            ["slug"],
        ),
        _tool(
            "tb24_inspect_seo_hub",
            "Inspect a ToolBox24 SEO Hub page (metadata, editorial content, FAQs).",
            {"hub_key": {"type": "string"}, "language": {"type": "string"}},
            ["hub_key"],
        ),
    ),
    "pulse": (
        _tool(
            "sync_outreach_inboxes",
            "Sync delta replies from Workspace Gmail.",
            {"account_label": {"type": "string"}},
        ),
        _tool(
            "read_gmail_thread",
            "Read full Gmail thread for reply context.",
            {"thread_id": {"type": "string"}},
            ["thread_id"],
        ),
        _tool(
            "handle_reply",
            "Classify reply or log a backlink win.",
            {"reply_id": {"type": "integer"}, "action": {"type": "string"}},
            ["reply_id", "action"],
        ),
        _tool(
            "check_suppression",
            "Check or add domain/email suppression.",
            {"email": {"type": "string"}},
            ["email"],
        ),
        _tool(
            "publish_context",
            "Publish reply/win signal to Shared Context.",
            {"summary": {"type": "string"}, "entity_type": {"type": "string"}, "entity_id": {"type": "integer"}},
            ["summary"],
        ),
    ),
}


def get_tools_for_agent(agent_slug: str) -> tuple[ScopedToolDef, ...]:
    """Return the strict, code-enforced tool list for an employee."""
    return AGENT_TOOL_REGISTRY.get(agent_slug.strip().lower(), ())


def is_tool_allowed(agent_slug: str, tool_name: str) -> bool:
    """Verify whether an agent is permitted to invoke a tool."""
    return any(t.name == tool_name for t in get_tools_for_agent(agent_slug))
