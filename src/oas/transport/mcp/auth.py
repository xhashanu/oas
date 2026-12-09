"""ASGI Bearer / API-key authentication middleware for MCP HTTP and SSE transports."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable

from starlette.types import ASGIApp, Receive, Scope, Send

from oas.services.auth_service import AuthService, Principal


class MCPAuthMiddleware:
    """Enforces OAS_AGENT_KEY or OAS_API_KEY on every HTTP/SSE MCP request."""

    def __init__(
        self,
        app: ASGIApp,
        auth_service: AuthService,
        on_authenticated: Callable[[Principal], Awaitable[None]] | None = None,
    ) -> None:
        self._app = app
        self._auth = auth_service
        self._on_authenticated = on_authenticated

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        token: str | None = None
        auth_hdr = headers.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            token = auth_hdr[7:].strip()
        if not token:
            token = headers.get("x-oas-api-key") or headers.get("x-api-key")

        principal: Principal | None = self._auth.authenticate_api_key(token or "")
        if principal is None or (
            "admin:*" not in principal.scopes and "agent:mcp" not in principal.scopes
        ):
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "error": {"code": -32001, "message": "Unauthorized MCP client"},
                }
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"www-authenticate", b"Bearer"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        scope["oas_principal"] = principal
        if self._on_authenticated is not None:
            await self._on_authenticated(principal)
        await self._app(scope, receive, send)
