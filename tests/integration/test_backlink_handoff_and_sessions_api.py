"""Integration tests for non-blocking interactive handoff, resume, credentials RBAC, and session clear."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.domain.enums import BacklinkActionStatus, BacklinkActionType, BacklinkFunnel
from oas.infra.browser_use_adapter import BrowserActionResult, BrowserUseAdapter
from oas.transport.api.app import create_app


async def test_backlink_handoff_resume_credentials_and_session_clear_api(
    container: ServiceContainer,
    migrated_settings: Settings,
    tmp_path: Path,
) -> None:
    migrated_settings.backlink_screenshots_dir = tmp_path / "shots"
    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    async with container.uow_factory() as uow:
        action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://alternativeto.net/add-app/",
            canonical_url_key="alternativeto.net/add-app",
            target_domain="alternativeto.net",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
        )
        await uow.backlinks.update_fields(
            int(action["id"]),
            needs_human_reason="captcha",
            last_paused_url="https://alternativeto.net/add-app/step2",
        )
        await uow.commit()
    action_id = int(action["id"])

    await container.backlinks._save_domain_session(
        target_domain="alternativeto.net",
        workspace_account_id=None,
        ttl_hours=72,
        storage_state_json='{"cookies":[{"name":"cf_clearance","value":"ok"}]}',
        portal_username="support@toolbox24.org",
        portal_password="portal-secret-password",
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
        )
        assert login_resp.status_code == 200
        dash_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

        # Agent key cannot trigger handoff, resume, reveal credentials, or clear session
        assert (
            await client.post(
                f"/api/v1/backlinks/actions/{action_id}/handoff-browser",
                headers=agent_headers,
            )
        ).status_code == 403
        assert (
            await client.get(
                f"/api/v1/backlinks/actions/{action_id}/credentials",
                headers=agent_headers,
            )
        ).status_code == 403

        # Dashboard owner can reveal stored portal credentials
        creds_resp = await client.get(
            f"/api/v1/backlinks/actions/{action_id}/credentials",
            headers=dash_headers,
        )
        assert creds_resp.status_code == 200
        assert creds_resp.json()["password"] == "portal-secret-password"

        # Non-blocking handoff-browser returns 202 Accepted and resumes against live cdp_url before closing
        run_task_mock = AsyncMock(
            return_value=BrowserActionResult(
                available=True,
                success=True,
                submitted=True,
                needs_human_action=False,
                extracted_url="https://alternativeto.net/software/toolbox24/",
                storage_state_json='{"cookies":[{"name":"cf_clearance","value":"refreshed"}]}',
                summary="Submitted after human CAPTCHA handoff",
                steps_taken=3,
            )
        )
        close_handoff_mock = AsyncMock(return_value=(None, None, None))
        with (
            patch.object(
                BrowserUseAdapter,
                "start_interactive_handoff",
                new=AsyncMock(return_value={"action_id": action_id, "started": True, "already_active": False}),
            ),
            patch.object(
                BrowserUseAdapter,
                "snapshot_interactive_handoff",
                new=AsyncMock(
                    return_value=(
                        "ws://127.0.0.1:59999/devtools/browser/live-handoff",
                        '{"cookies":[{"name":"cf_clearance","value":"refreshed"}]}',
                        "https://alternativeto.net/add-app/step2",
                        None,
                    )
                ),
            ),
            patch.object(
                BrowserUseAdapter,
                "close_interactive_handoff",
                new=close_handoff_mock,
            ),
            patch.object(
                BrowserUseAdapter,
                "is_available",
                return_value=True,
            ),
            patch.object(
                BrowserUseAdapter,
                "run_task",
                new=run_task_mock,
            ),
            patch(
                "oas.services.backlink_funnel_service.resolve_and_validate_host",
                return_value="93.184.216.34",
            ),
        ):
            h_resp = await client.post(
                f"/api/v1/backlinks/actions/{action_id}/handoff-browser",
                headers=dash_headers,
            )
            assert h_resp.status_code == 202
            assert h_resp.json()["started"] is True

            c_resp = await client.post(
                f"/api/v1/backlinks/actions/{action_id}/handoff-complete",
                headers=dash_headers,
                json={"auto_resume": True},
            )
            assert c_resp.status_code == 200
            assert c_resp.json()["action"]["status"] == BacklinkActionStatus.SUBMITTED.value
            assert run_task_mock.await_args is not None
            assert (
                run_task_mock.await_args.kwargs["cdp_url"]
                == "ws://127.0.0.1:59999/devtools/browser/live-handoff"
            )
            close_handoff_mock.assert_awaited_once_with(action_id)

        # Clear saved domain session
        del_resp = await client.delete(
            "/api/v1/backlinks/sessions/alternativeto.net",
            headers=dash_headers,
        )
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"] == 1
