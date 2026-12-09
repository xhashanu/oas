"""Discovery search query queue endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/queries", tags=["queries"])


class CreateQueryRequest(BaseModel):
    query_text: str
    category: str = "broken_link"
    provider_hint: str | None = None
    priority: int = 50
    cadence_hours: int = 168


class UpdateQueryRequest(BaseModel):
    query_text: str | None = None
    category: str | None = None
    provider_hint: str | None = None
    priority: int | None = None
    enabled: bool | None = None
    cadence_hours: int | None = None


class TestSearchRequest(BaseModel):
    query: str
    limit: int = 10
    provider_hint: str | None = None
    bypass_cache: bool = False


class DiscoverModeRequest(BaseModel):
    mode: str
    target: str | None = None
    limit: int = 10
    persist: bool = True


@router.get("/search-status")
async def search_status(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).discovery.get_search_status()


@router.post("/test-search")
async def run_test_search(
    body: TestSearchRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    return await get_container(request).discovery.test_search(
        query=body.query,
        limit=body.limit,
        provider_hint=body.provider_hint,
        bypass_cache=body.bypass_cache,
    )


@router.post("/discover-mode")
async def run_discovery_mode(
    body: DiscoverModeRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    disc = get_container(request).discovery
    mode = body.mode.strip().lower()
    actor_scope = ",".join(sorted(principal.scopes))
    if mode == "brand_mention":
        return await disc.discover_unlinked_brand_mentions(
            query=body.target,
            limit=max(1, min(body.limit, 25)),
            persist=body.persist,
            actor_id=principal.sub,
            actor_scope=actor_scope,
            correlation_id=corr_id,
        )
    if mode == "competitor_resource":
        return await disc.discover_competitor_resources(
            keyword_or_domain=str(body.target or "unit converter"),
            limit=max(1, min(body.limit, 25)),
            persist=body.persist,
            actor_id=principal.sub,
            actor_scope=actor_scope,
            correlation_id=corr_id,
        )
    return await disc.scan_url_lychee(
        str(body.target or ""),
        persist=body.persist,
        require_converter_anchor=mode == "broken_link",
        discovery_mode=mode,
        actor_id=principal.sub,
        actor_scope=actor_scope,
        correlation_id=corr_id,
    )


@router.get("")
async def list_queries(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items = await get_container(request).discovery.list_queries()
    return {"queries": items}


@router.post("")
async def create_query(
    body: CreateQueryRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).discovery.create_query(
        **body.model_dump(),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.patch("/{query_id}")
async def update_query(
    query_id: int,
    body: UpdateQueryRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).discovery.update_query(
        query_id,
        body.model_dump(exclude_unset=True),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.delete("/{query_id}")
async def delete_query(
    query_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, bool]:
    deleted = await get_container(request).discovery.delete_query(
        query_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return {"deleted": deleted}


@router.post("/{query_id}/run")
async def run_query_now(
    query_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("jobs:enqueue")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    job, created = await get_container(request).jobs.enqueue(
        job_type="discovery_run",
        payload={"query_ids": [query_id], "max_queries": 1},
        priority=80,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return {"job": job, "created": created}
