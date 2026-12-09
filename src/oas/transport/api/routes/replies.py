"""Replies inbox and triage endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from oas.domain.enums import ReplyAction
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/replies", tags=["replies"])


class HandleReplyRequest(BaseModel):
    action: ReplyAction
    notes: str | None = None
    operations: list[dict[str, Any]] | None = None
    branch_name: str | None = None
    dry_run: bool = True


@router.get("")
async def list_replies(
    request: Request,
    classification: str = Query(default="all"),
    status: str = Query(default="all"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).inbox.list_replies(
        classification=classification, status=status, limit=limit, offset=offset
    )
    return {"replies": items, "total": total, "limit": limit, "offset": offset}


@router.post("/{reply_id}/handle")
async def handle_reply(
    reply_id: int,
    body: HandleReplyRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).inbox.handle_reply(
        reply_id,
        action=body.action,
        notes=body.notes,
        operations=body.operations,
        branch_name=body.branch_name,
        dry_run=body.dry_run,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
