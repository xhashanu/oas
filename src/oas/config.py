"""Unified configuration and dynamic runtime config cache for OAS v2.0."""

from __future__ import annotations

import json
import re
import secrets
import time
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.fernet import Fernet, InvalidToken
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from oas.domain.enums import AutonomyTier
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
    auth_login_rate_limit: int = Field(default=10, ge=1, le=1000)
    auth_login_window_seconds: int = Field(default=60, ge=5, le=3600)
    trusted_proxies: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["127.0.0.1", "::1"]
    )

    # Google Workspace Internal OAuth 2.0 Web App
    google_oauth_client_id: str | None = None
    google_oauth_client_secret: SecretStr | None = None
    google_oauth_redirect_uri: str | None = None

    # Site & Owner Profile
    site_name: str = "Toolbox24"
    site_domain: str = "toolbox24.org"
    site_base_url: str = "https://toolbox24.org"
    toolbox24_admin_api_key: SecretStr | None = None
    toolbox24_db_api_url: str | None = None
    toolbox24_db_api_token: SecretStr | None = None
    toolbox24_db_api_hmac_secret: SecretStr | None = None
    onpage_daily_edit_cap: int = Field(default=20, ge=1, le=200)
    autonomy_mode: AutonomyTier | None = None
    owner_name: str = "Ashanul"
    owner_email: str = "owner@toolbox24.org"
    repo_path: Path | None = None
    github_token: SecretStr | None = None
    github_repo: str | None = None
    site_cache_prefix: str = "oas:site_cache:"

    # Telegram Bot
    telegram_bot_token: SecretStr | None = None
    telegram_admin_chat_ids: list[int] = Field(default_factory=list)
    deadman_ping_url: str | None = None

    # Search Providers (Google Custom Search) & Optional LLM Classifier
    google_cse_api_key: SecretStr | None = None
    google_cse_cx: str | None = None
    google_cse_daily_limit: int = Field(default=100, ge=1, le=10000)
    llm_api_key: SecretStr | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_fast_model: str | None = None
    llm_daily_token_budget: int = Field(default=500_000, ge=1000, le=50_000_000)
    llm_daily_usd_cap: float = Field(default=2.00, ge=0.05, le=1000.0)
    memory_embedding_provider: Literal["fastembed", "ollama", "gemini", "openai", "none"] = "fastembed"

    # Growth OS: Analytics (GA4 + GSC), Google Keyword Planner, Indexing & Workspace Sync
    ga4_property_id: str | None = None
    gsc_site_url: str | None = None
    gsc_inspect_daily_limit: int = Field(default=100, ge=1, le=2000)
    google_indexing_daily_limit: int = Field(default=200, ge=1, le=2000)
    goal_timezone: str = "Asia/Kolkata"
    google_calendar_id: str | None = None
    google_sheet_id: str | None = None
    google_ads_developer_token: SecretStr | None = None
    google_ads_customer_id: str | None = None
    google_ads_login_customer_id: str | None = None
    google_ads_api_version: str = "v21"
    google_ads_daily_limit: int = Field(default=200, ge=1, le=10000)

    # Sync Freshness Cooldowns & API Response Cache
    sync_cooldown_analytics_hours: int = Field(default=24, ge=0, le=168)
    sync_cooldown_snapshot_hours: int = Field(default=24, ge=0, le=168)
    sync_cooldown_github_hours: int = Field(default=24, ge=0, le=168)
    sync_cooldown_workspace_ops_hours: int = Field(default=24, ge=0, le=168)
    search_cache_ttl_hours: int = Field(default=24, ge=0, le=168)
    mailbox_list_cache_seconds: int = Field(default=45, ge=0, le=3600)
    gmail_msg_cache_ttl_days: int = Field(default=7, ge=1, le=90)

    # Lychee (Rust broken-link & outbound link verifier)
    lychee_bin: str = "lychee"
    lychee_cache_dir: Path = Path("./data/lychee-cache")
    lychee_max_links_per_page: int = Field(default=200, ge=10, le=1000)

    # Sellbird-style Anti-Bounce Email Verification
    reoon_api_key: SecretStr | None = None
    zerobounce_api_key: SecretStr | None = None
    emailverify_api_key: SecretStr | None = None
    verify_require_verified_to_send: bool = True
    verify_allow_risky_catchall: bool = False
    verify_allow_high_confidence_mailto_guess: bool = False
    verify_min_guess_deliverability_score: float = Field(default=0.75, ge=0.0, le=1.0)
    verify_api_min_pre_score: float = Field(default=0.35, ge=0.0, le=1.0)
    verify_smtp_control_probe: bool = False
    verify_api_daily_limit: int = Field(default=100, ge=1, le=10000)
    verify_cache_ttl_days: int = Field(default=30, ge=1, le=365)

    # Discovery Brand Mention Filtering
    brand_mention_exclude_domains: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # Claude-SEO On-Page & 5-Pillar GEO Auditing
    seo_audit_cooldown_hours: int = Field(default=24, ge=0, le=168)
    seo_audit_max_batch: int = Field(default=25, ge=1, le=100)
    site_public_dir: str = "."
    site_migrations_dir: str = "app/includes/migrations"
    pagespeed_api_key: SecretStr | None = None
    pagespeed_enabled: bool = True
    pagespeed_daily_limit: int = Field(default=100, ge=1, le=25000)
    sitemap_probe_limit: int = Field(default=50, ge=1, le=500)

    # Multi-Funnel Backlinks & Unified Browser-Use (.env LLM, Owner Live Browser)
    browser_use_enabled: bool = True
    browser_use_driver: Literal["auto", "env_llm", "human"] = "auto"
    browser_use_llm_provider: Literal[
        "auto", "gemini", "openai", "anthropic", "ollama", "browser_use"
    ] = "auto"
    browser_use_llm_model: str = ""
    browser_use_llm_api_key: SecretStr | None = None
    browser_use_llm_base_url: str | None = None
    browser_use_headless: bool = True
    browser_use_vision_enabled: bool = True
    browser_use_mode: Literal["auto", "default", "ultrafast"] = "auto"
    browser_use_judge_enabled: bool = False
    browser_use_primary_max_steps: int = Field(default=8, ge=3, le=20)
    browser_use_escalation_enabled: bool = True
    browser_use_escalation_provider: str | None = None
    browser_use_escalation_model: str | None = None
    browser_use_escalation_max_steps: int = Field(default=6, ge=2, le=12)
    browser_use_otp_enabled: bool = True
    browser_use_otp_account_label: str | None = None
    browser_use_allow_password_signup: bool = True
    browser_use_otp_initial_delay_seconds: int = Field(default=8, ge=0, le=60)
    browser_use_otp_poll_attempts: int = Field(default=6, ge=1, le=20)
    browser_use_otp_poll_interval_seconds: int = Field(default=15, ge=5, le=60)
    browser_use_non_captcha_max_retries: int = Field(default=2, ge=0, le=5)
    browser_use_session_ttl_hours: int = Field(default=72, ge=1, le=720)
    browser_use_allow_interactive_handoff: bool = True
    browser_use_max_steps: int = Field(default=20, ge=3, le=60)
    browser_use_timeout_seconds: int = Field(default=180, ge=30, le=600)
    browser_use_daily_limit: int = Field(default=0, ge=0, le=100000)
    funnel_auto_discover_enabled: bool = True
    funnel_auto_preview_enabled: bool = True
    funnel_auto_execute_approved: bool = True
    funnel_auto_approve_safe_directories: bool = False
    funnel_auto_run_logged_in_only: bool = True
    funnel_allow_public_no_login_auto: bool = True
    backlink_daily_directory_cap: int = Field(default=8, ge=1, le=50)
    brand_kit_seed_path: Path = Path("./data/brand_kit.json")
    brand_kit_assets_dir: Path = Path("./data/brand_kit/assets")
    backlink_screenshots_dir: Path = Path("./data/screenshots/backlink_actions")

    # Shared Persistent Server-Hosted Browser & Fail-Closed Proxy Relay
    shared_browser_enabled: bool = False
    shared_browser_mode: Literal["novnc_proxy", "cdp_screencast"] = "cdp_screencast"
    shared_browser_cdp_url: str = "http://127.0.0.1:9222"
    shared_browser_vnc_ws_url: str = "ws://127.0.0.1:6080/websockify"
    shared_browser_vnc_readonly_ws_url: str = "ws://127.0.0.1:6081/websockify"
    shared_browser_profile_dir: Path = Path("./data/browser_profile")
    shared_browser_human_idle_minutes: int = Field(default=15, ge=2, le=120)
    shared_browser_max_bot_tabs: int = Field(default=3, ge=1, le=5)
    shared_browser_max_human_tabs: int = Field(default=3, ge=1, le=10)
    shared_browser_tab_idle_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    shared_browser_reuse_bot_tab: bool = True
    shared_browser_auto_start_local: bool = True
    shared_browser_proxy_relay_port: int = Field(default=8888, ge=1024, le=65535)
    shared_browser_relay_control_url: str = "http://127.0.0.1:8889"
    browser_relay_token: SecretStr | None = None
    browser_relay_require_sync: bool = True
    browser_proxy_allow_local_upstream: bool = True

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
        "google_cse_api_key",
        "google_cse_cx",
        "llm_api_key",
        "llm_fast_model",
        "ga4_property_id",
        "gsc_site_url",
        "google_calendar_id",
        "google_sheet_id",
        "google_ads_developer_token",
        "google_ads_customer_id",
        "google_ads_login_customer_id",
        "reoon_api_key",
        "zerobounce_api_key",
        "emailverify_api_key",
        "pagespeed_api_key",
        "browser_use_llm_api_key",
        "browser_use_llm_base_url",
        "browser_use_escalation_provider",
        "browser_use_escalation_model",
        "browser_use_otp_account_label",
        "browser_relay_token",
        "toolbox24_db_api_url",
        "toolbox24_db_api_token",
        "toolbox24_db_api_hmac_secret",
        "autonomy_mode",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("browser_use_driver", mode="before")
    @classmethod
    def _normalize_browser_use_driver(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().lower() or "auto"
        return v

    @field_validator("browser_use_llm_provider", mode="before")
    @classmethod
    def _normalize_browser_use_provider(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().lower() or "auto"
        return v

    @field_validator("browser_use_mode", mode="before")
    @classmethod
    def _normalize_browser_use_mode(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().lower() or "auto"
        return v

    @field_validator("browser_use_llm_model", mode="before")
    @classmethod
    def _normalize_browser_use_model(cls, v: Any) -> str:
        if v is None:
            return ""
        return str(v).strip()

    @field_validator("env", mode="before")
    @classmethod
    def _normalize_env(cls, v: Any) -> Any:
        if isinstance(v, str):
            mapping = {"development": "dev", "testing": "test", "production": "prod"}
            lowered = v.strip().lower()
            return mapping.get(lowered, lowered)
        return v

    @staticmethod
    def _split_str_or_json_list(v: Any) -> list[str] | None:
        if isinstance(v, str):
            raw_s = v.strip()
            if raw_s.startswith("["):
                try:
                    parsed = json.loads(raw_s)
                    if isinstance(parsed, list):
                        return [str(item) for item in parsed]
                except json.JSONDecodeError:
                    pass
            return raw_s.split(",")
        if isinstance(v, (list, tuple, set)):
            return [str(item) for item in v]
        return None

    @field_validator("brand_mention_exclude_domains", mode="before")
    @classmethod
    def _parse_exclude_domains(cls, v: Any) -> list[str]:
        if v is None or (isinstance(v, str) and not v.strip()):
            return []
        raw_items = cls._split_str_or_json_list(v)
        if raw_items is None:
            return []
        cleaned: list[str] = []
        for item in raw_items:
            dom = item.strip().lower().removeprefix("http://").removeprefix("https://").split("/", 1)[0]
            if dom and dom not in cleaned:
                cleaned.append(dom)
        return cleaned

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _parse_trusted_proxies(cls, v: Any) -> list[str]:
        if v is None or (isinstance(v, str) and not v.strip()):
            return ["127.0.0.1", "::1"]
        raw_items = cls._split_str_or_json_list(v)
        if raw_items is None:
            return ["127.0.0.1", "::1"]
        return [item.strip() for item in raw_items if item.strip()]

    @field_validator("ga4_property_id")
    @classmethod
    def _normalize_ga4_property_id(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if cleaned.startswith("properties/"):
            cleaned = cleaned.removeprefix("properties/")
        return cleaned or None

    @field_validator("goal_timezone")
    @classmethod
    def _validate_goal_timezone(cls, v: str) -> str:
        cleaned = v.strip()
        try:
            ZoneInfo(cleaned)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Invalid IANA timezone '{v}' for OAS_GOAL_TIMEZONE") from exc
        return cleaned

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
            if self.shared_browser_enabled and (
                self.browser_relay_token is None
                or len(self.browser_relay_token.get_secret_value()) < 24
            ):
                raise ValueError(
                    "OAS_BROWSER_RELAY_TOKEN must be set (>= 24 chars) in prod when OAS_SHARED_BROWSER_ENABLED=true"
                )
        else:
            for field_name in secret_fields:
                if getattr(self, field_name) is None:
                    setattr(self, field_name, SecretStr(secrets.token_urlsafe(32)))
            if self.browser_relay_token is None:
                self.browser_relay_token = SecretStr(secrets.token_urlsafe(32))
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
