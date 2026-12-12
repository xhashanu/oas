"""Atlas — Head Orchestrator governing OAS authority growth with a 0-token dirty-state gate."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Any

from oas.agents.tool_executor import AgentToolExecutor
from oas.agents.tool_registry import get_tools_for_agent
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import AccountRole, SiteAuthState
from oas.infra.llm_gateway import LlmGateway
from oas.observability import get_logger
from oas.services.funnel_checker_service import FunnelCheckerService
from oas.services.meeting_service import MeetingService
from oas.services.memory_rag_service import MemoryRagService
from oas.services.shared_context_service import SharedContextService

logger = get_logger(__name__)

_DELEGATABLE_SLUGS = {"scout", "quill", "navigator", "sentinel", "sage", "pulse"}


class OrchestratorService:
    """Self-governing Head Orchestrator (Atlas) with dirty-state hash skip & task execution."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        llm: LlmGateway,
        shared_context: SharedContextService,
        meeting_service: MeetingService,
        funnel_checker: FunnelCheckerService,
        memory_rag: MemoryRagService | None = None,
        container_ref: Any | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._llm = llm
        self._shared_context = shared_context
        self._meetings = meeting_service
        self._funnel_checker = funnel_checker
        self._memory_rag = memory_rag
        self._container = container_ref
        self._last_state_hash: str | None = None

    async def get_authority_digest(self) -> dict[str, Any]:
        """Collect compact operational & authority KPIs without raw logs."""
        async with self._uow_factory() as uow:
            _, prospects_new = await uow.prospects.list_filtered(status="discovered", limit=1)
            _, drafts_pending = await uow.drafts.list_filtered(status="pending_approval", limit=1)
            actions, _ = await uow.backlinks.list_filtered(limit=200)
            _, replies_unclassified = await uow.replies.list_filtered(classification="unclassified", limit=1)
            _, open_bugs = await uow.bugs.list_filtered(status="open", limit=1)
            usage_today = await uow.agents.get_daily_usage_summary()

        runnable_actions = sum(1 for a in actions if a.get("status") in {"discovered", "approved"})
        unverified_subs = sum(
            1
            for a in actions
            if a.get("status") in {"submitted", "verified_live"} and a.get("funnel_check_status") is None
        )
        verified_live = sum(1 for a in actions if a.get("funnel_check_status") == "verified_live")

        return {
            "pending_prospects": prospects_new,
            "pending_drafts_approval": drafts_pending,
            "runnable_backlink_actions": runnable_actions,
            "unverified_submissions": unverified_subs,
            "verified_live_backlinks": verified_live,
            "unread_replies": replies_unclassified,
            "open_bugs": open_bugs,
            "daily_tokens_used": usage_today["total_tokens"],
            "daily_cost_usd": usage_today["est_cost_usd"],
        }

    @staticmethod
    def compute_state_hash(digest: dict[str, Any]) -> str:
        relevant = {
            "pending_prospects": digest.get("pending_prospects", 0),
            "pending_drafts_approval": digest.get("pending_drafts_approval", 0),
            "runnable_backlink_actions": digest.get("runnable_backlink_actions", 0),
            "unverified_submissions": digest.get("unverified_submissions", 0),
            "unread_replies": digest.get("unread_replies", 0),
            "open_bugs": digest.get("open_bugs", 0),
        }
        return hashlib.sha256(json.dumps(relevant, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _has_active_task(
        active_tasks: list[dict[str, Any]],
        agent_slug: str,
        *,
        entity_key: str | None = None,
        entity_val: int | None = None,
    ) -> bool:
        for t in active_tasks:
            if t.get("assigned_agent_slug") != agent_slug:
                continue
            if t.get("status") not in {"queued", "running"}:
                continue
            if entity_key is None:
                return True
            try:
                inp = json.loads(t.get("input_json") or "{}")
            except ValueError:
                inp = {}
            if inp.get(entity_key) == entity_val:
                return True
        return False

    async def tick(self, *, force: bool = False, trigger: str = "scheduled") -> dict[str, Any]:
        """Run Atlas orchestration cycle with a 0-token dirty-state gate and deduplicated funnel wiring."""
        await self._shared_context.ensure_default_souls_seeded()
        digest = await self.get_authority_digest()
        state_hash = self.compute_state_hash(digest)

        if not force and self._last_state_hash == state_hash:
            return {
                "status": "skipped_unchanged",
                "tokens_used": 0,
                "state_hash": state_hash,
                "delegated": [],
            }
        self._last_state_hash = state_hash

        await self._shared_context.set_agent_status(
            "atlas", status="thinking", current_activity=f"Evaluating authority state ({trigger})"
        )
        try:
            delegated: list[dict[str, Any]] = []
            now = utcnow()
            moderation_cutoff = now - timedelta(hours=72)

            async with self._uow_factory() as uow:
                queued_tasks = await uow.agents.list_tasks(status="queued", limit=200)
                running_tasks = await uow.agents.list_tasks(status="running", limit=100)
                active_tasks = [*queued_tasks, *running_tasks]
                actions, _ = await uow.backlinks.list_filtered(limit=200)
                blocked_domains_list, _ = await uow.target_domains.list_filtered(
                    auth_state=SiteAuthState.BLOCKED.value,
                    include_blocked=True,
                    limit=500,
                )
                blocked_domains = {str(d.get("domain") or "").lower() for d in blocked_domains_list}
                atlas_prof = await uow.agents.get_profile("atlas")

            # 1) Sentinel preflight for discovered actions (cap 5, skip blocked domains)
            sentinel_count = 0
            for act in actions:
                if sentinel_count >= 5:
                    break
                aid = int(act["id"])
                dom = str(act.get("target_domain") or "").lower()
                if dom in blocked_domains:
                    continue
                if act.get("status") == "discovered" and act.get("funnel_check_status") is None:
                    if not self._has_active_task(active_tasks, "sentinel", entity_key="action_id", entity_val=aid):
                        t = await self.delegate_task(
                            agent_slug="sentinel",
                            title=f"Preflight check #{aid} ({dom})",
                            objective=f"Pre-check funnel target {act.get('target_url')}",
                            input_data={"action_id": aid, "phase": "preflight"},
                            priority=80,
                        )
                        delegated.append(t)
                        active_tasks.append(t)
                        sentinel_count += 1

            # 2) Sentinel post-verify for submitted actions (72h cooldown on pending_moderation)
            for act in actions:
                if sentinel_count >= 5:
                    break
                aid = int(act["id"])
                dom = str(act.get("target_domain") or "").lower()
                if act.get("status") not in {"submitted", "verified_live"}:
                    continue
                fstatus = act.get("funnel_check_status")
                fchecked = act.get("funnel_checked_at")
                needs_post = fstatus is None or (
                    fstatus == "pending_moderation" and (fchecked is None or fchecked < moderation_cutoff)
                )
                if needs_post and not self._has_active_task(
                    active_tasks, "sentinel", entity_key="action_id", entity_val=aid
                ):
                    t = await self.delegate_task(
                        agent_slug="sentinel",
                        title=f"Verify live link #{aid} ({dom})",
                        objective=f"Verify DOM backlink on {act.get('result_url') or act.get('target_url')}",
                        input_data={"action_id": aid, "phase": "post"},
                        priority=85,
                    )
                    delegated.append(t)
                    active_tasks.append(t)
                    sentinel_count += 1

            # 3) Navigator execution for approved actions (cap 3, exclude blocked/dead_404)
            nav_count = 0
            for act in actions:
                if nav_count >= 3:
                    break
                aid = int(act["id"])
                dom = str(act.get("target_domain") or "").lower()
                if dom in blocked_domains:
                    continue
                if act.get("status") == "approved" and act.get("funnel_check_status") not in {"dead_404", "blocked"}:
                    if not self._has_active_task(active_tasks, "navigator", entity_key="action_id", entity_val=aid):
                        t = await self.delegate_task(
                            agent_slug="navigator",
                            title=f"Execute approved funnel #{aid} ({dom})",
                            objective=f"Execute submission on {act.get('target_url')}",
                            input_data={"action_id": aid},
                            priority=75,
                        )
                        delegated.append(t)
                        active_tasks.append(t)
                        nav_count += 1

            # 4) Quill batch drafting for discovered prospects (cap 5 via batch)
            if digest["pending_prospects"] > 0 and not self._has_active_task(active_tasks, "quill"):
                t = await self.delegate_task(
                    agent_slug="quill",
                    title="Draft personalized outreach batch",
                    objective=f"Create grounded pending_approval drafts for up to 5 of {digest['pending_prospects']} prospects.",
                    input_data={"limit": 5},
                    priority=70,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 5) Pulse inbox sync & triage when unread replies exist
            if digest["unread_replies"] > 0 and not self._has_active_task(active_tasks, "pulse"):
                t = await self.delegate_task(
                    agent_slug="pulse",
                    title="Sync & triage unread replies",
                    objective=f"Sync active outreach inboxes and triage {digest['unread_replies']} unread replies.",
                    input_data={},
                    priority=80,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 6) Scout discovery when pipeline is thin
            if (
                digest["pending_prospects"] == 0 or digest["runnable_backlink_actions"] < 3
            ) and not self._has_active_task(active_tasks, "scout"):
                t = await self.delegate_task(
                    agent_slug="scout",
                    title="Discover new prospects & backlink funnels",
                    objective="Run queued discovery queries, email verification, and multi-funnel discovery.",
                    input_data={"max_queries": 3, "funnel": "directory_launchpad", "limit": 5},
                    priority=60,
                )
                delegated.append(t)
                active_tasks.append(t)

            # 7) Optional Atlas LLM strategic review (only if enabled & configured)
            if atlas_prof and atlas_prof.get("enabled") and self._llm.configured:
                ctx_block = await self._shared_context.build_context_window(for_agent_slug="atlas")
                tools_schema = [
                    {"name": t.name, "description": t.description, "parameters": t.parameters}
                    for t in get_tools_for_agent("atlas")
                ]
                static_sys = (
                    f"{atlas_prof['soul_md']}\n\nINSTRUCTIONS:\n{atlas_prof['instructions_md']}\n"
                    f"ALLOWED TOOLS:\n{json.dumps(tools_schema)}\n"
                    'Respond strictly as JSON: {"priority_summary": "...", "delegations": [{"agent_slug": "...", "title": "...", "objective": "...", "priority": 50}]}'
                )
                dynamic_usr = f"AUTHORITY DIGEST:\n{json.dumps(digest)}\n\n{ctx_block}"
                res = await self._llm.complete(
                    agent_slug="atlas",
                    static_system_prompt=static_sys,
                    dynamic_user_prompt=dynamic_usr,
                    role_cap_key="atlas",
                    max_output_tokens=500,
                    model_override=atlas_prof.get("model_override"),
                    expect_json=True,
                )
                if res.ok and res.parsed_json:
                    summary = str(res.parsed_json.get("priority_summary") or "").strip()
                    if summary:
                        await self._shared_context.publish(
                            author_agent_slug="atlas",
                            category="authority_metric",
                            summary_text=summary,
                            payload=digest,
                            importance=7,
                            ttl_hours=24,
                        )
                    for item in (res.parsed_json.get("delegations") or [])[:3]:
                        if not isinstance(item, dict):
                            continue
                        target_slug = str(item.get("agent_slug") or "").strip().lower()
                        if target_slug not in _DELEGATABLE_SLUGS:
                            continue
                        if self._has_active_task(active_tasks, target_slug):
                            continue
                        t = await self.delegate_task(
                            agent_slug=target_slug,
                            title=str(item.get("title") or "Delegated task"),
                            objective=str(item.get("objective") or item.get("title") or ""),
                            priority=int(item.get("priority") or 55),
                        )
                        delegated.append(t)
                        active_tasks.append(t)

            return {
                "status": "evaluated",
                "state_hash": state_hash,
                "digest": digest,
                "delegated": delegated,
            }
        finally:
            await self._shared_context.set_agent_status("atlas", status="idle", current_activity=None)

    async def delegate_task(
        self,
        *,
        agent_slug: str,
        title: str,
        objective: str,
        input_data: dict[str, Any] | None = None,
        priority: int = 50,
        created_by: str = "atlas",
        enqueue_job: bool = True,
    ) -> dict[str, Any]:
        slug = agent_slug.strip().lower()
        if slug not in _DELEGATABLE_SLUGS:
            raise ValueError(f"Unknown or non-delegatable agent_slug: {agent_slug}")

        async with self._uow_factory() as uow:
            task = await uow.agents.create_task(
                assigned_agent_slug=slug,
                created_by_slug=created_by,
                title=title,
                objective=objective,
                input_json=json.dumps(input_data or {}, ensure_ascii=False),
                priority=priority,
            )
            if enqueue_job:
                await uow.jobs.enqueue(
                    job_type="agent_task_execute",
                    payload_json=json.dumps({"task_id": task["id"]}),
                    idempotency_key=f"agent-task-{task['id']}",
                    priority=priority,
                )
            await uow.commit()

        await self._shared_context.broadcast_office_event(
            "task_delegated",
            {"task_id": task["id"], "agent_slug": slug, "title": title, "created_by": created_by},
        )
        return task

    async def execute_task(self, task_id: int) -> dict[str, Any]:
        """Execute a delegated AgentTask using the assigned employee's deterministic/LLM path."""
        async with self._uow_factory() as uow:
            task = await uow.agents.get_task(task_id)
            if task is None:
                raise ValueError(f"AgentTask #{task_id} not found")
            await uow.agents.update_task_status(task_id, status="running")
            await uow.commit()

        slug = str(task["assigned_agent_slug"])
        await self._shared_context.set_agent_status(
            slug, status="working", current_task_id=task_id, current_activity=task["title"]
        )
        try:
            input_data = json.loads(task.get("input_json") or "{}")
            output: dict[str, Any] = {"summary": "completed"}

            if slug == "sentinel":
                if input_data.get("action_id"):
                    phase = str(input_data.get("phase") or "post")
                    aid = int(input_data["action_id"])
                    output = (
                        await self._funnel_checker.check_funnel_preflight(aid)
                        if phase == "preflight"
                        else await self._funnel_checker.verify_live_backlink_dom(aid)
                    )
                else:
                    output = await self._funnel_checker.run_sweep(limit=int(input_data.get("limit") or 20))

            elif slug == "navigator" and self._container is not None:
                if not input_data.get("action_id"):
                    output = {"skipped": True, "reason": "no_action_id"}
                else:
                    aid = int(input_data["action_id"])
                    pre = await self._funnel_checker.check_funnel_preflight(aid)
                    pre_status = str(pre.get("funnel_check_status") or "")
                    if pre_status in {"dead_404", "blocked"}:
                        output = {"skipped": True, "reason": f"preflight_{pre_status}", "preflight": pre}
                    else:
                        exec_res = await self._container.backlinks.execute_action(
                            aid,
                            actor_id="agent:navigator",
                            actor_scopes={"worker"},
                            correlation_id=f"task-{task_id}",
                        )
                        post_res = None
                        if isinstance(exec_res, dict) and exec_res.get("status") == "submitted":
                            post_res = await self._funnel_checker.verify_live_backlink_dom(aid)
                        output = {"execution": exec_res, "post_verify": post_res}

            elif slug == "scout" and self._container is not None:
                executor = AgentToolExecutor(self._container)
                ctx_res = await executor.execute(
                    "scout",
                    "read_shared_context",
                    {"category": "keyword_opportunity", "limit": 3},
                    task_id=task_id,
                )
                kw_seeds: list[str] = []
                for entry in ctx_res.get("entries", []):
                    try:
                        p_json = json.loads(entry.get("payload_json") or "{}")
                        for kw_item in p_json.get("keywords", [])[:5]:
                            if isinstance(kw_item, dict) and kw_item.get("keyword"):
                                kw_seeds.append(str(kw_item["keyword"]))
                    except (ValueError, TypeError):
                        continue

                q_res = await executor.execute(
                    "scout",
                    "run_discovery_query",
                    {"max_queries": int(input_data.get("max_queries") or 3)},
                    task_id=task_id,
                )
                verif_res = None
                if hasattr(self._container, "email_verification"):
                    verif_res = await executor.execute(
                        "scout",
                        "verify_prospects_batch",
                        {"limit": 15},
                        task_id=task_id,
                    )
                funnel_res = None
                if input_data.get("funnel"):
                    eff_topic = str(
                        input_data.get("seed_topic")
                        or (kw_seeds[0] if kw_seeds else "online converter utilities")
                    )
                    funnel_res = await executor.execute(
                        "scout",
                        "discover_backlink_funnel",
                        {
                            "funnel": str(input_data["funnel"]),
                            "seed_topic": eff_topic,
                            "limit": int(input_data.get("limit") or 5),
                        },
                        task_id=task_id,
                    )
                output = {
                    "seed_keywords_from_context": kw_seeds,
                    "queries": q_res,
                    "email_verification": verif_res,
                    "funnel_discovery": funnel_res,
                }
                await executor.execute(
                    "scout",
                    "publish_context",
                    {
                        "category": "discovery",
                        "summary": f"Scout completed discovery task #{task_id} (seeds={kw_seeds[:3]}).",
                        "entity_type": "agent_task",
                        "entity_id": task_id,
                        "payload": {
                            "seed_keywords": kw_seeds[:5],
                            "queries": q_res,
                            "verified": verif_res,
                        },
                    },
                    task_id=task_id,
                )

            elif slug == "quill" and self._container is not None:
                if input_data.get("prospect_id"):
                    output = await self._container.drafts.generate_for_prospect(
                        int(input_data["prospect_id"]),
                        actor_id="agent:quill",
                        actor_scope="agent:quill",
                        correlation_id=f"task-{task_id}",
                    )
                else:
                    lim = int(input_data.get("limit") or 5)
                    async with self._uow_factory() as uow:
                        disc_rows, _ = await uow.prospects.list_filtered(status="discovered", limit=lim * 2)
                        qual_rows, _ = await uow.prospects.list_filtered(status="qualified", limit=lim * 2)
                    candidates = [p for p in [*disc_rows, *qual_rows] if p.get("contact_email")][:lim]
                    drafted_ids: list[int] = []
                    for p in candidates:
                        try:
                            d = await self._container.drafts.create_draft(
                                prospect_id=int(p["id"]),
                                actor_id="agent:quill",
                                actor_scope="agent:quill",
                                correlation_id=f"task-{task_id}",
                            )
                            drafted_ids.append(int(d["id"]))
                        except Exception as exc:
                            logger.debug("quill_batch_skip_prospect", prospect_id=p.get("id"), error=str(exc))
                    output = {"drafted_count": len(drafted_ids), "draft_ids": drafted_ids}

            elif slug == "pulse" and self._container is not None:
                async with self._uow_factory() as uow:
                    active_accts = await uow.workspaces.list_active_syncable()
                outreach_accts = [
                    a for a in active_accts
                    if a.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
                ]
                synced: list[dict[str, Any]] = []
                for acct in outreach_accts:
                    synced.append(
                        await self._container.inbox.sync_account(
                            account_label=acct.label,
                            actor_id="agent:pulse",
                            correlation_id=f"task-{task_id}",
                        )
                    )
                output = {"accounts_synced": len(synced), "results": synced}

            elif slug == "sage" and self._container is not None:
                executor = AgentToolExecutor(self._container)
                seo_res = await self._container.seo_audits.run_batch(
                    limit=int(input_data.get("limit") or 5),
                    force=False,
                    check_internal_links=True,
                    actor_id="agent:sage",
                    actor_scope="worker",
                    correlation_id=f"task-{task_id}",
                )
                analytics_res = None
                try:
                    analytics_res = await self._container.analytics.sync(
                        days_back=5,
                        inspect_limit=10,
                        force=False,
                        actor_id="agent:sage",
                        actor_scope="worker",
                        correlation_id=f"task-{task_id}",
                    )
                except Exception as exc:
                    analytics_res = {"skipped_or_error": str(exc)[:140]}

                opps_res = await executor.execute("sage", "get_seo_opportunities", {"limit": 10}, task_id=task_id)
                opps = opps_res.get("opportunities") or []
                seed_kws = [
                    str(o["top_query"]).strip()
                    for o in opps
                    if o.get("top_query") and str(o["top_query"]).strip()
                ][:5]
                if not seed_kws and input_data.get("seed_keywords"):
                    seed_kws = [str(s) for s in input_data["seed_keywords"] if s][:5]

                kw_res = None
                if seed_kws and hasattr(self._container, "keyword_research"):
                    try:
                        kw_res = await executor.execute(
                            "sage",
                            "research_keywords",
                            {"seed_keywords": seed_kws, "include_serp": True, "limit": 15},
                            task_id=task_id,
                        )
                    except Exception as exc:
                        kw_res = {"skipped_or_error": str(exc)[:140]}

                unindexed_urls = [
                    str(o["page_url"])
                    for o in opps
                    if o.get("page_url") and o.get("index_verdict") in {None, "FAIL", "NEUTRAL"}
                ][:5]
                idx_res = None
                if unindexed_urls and hasattr(self._container, "keyword_research"):
                    try:
                        idx_res = await executor.execute(
                            "sage",
                            "inspect_and_index_urls",
                            {"urls": unindexed_urls, "request_indexing": True},
                            task_id=task_id,
                        )
                    except Exception as exc:
                        idx_res = {"skipped_or_error": str(exc)[:140]}

                output = {
                    "seo_audits": seo_res,
                    "analytics_sync": analytics_res,
                    "keyword_research": kw_res,
                    "indexing": idx_res,
                }
                top_keywords = (kw_res or {}).get("keywords", [])[:10] if isinstance(kw_res, dict) else []
                if top_keywords:
                    await executor.execute(
                        "sage",
                        "publish_context",
                        {
                            "category": "keyword_opportunity",
                            "summary": f"Sage found {len(top_keywords)} verified keyword opportunities (task #{task_id}).",
                            "payload": {"keywords": top_keywords, "unindexed_submitted": unindexed_urls},
                        },
                        task_id=task_id,
                    )
                await self._shared_context.publish(
                    author_agent_slug="sage",
                    category="authority_metric",
                    summary_text=f"Sage completed SEO/Keyword/Indexing check (task #{task_id}).",
                    payload={"opportunities_count": len(opps), "indexed_urls": unindexed_urls},
                    entity_type="agent_task",
                    entity_id=task_id,
                    importance=7,
                    ttl_hours=48,
                )

            async with self._uow_factory() as uow:
                updated = await uow.agents.update_task_status(
                    task_id,
                    status="completed",
                    output_json=json.dumps(output, default=str, ensure_ascii=False)[:8000],
                )
                await uow.commit()
            return updated or {"id": task_id, "status": "completed"}
        except Exception as exc:
            async with self._uow_factory() as uow:
                await uow.agents.update_task_status(
                    task_id, status="failed", error_message=str(exc)[:500]
                )
                await uow.commit()
            raise
        finally:
            await self._shared_context.set_agent_status(slug, status="idle", current_activity=None)
