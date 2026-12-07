"""FastAPI dependency injection and RBAC scope guards."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from oas.container import ServiceContainer
from oas.services.auth_service import AuthService, Principal

_bearer = HTTPBearer(auto_error=False)


def get_container(request: Request) -> ServiceContainer:
    container: ServiceContainer = request.app.state.container
    return container


def get_correlation_id(request: Request) -> str:
    return str(getattr(request.state, "correlation_id", "unknown"))


async def get_current_principal(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-OAS-API-Key"),
    x_alt_api_key: str | None = Header(default=None, alias="X-API-Key"),
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    """Authenticate caller via HS256 JWT Bearer token or constant-time API key."""
    container = get_container(request)
    auth = container.auth

    if bearer and bearer.scheme.lower() == "bearer":
        principal = auth.decode_jwt(bearer.credentials)
        if principal is not None:
            return principal
        # Also allow direct API key as Bearer for API/automation clients
        key_principal = auth.authenticate_api_key(bearer.credentials)
        if key_principal is not None:
            return key_principal

    raw_key = x_api_key or x_alt_api_key
    if raw_key:
        key_principal = auth.authenticate_api_key(raw_key)
        if key_principal is not None:
            return key_principal

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Valid JWT or API key required",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_scope(
    scope: str,
) -> Callable[[Principal], Coroutine[Any, Any, Principal]]:
    """Dependency factory enforcing RBAC scope on an endpoint."""

    async def _dependency(principal: Principal = Depends(get_current_principal)) -> Principal:
        AuthService.require_scope(principal, scope)
        return principal

    return _dependency
