"""Draft generation, editing, owner approval, rejection, and send endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/drafts", tags=["drafts"])


class CreateDraftRequest(BaseModel):
    prospect_id: int
    step_number: int = 1
    sender_domain: str | None = None
    template_variant: str | None = None
    custom_subject: str | None = None
    custom_body: str | None = None


class FollowupBatchRequest(BaseModel):
    limit: int = 25
    template_variant: str = "auto"


class EditDraftRequest(BaseModel):
    subject: str | None = None
    body_text: str | None = None


class RejectDraftRequest(BaseModel):
    reason: str


class DirectSendRequest(BaseModel):
    account_id: int | None = None
    override_warmup: bool = False


class BatchSendRequest(BaseModel):
    account_label: str = "auto"
    limit: int = 5


@router.get("")
async def list_drafts(
    request: Request,
    status: str = Query(default="pending"),
    active_only: bool = Query(default=True),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).drafts.list_drafts(
        status=status, active_only=active_only, limit=limit, offset=offset
    )
    return {"drafts": items, "total": total, "limit": limit, "offset": offset}


@router.post("")
async def create_draft(
    body: CreateDraftRequest,
    request: Request,
    principal: Principal = Depends(require_scope("drafts:create")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).drafts.create_draft(
        **body.model_dump(),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/followup-candidates")
async def get_followup_candidates(
    request: Request,
    limit: int = Query(default=25, ge=1, le=100),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items = await get_container(request).drafts.prepare_followup_candidates(limit=limit)
    return {"candidates": items}


@router.post("/followup-batch")
async def run_followup_batch(
    request: Request,
    body: FollowupBatchRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    opts = body or FollowupBatchRequest()
    return await get_container(request).drafts.run_followup_draft_batch(
        limit=max(1, min(opts.limit, 100)),
        template_variant=opts.template_variant,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.patch("/{draft_id}")
async def edit_draft(
    draft_id: int,
    body: EditDraftRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).drafts.edit_draft(
        draft_id,
        subject=body.subject,
        body_text=body.body_text,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{draft_id}/lint")
async def lint_draft(
    draft_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).drafts.run_draft_lint(
        draft_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{draft_id}/approve")
async def approve_draft(
    draft_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).drafts.approve_draft(
        draft_id,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/{draft_id}/reject")
async def reject_draft(
    draft_id: int,
    body: RejectDraftRequest,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).drafts.reject_draft(
        draft_id,
        reason=body.reason,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{draft_id}/send")
async def send_draft_now(
    draft_id: int,
    request: Request,
    body: DirectSendRequest | None = None,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    opts = body or DirectSendRequest()
    return await get_container(request).outreach.execute_send_job(
        draft_id=draft_id,
        account_id=opts.account_id,
        direct_send=True,
        override_warmup=opts.override_warmup,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )


@router.post("/send-batch")
async def enqueue_send_batch(
    body: BatchSendRequest,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).outreach.enqueue_approved_sends(
        account_label=body.account_label,
        limit=body.limit,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
