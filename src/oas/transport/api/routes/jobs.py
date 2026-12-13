"""Background job queue inspection, logs, retry, and cancel endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/jobs", tags=["jobs"])


class EnqueueJobRequest(BaseModel):
    job_type: str
    payload: dict[str, Any] = {}
    priority: int = 50
    idempotency_key: str | None = None


class RejectPrRequest(BaseModel):
    reason: str = "Rejected via Dashboard"


@router.get("")
async def list_jobs(
    request: Request,
    status: str = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).jobs.list_jobs(
        status=status, limit=limit, offset=offset
    )
    return {"jobs": items, "total": total, "limit": limit, "offset": offset}


@router.post("")
async def enqueue_job(
    body: EnqueueJobRequest,
    request: Request,
    principal: Principal = Depends(require_scope("jobs:enqueue")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    job, created = await get_container(request).jobs.enqueue(
        job_type=body.job_type,
        payload=body.payload,
        priority=body.priority,
        idempotency_key=body.idempotency_key,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return {"job": job, "created": created}


@router.get("/{job_id}")
async def get_job_detail(
    job_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).jobs.get_job(job_id)


@router.get("/{job_id}/logs")
async def get_job_logs(
    job_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    logs = await get_container(request).jobs.get_logs(job_id)
    return {"logs": logs}


@router.post("/{job_id}/retry")
async def retry_job(
    job_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).jobs.retry_job(
        job_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{job_id}/cancel")
async def cancel_job(
    job_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).jobs.cancel_job(
        job_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{job_id}/approve-pr")
async def approve_pending_pr_job(
    job_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).updater.approve_pending_patch_job(
        job_id,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/{job_id}/reject-pr")
async def reject_pending_pr_job(
    job_id: int,
    request: Request,
    body: RejectPrRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    req = body or RejectPrRequest()
    return await get_container(request).updater.reject_pending_patch_job(
        job_id,
        reason=req.reason,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


class ReconcileJobsRequest(BaseModel):
    dry_run: bool = False
    include_all_failed_jobs: bool = True
    acknowledge_tasks: bool = True


@router.post("/reconcile")
async def reconcile_job_errors(
    request: Request,
    body: ReconcileJobsRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    req = body or ReconcileJobsRequest()
    return await get_container(request).jobs.reconcile_errors(
        dry_run=req.dry_run,
        include_all_failed_jobs=req.include_all_failed_jobs,
        acknowledge_tasks=req.acknowledge_tasks,
        actor_id=principal.sub,
        actor_scope="dashboard:write",
        correlation_id=corr_id,
    )
