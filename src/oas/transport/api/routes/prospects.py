"""Prospects CRM endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/prospects", tags=["prospects"])


class VerifyProspectRequest(BaseModel):
    force: bool = False


class VerifyBatchRequest(BaseModel):
    prospect_ids: list[int] | None = None
    limit: int = Field(default=50, ge=1, le=200)
    force: bool = False


class VerifyEmailRequest(BaseModel):
    email: str
    force: bool = False


class CreateProspectRequest(BaseModel):
    target_url: str
    contact_email: str | None = None
    contact_name: str | None = None
    contact_role: str | None = None
    broken_url: str | None = None
    page_title: str | None = None
    page_section: str | None = None
    anchor_text: str | None = None
    suggested_tool_slug: str | None = None
    suggested_tool_url: str | None = None
    discovery_mode: str = "broken_link"
    notes: str | None = None


class UpdateProspectRequest(BaseModel):
    contact_email: str | None = None
    contact_name: str | None = None
    contact_role: str | None = None
    suggested_tool_url: str | None = None
    status: str | None = None
    notes: str | None = None


class PromoteContactRequest(BaseModel):
    email: str


@router.get("")
async def list_prospects(
    request: Request,
    status: str = Query(default="all"),
    verification_status: str = Query(default="all"),
    discovery_mode: str = Query(default="all"),
    domain: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    items, total = await get_container(request).prospects.list_prospects(
        status=status,
        verification_status=verification_status,
        discovery_mode=discovery_mode,
        domain=domain,
        search=search,
        limit=limit,
        offset=offset,
    )
    return {"prospects": items, "total": total, "limit": limit, "offset": offset}


@router.post("")
async def create_prospect(
    body: CreateProspectRequest,
    request: Request,
    principal: Principal = Depends(require_scope("prospects:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).prospects.create_prospect(
        **body.model_dump(),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/verify-batch")
async def verify_prospects_batch(
    body: VerifyBatchRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).email_verification.verify_batch(
        prospect_ids=body.prospect_ids,
        limit=body.limit,
        force=body.force,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/verify-email")
async def verify_single_email(
    body: VerifyEmailRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    res = await get_container(request).email_verification.verify_email(
        body.email,
        force=body.force,
    )
    return res.model_dump(mode="json")


@router.post("/{prospect_id}/verify")
async def verify_prospect(
    prospect_id: int,
    request: Request,
    body: VerifyProspectRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).email_verification.verify_prospect(
        prospect_id,
        force=body.force if body else False,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{prospect_id}/promote-contact")
async def promote_prospect_contact(
    prospect_id: int,
    body: PromoteContactRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).prospects.promote_secondary_contact(
        prospect_id,
        email=body.email,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.get("/{prospect_id}/domain")
async def resolve_prospect_domain(
    prospect_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).domains.resolve_prospect_domain(prospect_id)


@router.get("/{prospect_id}")
async def get_prospect_detail(
    prospect_id: int,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).prospects.get_prospect_detail(prospect_id)


@router.patch("/{prospect_id}")
async def update_prospect(
    prospect_id: int,
    body: UpdateProspectRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    updates = body.model_dump(exclude_unset=True)
    return await get_container(request).prospects.update_prospect(
        prospect_id,
        updates,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.post("/{prospect_id}/to-contact-form")
async def send_prospect_to_contact_form_funnel(
    prospect_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).backlinks.create_contact_form_from_prospect(
        prospect_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.delete("/{prospect_id}")
async def delete_prospect(
    prospect_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, bool]:
    deleted = await get_container(request).prospects.delete_prospect(
        prospect_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return {"deleted": deleted}
