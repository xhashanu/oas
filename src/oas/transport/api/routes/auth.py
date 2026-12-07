"""Authentication routes: JWT login, single-use WS ticket issuance, and identity check."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_current_principal, require_scope

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    api_key: str


@router.post("/login")
async def login(body: LoginRequest, request: Request) -> dict[str, object]:
    container = get_container(request)
    principal = container.auth.authenticate_api_key(body.api_key)
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )
    if "admin:*" not in principal.scopes and "dashboard:read" not in principal.scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Agent keys cannot log into dashboard UI",
        )
    token, expires_in = container.auth.create_jwt(principal)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "role": principal.role,
        "scopes": sorted(principal.scopes),
    }


@router.post("/ws-ticket")
async def issue_ws_ticket(
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, object]:
    container = get_container(request)
    ticket = await container.auth.issue_ws_ticket(principal)
    return {"ticket": ticket, "expires_in": 30}


@router.get("/me")
async def whoami(principal: Principal = Depends(get_current_principal)) -> dict[str, object]:
    return {
        "sub": principal.sub,
        "role": principal.role,
        "scopes": sorted(principal.scopes),
    }
