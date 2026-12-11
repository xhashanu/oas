"""Domain-centric prospect hub endpoints (target_domains + Domain 360)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from oas.domain.errors import PolicyDeniedError
from oas.services.auth_service import Principal
from oas.transport.api.deps import (
    get_container,
    get_correlation_id,
    get_current_principal,
    require_scope,
)

router = APIRouter(prefix="/domains", tags=["domains"])


class CreateDomainRequest(BaseModel):
    domain: str
    display_name: str | None = Field(default=None, max_length=255)
    site_type: str = "website"
    priority_score: int = Field(default=50, ge=0, le=100)
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None


class UpdateDomainRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=255)
    site_type: str | None = None
    status: str | None = None
    priority_score: int | None = Field(default=None, ge=0, le=100)
    tags: list[str] | None = None
    notes: str | None = None
    reminder_at: datetime | None = None


class ClassifyDomainRequest(BaseModel):
    auth_state: str | None = None
    auto_run_supported: bool | None = None
    site_type: str | None = None
    notes: str | None = None


class OmitDomainRequest(BaseModel):
    reason: str = "ip_blocked"
    notes: str | None = None


class OmitDomainByNameRequest(BaseModel):
    domain_or_url: str
    reason: str = "ip_blocked"
    notes: str | None = None


@router.get("")
async def list_domains(
    request: Request,
    status: str = Query(default="all"),
    site_type: str = Query(default="all"),
    auth_state: str = Query(default="all"),
    auto_run_supported: bool | None = Query(default=None),
    include_blocked: bool = Query(default=False),
    search: str | None = Query(default=None),
    preset: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).domains.list_domains(
        status=status,
        site_type=site_type,
        auth_state=auth_state,
        auto_run_supported=auto_run_supported,
        include_blocked=include_blocked,
        search=search,
        preset=preset,
        limit=limit,
        offset=offset,
    )


@router.post("")
async def create_domain(
    body: CreateDomainRequest,
    request: Request,
    principal: Principal = Depends(get_current_principal),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    if not (
        "admin:*" in principal.scopes
        or "dashboard:write" in principal.scopes
        or "prospects:write" in principal.scopes
    ):
        raise PolicyDeniedError(
            code="INSUFFICIENT_SCOPE",
            reason=f"Caller role '{principal.role}' lacks dashboard:write or prospects:write",
            status_code=403,
        )
    return await get_container(request).domains.create_domain(
        domain=body.domain,
        display_name=body.display_name,
        site_type=body.site_type,
        priority_score=body.priority_score,
        tags=body.tags,
        notes=body.notes,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/omit-by-name")
async def omit_domain_by_name(
    body: OmitDomainByNameRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).domains.omit_and_discard_domain(
        domain_or_url=body.domain_or_url,
        reason=body.reason,
        notes=body.notes,
        actor_id=principal.sub,
        actor_scopes=set(principal.scopes),
        correlation_id=corr_id,
    )


@router.get("/{domain_id}")
async def get_domain_360(
    domain_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).domains.get_domain_360(domain_id)


@router.patch("/{domain_id}")
async def update_domain(
    domain_id: int,
    body: UpdateDomainRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).domains.update_domain(
        domain_id,
        body.model_dump(exclude_unset=True),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{domain_id}/verify-links")
async def verify_domain_links(
    domain_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).domains.verify_domain_links(
        domain_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.patch("/{domain_id}/classification")
async def classify_domain(
    domain_id: int,
    body: ClassifyDomainRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).domains.classify_domain(
        domain_id,
        auth_state=body.auth_state,
        auto_run_supported=body.auto_run_supported,
        site_type=body.site_type,
        notes=body.notes,
        actor_id=principal.sub,
        actor_scopes=set(principal.scopes),
        correlation_id=corr_id,
    )


@router.post("/{domain_id}/omit")
async def omit_domain(
    domain_id: int,
    request: Request,
    body: OmitDomainRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    payload = body or OmitDomainRequest()
    return await get_container(request).domains.omit_and_discard_domain(
        domain_id=domain_id,
        reason=payload.reason,
        notes=payload.notes,
        actor_id=principal.sub,
        actor_scopes=set(principal.scopes),
        correlation_id=corr_id,
    )


@router.post("/{domain_id}/restore")
async def restore_domain(
    domain_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("outreach:approve")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).domains.restore_omitted_domain(
        domain_id,
        actor_id=principal.sub,
        actor_scopes=set(principal.scopes),
        correlation_id=corr_id,
    )
