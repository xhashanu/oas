"""Engineering (Bug Reports + Codebase PRs + GitHub Sync) endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from oas.domain.enums import BugSeverity, BugSource, BugStatus, GoalCadence
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(tags=["engineering"])


class CreateBugRequest(BaseModel):
    title: str
    description: str
    severity: BugSeverity = BugSeverity.MEDIUM
    source: BugSource = BugSource.MANUAL
    affected_url: str | None = None
    push_to_github: bool = False


class UpdateBugRequest(BaseModel):
    title: str | None = None
    description: str | None = None
    severity: BugSeverity | None = None
    status: BugStatus | None = None
    affected_url: str | None = None
    linked_pr_id: int | None = None


class LinkBugGoalRequest(BaseModel):
    cadence: GoalCadence = GoalCadence.WEEKLY


class SyncGitHubRequest(BaseModel):
    labels: list[str] | None = None
    force: bool = False


class PushBugGithubRequest(BaseModel):
    autofix_label: bool = True
    labels: list[str] | None = None


class PushBugsBatchRequest(BaseModel):
    bug_ids: list[int] | None = None
    autofix_label: bool = True
    limit: int = 20


class TriggerBugAutofixRequest(BaseModel):
    workflow_id: str = "antigravity-autofix.yml"
    ref: str = "main"


@router.get("/bugs")
async def list_bugs(
    request: Request,
    source: str = Query(default="all"),
    severity: str = Query(default="all"),
    status: str = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).engineering.list_bugs(
        source=source, severity=severity, status=status, limit=limit, offset=offset
    )
    return {"bugs": items, "total": total, "limit": limit, "offset": offset}


@router.post("/bugs")
async def create_bug(
    body: CreateBugRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).engineering.create_bug(
        **body.model_dump(),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.patch("/bugs/{bug_id}")
async def update_bug(
    bug_id: int,
    body: UpdateBugRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    updates = body.model_dump(exclude_unset=True)
    if "severity" in updates and updates["severity"] is not None:
        updates["severity"] = updates["severity"].value
    if "status" in updates and updates["status"] is not None:
        updates["status"] = updates["status"].value
    return await get_container(request).engineering.update_bug(
        bug_id,
        updates,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/bugs/push-github-batch")
async def push_open_bugs_to_github(
    request: Request,
    body: PushBugsBatchRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).engineering.push_open_bugs_to_github(
        bug_ids=body.bug_ids if body else None,
        autofix_label=body.autofix_label if body else True,
        limit=min(max(1, body.limit), 50) if body else 20,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/bugs/{bug_id}/push-github")
async def push_bug_to_github(
    bug_id: int,
    request: Request,
    body: PushBugGithubRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).engineering.push_bug_to_github(
        bug_id,
        autofix_label=body.autofix_label if body else True,
        labels=body.labels if body else None,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/bugs/{bug_id}/trigger-autofix")
async def trigger_bug_autofix(
    bug_id: int,
    request: Request,
    body: TriggerBugAutofixRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).engineering.trigger_bug_autofix(
        bug_id,
        workflow_id=body.workflow_id if body else "antigravity-autofix.yml",
        ref=body.ref if body else "main",
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/bugs/{bug_id}/link-goal")
async def link_bug_to_goal(
    bug_id: int,
    request: Request,
    body: LinkBugGoalRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).engineering.link_bug_to_goal(
        bug_id,
        cadence=body.cadence if body else GoalCadence.WEEKLY,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/prs")
async def list_prs(
    request: Request,
    status: str = Query(default="all"),
    source: str = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).engineering.list_prs(
        status=status, source=source, limit=limit, offset=offset
    )
    return {"prs": items, "total": total, "limit": limit, "offset": offset}


@router.post("/prs/sync-github")
async def sync_github_prs_and_issues(
    request: Request,
    body: SyncGitHubRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).engineering.sync_github(
        labels=body.labels if body else None,
        force=body.force if body else False,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
