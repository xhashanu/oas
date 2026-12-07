"""Authentication, RBAC scopes, JWT issuance, and WebSocket ticket management."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from pydantic import BaseModel

from oas.config import Settings
from oas.domain.errors import PolicyDeniedError
from oas.infra.redis_client import EventBusClient

JWT_ALGORITHM = "HS256"

ROLE_SCOPES: dict[str, frozenset[str]] = {
    "master": frozenset(
        {
            "admin:*",
            "dashboard:read",
            "dashboard:write",
            "outreach:approve",
            "agent:mcp",
            "prospects:write",
            "drafts:create",
            "jobs:enqueue",
        }
    ),
    "dashboard": frozenset({"dashboard:read", "dashboard:write", "outreach:approve"}),
    "agent": frozenset({"agent:mcp", "prospects:write", "drafts:create", "jobs:enqueue"}),
}


class Principal(BaseModel):
    """Authenticated caller identity and granted scopes."""

    sub: str
    role: str
    scopes: set[str]


def _constant_time_equal(provided: str, expected: str) -> bool:
    provided_digest = hashlib.sha256(provided.encode("utf-8")).digest()
    expected_digest = hashlib.sha256(expected.encode("utf-8")).digest()
    return hmac.compare_digest(provided_digest, expected_digest)


class AuthService:
    """Validate API keys, issue scoped JWTs, and mint single-use WebSocket tickets."""

    def __init__(self, settings: Settings, bus: EventBusClient) -> None:
        self._settings = settings
        self._bus = bus

    def authenticate_api_key(self, raw_key: str) -> Principal | None:
        """Verify an API key in constant time and return Principal if valid."""
        if not raw_key:
            return None
        candidates: list[tuple[str, str | None]] = [
            ("master", self._settings.api_key.get_secret_value() if self._settings.api_key else None),
            (
                "dashboard",
                self._settings.dashboard_key.get_secret_value()
                if self._settings.dashboard_key
                else None,
            ),
            (
                "agent",
                self._settings.agent_key.get_secret_value() if self._settings.agent_key else None,
            ),
        ]
        for role, expected in candidates:
            if expected and _constant_time_equal(raw_key, expected):
                return Principal(sub=f"key:{role}", role=role, scopes=set(ROLE_SCOPES[role]))
        return None

    def create_jwt(self, principal: Principal) -> tuple[str, int]:
        """Issue a short-lived HS256 JWT token for dashboard sessions."""
        assert self._settings.jwt_secret is not None
        ttl = self._settings.jwt_ttl_seconds
        now = datetime.now(UTC)
        payload: dict[str, Any] = {
            "sub": principal.sub,
            "role": principal.role,
            "scopes": sorted(principal.scopes),
            "jti": secrets.token_urlsafe(12),
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=ttl)).timestamp()),
        }
        token = jwt.encode(
            payload,
            self._settings.jwt_secret.get_secret_value(),
            algorithm=JWT_ALGORITHM,
        )
        return token, ttl

    def decode_jwt(self, token: str) -> Principal | None:
        """Decode and validate a JWT with explicit HS256 algorithm allowlist."""
        assert self._settings.jwt_secret is not None
        try:
            payload = jwt.decode(
                token,
                self._settings.jwt_secret.get_secret_value(),
                algorithms=[JWT_ALGORITHM],
            )
            return Principal(
                sub=str(payload["sub"]),
                role=str(payload["role"]),
                scopes={str(s) for s in payload.get("scopes", [])},
            )
        except (jwt.PyJWTError, KeyError, TypeError):
            return None

    @staticmethod
    def require_scope(principal: Principal, required_scope: str) -> None:
        """Raise PolicyDeniedError if principal lacks required_scope or admin:*."""
        if "admin:*" in principal.scopes or required_scope in principal.scopes:
            return
        raise PolicyDeniedError(
            code="INSUFFICIENT_SCOPE",
            reason=f"Caller role '{principal.role}' lacks scope '{required_scope}'",
            status_code=403,
        )

    async def issue_ws_ticket(self, principal: Principal) -> str:
        """Create a single-use 30s WebSocket handshake ticket."""
        ticket = secrets.token_urlsafe(24)
        await self._bus.store_one_time_ticket(
            ticket,
            {"sub": principal.sub, "role": principal.role, "scopes": sorted(principal.scopes)},
            ttl_seconds=30,
        )
        return ticket

    async def consume_ws_ticket(self, ticket: str) -> Principal | None:
        """Consume a single-use WebSocket ticket; returns None if invalid or expired."""
        if not ticket:
            return None
        payload = await self._bus.consume_one_time_ticket(ticket)
        if payload is None:
            return None
        return Principal(
            sub=str(payload["sub"]),
            role=str(payload["role"]),
            scopes={str(s) for s in payload.get("scopes", [])},
        )
