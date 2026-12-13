"""Hot-wired, per-agent allowlisted tool executor backed by OAS services & Google APIs."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from oas.agents.tool_registry import is_tool_allowed
from oas.domain.errors import PolicyDeniedError, ValidationError

if TYPE_CHECKING:
    from oas.container import ServiceContainer


class AgentToolExecutor:
    """Dispatches individual scoped agent tool calls to their exact backing API/service."""

    def __init__(self, container: ServiceContainer) -> None:
        self._c = container

    async def execute(
        self,
        agent_slug: str,
        tool_name: str,
        args: dict[str, Any] | None = None,
        *,
        task_id: int | None = None,
    ) -> dict[str, Any]:
        slug = agent_slug.strip().lower()
        if not is_tool_allowed(slug, tool_name):
            raise PolicyDeniedError(
                "agent_tool_allowlist",
                f"Tool '{tool_name}' is not allowed for agent '{slug}'",
            )

        p = args or {}
        actor_id = f"agent:{slug}"
        corr = f"task-{task_id}" if task_id is not None else f"agent-{slug}"

        # --- Shared Context & Authority Digest ---
        if tool_name == "get_authority_digest":
            return await self._c.orchestrator.get_authority_digest()

        if tool_name == "read_shared_context":
            cat = p.get("category")
            limit = int(p.get("limit") or 10)
            async with self._c.uow_factory() as uow:
                rows = await uow.agents.list_context_entries(
                    categories=[str(cat)] if cat else None,
                    limit=max(1, min(limit, 50)),
                )
            return {"entries": rows}

        if tool_name == "publish_context":
            summary = str(p.get("summary") or "").strip()
            if not summary:
                raise ValidationError("publish_context requires non-empty summary")
            default_cat = {
                "sage": "keyword_opportunity",
                "nova": "link_target_boost",
                "forge": "discovery",
                "scout": "discovery",
                "quill": "draft_context",
                "sentinel": "funnel_audit",
                "navigator": "browser_outcome",
                "pulse": "authority_metric",
                "atlas": "authority_metric",
            }.get(slug, "authority_metric")
            return await self._c.shared_context.publish(
                author_agent_slug=slug,
                category=str(p.get("category") or default_cat),
                summary_text=summary,
                payload=p.get("payload") if isinstance(p.get("payload"), dict) else None,
                importance=int(p.get("importance") or 6),
                entity_type=str(p["entity_type"]) if p.get("entity_type") else None,
                entity_id=int(p["entity_id"]) if p.get("entity_id") is not None else None,
                ttl_hours=int(p.get("ttl_hours") or 48),
            )

        # --- Google Keyword Planner, GSC, GA4, PageSpeed, Indexing, SERP ---
        if tool_name == "research_keywords":
            return await self._c.keyword_research.research_keywords(
                seed_keywords=list(p.get("seed_keywords") or []),
                page_url=p.get("page_url"),
                include_serp=bool(p.get("include_serp", False)),
                limit=int(p.get("limit") or 20),
            )

        if tool_name in {"inspect_and_index_urls", "inspect_url_index", "request_url_indexing"}:
            urls = [str(u) for u in (p.get("urls") or []) if u]
            req_idx = (
                False
                if tool_name == "inspect_url_index"
                else bool(p.get("request_indexing", True))
            )
            return await self._c.keyword_research.request_indexing(
                urls=urls,
                request_indexing=req_idx,
                inspect_first=True,
            )

        if tool_name == "check_page_cwv":
            res = await self._c.pagespeed.fetch_cwv(
                str(p["url"]),
                strategy=str(p.get("strategy") or "mobile"),
            )
            return res.to_dict()

        if tool_name == "search_google_serp":
            results, cached = await self._c.search_router.search_with_meta(
                str(p["query"]),
                limit=int(p.get("limit") or 10),
                provider_hint="google_cse",
            )
            return {
                "query": str(p["query"]),
                "cached": cached,
                "results": [
                    {
                        "rank": r.rank,
                        "url": r.url,
                        "title": r.title,
                        "snippet": r.snippet,
                        "provider": r.provider,
                    }
                    for r in results
                ],
            }

        if tool_name == "get_seo_opportunities":
            items, total = await self._c.analytics.list_opportunities(
                limit=int(p.get("limit") or 20),
            )
            return {"total": total, "opportunities": items}

        if tool_name == "run_seo_audit":
            return await self._c.seo_audits.audit_single_url(
                str(p["url"]),
                force=bool(p.get("force", False)),
                actor_id=actor_id,
                actor_scope="worker",
                correlation_id=corr,
            )

        if tool_name == "run_sitemap_parity":
            return await self._c.seo_audits.audit_sitemap_parity(
                actor_id=actor_id,
                actor_scope="worker",
                correlation_id=corr,
            )

        if tool_name == "evaluate_pr_lift":
            items, total = await self._c.analytics.list_pr_lift(limit=25)
            return {"total": total, "items": items}

        # --- Discovery & Email Verification ---
        if tool_name == "run_discovery_query":
            return await self._c.discovery.run_queries(max_queries=int(p.get("max_queries") or 3))

        if tool_name == "run_discovery_mode":
            return await self._c.discovery.run_queries(
                max_queries=int(p.get("limit") or 3),
            )

        if tool_name == "discover_backlink_funnel":
            return await self._c.backlinks.discover_funnel(
                funnel=str(p["funnel"]),
                seed_topic=str(p.get("seed_topic") or "online converter utilities"),
                limit=int(p.get("limit") or 5),
                actor_id=actor_id,
                actor_scope="worker",
                correlation_id=corr,
            )

        if tool_name == "verify_prospects_batch":
            return await self._c.email_verification.verify_batch(limit=int(p.get("limit") or 15))

        # --- Outreach & Drafting ---
        if tool_name == "get_prospect_page_context":
            pid = int(p["prospect_id"])
            async with self._c.uow_factory() as uow:
                prospect = await uow.prospects.get_by_id(pid)
            return {"prospect": prospect}

        if tool_name == "get_brand_kit":
            return {"brand_kit": self._c.backlinks.get_brand_kit()}

        if tool_name == "create_email_draft":
            return await self._c.drafts.create_draft(
                prospect_id=int(p["prospect_id"]),
                custom_subject=str(p["subject"]) if p.get("subject") is not None else None,
                custom_body=str(p["body_text"]) if p.get("body_text") is not None else None,
                actor_id=actor_id,
                actor_scope=actor_id,
                correlation_id=corr,
            )

        if tool_name == "lint_draft":
            did = int(p["draft_id"])
            async with self._c.uow_factory() as uow:
                draft = await uow.drafts.get_by_id(did)
            if draft is None:
                return {"ok": False, "error": f"Draft #{did} not found"}
            return await self._c.drafts.lint_draft_payload(
                subject=str(draft.get("subject") or ""),
                body_text=str(draft.get("body_text") or ""),
            )

        # --- Funnel Checker & Navigator ---
        if tool_name == "check_funnel_preflight":
            return await self._c.funnel_checker.check_funnel_preflight(int(p["action_id"]))

        if tool_name == "verify_live_backlink_dom":
            return await self._c.funnel_checker.verify_live_backlink_dom(int(p["action_id"]))

        if tool_name == "browser_fill_or_act":
            return await self._c.backlinks.execute_action(
                int(p["action_id"]),
                actor_id=actor_id,
                actor_scopes={"worker"},
                correlation_id=corr,
            )

        # --- Inbox & Pulse ---
        if tool_name == "sync_outreach_inboxes":
            label = p.get("account_label")
            if label:
                return await self._c.inbox.sync_account(
                    account_label=str(label),
                    actor_id=actor_id,
                    correlation_id=corr,
                )
            return {"skipped": True, "reason": "account_label_required"}

        if tool_name == "read_gmail_thread":
            async with self._c.uow_factory() as uow:
                accts = await uow.workspaces.list_active_syncable()
            if not accts:
                return {"error": "No active workspace account"}
            thread_data = await self._c.gmail.gmail_read_thread(int(accts[0].id), str(p["thread_id"]))
            return dict(thread_data)

        # --- Atlas Orchestration ---
        if tool_name == "delegate_agent_task":
            return await self._c.orchestrator.delegate_task(
                agent_slug=str(p["agent_slug"]),
                title=str(p["title"]),
                objective=str(p["objective"]),
                input_data=p.get("input_data") if isinstance(p.get("input_data"), dict) else None,
                priority=int(p.get("priority") or 55),
            )

        if tool_name == "convene_meeting":
            meeting_res = await self._c.meetings.convene_meeting(
                topic=str(p["topic"]),
                participant_slugs=[str(x) for x in (p.get("participants") or [])],
            )
            return dict(meeting_res)

        if tool_name == "evaluate_closed_loops":
            return await self._c.closed_loop.evaluate_due_cycles(
                limit=int(p.get("limit") or 30)
            )

        # --- Scoped Local OAS DB Accessor ---
        if tool_name == "oas_db_query":
            return await self._c.oas_db_accessor.query(
                table=str(p["table"]),
                filters=p.get("filters") if isinstance(p.get("filters"), dict) else None,
                limit=int(p.get("limit") or 25),
            )

        if tool_name == "oas_db_mutate":
            return await self._c.oas_db_accessor.mutate(
                table=str(p["table"]),
                operation=str(p["operation"]),
                payload=dict(p.get("payload") or {}),
                agent_slug=slug,
            )

        # --- ToolBox24 Admin API & Scoped DB Bridge ---
        if tool_name == "tb24_inspect_tool":
            return await self._c.tool_orchestration.inspect_tool(
                str(p["identifier"]),
                language=str(p.get("language") or "english"),
            )

        if tool_name == "tb24_inspect_discipline":
            return await self._c.tool_orchestration.inspect_discipline(
                str(p["slug"]),
                language=str(p.get("language") or "english"),
            )

        if tool_name == "tb24_inspect_seo_hub":
            return await self._c.tool_orchestration.inspect_seo_hub(
                str(p["hub_key"]),
                language=str(p.get("language") or "english"),
            )

        if tool_name == "tb24_propose_tool_content":
            return await self._c.tool_orchestration.propose_tool_update(
                str(p["identifier"]),
                dict(p.get("payload") or {}),
                language=str(p.get("language") or "english"),
                proposed_by=slug,
            )

        if tool_name == "tb24_apply_orchestration_batch":
            return await self._c.tool_orchestration.apply_batch(
                list(p.get("items") or []),
                dry_run=bool(p.get("dry_run", True)),
                ping_indexnow=bool(p.get("ping_indexnow", True)),
                owner_approved=bool(p.get("owner_approved", False)),
                actor=slug,
            )

        if tool_name == "tb24_db_get_tool":
            return await self._c.toolbox24_db.get_tool(
                str(p["slug"]),
                language=str(p.get("language") or "english"),
            )

        if tool_name == "tb24_db_patch_seo":
            return await self._c.toolbox24_db.patch_tool_seo(
                str(p["slug"]),
                dict(p.get("payload") or {}),
                changed_by=actor_id,
                cycle_id=int(p["cycle_id"]) if p.get("cycle_id") is not None else None,
                expected_revision_id=(
                    int(p["expected_revision_id"])
                    if p.get("expected_revision_id") is not None
                    else None
                ),
                baseline_text=str(p["baseline_text"]) if p.get("baseline_text") else None,
            )

        if tool_name == "tb24_db_rotate_indexability":
            return await self._c.toolbox24_db.rotate_indexability(
                str(p["slug"]),
                is_indexable=bool(p.get("is_indexable", True)),
                swap_out_slug=str(p["swap_out_slug"]) if p.get("swap_out_slug") else None,
            )

        if tool_name == "tb24_db_sitemap_parity":
            return await self._c.toolbox24_db.get_sitemap_parity()

        if tool_name == "tb24_db_purge_cache":
            return await self._c.toolbox24_db.purge_cache(
                urls=[str(u) for u in (p.get("urls") or [])] if p.get("urls") else None,
                slugs=[str(s) for s in (p.get("slugs") or [])] if p.get("slugs") else None,
            )

        if tool_name == "trigger_tool_rollback":
            return await self._c.toolbox24_db.rollback_tool_seo(
                str(p["slug"]),
                revision_id=int(p["revision_id"]) if p.get("revision_id") is not None else None,
                reason=str(p.get("reason") or "sentinel_dom_failure"),
            )

        if tool_name == "verify_onpage_live_dom":
            return await self._c.funnel_checker.verify_onpage_live_dom(
                str(p["page_url"]),
                expected_title=str(p["expected_title"]) if p.get("expected_title") else None,
                expected_h1=str(p["expected_h1"]) if p.get("expected_h1") else None,
                expect_indexable=(
                    bool(p["expect_indexable"]) if p.get("expect_indexable") is not None else None
                ),
            )

        if tool_name == "propose_seo_fix_pr":
            return await self._c.seo_audits.generate_fix_pr(
                int(p["audit_id"]),
                dry_run=bool(p.get("dry_run", True)),
                actor_id=actor_id,
                actor_scope="worker",
                correlation_id=corr,
            )

        if tool_name in {
            "execute_github_awesome_pr",
            "execute_canonical_syndication",
            "prepare_dataset_artifact",
            "generate_embed_widget",
        }:
            return await self._c.backlinks.execute_action(
                int(p["action_id"]),
                actor_id=actor_id,
                actor_scopes={"worker"},
                correlation_id=corr,
            )

        return {"status": "noop", "tool": tool_name, "args": json.loads(json.dumps(p, default=str))}
