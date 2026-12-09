"""Overview, reporting, and audit log endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, require_scope

router = APIRouter(tags=["overview"])


class SnapshotRequest(BaseModel):
    force: bool = False


@router.get("/overview")
async def get_overview(
    request: Request,
    period_days: int = Query(default=7, ge=1, le=90),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    container = get_container(request)
    metrics = await container.reporting.get_overview_metrics(period_days=period_days)
    telemetry = await container.reporting.collect_quota_and_sync_telemetry()
    _, readiness = await container.health.readiness(probe_external_catalog=False)
    return {
        **metrics,
        "controls": readiness["controls"],
        "components": readiness["components"],
        "workspaces": readiness["metrics"]["workspaces"],
        "quotas": telemetry["quotas"],
        "sync_savings": telemetry["sync_savings"],
    }


@router.get("/reports/weekly")
async def get_weekly_report(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).reporting.generate_weekly_brief()


@router.post("/reports/snapshot")
async def trigger_snapshot(
    request: Request,
    body: SnapshotRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    return await get_container(request).reporting.capture_daily_snapshot(
        force=body.force if body else False,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
    )


@router.get("/audit")
async def list_audit_log(
    request: Request,
    actor_scope: str | None = Query(default=None),
    entity_type: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    container = get_container(request)
    async with container.uow_factory() as uow:
        items, total = await uow.audit.list_recent(
            actor_scope=actor_scope, entity_type=entity_type, limit=limit, offset=offset
        )
    return {"items": items, "total": total, "limit": limit, "offset": offset}
