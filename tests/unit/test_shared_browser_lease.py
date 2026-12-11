"""Unit tests for shared persistent browser lease, worker deferral, and navigation SSRF guards."""

from __future__ import annotations

import asyncio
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
from oas.domain.errors import BrowserBusyHumanError, ProxyUnreachableError, TabBudgetExhaustedError
from oas.infra.browser_use_adapter import BrowserUseAdapter
from oas.infra.shared_browser_manager import SharedBrowserManager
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


async def test_last_tab_sentinel_safety_tab_budget_and_human_oauth_protection(
    migrated_settings: Settings,
) -> None:
    mgr = SharedBrowserManager(migrated_settings, can_spawn_local=False)
    tabs_state: list[dict[str, str]] = [
        {"id": "t1", "title": "Login", "url": "https://example.org/login", "ws_url": "ws://127.0.0.1:9222/t1"}
    ]
    nav_calls: list[tuple[str, str]] = []
    closed_http_ids: list[str] = []

    async def fake_list_tabs() -> list[dict[str, str]]:
        return [dict(t) for t in tabs_state]

    async def fake_send_cdp(ws_url: str, method: str, **params: object) -> dict[str, object]:
        if method == "Page.navigate":
            nav_calls.append((ws_url, str(params.get("url") or "")))
            for t in tabs_state:
                if t["ws_url"] == ws_url:
                    t["url"] = str(params.get("url") or "about:blank")
        return {}

    async def fake_activate(tab_id: str) -> dict[str, object]:
        return {"tab_id": tab_id, "activated": True}

    async def fake_open_tab(url: str | None = None) -> dict[str, str]:
        tid = f"t{len(tabs_state) + 10}"
        item = {"id": tid, "title": url or "about:blank", "url": url or "about:blank", "ws_url": f"ws://127.0.0.1:9222/{tid}"}
        tabs_state.append(item)
        return dict(item)

    with (
        patch.object(mgr, "list_tabs", side_effect=fake_list_tabs),
        patch.object(mgr, "_send_cdp", side_effect=fake_send_cdp),
        patch.object(mgr, "activate_tab", side_effect=fake_activate),
        patch.object(mgr, "open_tab", side_effect=fake_open_tab),
        patch.object(mgr, "validate_navigation_url", side_effect=AsyncMock(side_effect=lambda u: u)),
    ):
        # 1. Closing final tab navigates it to about:blank sentinel instead of calling Target.closeTarget
        res_last = await mgr.close_tab("t1")
        assert res_last["closed"] is False
        assert res_last["recycled_to_blank"] is True
        assert tabs_state[0]["url"] == "about:blank"
        assert nav_calls[-1][1] == "about:blank"

        # 2. Single about:blank sentinel counts as 0 active bot tabs & is reused on prepare_bot_tab
        prep1 = await mgr.prepare_bot_tab(
            target_url="https://one.org/submit",
            max_bot_tabs=3,
            reuse_bot_tab=False,
        )
        assert prep1["id"] == "t1"

        # 3. 3 busy bot tabs + 1 human tab -> 4th bot tab raises TabBudgetExhaustedError
        tabs_state[:] = [
            {"id": "b1", "title": "B1", "url": "https://one.org", "ws_url": "ws://127.0.0.1/b1"},
            {"id": "b2", "title": "B2", "url": "https://two.org", "ws_url": "ws://127.0.0.1/b2"},
            {"id": "b3", "title": "B3", "url": "https://three.org", "ws_url": "ws://127.0.0.1/b3"},
            {"id": "h1", "title": "H1", "url": "https://oauth.org", "ws_url": "ws://127.0.0.1/h1"},
        ]
        with pytest.raises(TabBudgetExhaustedError):
            await mgr.prepare_bot_tab(
                target_url="https://four.org/submit",
                excluded_tab_ids={"h1"},
                human_tab_ids={"h1"},
                active_bot_tab_ids={"b1", "b2", "b3"},
                max_bot_tabs=3,
                reuse_bot_tab=False,
            )

        # 4. Human OAuth tabs are preserved when human_control_active=True even if > max_human_tabs
        tabs_state[:] = [
            {"id": "h1", "title": "H1", "url": "https://site1.org", "ws_url": "ws://127.0.0.1/h1"},
            {"id": "h2", "title": "H2", "url": "https://site2.org", "ws_url": "ws://127.0.0.1/h2"},
            {"id": "h3", "title": "H3", "url": "https://site3.org", "ws_url": "ws://127.0.0.1/h3"},
            {"id": "h4", "title": "OAuth Popup", "url": "https://accounts.google.com", "ws_url": "ws://127.0.0.1/h4"},
        ]
        reconcile_human = await mgr.reconcile_page_tabs(
            human_tab_ids={"h1", "h2", "h3", "h4"},
            max_human_tabs=3,
            human_control_active=True,
        )
        assert reconcile_human["closed_ids"] == []
        assert len(tabs_state) == 4
        _ = closed_http_ids


async def test_worker_defers_tab_budget_and_navigate_enforces_human_tab_cap(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    migrated_settings.shared_browser_enabled = True
    migrated_settings.shared_browser_max_human_tabs = 3
    app = create_app(migrated_settings, container=container)

    async with container.uow_factory() as uow:
        action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://example.org/submit",
            canonical_url_key="example.org/submit",
            target_domain="example.org",
            status=BacklinkActionStatus.APPROVED.value,
        )
        job, _ = await uow.jobs.enqueue(
            job_type="backlink_execute_action",
            payload_json=json.dumps({"action_id": int(action["id"])}),
            max_attempts=3,
        )

    worker = WorkerRuntime(container)
    with patch.object(
        container.backlinks,
        "execute_action",
        new=AsyncMock(
            side_effect=TabBudgetExhaustedError(
                "Bot browser tab budget reached (3/3 bot tabs in use)",
                next_eligible_at=utcnow() + timedelta(seconds=30),
            )
        ),
    ):
        did = await worker.process_one_job(claimer_id="w-budget")
        assert did is True

    async with container.uow_factory() as uow:
        j_after = await uow.jobs.get_by_id(int(job["id"]))
        assert j_after is not None
        assert j_after["status"] == "queued"
        assert j_after["attempts"] == 0

    three_tabs = [
        {"id": f"h{i}", "title": f"Tab {i}", "url": f"https://site{i}.org", "ws_url": f"ws://127.0.0.1/h{i}"}
        for i in (1, 2, 3)
    ]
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
            new=AsyncMock(return_value=three_tabs),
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
            assert (await client.post("/api/v1/browser/take-control", headers=headers)).status_code == 200

            cap_resp = await client.post(
                "/api/v1/browser/navigate",
                headers=headers,
                json={"action": "new_tab", "url": "https://fourth.org"},
            )
            assert cap_resp.status_code == 409
            assert cap_resp.json()["code"] == "TAB_BUDGET_EXHAUSTED"


async def test_browser_use_adapter_parent_closes_extra_cdp_tabs_on_timeout(
    migrated_settings: Settings,
) -> None:
    adapter = BrowserUseAdapter(settings=migrated_settings)

    class _HangingProc:
        returncode = None

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            _ = input
            await asyncio.sleep(5.0)
            return b"", b""

        def kill(self) -> None:
            return None

        def terminate(self) -> None:
            return None

        async def wait(self) -> int:
            return -9

    close_spy = AsyncMock(return_value=1)
    with (
        patch.object(adapter, "_list_cdp_page_tab_ids", new=AsyncMock(return_value={"bot-1"})),
        patch.object(adapter, "_close_extra_cdp_tabs", new=close_spy),
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=_HangingProc())),
    ):
        with pytest.raises(TimeoutError):
            await adapter._invoke_runner(
                spec={"action": "agent_task", "cdp_url": "http://127.0.0.1:9222", "tab_id": "bot-1"},
                scrubbed_env={},
                timeout_seconds=-20,
            )

    close_spy.assert_awaited_once_with("http://127.0.0.1:9222", {"bot-1"}, keep_tab_id="bot-1")
