"""SEO & Analytics (GA4 + GSC + URL Inspection + DataForSEO status) endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/analytics", tags=["analytics"])


class AnalyticsSyncRequest(BaseModel):
    account_id: int | None = None
    ga4_property_id: str | None = None
    gsc_site_url: str | None = None
    sync_all_in_account: bool = False
    days_back: int = Field(default=5, ge=1, le=30)
    inspect_limit: int = Field(default=20, ge=0, le=100)
    inspect_urls: list[str] | None = None
    min_prev_clicks: int = Field(default=10, ge=1, le=1000)
    force: bool = False


class SaveAnalyticsSourcesRequest(BaseModel):
    workspace_account_id: int
    ga4_property_id: str | None = None
    gsc_site_url: str | None = None
    property_key: str | None = None
    is_primary: bool = True


@router.get("/summary")
async def get_analytics_summary(
    request: Request,
    days: int = Query(default=28, ge=1, le=90),
    account_id: int | None = Query(default=None),
    ga4_property_id: str | None = Query(default=None),
    gsc_site_url: str | None = Query(default=None),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).analytics.get_summary(
        days=days,
        account_id=account_id,
        ga4_property_id=ga4_property_id,
        gsc_site_url=gsc_site_url,
    )


@router.get("/pages")
async def list_analytics_pages(
    request: Request,
    filter_mode: str = Query(
        default="all",
        alias="filter",
        pattern="^(all|striking_distance|low_ctr|index_issues)$",
    ),
    min_impressions: int = Query(default=300, ge=0),
    max_ctr: float = Query(default=0.025, ge=0.0, le=1.0),
    pos_min: float = Query(default=4.0, ge=1.0, le=100.0),
    pos_max: float = Query(default=18.0, ge=1.0, le=100.0),
    account_id: int | None = Query(default=None),
    ga4_property_id: str | None = Query(default=None),
    gsc_site_url: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).analytics.list_opportunities(
        min_impressions=min_impressions,
        max_ctr=max_ctr,
        pos_min=pos_min,
        pos_max=pos_max,
        filter_mode=filter_mode,
        account_id=account_id,
        ga4_property_id=ga4_property_id,
        gsc_site_url=gsc_site_url,
        limit=limit,
        offset=offset,
    )
    return {"pages": items, "total": total, "limit": limit, "offset": offset}


@router.post("/sync")
async def sync_analytics(
    body: AnalyticsSyncRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).analytics.sync(
        account_id=body.account_id,
        ga4_property_id=body.ga4_property_id,
        gsc_site_url=body.gsc_site_url,
        sync_all_in_account=body.sync_all_in_account,
        days_back=body.days_back,
        inspect_limit=body.inspect_limit,
        inspect_urls=body.inspect_urls,
        min_prev_clicks=body.min_prev_clicks,
        force=body.force,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/intel/status")
async def get_seo_intel_status(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).analytics.intel_status()


@router.get("/sources")
async def get_analytics_sources(
    request: Request,
    account_id: int | None = Query(default=None),
    discover: bool = Query(default=False),
    refresh: bool = Query(default=False),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).analytics.get_sources_status(
        account_id=account_id, discover=discover, refresh=refresh
    )


@router.put("/sources")
async def save_analytics_sources(
    body: SaveAnalyticsSourcesRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).analytics.save_sources(
        workspace_account_id=body.workspace_account_id,
        ga4_property_id=body.ga4_property_id,
        gsc_site_url=body.gsc_site_url,
        property_key=body.property_key,
        is_primary=body.is_primary,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/pr-lift")
async def list_seo_pr_lift(
    request: Request,
    status: str = Query(default="all"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).analytics.list_pr_lift(
        status=status, limit=limit, offset=offset
    )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/pr-lift/evaluate")
async def evaluate_seo_pr_lift(
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).analytics.evaluate_post_merge_lift(
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
