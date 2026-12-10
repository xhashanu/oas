"""Pytest fixtures providing isolated WAL SQLite DBs migrated via Alembic and wired containers."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from cryptography.fernet import Fernet

from oas.config import Settings, reset_settings_cache
from oas.container import ServiceContainer, build_container

_BASELINE_OAS_ENV: dict[str, str] = {
    k: v for k, v in os.environ.items() if k.startswith("OAS_")
}


@pytest.fixture(autouse=True)
def _isolate_oas_env() -> Iterator[None]:
    """Prevent third-party vendor imports (e.g. browser_use.load_env) from leaking host .env across tests."""
    for key in [k for k in os.environ if k.startswith("OAS_")]:
        if key not in _BASELINE_OAS_ENV:
            os.environ.pop(key, None)
    for key, val in _BASELINE_OAS_ENV.items():
        os.environ[key] = val
    reset_settings_cache()
    try:
        yield
    finally:
        for key in [k for k in os.environ if k.startswith("OAS_")]:
            if key not in _BASELINE_OAS_ENV:
                os.environ.pop(key, None)
        for key, val in _BASELINE_OAS_ENV.items():
            os.environ[key] = val
        reset_settings_cache()


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Create isolated test Settings backed by a temporary WAL SQLite database."""
    reset_settings_cache()
    db_file = tmp_path / "oas_test.db"
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        env="test",
        public_base_url="https://oas.example.org",
        database_url=f"sqlite+aiosqlite:///{db_file.as_posix()}",
        redis_url=None,
        prod_db_url=None,
        catalog_json_path=None,
        api_key="sk-oas-master-" + ("a" * 32),
        agent_key="sk-oas-agent-" + ("b" * 32),
        dashboard_key="sk-oas-dash-" + ("c" * 32),
        jwt_secret="j" * 48,
        vault_key=Fernet.generate_key().decode("ascii"),
        google_oauth_client_id="test-client-id.apps.googleusercontent.com",
        google_oauth_client_secret="test-client-secret-value-123456",
        site_name="Toolbox24",
        site_domain="toolbox24.org",
        site_base_url="https://toolbox24.org",
        owner_name="Ashanul",
        owner_email="owner@toolbox24.org",
        telegram_admin_chat_ids=[7034128861],
    )


@pytest.fixture
def migrated_settings(test_settings: Settings) -> Settings:
    """Run Alembic upgrade head against temporary SQLite database."""
    repo_root = Path(__file__).resolve().parents[1]
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", test_settings.database_url)
    command.upgrade(cfg, "head")
    return test_settings


@pytest.fixture
async def container(migrated_settings: Settings) -> AsyncIterator[ServiceContainer]:
    """Provide wired ServiceContainer closed cleanly after each test."""
    c = build_container(migrated_settings)
    try:
        yield c
    finally:
        await c.close()
