"""SEO & 5-Pillar GEO audit API endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/seo-audits", tags=["seo-audits"])


class SeoAuditRunRequest(BaseModel):
    url: str | None = None
    urls: list[str] | None = None
    limit: int | None = Field(default=None, ge=1, le=50)
    force: bool = False
    check_internal_links: bool = False
    check_spa: bool = False
    fetch_cwv: bool | None = None


class SitemapParityRequest(BaseModel):
    origin: str | None = None
    probe_limit: int | None = Field(default=None, ge=1, le=500)
    force: bool = False


class SeoProposePrRequest(BaseModel):
    patch_operations: list[dict[str, Any]] | None = None
    create_root_ai_files: bool = True
    emit_db_migrations: bool = True
    issue_ids: list[int] | None = None
    branch_name: str | None = None
    dry_run: bool = True


@router.get("")
async def list_seo_audits(
    request: Request,
    audit_type: str | None = Query(default=None),
    min_overall: int | None = Query(default=None, ge=0, le=100),
    max_overall: int | None = Query(default=None, ge=0, le=100),
    has_critical: bool | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    rows, summary = await get_container(request).seo_audits.list_audits(
        audit_type=audit_type,
        min_overall=min_overall,
        max_overall=max_overall,
        has_critical=has_critical,
        page_url_substr=q,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "summary": summary}


@router.get("/{audit_id}")
async def get_seo_audit(
    audit_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).seo_audits.get_audit_detail(audit_id)


@router.post("/run")
async def run_seo_audit(
    body: SeoAuditRunRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    container = get_container(request)
    actor_scope = ",".join(sorted(principal.scopes))
    corr_id = get_correlation_id(request)
    if body.url:
        audit = await container.seo_audits.audit_single_url(
            body.url,
            force=body.force,
            check_internal_links=body.check_internal_links,
            check_spa=body.check_spa,
            fetch_cwv=body.fetch_cwv,
            actor_id=principal.sub,
            actor_scope=actor_scope,
            correlation_id=corr_id,
        )
        return {"audit": audit}
    return await container.seo_audits.run_batch(
        urls=body.urls,
        limit=body.limit,
        force=body.force,
        check_internal_links=body.check_internal_links,
        check_spa=body.check_spa,
        fetch_cwv=bool(body.fetch_cwv) if body.fetch_cwv is not None else False,
        actor_id=principal.sub,
        actor_scope=actor_scope,
        correlation_id=corr_id,
    )


@router.post("/sitemap-parity")
async def run_sitemap_parity_audit(
    body: SitemapParityRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    audit = await get_container(request).seo_audits.audit_sitemap_parity(
        origin=body.origin,
        probe_limit=body.probe_limit,
        force=body.force,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=get_correlation_id(request),
    )
    return {"audit": audit}


@router.post("/{audit_id}/propose-pr")
async def propose_seo_fix_pr(
    audit_id: int,
    body: SeoProposePrRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    return await get_container(request).seo_audits.generate_fix_pr(
        audit_id,
        patch_operations=body.patch_operations,
        create_root_ai_files=body.create_root_ai_files,
        emit_db_migrations=body.emit_db_migrations,
        issue_ids=body.issue_ids,
        branch_name=body.branch_name,
        dry_run=body.dry_run,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=get_correlation_id(request),
    )
