#!/usr/bin/env python3
"""
OAS Configuration - Pydantic Settings
"""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )
    
    # Environment
    ENV: str = "production"
    LOG_LEVEL: str = "INFO"
    
    # Paths
    BASE_DIR: Path = Path("/home/hermes/toolbox24-ops/outreach-agent-os")
    OPS_DIR: Path = Path("/home/hermes/toolbox24-ops")
    
    # Database
    SQLITE_PATH: Path = Path("/home/hermes/toolbox24-ops/outreach.db")
    MARIADB_HOST: str = "localhost"
    MARIADB_PORT: int = 3306
    MARIADB_DATABASE: str = "tool"
    MARIADB_USER: str = "toolbox24"
    MARIADB_PASSWORD: str = "toolbox24_secure_pass"
    
    # Redis
    REDIS_URL: str = "redis://localhost:6379/1"
    
    # Network
    DASHBOARD_PORT: int = 8766
    MCP_HTTP_PORT: int = 8765
    MCP_SSE_PATH: str = "/mcp/sse"
    
    # Auth
    JWT_SECRET: str = Field(default="", min_length=32)
    API_KEY: str = Field(default="", min_length=32)
    AGENT_KEY: str = Field(default="", min_length=32)
    DASHBOARD_KEY: str = Field(default="", min_length=32)
    
    # Telegram
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = "7034128861"
    TELEGRAM_ALLOWED_USERS: str = "7034128861"
    
    # Email (Phase 2)
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SENDER_DOMAINS: str = "toolbox24.me"
    PRIMARY_DOMAIN: str = "toolbox24.org"
    
    # GitHub
    GITHUB_TOKEN: str = ""
    GITHUB_REPO: str = "xhashanu/toolbox24"
    
    # Monitoring
    SENTRY_DSN: str = ""
    
    # Guardrails (can be overridden via dashboard)
    TIER1_MAX_DRAFTS_PER_DAY: int = 10
    TIER1_MAX_PAGES_PER_PR: int = 250
    TIER1_WARMUP_WEEK1_CAP: int = 5
    TIER1_WARMUP_WEEK2_CAP: int = 10
    TIER1_WARMUP_WEEK3_CAP: int = 25
    TIER1_DOMAIN_DEDUP_DAYS: int = 90
    TIER1_REQUIRE_APPROVAL_FOR_SEND: bool = True
    
    TIER2_MAX_DRAFTS_PER_DAY: int = 50
    TIER2_MAX_PAGES_PER_PR: int = 5000
    TIER2_MAX_OUTREACH_PER_DAY: int = 30
    TIER2_REQUIRE_APPROVAL_FOR_DEPLOY: bool = True
    
    @property
    def sender_domains_list(self) -> list[str]:
        return [d.strip() for d in self.SENDER_DOMAINS.split(",") if d.strip()]
    
    @property
    def telegram_allowed_users_list(self) -> list[int]:
        return [int(u.strip()) for u in self.TELEGRAM_ALLOWED_USERS.split(",") if u.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()