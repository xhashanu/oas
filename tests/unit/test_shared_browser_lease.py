"""Unit tests for shared persistent browser lease, worker deferral, and navigation SSRF guards."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import update

from oas.config import Settings
from oas.container import ServiceContainer
from oas.db.models import SharedBrowserLease, utcnow
from oas.domain.enums import BacklinkActionStatus, BacklinkActionType, BacklinkFunnel
from oas.domain.errors import BrowserBusyHumanError, ProxyUnreachableError
from oas.runtime.worker import WorkerRuntime
from oas.transport.api.app import create_app


async def test_shared_browser_lease_transitions_and_idle_expiry(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    migrated_settings.shared_browser_enabled = True
    migrated_settings.shared_browser_auto_start_local = False

    async with container.uow_factory() as uow:
        action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://example.org/submit",
            canonical_url_key="example.org/submit",
            target_domain="example.org",
            status=BacklinkActionStatus.APPROVED.value,
        )
        aid = int(action["id"])

    with (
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
        patch.object(
            container.shared_browser.manager,
            "list_tabs",
            new=AsyncMock(return_value=[]),
        ),
    ):
        # Owner acquires human_control
        st = await container.shared_browser.acquire_human_control("dash:owner")
        assert st["lease"]["lease_state"] == "human_control"
        assert st["lease"]["holder_id"] == "dash:owner"

        # Worker cannot steal lease while human_control is active -> raises BrowserBusyHumanError
        with pytest.raises(BrowserBusyHumanError) as busy_exc:
            await container.shared_browser.acquire_bot_lease(
                worker_id="bot:action:1", action_id=aid
            )
        assert "human_control" in str(busy_exc.value)

        # Simulate 15m idle expiry in DB -> auto-reclaimed -> worker can now acquire bot_control
        async with container.uow_factory() as uow:
            await uow.session.execute(
                update(SharedBrowserLease)
                .where(SharedBrowserLease.id == 1)
                .values(expires_at=utcnow() - timedelta(minutes=1))
            )

        bot_lease = await container.shared_browser.acquire_bot_lease(
            worker_id="bot:action:1", action_id=aid
        )
        assert bot_lease["lease_state"] == "bot_control"
        assert bot_lease["action_id"] == aid

        await container.shared_browser.release_bot_lease(
            worker_id="bot:action:1", action_id=aid
        )
        async with container.uow_factory() as uow:
            final_lease = await uow.shared_browser.get_state()
        assert final_lease["lease_state"] == "idle"


async def test_worker_defers_without_retry_burn_on_human_control_and_proxy_down(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    async with container.uow_factory() as uow:
        action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://example.org/submit",
            canonical_url_key="example.org/submit",
            target_domain="example.org",
            status=BacklinkActionStatus.APPROVED.value,
        )
        job1, _ = await uow.jobs.enqueue(
            job_type="backlink_execute_action",
            payload_json=json.dumps({"action_id": int(action["id"])}),
            max_attempts=3,
        )
        job2, _ = await uow.jobs.enqueue(
            job_type="backlink_execute_action",
            payload_json=json.dumps({"action_id": int(action["id"])}),
            max_attempts=3,
        )

    worker = WorkerRuntime(container)

    # 1. Human in control -> BrowserBusyHumanError defers job without burning attempts
    with patch.object(
        container.backlinks,
        "execute_action",
        new=AsyncMock(
            side_effect=BrowserBusyHumanError(
                "Shared browser busy (human_control)",
                next_eligible_at=utcnow() + timedelta(seconds=60),
            )
        ),
    ):
        did = await worker.process_one_job(claimer_id="w1")
        assert did is True

    async with container.uow_factory() as uow:
        j1_after = await uow.jobs.get_by_id(int(job1["id"]))
        assert j1_after is not None
        assert j1_after["status"] == "queued"
        assert j1_after["attempts"] == 0

    # Make job1 future-dated so job2 is claimed next, then simulate ProxyUnreachableError
    async with container.uow_factory() as uow:
        await uow.jobs.reschedule_without_penalty(
            int(job1["id"]),
            scheduled_at=utcnow() + timedelta(hours=1),
            reason="defer",
        )

    with patch.object(
        container.backlinks,
        "execute_action",
        new=AsyncMock(
            side_effect=ProxyUnreachableError(
                "Fail-closed proxy unreachable",
                next_eligible_at=utcnow() + timedelta(seconds=60),
            )
        ),
    ):
        did2 = await worker.process_one_job(claimer_id="w1")
        assert did2 is True

    async with container.uow_factory() as uow:
        j2_after = await uow.jobs.get_by_id(int(job2["id"]))
        assert j2_after is not None
        assert j2_after["status"] == "queued"
        assert j2_after["attempts"] == 0
        outbox = await uow.outbox.list_due(limit=20)
        assert any(ev["event_type"] == "telegram.alert" for ev in outbox)


async def test_browser_navigate_blocks_ssrf_targets(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    migrated_settings.shared_browser_enabled = True
    app = create_app(migrated_settings, container=container)

    with (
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
        patch.object(
            container.shared_browser.manager,
            "list_tabs",
            new=AsyncMock(return_value=[{"id": "t1", "title": "Blank", "url": "about:blank", "ws_url": "ws://127.0.0.1:9222/t1"}]),
        ),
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

            tc = await client.post("/api/v1/browser/take-control", headers=headers)
            assert tc.status_code == 200

            for bad_url in (
                "http://127.0.0.1:8766/api/v1/config",
                "http://169.254.169.254/latest/meta-data/",
                "file:///etc/passwd",
            ):
                resp = await client.post(
                    "/api/v1/browser/navigate",
                    headers=headers,
                    json={"action": "goto", "url": bad_url},
                )
                assert resp.status_code == 400


async def test_shared_browser_get_status_probes_lazily_without_spawning_chromium(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    migrated_settings.shared_browser_enabled = True
    ensure_spy = AsyncMock()
    probe_mock = AsyncMock(side_effect=[None, {"Browser": "Chrome/131.0.0.0"}])
    with (
        patch.object(container.shared_browser.manager, "ensure_running", new=ensure_spy),
        patch.object(container.shared_browser.manager, "probe_cdp_version", new=probe_mock),
        patch.object(
            container.shared_browser.manager,
            "probe_relay_health",
            new=AsyncMock(return_value={"ok": True, "configured": True, "mode": "direct"}),
        ),
        patch.object(
            container.shared_browser.manager,
            "list_tabs",
            new=AsyncMock(return_value=[]),
        ),
    ):
        status_cold = await container.shared_browser.get_status()
        status_warm = await container.shared_browser.get_status()

    assert ensure_spy.await_count == 0
    assert status_cold["running"] is False
    assert status_warm["running"] is True
    assert status_warm["browser_version"] == "Chrome/131.0.0.0"
