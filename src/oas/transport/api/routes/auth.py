"""Authentication routes: JWT login, single-use WS ticket issuance, and identity check."""

from __future__ import annotations

import ipaddress

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from oas.observability import AUTH_RATE_LIMIT_DENIALS_TOTAL
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_current_principal, require_scope

router = APIRouter(prefix="/auth", tags=["auth"])


def _ip_in_trusted_proxies(raw_ip: str, trusted_proxies: list[str]) -> bool:
    clean = raw_ip.strip()
    if not clean:
        return False
    if clean in trusted_proxies:
        return True
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return False
    for entry in trusted_proxies:
        tok = entry.strip()
        if not tok:
            continue
        try:
            if "/" in tok:
                if addr in ipaddress.ip_network(tok, strict=False):
                    return True
            elif addr == ipaddress.ip_address(tok):
                return True
        except ValueError:
            continue
    return False


def _resolve_client_ip(request: Request, trusted_proxies: list[str]) -> str:
    """Resolve client IP honoring CF-Connecting-IP / X-Forwarded-For only from trusted proxies."""
    peer_ip = request.client.host if request.client and request.client.host else "unknown"
    if not _ip_in_trusted_proxies(peer_ip, trusted_proxies):
        return peer_ip

    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        try:
            ipaddress.ip_address(cf_ip)
            return cf_ip
        except ValueError:
            pass

    xff = request.headers.get("x-forwarded-for") or ""
    if xff:
        hops = [h.strip() for h in xff.split(",") if h.strip()]
        for hop in reversed(hops):
            try:
                ipaddress.ip_address(hop)
            except ValueError:
                continue
            if not _ip_in_trusted_proxies(hop, trusted_proxies):
                return hop
        if hops:
            return hops[0]

    return peer_ip


class LoginRequest(BaseModel):
    api_key: str


@router.post("/login")
async def login(body: LoginRequest, request: Request) -> dict[str, object]:
    container = get_container(request)
    client_ip = _resolve_client_ip(request, container.settings.trusted_proxies)
    allowed = await container.bus.allow_rate_limit(
        f"oas:auth:login:{client_ip}",
        limit=container.settings.auth_login_rate_limit,
        window_seconds=container.settings.auth_login_window_seconds,
    )
    if not allowed:
        AUTH_RATE_LIMIT_DENIALS_TOTAL.labels(route="/auth/login").inc()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts; please try again later",
            headers={"Retry-After": str(container.settings.auth_login_window_seconds)},
        )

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
