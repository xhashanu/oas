"""Unit tests for encrypted browser session persistence, scrubbed env, and CAPTCHA non-retry bounds."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import SecretStr

from oas.config import Settings
from oas.container import ServiceContainer
from oas.db.models import utcnow
from oas.domain.enums import BacklinkActionStatus, BacklinkActionType, BacklinkFunnel
from oas.domain.errors import PolicyDeniedError
from oas.infra.browser_use_adapter import BrowserUseAdapter, build_scrubbed_subprocess_env


def test_build_scrubbed_subprocess_env_contains_zero_oas_secrets() -> None:
    fake_env = {
        "PATH": os.environ.get("PATH", ""),
        "OAS_VAULT_KEY": "super-secret-vault-key",
        "OAS_API_KEY": "super-secret-api-key",
        "OAS_GOOGLE_OAUTH_CLIENT_SECRET": "oauth-secret",
        "GOOGLE_API_KEY": "should-not-leak-directly",
    }
    scrubbed = build_scrubbed_subprocess_env(
        provider="gemini",
        llm_api_key="scoped-gemini-key",
        source_env=fake_env,
    )
    assert not any(k.startswith("OAS_") for k in scrubbed)
    assert scrubbed["BROWSER_USE_AUTO_LOGIN"] == "false"
    assert scrubbed["GOOGLE_API_KEY"] == "scoped-gemini-key"


async def test_adapter_transfers_storage_state_via_temp_files_only(
    migrated_settings: Settings,
    tmp_path: Path,
) -> None:
    migrated_settings.backlink_screenshots_dir = tmp_path / "shots"
    migrated_settings.browser_use_llm_api_key = SecretStr("test-gemini-key")
    adapter = BrowserUseAdapter(settings=migrated_settings)

    captured_specs: list[dict[str, object]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            spec = json.loads((input or b"{}").decode("utf-8"))
            captured_specs.append(spec)
            assert Path(str(spec["state_in_path"])).read_text(encoding="utf-8") == '{"cookies":[{"name":"sid"}]}'
            Path(str(spec["state_out_path"])).write_text('{"cookies":[{"name":"sid2"}]}', encoding="utf-8")
            stdout_payload = json.dumps(
                {
                    "available": True,
                    "success": True,
                    "submitted": True,
                    "needs_human_action": False,
                    "steps_taken": 2,
                    "cost_usd": 0.0,
                }
            )
            return stdout_payload.encode("utf-8"), b""

    with (
        patch.object(BrowserUseAdapter, "is_available", return_value=True),
        patch.object(BrowserUseAdapter, "is_agent_available", return_value=True),
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
        patch("asyncio.create_subprocess_exec", return_value=_FakeProc()),
    ):
        res = await adapter.run_task(
            action_id=99,
            target_url="https://futurepedia.io/submit",
            task_prompt="Submit form",
            dry_run=False,
            mode="agent",
            llm_provider="gemini",
            storage_state_json='{"cookies":[{"name":"sid"}]}',
            otp_broker_url="http://127.0.0.1:50001/internal/otp/poll",
            otp_bearer_token="tok-123",
        )

    assert res.submitted is True
    assert res.storage_state_json == '{"cookies":[{"name":"sid2"}]}'
    assert captured_specs
    # Temp directory cleaned up after _invoke_runner returns
    assert not Path(str(captured_specs[0]["state_in_path"])).exists()
    assert not Path(str(captured_specs[0]["state_out_path"])).exists()


async def test_encrypted_domain_session_and_owner_only_credentials(
    container: ServiceContainer,
) -> None:
    async with container.uow_factory() as uow:
        action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://futurepedia.io/submit",
            canonical_url_key="futurepedia.io/submit",
            target_domain="futurepedia.io",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
        )
        await uow.commit()

    await container.backlinks._save_domain_session(
        target_domain="futurepedia.io",
        workspace_account_id=None,
        ttl_hours=24,
        storage_state_json='{"cookies":[{"name":"auth","value":"secret"}]}',
        portal_username="support@toolbox24.org",
        portal_password="generated-password-xyz",
    )

    state, user, pwd = await container.backlinks._load_domain_session(
        target_domain="futurepedia.io",
        workspace_account_id=None,
    )
    assert state == '{"cookies":[{"name":"auth","value":"secret"}]}'
    assert user == "support@toolbox24.org"
    assert pwd == "generated-password-xyz"

    # Agent principal cannot reveal portal credentials
    with pytest.raises(PolicyDeniedError):
        await container.backlinks.reveal_portal_credentials(
            int(action["id"]),
            actor_id="agent:mcp",
            actor_scopes={"agent:mcp"},
            correlation_id="test",
        )

    revealed = await container.backlinks.reveal_portal_credentials(
        int(action["id"]),
        actor_id="dashboard:owner",
        actor_scopes={"dashboard:read", "dashboard:write", "outreach:approve"},
        correlation_id="test",
    )
    assert revealed["password"] == "generated-password-xyz"

    # Expired storage_state is ignored
    async with container.uow_factory() as uow:
        await uow.backlink_sessions.upsert_session(
            target_domain="futurepedia.io",
            workspace_account_id=None,
            expires_at=utcnow() - timedelta(hours=1),
        )
        await uow.commit()

    expired_state, _, _ = await container.backlinks._load_domain_session(
        target_domain="futurepedia.io",
        workspace_account_id=None,
    )
    assert expired_state is None


def test_runner_has_zero_playwright_and_strict_otp_guide() -> None:
    import ast
    import inspect

    from oas.infra import _browser_use_runner, browser_use_adapter

    for mod in (_browser_use_runner, browser_use_adapter):
        src = inspect.getsource(mod)
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any("playwright" in alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert "playwright" not in (node.module or "")
        assert "playwright_form" not in src
        assert "playwright_direct" not in src

    guide = _browser_use_runner._build_strict_browser_guide(
        otp_enabled=True,
        otp_email="support@toolbox24.org",
        has_portal_password=True,
        dry_run=False,
    )
    assert "fetch_workspace_verification_otp" in guide
    assert "support@toolbox24.org" in guide
    assert "ZERO SPURIOUS HANDOFFS" in guide
    assert "captcha_detected=true" in guide
    assert "STOP_OFF_DOMAIN_VERIFY_URL" in guide
