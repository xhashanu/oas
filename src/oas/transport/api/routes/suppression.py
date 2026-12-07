"""Suppression list CRUD and domain-chain lookup endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from oas.domain.enums import SuppressionReason
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/suppression", tags=["suppression"])


class CreateSuppressionRequest(BaseModel):
    value: str
    reason: SuppressionReason = SuppressionReason.MANUAL
    source_ref: str | None = None


@router.get("")
async def list_suppressions(
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).suppression.list_entries(
        limit=limit, offset=offset
    )
    return {"entries": items, "total": total, "limit": limit, "offset": offset}


@router.get("/check")
async def check_suppression(
    request: Request,
    value: str = Query(...),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).suppression.check(value)


@router.post("")
async def add_suppression(
    body: CreateSuppressionRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    entry, created = await get_container(request).suppression.add_entry(
        value=body.value,
        reason=body.reason,
        source_ref=body.source_ref,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return {"entry": entry, "created": created}


@router.delete("/{entry_id}")
async def delete_suppression(
    entry_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, bool]:
    deleted = await get_container(request).suppression.remove_entry(
        entry_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return {"deleted": deleted}
