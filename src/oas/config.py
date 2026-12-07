"""Unified configuration and dynamic runtime config cache for OAS v2.0."""

from __future__ import annotations

import re
import secrets
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from cryptography.fernet import Fernet, InvalidToken
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from oas.domain.models import RuntimeConfig as RuntimeConfig

_THREAD_SPOOF_RE = re.compile(r"(?:^|\b)(?:re|fwd?)\s*:|\(\d+\)|\[\d+\s*unread\]", re.IGNORECASE)


def validate_display_name(value: str) -> str:
    """Validate an email display name per RFC 5322 sender hygiene rules."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Display name must not be empty")
    if len(cleaned) > 78:
        raise ValueError("Display name exceeds 78 characters")
    for ch in cleaned:
        code = ord(ch)
        if code < 32 or code == 127:
            raise ValueError("Display name must not contain control characters or newlines")
        if code > 0xFFFF:
            raise ValueError("Display name must not contain supplementary plane emojis")
    if _THREAD_SPOOF_RE.search(cleaned):
        raise ValueError("Display name must not contain deceptive thread or unread indicators")
    return cleaned


class Settings(BaseSettings):
    """Static startup configuration loaded from OAS_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="OAS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"

    # Public URLs & Unsubscribe
    public_base_url: str = "http://127.0.0.1:8766"
    unsubscribe_email: str | None = None

    # Databases & Redis
    database_url: str = "sqlite+aiosqlite:///./data/oas.db"
    redis_url: str | None = None
    prod_db_url: str | None = None
    catalog_json_path: Path | None = None

    # Network & CORS
    api_host: str = "127.0.0.1"
    api_port: int = 8766
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8765
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://127.0.0.1:8766", "http://localhost:8766"]
    )

    # Auth & Vault Secrets
    api_key: SecretStr | None = None
    agent_key: SecretStr | None = None
    dashboard_key: SecretStr | None = None
    jwt_secret: SecretStr | None = None
    jwt_ttl_seconds: int = 3600
    vault_key: SecretStr | None = None

    # Google Workspace Internal OAuth 2.0 Web App
    google_oauth_client_id: str | None = None
    google_oauth_client_secret: SecretStr | None = None
    google_oauth_redirect_uri: str | None = None

    # Site & Owner Profile
    site_name: str = "Toolbox24"
    site_domain: str = "toolbox24.org"
    site_base_url: str = "https://toolbox24.org"
    owner_name: str = "Ashanul"
    owner_email: str = "owner@toolbox24.org"
    repo_path: Path | None = None
    github_token: SecretStr | None = None
    github_repo: str | None = None
    site_cache_prefix: str = "oas:site_cache:"

    # Telegram Bot
    telegram_bot_token: SecretStr | None = None
    telegram_admin_chat_ids: list[int] = Field(default_factory=list)

    # Search Providers & Optional LLM Classifier
    serper_api_key: SecretStr | None = None
    serpapi_key: SecretStr | None = None
    brave_api_key: SecretStr | None = None
    google_cse_api_key: SecretStr | None = None
    google_cse_cx: str | None = None
    google_cse_daily_limit: int = Field(default=100, ge=1, le=10000)
    llm_api_key: SecretStr | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"

    @field_validator(
        "unsubscribe_email",
        "redis_url",
        "prod_db_url",
        "catalog_json_path",
        "api_key",
        "agent_key",
        "dashboard_key",
        "jwt_secret",
        "vault_key",
        "google_oauth_client_id",
        "google_oauth_client_secret",
        "google_oauth_redirect_uri",
        "repo_path",
        "github_token",
        "github_repo",
        "telegram_bot_token",
        "serper_api_key",
        "serpapi_key",
        "brave_api_key",
        "google_cse_api_key",
        "google_cse_cx",
        "llm_api_key",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("env", mode="before")
    @classmethod
    def _normalize_env(cls, v: Any) -> Any:
        if isinstance(v, str):
            mapping = {"development": "dev", "testing": "test", "production": "prod"}
            lowered = v.strip().lower()
            return mapping.get(lowered, lowered)
        return v

    @field_validator("owner_name")
    @classmethod
    def _validate_owner_name(cls, v: str) -> str:
        return validate_display_name(v)

    @field_validator("public_base_url", "site_base_url")
    @classmethod
    def _normalize_base_url(cls, v: str) -> str:
        cleaned = v.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        return cleaned

    @model_validator(mode="after")
    def _validate_environment_secrets(self) -> Settings:
        secret_fields = ("api_key", "agent_key", "dashboard_key", "jwt_secret")
        if self.env == "prod":
            for field_name in secret_fields:
                val = getattr(self, field_name)
                if val is None or len(val.get_secret_value()) < 32:
                    raise ValueError(
                        f"OAS_{field_name.upper()} must be set and >= 32 chars in prod"
                    )
            if self.vault_key is None or not self.vault_key.get_secret_value().strip():
                raise ValueError("OAS_VAULT_KEY must be set in prod")
            self._validate_fernet_keys(self.vault_key.get_secret_value())
            if not self.public_base_url.startswith("https://"):
                raise ValueError(
                    "OAS_PUBLIC_BASE_URL must use https:// in prod for RFC 8058 unsubscribe"
                )
        else:
            for field_name in secret_fields:
                if getattr(self, field_name) is None:
                    setattr(self, field_name, SecretStr(secrets.token_urlsafe(32)))
            if self.vault_key is None or not self.vault_key.get_secret_value().strip():
                self.vault_key = SecretStr(Fernet.generate_key().decode("ascii"))
            else:
                self._validate_fernet_keys(self.vault_key.get_secret_value())
        return self

    @staticmethod
    def _validate_fernet_keys(raw_keys: str) -> None:
        keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
        if not keys:
            raise ValueError("OAS_VAULT_KEY must contain at least one Fernet key")
        for key in keys:
            try:
                Fernet(key.encode("ascii"))
            except (ValueError, TypeError, InvalidToken) as exc:
                raise ValueError(f"Invalid Fernet key in OAS_VAULT_KEY: {exc}") from exc

    @property
    def resolved_google_oauth_redirect_uri(self) -> str:
        """Return configured OAuth callback URI or derive from public_base_url."""
        if self.google_oauth_redirect_uri:
            return self.google_oauth_redirect_uri.strip()
        return f"{self.public_base_url.rstrip('/')}/api/v1/workspaces/oauth/callback"

    @property
    def vault_keys_list(self) -> list[bytes]:
        """Return ordered Fernet keys for MultiFernet (primary key first)."""
        assert self.vault_key is not None
        return [
            k.strip().encode("ascii")
            for k in self.vault_key.get_secret_value().split(",")
            if k.strip()
        ]


class DynamicConfigStore:
    """Short-TTL in-process cache for DB-backed RuntimeConfig with explicit invalidation."""

    def __init__(self, ttl_seconds: float = 5.0) -> None:
        self._ttl = ttl_seconds
        self._cached: RuntimeConfig | None = None
        self._expires_at: float = 0.0

    def get_cached(self) -> RuntimeConfig | None:
        """Return cached RuntimeConfig if within TTL, else None."""
        if self._cached is not None and time.monotonic() < self._expires_at:
            return self._cached
        return None

    def set_cached(self, cfg: RuntimeConfig) -> None:
        """Populate cached RuntimeConfig and refresh TTL."""
        self._cached = cfg
        self._expires_at = time.monotonic() + self._ttl

    def invalidate(self) -> None:
        """Invalidate cached RuntimeConfig immediately (e.g., on Redis oas:config event)."""
        self._cached = None
        self._expires_at = 0.0

    @staticmethod
    def defaults_dict() -> dict[str, Any]:
        """Return default key-value map for initial system_config seeding."""
        cfg = RuntimeConfig()
        return cfg.model_dump(mode="json", exclude={"version"})


@lru_cache
def get_settings() -> Settings:
    """Return cached application Settings singleton."""
    return Settings()


def reset_settings_cache() -> None:
    """Clear cached Settings singleton (primarily for tests)."""
    get_settings.cache_clear()
