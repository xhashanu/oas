"""Target site catalog browser, BM25 matcher preview, and live sync API endpoints."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from oas.domain.errors import ConflictError
from oas.infra.site_adapters.live_scraper import scrape_live_catalog, write_catalog_json
from oas.infra.site_adapters.mariadb_catalog import MariaDBCatalogAdapter
from oas.infra.site_adapters.static_catalog import StaticJsonCatalogAdapter
from oas.observability import get_logger
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, require_scope

logger = get_logger(__name__)

router = APIRouter(prefix="/catalog", tags=["catalog"])


class CatalogMatchRequest(BaseModel):
    anchor_text: str | None = None
    page_section: str | None = None
    broken_url: str | None = None
    limit: int = Field(default=10, ge=1, le=25)


class CatalogSyncRequest(BaseModel):
    include_currency_pairs: bool = True


class ToolOrchestrateRequest(BaseModel):
    payload: dict[str, Any]
    language: str = "english"
    apply: bool = False
    owner_approved: bool = False


class BatchOrchestrateRequest(BaseModel):
    items: list[dict[str, Any]]
    dry_run: bool = True
    ping_indexnow: bool = True
    owner_approved: bool = False


async def _summarize_catalog(
    catalog: Any,
    *,
    site_base_url: str,
) -> dict[str, Any]:
    if isinstance(catalog, (StaticJsonCatalogAdapter, MariaDBCatalogAdapter)):
        return await catalog.get_catalog_summary()
    stats = await catalog.get_crawl_budget_stats()
    ping = await catalog.ping()
    return {
        "site_base_url": site_base_url.rstrip("/"),
        "catalog_path": None,
        "stats": stats,
        "ping": ping,
        "scrape_stats": {},
        "facets": {"route_types": [], "categories": []},
    }


@router.get("/summary")
async def get_catalog_summary(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    """Return catalog crawl-budget stats, SEO indexability counts, scrape metadata, and facets."""
    container = get_container(request)
    return await _summarize_catalog(
        container.catalog,
        site_base_url=container.settings.site_base_url,
    )


@router.get("/routes")
async def list_catalog_routes(
    request: Request,
    q: str | None = Query(default=None),
    route_type: str | None = Query(default=None),
    category: str | None = Query(default=None),
    is_indexable: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    """Browse and filter catalog routes with server-side pagination."""
    catalog = get_container(request).catalog
    if not hasattr(catalog, "list_routes"):
        return {"items": [], "total": 0, "limit": limit, "offset": offset}
    result: dict[str, Any] = await catalog.list_routes(
        q=q,
        route_type=route_type,
        category=category,
        is_indexable=is_indexable,
        limit=limit,
        offset=offset,
    )
    return result


@router.post("/match")
async def test_catalog_match(
    body: CatalogMatchRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    """Run BM25 matching against the active catalog to preview outreach link suggestions."""
    catalog = get_container(request).catalog
    t0 = time.monotonic()
    matches = await catalog.search(
        anchor_text=body.anchor_text,
        page_section=body.page_section,
        broken_url=body.broken_url,
        limit=body.limit,
    )
    elapsed_ms = round((time.monotonic() - t0) * 1000, 2)
    return {
        "matches": [
            {
                "slug": m.slug,
                "url": m.url,
                "title": m.title,
                "score": m.score,
                "passes_threshold": m.score >= 0.1,
            }
            for m in matches
        ],
        "elapsed_ms": elapsed_ms,
    }


@router.post("/sync")
async def sync_live_catalog(
    body: CatalogSyncRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    """Scrape live target site routes and hot-reload the local JSON catalog adapter."""
    container = get_container(request)
    if isinstance(container.catalog, MariaDBCatalogAdapter):
        raise ConflictError(
            "Catalog is backed by production MariaDB (OAS_PROD_DB_URL); live JSON sync is disabled."
        )

    t0 = time.monotonic()
    dest_path = container.settings.catalog_json_path or Path("data/toolbox24_catalog.json")
    payload = await scrape_live_catalog(
        container.settings.site_base_url,
        include_currency_pairs=body.include_currency_pairs,
    )
    written_path = write_catalog_json(payload, dest_path)

    if isinstance(container.catalog, StaticJsonCatalogAdapter):
        container.catalog.reload(json_path=written_path)

    elapsed_seconds = round(time.monotonic() - t0, 2)
    summary = await _summarize_catalog(
        container.catalog,
        site_base_url=container.settings.site_base_url,
    )
    logger.info(
        "live_catalog_synced_via_api",
        total_routes=summary["stats"].get("total_routes"),
        indexable_routes=summary["stats"].get("indexable_routes"),
        elapsed_seconds=elapsed_seconds,
    )
    return {
        "synced": True,
        "elapsed_seconds": elapsed_seconds,
        "output_path": str(written_path),
        "summary": summary,
    }


@router.get("/tools/{identifier}")
async def inspect_toolbox24_tool(
    identifier: str,
    request: Request,
    language: str = Query(default="english"),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    """Fetch full tool page state (SEO, FAQs, display modules, discipline) from ToolBox24 Admin API."""
    svc = get_container(request).tool_orchestration
    return await svc.inspect_tool(identifier, language=language)


@router.post("/tools/{identifier}/orchestrate")
async def orchestrate_toolbox24_tool(
    identifier: str,
    body: ToolOrchestrateRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    """Validate/propose or apply coordinated AI updates to a ToolBox24 tool page."""
    svc = get_container(request).tool_orchestration
    if body.apply:
        return await svc.apply_tool_update(
            identifier,
            {"language": body.language, **body.payload},
            owner_approved=body.owner_approved,
        )
    return await svc.propose_tool_update(
        identifier,
        body.payload,
        language=body.language,
    )


@router.get("/disciplines/{slug}")
async def inspect_toolbox24_discipline(
    slug: str,
    request: Request,
    language: str = Query(default="english"),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    """Fetch Scientific Discipline metadata, axioms, benchmarks, and FAQs from ToolBox24 Admin API."""
    svc = get_container(request).tool_orchestration
    return await svc.inspect_discipline(slug, language=language)


@router.post("/orchestrate/batch")
async def orchestrate_toolbox24_batch(
    body: BatchOrchestrateRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    """Run dry-run or apply a coordinated batch of ToolBox24 page updates."""
    svc = get_container(request).tool_orchestration
    return await svc.apply_batch(
        body.items,
        dry_run=body.dry_run,
        ping_indexnow=body.ping_indexnow,
        owner_approved=body.owner_approved,
    )
