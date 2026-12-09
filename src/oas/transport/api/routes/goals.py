"""Daily & Weekly Growth Goals endpoints."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from oas.domain.enums import GoalCadence, GoalStatus, GoalType
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/goals", tags=["goals"])


class CreateGoalRequest(BaseModel):
    title: str
    description: str | None = None
    cadence: GoalCadence = GoalCadence.WEEKLY
    goal_type: GoalType = GoalType.MANUAL
    metric_key: str | None = None
    target_value: float = 1.0
    current_value: float = 0.0
    unit: str = "count"
    is_recurring: bool = False
    period_start: date | None = None
    period_end: date | None = None
    linked_entity_type: str | None = None
    linked_entity_id: int | None = None


class UpdateGoalRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    target_value: float | None = None
    current_value: float | None = None
    unit: str | None = None
    status: GoalStatus | None = None
    is_recurring: bool | None = None
    period_start: date | None = None
    period_end: date | None = None
    linked_entity_type: str | None = None
    linked_entity_id: int | None = None


class EvaluateGoalsRequest(BaseModel):
    sync_workspace: bool = False
    force_sync: bool = False


@router.get("")
async def list_goals(
    request: Request,
    cadence: str = Query(default="all"),
    status: str = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).goals.list_goals(
        cadence=cadence, status=status, limit=limit, offset=offset
    )
    return {"goals": items, "total": total, "limit": limit, "offset": offset}


@router.post("")
async def create_goal(
    body: CreateGoalRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).goals.create_goal(
        **body.model_dump(),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/evaluate")
async def evaluate_goals(
    request: Request,
    body: EvaluateGoalsRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    c = get_container(request)
    actor_scope = ",".join(sorted(principal.scopes))
    eval_res = await c.goals.evaluate_and_rollover(
        actor_id=principal.sub,
        actor_scope=actor_scope,
        correlation_id=corr_id,
    )
    sync_res: dict[str, Any] | None = None
    if body and body.sync_workspace:
        sync_res = await c.workspace_sync.sync_ops(
            calendar=True,
            sheets=True,
            force=body.force_sync,
            actor_id=principal.sub,
            actor_scope=actor_scope,
            correlation_id=corr_id,
        )
    return {**eval_res, "workspace_sync": sync_res}


@router.patch("/{goal_id}")
async def update_goal(
    goal_id: int,
    body: UpdateGoalRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    updates = body.model_dump(exclude_unset=True)
    if "status" in updates and updates["status"] is not None:
        updates["status"] = updates["status"].value
    return await get_container(request).goals.update_goal(
        goal_id,
        updates,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.delete("/{goal_id}")
async def delete_goal(
    goal_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).goals.delete_goal(
        goal_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
