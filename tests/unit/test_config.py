"""Unit tests for OAS_ environment configuration, validation, and display name hygiene."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from oas.config import Settings


def test_env_prefix_and_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OAS_ENV", "development")
    monkeypatch.setenv("OAS_PUBLIC_BASE_URL", "http://127.0.0.1:8766/")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.env == "dev"
    assert settings.public_base_url == "http://127.0.0.1:8766"
    assert (
        settings.resolved_google_oauth_redirect_uri
        == "http://127.0.0.1:8766/api/v1/workspaces/oauth/callback"
    )


def test_prod_requires_strong_secrets_vault_and_https(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OAS_ENV", "prod")
    monkeypatch.setenv("OAS_API_KEY", "short")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]

    valid_key = "x" * 40
    fernet = Fernet.generate_key().decode("ascii")
    with pytest.raises(ValidationError, match="https://"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            env="prod",
            public_base_url="http://insecure.example.com",
            api_key=valid_key,
            agent_key=valid_key,
            dashboard_key=valid_key,
            jwt_secret=valid_key,
            vault_key=fernet,
        )

    prod = Settings(
        _env_file=None,  # type: ignore[call-arg]
        env="prod",
        public_base_url="https://oas.example.com",
        api_key=valid_key,
        agent_key=valid_key,
        dashboard_key=valid_key,
        jwt_secret=valid_key,
        vault_key=fernet,
    )
    assert prod.env == "prod"
    assert prod.resolved_google_oauth_redirect_uri == "https://oas.example.com/api/v1/workspaces/oauth/callback"


def test_display_name_rejects_injection_and_thread_spoofing() -> None:
    for bad in ("Ashanul\r\nBcc: evil@x.com", "Re: Quick Question", "Inbox (2)", "🚀 Rocket"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, owner_name=bad)  # type: ignore[call-arg]
