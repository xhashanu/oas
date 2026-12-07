#!/usr/bin/env python3
"""
OAS Authentication - API Keys + JWT
"""

import os
import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Optional

from fastapi import Depends, HTTPException, status, Header
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import jwt, JWTError
from pydantic import BaseModel

from oas.config import settings


# JWT Configuration
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = 60 * 24 * 7  # 7 days


class TokenData(BaseModel):
    sub: str
    scope: str
    exp: int


security = HTTPBearer(auto_error=False)


def hash_key(key: str) -> str:
    """Hash API key for storage."""
    return hashlib.sha256(key.encode()).hexdigest()


def verify_key(provided: str, stored_hash: str) -> bool:
    """Verify provided key against stored hash."""
    return hash_key(provided) == stored_hash


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """Create JWT access token."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=JWT_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> TokenData:
    """Decode and validate JWT token."""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return TokenData(**payload)
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def verify_api_key(
    x_api_key: Optional[str] = Header(None, alias="X-OAS-API-Key"),
    authorization: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> str:
    """
    Verify API key from header or Authorization Bearer token.
    Accepts: X-OAS-API-Key header or Authorization: Bearer <key>
    """
    key = x_api_key
    if not key and authorization:
        key = authorization.credentials
    
    if not key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API key required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    # Check against master, agent, and dashboard keys
    valid_keys = [
        settings.API_KEY,
        settings.AGENT_KEY,
        settings.DASHBOARD_KEY,
    ]
    
    for valid_key in valid_keys:
        if valid_key and verify_key(key, hash_key(valid_key)):
            return key
    
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid API key",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def verify_dashboard_key(
    x_api_key: Optional[str] = Header(None, alias="X-OAS-API-Key"),
    authorization: Optional[HTTPAuthorizationCredentials] = Depends(security),
) -> str:
    """Verify dashboard-specific API key (or JWT)."""
    # First try JWT from Authorization header
    if authorization and authorization.scheme.lower() == "bearer":
        try:
            token_data = decode_token(authorization.credentials)
            if token_data.scope == "dashboard":
                return "jwt"
        except HTTPException:
            pass
    
    # Fall back to API key
    key = x_api_key
    if not key and authorization:
        key = authorization.credentials
    
    if not key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Dashboard authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    if settings.DASHBOARD_KEY and verify_key(key, hash_key(settings.DASHBOARD_KEY)):
        return key
    
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid dashboard credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def verify_agent_key(
    x_api_key: Optional[str] = Header(None, alias="X-OAS-API-Key"),
) -> str:
    """Verify agent API key (Hermes, Claude, Codex)."""
    if not x_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Agent API key required",
        )
    
    if settings.AGENT_KEY and verify_key(x_api_key, hash_key(settings.AGENT_KEY)):
        return x_api_key
    
    # Also accept master key for agents
    if settings.API_KEY and verify_key(x_api_key, hash_key(settings.API_KEY)):
        return x_api_key
    
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid agent API key",
    )


def generate_api_key() -> tuple[str, str]:
    """Generate a new API key and its hash."""
    key = f"sk-oas-{secrets.token_urlsafe(32)}"
    return key, hash_key(key)


def get_key_scope(key: str) -> str:
    """Determine the scope of an API key."""
    if settings.API_KEY and verify_key(key, hash_key(settings.API_KEY)):
        return "master"
    if settings.AGENT_KEY and verify_key(key, hash_key(settings.AGENT_KEY)):
        return "agent"
    if settings.DASHBOARD_KEY and verify_key(key, hash_key(settings.DASHBOARD_KEY)):
        return "dashboard"
    return "unknown"