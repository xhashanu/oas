"""REST API routes for Autonomous Multi-Agent Office Room, Souls, Meetings, Usage & Memory RAG."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from oas.domain.errors import NotFoundError
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/agents", tags=["agents"])


def _ensure_not_mcp_agent(principal: Principal) -> None:
    if "agent:mcp" in principal.scopes and "admin" not in principal.scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="agent:mcp tokens cannot mutate agent souls, meetings, or memory",
        )


class UpdateAgentProfileRequest(BaseModel):
    soul_md: str | None = None
    instructions_md: str | None = None
    enabled: bool | None = None
    model_override: str | None = None
    clear_model_override: bool = False
    daily_token_cap: int | None = Field(default=None, ge=1000, le=5_000_000)


class DelegateTaskRequest(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    objective: str = Field(min_length=2, max_length=2000)
    priority: int = Field(default=60, ge=1, le=100)
    input_data: dict[str, Any] | None = None


class ConveneMeetingRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=255)
    participants: list[str] | None = None


class PublishContextRequest(BaseModel):
    category: str = Field(default="authority_metric", max_length=40)
    summary_text: str = Field(min_length=3, max_length=500)
    importance: int = Field(default=6, ge=1, le=10)


class IngestMemoryRequest(BaseModel):
    memory_type: str = Field(default="playbook", max_length=40)
    content_text: str = Field(min_length=5, max_length=600)
    domain: str | None = None
    importance: int = Field(default=10, ge=1, le=10)


class LogOfficeReportRequest(BaseModel):
    note: str | None = Field(default=None, max_length=500)
    send_telegram: bool = False
    capture_snapshot: bool = True


@router.get("/office")
async def get_office_room_state(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    profiles = await c.shared_context.ensure_default_souls_seeded()
    async with c.uow_factory() as uow:
        tasks = await uow.agents.list_tasks(limit=30)
        meetings = await uow.agents.list_meetings(limit=10)
        context_entries = await uow.agents.list_context_entries(limit=25)
        usage_global = await uow.agents.get_daily_usage_summary()
        usage_by_agent = await uow.agents.get_daily_usage_by_agent()
        cycles = await uow.agents.list_cycles(limit=40)
        cycle_scorecard = await uow.agents.get_cycle_scorecard_summary()
    digest = await c.orchestrator.get_authority_digest()
    brief_report = await c.reporting.get_office_brief_report(log_limit=10)
    return {
        "agents": profiles,
        "tasks": tasks,
        "meetings": meetings,
        "shared_context": context_entries,
        "cycles": cycles,
        "cycle_scorecard": cycle_scorecard,
        "ceo_pace": digest.get("growth_ceo_pace"),
        "brief_report": brief_report,
        "usage": {
            "global": usage_global,
            "by_agent": usage_by_agent,
            "daily_token_budget": c.settings.llm_daily_token_budget,
            "daily_usd_cap": c.settings.llm_daily_usd_cap,
            "llm_configured": c.llm_gateway.configured,
        },
    }


@router.get("/report")
async def get_office_brief_report(
    request: Request,
    limit: int = 10,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    return await c.reporting.get_office_brief_report(log_limit=max(1, min(limit, 50)))


@router.post("/report")
async def log_office_brief_report(
    request: Request,
    body: LogOfficeReportRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    req = body or LogOfficeReportRequest()
    return await c.reporting.log_office_brief_report(
        note=req.note,
        send_telegram=req.send_telegram,
        capture_snapshot=req.capture_snapshot,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/digest")
async def get_growth_ceo_digest(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    return await c.orchestrator.get_authority_digest()


@router.post("/ceo-brief")
async def trigger_daily_ceo_brief(
    request: Request,
    send_telegram: bool = True,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    return await c.reporting.generate_and_send_daily_ceo_brief(send_telegram=send_telegram)


@router.get("/cycles")
async def list_agent_cycles(
    request: Request,
    agent_slug: str | None = None,
    channel: str | None = None,
    verdict: str | None = None,
    limit: int = 50,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    async with c.uow_factory() as uow:
        items = await uow.agents.list_cycles(
            agent_slug=agent_slug,
            channel=channel,
            verdict=verdict,
            limit=max(1, min(limit, 200)),
        )
        scorecard = await uow.agents.get_cycle_scorecard_summary()
    return {"items": items, "scorecard": scorecard}


@router.post("/cycles/evaluate")
async def evaluate_due_agent_cycles(
    request: Request,
    limit: int = 30,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    return await c.closed_loop.evaluate_due_cycles(limit=max(1, min(limit, 100)))


@router.post("/cycles/{cycle_id}/rollback")
async def force_rollback_agent_cycle(
    cycle_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    return await c.closed_loop.force_rollback_cycle(cycle_id, actor_id=principal.sub)


@router.get("/usage")
async def get_agent_usage(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    async with c.uow_factory() as uow:
        usage_global = await uow.agents.get_daily_usage_summary()
        usage_by_agent = await uow.agents.get_daily_usage_by_agent()
    return {
        "global": usage_global,
        "by_agent": usage_by_agent,
        "daily_token_budget": c.settings.llm_daily_token_budget,
        "daily_usd_cap": c.settings.llm_daily_usd_cap,
    }


@router.get("/context")
async def list_shared_context(
    request: Request,
    limit: int = 30,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    async with c.uow_factory() as uow:
        items = await uow.agents.list_context_entries(limit=max(1, min(limit, 100)))
    return {"items": items}


@router.post("/context")
async def publish_shared_context(
    body: PublishContextRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    item = await c.shared_context.publish(
        author_agent_slug="owner",
        category=body.category,
        summary_text=body.summary_text,
        importance=body.importance,
    )
    return {"item": item}


@router.get("/meetings")
async def list_meetings(
    request: Request,
    limit: int = 20,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    async with c.uow_factory() as uow:
        items = await uow.agents.list_meetings(limit=max(1, min(limit, 50)))
    return {"items": items}


@router.get("/meetings/{meeting_id}")
async def get_meeting_detail(
    meeting_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    async with c.uow_factory() as uow:
        meeting = await uow.agents.get_meeting(meeting_id)
    if meeting is None:
        raise NotFoundError(f"Meeting #{meeting_id} not found")
    return {"meeting": meeting}


@router.post("/meetings")
async def convene_meeting(
    body: ConveneMeetingRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    digest = await c.orchestrator.get_authority_digest()
    meeting = await c.meetings.convene_meeting(
        topic=body.topic,
        participant_slugs=body.participants,
        called_by=f"owner:{principal.sub}",
        authority_digest=digest,
    )
    async with c.uow_factory() as uow:
        await uow.audit.record(
            correlation_id=corr_id,
            actor_id=principal.sub,
            actor_scope="dashboard:write",
            action="agent.meeting_convened",
            entity_type="agent_meeting",
            entity_id=meeting["id"],
            after={"topic": body.topic},
        )
        await uow.commit()
    return {"meeting": meeting}


@router.post("/orchestrator/tick")
async def trigger_orchestrator_tick(
    request: Request,
    force: bool = True,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    return await c.orchestrator.tick(force=force, trigger=f"manual:{principal.sub}")


@router.get("/memory/search")
async def search_memory_rag(
    request: Request,
    q: str = "",
    domain: str | None = None,
    agent_slug: str = "atlas",
    limit: int = 20,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    c = get_container(request)
    if q.strip():
        items = await c.memory_rag.retrieve(
            query=q.strip(),
            agent_slug=agent_slug,
            domain=domain,
            top_k=max(1, min(limit, 50)),
            max_tokens=2000,
        )
    else:
        async with c.uow_factory() as uow:
            raw_items = await uow.agents.list_memory_candidates(
                domain=domain, limit=max(1, min(limit, 100))
            )
        items = [{k: v for k, v in it.items() if k != "embedding_blob"} for it in raw_items]
    return {"items": items}


@router.post("/memory")
async def ingest_owner_memory(
    body: IngestMemoryRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    created = await c.memory_rag.ingest(
        memory_type=body.memory_type,
        author_agent="owner",
        content_text=body.content_text,
        domain=body.domain,
        importance=body.importance,
    )
    async with c.uow_factory() as uow:
        await uow.audit.record(
            correlation_id=corr_id,
            actor_id=principal.sub,
            actor_scope="dashboard:write",
            action="agent.memory_ingested",
            entity_type="agent_memory_chunk",
            entity_id=created["id"],
            after={"memory_type": body.memory_type, "domain": body.domain},
        )
        await uow.commit()
    item = {k: v for k, v in created.items() if k != "embedding_blob"}
    return {"item": item}


@router.delete("/memory/{memory_id}")
async def delete_memory_chunk(
    memory_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    async with c.uow_factory() as uow:
        deleted = await uow.agents.delete_memory_chunk(memory_id)
        if not deleted:
            raise NotFoundError(f"Memory chunk #{memory_id} not found")
        await uow.audit.record(
            correlation_id=corr_id,
            actor_id=principal.sub,
            actor_scope="dashboard:write",
            action="agent.memory_deleted",
            entity_type="agent_memory_chunk",
            entity_id=memory_id,
        )
        await uow.commit()
    return {"deleted": True, "id": memory_id}


@router.patch("/{slug}")
async def update_agent_soul(
    slug: str,
    body: UpdateAgentProfileRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    await c.shared_context.ensure_default_souls_seeded()
    async with c.uow_factory() as uow:
        before = await uow.agents.get_profile(slug)
        if before is None:
            raise NotFoundError(f"Agent '{slug}' not found")
        updated = await uow.agents.update_profile(
            slug,
            soul_md=body.soul_md,
            instructions_md=body.instructions_md,
            enabled=body.enabled,
            model_override=body.model_override,
            clear_model_override=body.clear_model_override,
            daily_token_cap=body.daily_token_cap,
        )
        await uow.audit.record(
            correlation_id=corr_id,
            actor_id=principal.sub,
            actor_scope="dashboard:write",
            action="agent.profile_updated",
            entity_type="agent_profile",
            entity_id=before["id"],
            before={"enabled": before["enabled"], "daily_token_cap": before["daily_token_cap"]},
            after={"enabled": updated["enabled"] if updated else None},
        )
        await uow.commit()
    return {"agent": updated}


class ReconcileTasksRequest(BaseModel):
    dry_run: bool = False
    task_ids: list[int] | None = None
    include_jobs: bool = False


@router.post("/tasks/reconcile")
async def reconcile_failed_agent_tasks(
    request: Request,
    body: ReconcileTasksRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    req = body or ReconcileTasksRequest()
    c = get_container(request)
    corr_id = str(getattr(request.state, "correlation_id", "api-agents-reconcile"))
    if req.include_jobs:
        return await c.jobs.reconcile_errors(
            dry_run=req.dry_run,
            include_all_failed_jobs=True,
            acknowledge_tasks=True,
            actor_id=principal.sub,
            actor_scope="dashboard:write",
            correlation_id=corr_id,
        )
    return await c.jobs.reconcile_failed_tasks(
        dry_run=req.dry_run,
        task_ids=req.task_ids,
        actor_id=principal.sub,
        actor_scope="dashboard:write",
        correlation_id=corr_id,
    )


@router.post("/{slug}/tasks")
async def delegate_manual_task(
    slug: str,
    body: DelegateTaskRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    _ensure_not_mcp_agent(principal)
    c = get_container(request)
    task = await c.orchestrator.delegate_task(
        agent_slug=slug,
        title=body.title,
        objective=body.objective,
        input_data=body.input_data,
        priority=body.priority,
        created_by=f"owner:{principal.sub}",
    )
    return {"task": task}
