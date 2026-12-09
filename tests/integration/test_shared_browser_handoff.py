"""Integration tests for Shared Persistent Browser take-control -> save-to-vault -> bot handoff."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.domain.enums import BacklinkActionStatus, BacklinkActionType, BacklinkFunnel
from oas.infra.browser_use_adapter import BrowserActionResult, BrowserUseAdapter
from oas.infra.http_safe import resolve_and_validate_host as real_resolve_and_validate_host
from oas.runtime.worker import WorkerRuntime
from oas.transport.api.app import create_app


async def test_shared_browser_take_control_vault_save_and_bot_handoff(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    migrated_settings.shared_browser_enabled = True
    migrated_settings.shared_browser_auto_start_local = False
    migrated_settings.browser_use_enabled = True
    migrated_settings.llm_api_key = migrated_settings.api_key  # type: ignore[assignment]
    app = create_app(migrated_settings, container=container)

    async with container.uow_factory() as uow:
        action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://alternativeto.net/add-app/",
            canonical_url_key="alternativeto.net/add-app",
            target_domain="alternativeto.net",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
        )
        action_id = int(action["id"])

    fake_tabs = [
        {
            "id": "tab-1",
            "title": "AlternativeTo Login",
            "url": "https://alternativeto.net/add-app/",
            "ws_url": "ws://127.0.0.1:9222/devtools/page/tab-1",
        }
    ]

    async def _fake_resolve(host: str, port: int) -> str:
        if host == "alternativeto.net":
            return "93.184.216.34"
        return await real_resolve_and_validate_host(host, port)

    run_calls: list[dict[str, object]] = []

    async def _fake_run_task(**kwargs: object) -> BrowserActionResult:
        run_calls.append(kwargs)
        return BrowserActionResult(
            available=True,
            success=True,
            submitted=True,
            extracted_url="https://alternativeto.net/software/toolbox24/",
            summary="Submitted using shared persistent profile",
            steps_taken=3,
        )

    with (
        patch("oas.infra.http_safe.resolve_and_validate_host", side_effect=_fake_resolve),
        patch.object(
            container.shared_browser.manager,
            "ensure_running",
            new=AsyncMock(return_value={"Browser": "Chrome/132.0"}),
        ),
        patch.object(
            container.shared_browser.manager,
            "probe_relay_health",
            new=AsyncMock(return_value={"ok": True, "configured": True, "mode": "direct"}),
        ),
        patch.object(container.shared_browser.manager, "list_tabs", new=AsyncMock(return_value=fake_tabs)),
        patch.object(container.shared_browser.manager, "activate_tab", new=AsyncMock(return_value={"activated": True})),
        patch.object(
            container.shared_browser.manager,
            "navigate",
            new=AsyncMock(return_value={"tab_id": "tab-1", "url": "https://alternativeto.net/add-app/"}),
        ),
        patch.object(
            container.shared_browser.manager,
            "export_domain_cookies",
            new=AsyncMock(return_value='{"cookies":[{"name":"session","value":"abc","domain":"alternativeto.net"}]}'),
        ),
        patch.object(BrowserUseAdapter, "is_available", return_value=True),
        patch.object(BrowserUseAdapter, "run_task", side_effect=_fake_run_task),
    ):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://oas.example.org",
        ) as client:
            login = await client.post(
                "/api/v1/auth/login",
                json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
            )
            assert login.status_code == 200
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # 1. Owner claims control at directory URL
            tc = await client.post(
                "/api/v1/browser/take-control",
                headers=headers,
                json={"url": "https://alternativeto.net/add-app/", "action_id": action_id},
            )
            assert tc.status_code == 200
            assert tc.json()["lease"]["lease_state"] == "human_control"

            # 2. Owner saves verified login into Vault
            vault_res = await client.post(
                "/api/v1/browser/save-to-vault",
                headers=headers,
                json={
                    "platform_name": "AlternativeTo",
                    "login_email": "owner@toolbox24.org",
                    "profile_url": "https://alternativeto.net/software/toolbox24/",
                    "password": "vault-password-123",
                },
            )
            assert vault_res.status_code == 200
            assert vault_res.json()["logged_in_confirmed"] is True

            # 3. Owner releases and hands off directly to bot
            rel = await client.post(
                "/api/v1/browser/release",
                headers=headers,
                json={"save_domain_session": True, "handoff_action_id": action_id},
            )
            assert rel.status_code == 200
            assert rel.json()["lease"]["lease_state"] == "idle"
            assert rel.json()["handoff_job"] is not None

        # 4. Worker executes queued handoff job using shared_browser CDP URL
        worker = WorkerRuntime(container)
        did = await worker.process_one_job(claimer_id="worker:test")
        assert did is True

    assert len(run_calls) == 1
    assert run_calls[0]["cdp_url"] == migrated_settings.shared_browser_cdp_url
    assert run_calls[0]["shared_browser"] is True

    async with container.uow_factory() as uow:
        updated_action = await uow.backlinks.get_by_id(action_id)
        assert updated_action is not None
        assert updated_action["status"] == BacklinkActionStatus.SUBMITTED.value
        assert updated_action["result_url"] == "https://alternativeto.net/software/toolbox24/"
        sess = await uow.backlink_sessions.get_latest_for_domain("alternativeto.net")
        assert sess is not None
        assert sess["logged_in_confirmed"] is True
        assert sess["platform_name"] == "AlternativeTo"
        assert sess["profile_synced_at"] is not None
