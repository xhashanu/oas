"""Saved Profiles and Portal Credentials Vault REST endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from oas.domain.enums import CredentialAuthMethod, CredentialVerificationStatus
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(prefix="/credentials", tags=["credentials"])


class CreateCredentialRequest(BaseModel):
    platform_name: str = Field(min_length=1, max_length=120)
    portal_url: str = Field(min_length=1, max_length=2048)
    login_email: str = Field(min_length=3, max_length=320)
    domain: str | None = Field(default=None, max_length=255)
    login_url: str | None = Field(default=None, max_length=2048)
    profile_url: str | None = Field(default=None, max_length=2048)
    auth_method: str = CredentialAuthMethod.EMAIL_OTP.value
    username: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=512)
    recovery_notes: str | None = Field(default=None, max_length=2000)
    notes: str | None = Field(default=None, max_length=2000)
    verification_status: str = CredentialVerificationStatus.UNVERIFIED.value
    login_verified: bool = False


class UpdateCredentialRequest(BaseModel):
    platform_name: str | None = Field(default=None, max_length=120)
    portal_url: str | None = Field(default=None, max_length=2048)
    login_url: str | None = Field(default=None, max_length=2048)
    profile_url: str | None = Field(default=None, max_length=2048)
    auth_method: str | None = None
    login_email: str | None = Field(default=None, max_length=320)
    username: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=512)
    recovery_notes: str | None = Field(default=None, max_length=2000)
    verification_status: str | None = None
    notes: str | None = Field(default=None, max_length=2000)


class VerifyCredentialRequest(BaseModel):
    login_verified: bool | None = None
    profile_url_verified: bool | None = None
    backlink_verified: bool | None = None
    verified_rel: str | None = None
    notes: str | None = Field(default=None, max_length=2000)
    run_live_link_check: bool = False


@router.get("")
async def list_credentials(
    request: Request,
    verification_status: str = Query(default="all"),
    target_domain_id: int | None = Query(default=None),
    domain: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=300),
    offset: int = Query(default=0, ge=0),
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).credentials.list_credentials(
        verification_status=verification_status,
        target_domain_id=target_domain_id,
        domain=domain,
        search=search,
        limit=limit,
        offset=offset,
    )


@router.post("")
async def create_credential(
    body: CreateCredentialRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).credentials.create_credential(
        **body.model_dump(),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.patch("/{cred_id}")
async def update_credential(
    cred_id: int,
    body: UpdateCredentialRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    return await get_container(request).credentials.update_credential(
        cred_id,
        body.model_dump(exclude_unset=True),
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )


@router.delete("/{cred_id}")
async def delete_credential(
    cred_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, bool]:
    deleted = await get_container(request).credentials.delete_credential(
        cred_id,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return {"deleted": deleted}


@router.post("/{cred_id}/reveal")
async def reveal_credential(
    cred_id: int,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> JSONResponse:
    """Owner/dashboard-only on-demand secret decryption with strict no-store caching."""
    data = await get_container(request).credentials.reveal_credential(
        cred_id,
        actor_id=principal.sub,
        actor_scopes=principal.scopes,
        correlation_id=corr_id,
    )
    return JSONResponse(content=data, headers={"Cache-Control": "no-store"})


@router.post("/{cred_id}/verify")
async def verify_credential(
    cred_id: int,
    request: Request,
    body: VerifyCredentialRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    payload = body or VerifyCredentialRequest()
    return await get_container(request).credentials.verify_credential(
        cred_id,
        login_verified=payload.login_verified,
        profile_url_verified=payload.profile_url_verified,
        backlink_verified=payload.backlink_verified,
        verified_rel=payload.verified_rel,
        notes=payload.notes,
        run_live_link_check=payload.run_live_link_check,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
