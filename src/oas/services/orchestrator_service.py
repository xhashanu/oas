"""Atlas — Head Orchestrator governing OAS authority growth with a 0-token dirty-state gate."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from oas.agents.tool_registry import get_tools_for_agent
from oas.db.uow import UoWFactory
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

    async def tick(self, *, force: bool = False, trigger: str = "scheduled") -> dict[str, Any]:
        """Run Atlas orchestration cycle with a 0-token dirty-state gate."""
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
            # Deterministic high-priority fast paths (0 tokens)
            if digest["unverified_submissions"] > 0:
                t = await self.delegate_task(
                    agent_slug="sentinel",
                    title="Verify unverified backlink submissions",
                    objective=f"Run DOM funnel verification on {digest['unverified_submissions']} submission(s).",
                    input_data={"mode": "sweep", "limit": 20},
                    priority=85,
                )
                delegated.append(t)

            async with self._uow_factory() as uow:
                atlas_prof = await uow.agents.get_profile("atlas")

            if atlas_prof and atlas_prof.get("enabled"):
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
                    for item in (res.parsed_json.get("delegations") or [])[:4]:
                        if not isinstance(item, dict):
                            continue
                        target_slug = str(item.get("agent_slug") or "").strip().lower()
                        if target_slug not in _DELEGATABLE_SLUGS:
                            continue
                        t = await self.delegate_task(
                            agent_slug=target_slug,
                            title=str(item.get("title") or "Delegated task"),
                            objective=str(item.get("objective") or item.get("title") or ""),
                            priority=int(item.get("priority") or 55),
                        )
                        delegated.append(t)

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
            elif slug == "scout" and self._container is not None:
                output = await self._container.discovery.run_queued_queries(
                    max_queries=int(input_data.get("max_queries") or 3)
                )
            elif slug == "quill" and self._container is not None and input_data.get("prospect_id"):
                output = await self._container.drafts.generate_for_prospect(
                    int(input_data["prospect_id"]),
                    actor_id="agent:quill",
                    actor_scope="agent:quill",
                    correlation_id=f"task-{task_id}",
                )
            elif slug == "pulse" and self._container is not None:
                output = await self._container.inbox.sync_all_active_inboxes(
                    actor_id="agent:pulse",
                    correlation_id=f"task-{task_id}",
                )
            else:
                await self._shared_context.publish(
                    author_agent_slug=slug,
                    category="authority_metric",
                    summary_text=f"{slug.title()} processed task #{task_id}: {task['title']}",
                    entity_type="agent_task",
                    entity_id=task_id,
                    importance=5,
                    ttl_hours=24,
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
