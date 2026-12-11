"""Integration tests for JSON error handling and multi-tab human verification queue."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.db.models import JobQueue
from oas.domain.enums import BacklinkActionStatus, BacklinkActionType, BacklinkFunnel
from oas.domain.errors import (
    BrowserBusyHumanError,
    ProxyUnreachableError,
    TransientVerificationError,
)
from oas.infra.browser_use_adapter import BrowserActionResult
from oas.infra.shared_browser_manager import SharedBrowserManager
from oas.runtime.worker import WorkerRuntime
from oas.transport.api.app import create_app


@dataclass
class _FakeTab:
    id: str
    url: str
    title: str = ""
    active: bool = False


class _FakeSharedBrowserManager(SharedBrowserManager):
    """In-memory multi-tab substitute for CDP SharedBrowserManager."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings, can_spawn_local=False)
        self.running = False
        self.tabs: list[_FakeTab] = []
        self.active_id: str | None = None
        self.prepared_tab_ids: list[str | None] = []
        self.open_tab_calls: list[str] = []
        self.navigate_calls: list[tuple[str, str | None]] = []
        self._next_num = 1

    async def probe_relay_health(self, timeout: float = 2.0) -> dict[str, Any] | None:
        return None

    async def probe_cdp_version(self, timeout: float = 2.5) -> dict[str, Any] | None:
        if not self.running:
            return None
        return {"Browser": "Chrome/Test", "Protocol-Version": "1.3"}

    async def ensure_running(self) -> dict[str, Any] | None:
        self.running = True
        if not self.tabs:
            tab = _FakeTab(id="tab-0", url="about:blank", title="Initial", active=True)
            self.tabs.append(tab)
            self.active_id = tab.id
        return await self.probe_cdp_version()

    async def list_tabs(self) -> list[dict[str, Any]]:
        return [
            {
                "id": t.id,
                "url": t.url,
                "title": t.title or t.url,
                "active": t.id == self.active_id,
            }
            for t in self.tabs
        ]

    async def open_tab(self, url: str | None = None) -> dict[str, Any]:
        await self.ensure_running()
        tid = f"tab-{self._next_num}"
        self._next_num += 1
        eff_url = url or "about:blank"
        self.open_tab_calls.append(eff_url)
        tab = _FakeTab(id=tid, url=eff_url, title=eff_url, active=True)
        for existing in self.tabs:
            existing.active = False
        self.tabs.append(tab)
        self.active_id = tab.id
        return {"id": tab.id, "url": tab.url, "title": tab.title, "active": True}

    async def activate_tab(self, tab_id: str) -> dict[str, Any]:
        found = None
        for t in self.tabs:
            if t.id == tab_id:
                t.active = True
                found = t
            else:
                t.active = False
        if not found:
            raise ValueError(f"Unknown tab: {tab_id}")
        self.active_id = found.id
        return {"id": found.id, "url": found.url, "title": found.title, "active": True}

    async def navigate(self, url: str, *, tab_id: str | None = None) -> dict[str, Any]:
        await self.ensure_running()
        target_id = tab_id or self.active_id
        self.navigate_calls.append((url, target_id))
        for t in self.tabs:
            if t.id == target_id:
                t.url = url
                t.title = url
                return {"id": t.id, "url": t.url, "title": t.title, "active": t.id == self.active_id}
        return await self.open_tab(url)

    async def restore_tab_session(
        self,
        storage_state_json: str | None,
        *,
        tab_id: str | None = None,
        restore_local_storage_only: bool = False,
    ) -> None:
        return None

    async def export_domain_cookies(self, *, domain: str, tab_id: str | None = None) -> str | None:
        return json.dumps(
            {
                "cookies": [
                    {
                        "name": "session_tok",
                        "value": "verified_123",
                        "domain": f".{domain}",
                        "path": "/",
                        "secure": True,
                    }
                ],
                "origins": [],
            }
        )

    async def prepare_bot_tab(
        self,
        *,
        target_url: str,
        reuse_url: str | None = None,
        preferred_tab_id: str | None = None,
        excluded_tab_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        self.prepared_tab_ids.append(preferred_tab_id)
        excluded = excluded_tab_ids or set()
        if preferred_tab_id:
            for t in self.tabs:
                if t.id == preferred_tab_id:
                    await self.activate_tab(t.id)
                    return {
                        "id": t.id,
                        "tab_id": t.id,
                        "url": t.url,
                        "cdp_url": "http://127.0.0.1:9222",
                        "reused": True,
                    }
        for t in self.tabs:
            if t.id not in excluded and t.url == "about:blank":
                await self.activate_tab(t.id)
                return {
                    "id": t.id,
                    "tab_id": t.id,
                    "url": t.url,
                    "cdp_url": "http://127.0.0.1:9222",
                    "reused": False,
                }
        opened = await self.open_tab("about:blank")
        return {
            "id": opened["id"],
            "tab_id": opened["id"],
            "url": opened["url"],
            "cdp_url": "http://127.0.0.1:9222",
            "reused": False,
        }

    async def close_tab(self, tab_id: str) -> dict[str, Any]:
        self.tabs = [t for t in self.tabs if t.id != tab_id]
        if self.active_id == tab_id:
            self.active_id = self.tabs[0].id if self.tabs else None
        return {"closed": tab_id}

    async def shutdown(self) -> None:
        self.running = False
        self.tabs.clear()
        self.active_id = None


async def _login_dashboard(client: httpx.AsyncClient, settings: Settings) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"api_key": settings.dashboard_key.get_secret_value()},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_api_error_handlers_return_json_for_browser_errors_and_unhandled_exceptions(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="https://oas.example.org",
    ) as client:
        headers = await _login_dashboard(client, migrated_settings)

        future_at = datetime.now(UTC) + timedelta(seconds=60)
        cases = [
            (
                BrowserBusyHumanError("Human is controlling Live Browser", next_eligible_at=future_at),
                409,
                "BROWSER_BUSY_HUMAN",
            ),
            (
                ProxyUnreachableError("SOCKS5 proxy offline", next_eligible_at=future_at),
                503,
                "PROXY_UNREACHABLE",
            ),
            (TransientVerificationError("Target returned 502"), 503, "TRANSIENT_VERIFICATION_ERROR"),
            (RuntimeError("Unexpected boom"), 500, "INTERNAL_ERROR"),
        ]
        for exc, expected_status, expected_code in cases:
            with patch.object(container.backlinks, "execute_action", AsyncMock(side_effect=exc)):
                resp = await client.post("/api/v1/backlinks/actions/1/execute", headers=headers)
            assert resp.status_code == expected_status
            assert resp.headers["content-type"].startswith("application/json")
            body = resp.json()
            assert body["code"] == expected_code
            assert isinstance(body["detail"], str) and body["detail"]
            if expected_status == 500:
                assert body.get("correlation_id")


async def test_multi_tab_verification_queue_oauth_context_and_worker_handoff(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    updated_settings = migrated_settings.model_copy(
        update={
            "shared_browser_enabled": True,
            "browser_use_enabled": True,
            "browser_use_llm_provider": "openai",
            "browser_use_llm_model": "gpt-4o-mini",
        }
    )
    fake_mgr = _FakeSharedBrowserManager(updated_settings)
    container.shared_browser._manager = fake_mgr
    container.settings = updated_settings
    container.shared_browser._settings = updated_settings
    container.backlinks._settings = updated_settings

    # Seed two needs_human_action rows and one failed row
    async with container.uow_factory() as uow:
        a1, _ = await uow.backlinks.create_or_get(
            prospect_id=None,
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://www.futurepedia.io/submit-tool",
            canonical_url_key="futurepedia.io/submit-tool",
            target_domain="futurepedia.io",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
            payload={"tool_name": "Toolbox24"},
        )
        await uow.backlinks.update_fields(
            int(a1["id"]), needs_human_reason="Cloudflare verification needed"
        )
        a2, _ = await uow.backlinks.create_or_get(
            prospect_id=None,
            funnel=BacklinkFunnel.BRAND_PROFILE.value,
            action_type=BacklinkActionType.PROFILE_CREATE.value,
            target_url="https://sell.g2.com/claim",
            canonical_url_key="sell.g2.com/claim",
            target_domain="sell.g2.com",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
            payload={"brand": "Toolbox24"},
        )
        await uow.backlinks.update_fields(
            int(a2["id"]), needs_human_reason="Login with work email"
        )
        _a3, _ = await uow.backlinks.create_or_get(
            prospect_id=None,
            funnel=BacklinkFunnel.DIGITAL_PR.value,
            action_type=BacklinkActionType.BROWSER_FORM.value,
            target_url="https://helpab2bwriter.com/submit",
            canonical_url_key="helpab2bwriter.com/submit",
            target_domain="helpab2bwriter.com",
            status=BacklinkActionStatus.FAILED.value,
            payload={"pitch": "Toolbox24"},
        )
        action1_id = int(a1["id"])
        action2_id = int(a2["id"])
        await uow.commit()

    app = create_app(container.settings, container=container)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        headers = await _login_dashboard(client, container.settings)

        # 1. Load only needs_human_action tasks into Live Browser tabs
        load_resp = await client.post(
            "/api/v1/browser/load-human-queue",
            headers=headers,
            json={"statuses": ["needs_human_action"]},
        )
        assert load_resp.status_code == 200, load_resp.text
        loaded = load_resp.json()
        assert loaded["loaded_count"] == 2
        assert loaded["status"]["lease"]["lease_state"] == "human_control"
        bindings = {b["action_id"]: b for b in loaded["tabs"]}
        tab1_id = bindings[action1_id]["tab_id"]
        tab2_id = bindings[action2_id]["tab_id"]
        assert loaded["status"]["active_tab"]["id"] == tab1_id

        # 2. Simulate user navigating tab1 to an OAuth redirect URL; context must stay pinned to action1
        await fake_mgr.navigate("https://accounts.google.com/o/oauth2/v2/auth", tab_id=tab1_id)
        ctx_resp = await client.get(
            "/api/v1/browser/context",
            headers=headers,
            params={"url": "https://accounts.google.com/o/oauth2/v2/auth", "tab_id": tab1_id},
        )
        assert ctx_resp.status_code == 200
        ctx_body = ctx_resp.json()
        assert ctx_body["bound_action"]["id"] == action1_id
        assert ctx_body["actions"][0]["id"] == action1_id

        # 3. Mark tab1 done & enqueue -> stays in human_control and advances active tab to tab2
        comp1 = await client.post(
            f"/api/v1/browser/tabs/{tab1_id}/complete-handoff",
            headers=headers,
            json={"enqueue_execution": True, "auto_advance": True},
        )
        assert comp1.status_code == 200
        c1_body = comp1.json()
        assert c1_body["action"]["status"] == BacklinkActionStatus.APPROVED.value
        assert c1_body["job"]["job_type"] == "backlink_execute_action"
        assert c1_body["next_tab_id"] == tab2_id
        assert c1_body["remaining_count"] == 1
        assert c1_body["status"]["lease"]["lease_state"] == "human_control"
        assert c1_body["status"]["active_tab"]["id"] == tab2_id
        assert c1_body["status"]["tab_bindings"][tab1_id]["queue_state"] == "enqueued"
        job1_id = int(c1_body["job"]["id"])
        async with container.uow_factory() as uow:
            j1_row = await uow.session.get(JobQueue, job1_id)
            assert j1_row is not None
            assert json.loads(j1_row.payload_json) == {"action_id": action1_id, "tab_id": tab1_id}

        # While human still verifies tab2, direct execute_action returns JSON 409 cleanly
        busy_resp = await client.post(
            f"/api/v1/backlinks/actions/{action1_id}/execute",
            headers=headers,
        )
        assert busy_resp.status_code == 409
        assert busy_resp.json()["code"] == "BROWSER_BUSY_HUMAN"

        # 4. Mark tab2 done & enqueue -> remaining_count == 0
        comp2 = await client.post(
            f"/api/v1/browser/tabs/{tab2_id}/complete-handoff",
            headers=headers,
            json={"enqueue_execution": True, "auto_advance": True},
        )
        assert comp2.status_code == 200
        c2_body = comp2.json()
        assert c2_body["remaining_count"] == 0
        assert c2_body["status"]["tab_bindings"][tab2_id]["queue_state"] == "enqueued"
        job2_id = int(c2_body["job"]["id"])
        async with container.uow_factory() as uow:
            j2_row = await uow.session.get(JobQueue, job2_id)
            assert j2_row is not None
            assert json.loads(j2_row.payload_json) == {"action_id": action2_id, "tab_id": tab2_id}

        # Simulate worker having previously deferred job1 due to human_control; release must wake it immediately
        async with container.uow_factory() as uow:
            j1_deferred = await uow.session.get(JobQueue, job1_id)
            assert j1_deferred is not None
            j1_deferred.scheduled_at = datetime.now(UTC) + timedelta(minutes=10)
            await uow.commit()

        # 5. Release browser control so worker executes each enqueued action on its exact tab_id
        rel_resp = await client.post(
            "/api/v1/browser/release",
            headers=headers,
            json={"save_domain_session": True},
        )
        assert rel_resp.status_code == 200
        assert rel_resp.json()["lease"]["lease_state"] == "idle"

        async with container.uow_factory() as uow:
            j1_woken = await uow.session.get(JobQueue, job1_id)
            assert j1_woken is not None
            sched = j1_woken.scheduled_at
            if sched.tzinfo is None:
                sched = sched.replace(tzinfo=UTC)
            assert sched <= datetime.now(UTC) + timedelta(seconds=5)

        worker = WorkerRuntime(container, concurrency=1)
        run_calls: list[dict[str, Any]] = []

        async def _fake_run_task(*_args: Any, **kwargs: Any) -> BrowserActionResult:
            run_calls.append(kwargs)
            return BrowserActionResult(
                available=True,
                success=True,
                submitted=True,
                extracted_url=f"https://{kwargs['target_url'].split('/')[2]}/toolbox24",
                summary="Completed from pinned tab",
                steps_taken=3,
                cost_usd=0.01,
            )

        with (
            patch(
                "oas.services.backlink_funnel_service.resolve_and_validate_host",
                return_value="93.184.216.34",
            ),
            patch(
                "oas.infra.browser_use_adapter.BrowserUseAdapter.run_task",
                side_effect=_fake_run_task,
            ),
        ):
            r1 = await worker._execute_job(
                job_id=job1_id,
                job_type="backlink_execute_action",
                payload={"action_id": action1_id, "tab_id": tab1_id},
            )
            r2 = await worker._execute_job(
                job_id=job2_id,
                job_type="backlink_execute_action",
                payload={"action_id": action2_id, "tab_id": tab2_id},
            )

        assert r1["status"] == BacklinkActionStatus.SUBMITTED.value
        assert r2["status"] == BacklinkActionStatus.SUBMITTED.value
        assert fake_mgr.prepared_tab_ids == [tab1_id, tab2_id]
        assert [c.get("tab_id") for c in run_calls] == [tab1_id, tab2_id]


async def test_single_tab_persists_across_take_control_handoff_failure_and_resume(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    updated_settings = migrated_settings.model_copy(
        update={
            "shared_browser_enabled": True,
            "browser_use_enabled": True,
            "browser_use_llm_provider": "openai",
            "browser_use_llm_model": "gpt-4o-mini",
        }
    )
    fake_mgr = _FakeSharedBrowserManager(updated_settings)
    await fake_mgr.ensure_running()
    container.shared_browser._manager = fake_mgr
    container.settings = updated_settings
    container.shared_browser._settings = updated_settings
    container.backlinks._settings = updated_settings

    async with container.uow_factory() as uow:
        a1, _ = await uow.backlinks.create_or_get(
            prospect_id=None,
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://www.futurepedia.io/submit-tool",
            canonical_url_key="futurepedia.io/submit-tool",
            target_domain="futurepedia.io",
            status=BacklinkActionStatus.APPROVED.value,
            payload={"tool_name": "Toolbox24"},
        )
        await uow.backlinks.update_fields(int(a1["id"]), approved_by="owner:dash")
        a2, _ = await uow.backlinks.create_or_get(
            prospect_id=None,
            funnel=BacklinkFunnel.BRAND_PROFILE.value,
            action_type=BacklinkActionType.PROFILE_CREATE.value,
            target_url="https://sell.g2.com/claim",
            canonical_url_key="sell.g2.com/claim",
            target_domain="sell.g2.com",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
            payload={"brand": "Toolbox24"},
        )
        action1_id = int(a1["id"])
        action2_id = int(a2["id"])
        await uow.commit()

    run_calls: list[dict[str, Any]] = []
    outcomes = [
        BrowserActionResult(
            available=True,
            success=False,
            needs_human_action=True,
            human_reason="captcha",
            last_paused_url="https://www.futurepedia.io/submit-tool?step=2",
            summary="Cloudflare verification needed",
            steps_taken=2,
        ),
        BrowserActionResult(
            available=True,
            success=False,
            submitted=False,
            needs_human_action=False,
            last_paused_url="https://www.futurepedia.io/submit-tool?cf_verified=1",
            error="Temporary network stall after submit click",
            summary="Retry needed",
            steps_taken=2,
        ),
        BrowserActionResult(
            available=True,
            success=True,
            submitted=True,
            extracted_url="https://www.futurepedia.io/tool/toolbox24",
            summary="Submitted on persistent tab",
            steps_taken=2,
        ),
    ]

    async def _fake_run_task(*_args: Any, **kwargs: Any) -> BrowserActionResult:
        run_calls.append(kwargs)
        return outcomes.pop(0)

    app = create_app(container.settings, container=container)
    with (
        patch(
            "oas.services.backlink_funnel_service.resolve_and_validate_host",
            return_value="93.184.216.34",
        ),
        patch(
            "oas.infra.browser_use_adapter.BrowserUseAdapter.run_task",
            side_effect=_fake_run_task,
        ),
    ):
        # 1. Initial bot run pauses for CAPTCHA and binds tab-0 to action1
        first_res = await container.backlinks.execute_action(
            action1_id,
            actor_id="worker:test",
            actor_scopes={"worker"},
            correlation_id="persist-1",
        )
        assert first_res["status"] == BacklinkActionStatus.NEEDS_HUMAN_ACTION.value
        assert len(fake_mgr.tabs) == 1
        tab1_id = fake_mgr.tabs[0].id
        assert len(run_calls) == 1
        assert run_calls[0]["tab_id"] == tab1_id

        # Simulate form progress / verification URL inside Chrome on tab1
        fake_mgr.tabs[0].url = "https://www.futurepedia.io/submit-tool?step=2&draft=saved"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://oas.example.org",
        ) as client:
            headers = await _login_dashboard(client, container.settings)
            nav_count_before_tc = len(fake_mgr.navigate_calls)
            open_count_before_tc = len(fake_mgr.open_tab_calls)

            # 2. "Open in Live Browser" passes target_url + action_id -> reuses tab1 WITHOUT reload or new tab
            tc1 = await client.post(
                "/api/v1/browser/take-control",
                headers=headers,
                json={"url": "https://www.futurepedia.io/submit-tool", "action_id": action1_id},
            )
            assert tc1.status_code == 200
            assert tc1.json()["active_tab"]["id"] == tab1_id
            assert tc1.json()["active_tab"]["url"] == "https://www.futurepedia.io/submit-tool?step=2&draft=saved"
            assert len(fake_mgr.navigate_calls) == nav_count_before_tc
            assert len(fake_mgr.open_tab_calls) == open_count_before_tc

            # 3. Opening Action B opens its own dedicated tab2 without touching tab1
            tc2 = await client.post(
                "/api/v1/browser/take-control",
                headers=headers,
                json={"url": "https://sell.g2.com/claim", "action_id": action2_id},
            )
            assert tc2.status_code == 200
            tab2_id = tc2.json()["active_tab"]["id"]
            assert tab2_id != tab1_id
            assert len(fake_mgr.tabs) == 2

            # 4. Taking control back on tab1 (no URL) preserves tab1 and does not reload
            tc1_again = await client.post(
                "/api/v1/browser/take-control",
                headers=headers,
                json={"tab_id": tab1_id, "action_id": action1_id},
            )
            assert tc1_again.status_code == 200
            assert tc1_again.json()["active_tab"]["id"] == tab1_id
            assert tc1_again.json()["active_tab"]["url"] == "https://www.futurepedia.io/submit-tool?step=2&draft=saved"

            # Human finishes Cloudflare check and hands off to bot
            fake_mgr.tabs[0].url = "https://www.futurepedia.io/submit-tool?cf_verified=1"
            rel = await client.post(
                "/api/v1/browser/release",
                headers=headers,
                json={"save_domain_session": True, "handoff_action_id": action1_id},
            )
            assert rel.status_code == 200
            handoff_job = rel.json()["handoff_job"]
            assert handoff_job is not None
            assert json.loads(handoff_job["payload_json"]) == {"action_id": action1_id, "tab_id": tab1_id}

            # 5. Bot attempt hits a transient failure -> tab1 binding + paused URL MUST persist!
            worker = WorkerRuntime(container, concurrency=1)
            fail_res = await worker._execute_job(
                job_id=int(handoff_job["id"]),
                job_type="backlink_execute_action",
                payload={"action_id": action1_id, "tab_id": tab1_id},
            )
            assert fail_res["status"] == BacklinkActionStatus.FAILED.value
            assert run_calls[1]["tab_id"] == tab1_id
            assert "DO NOT call new_tab()" in str(run_calls[1]["task_prompt"])

            st_after_fail = await client.get("/api/v1/browser/status", headers=headers)
            assert st_after_fail.status_code == 200
            bindings_after_fail = st_after_fail.json()["tab_bindings"]
            assert tab1_id in bindings_after_fail
            assert bindings_after_fail[tab1_id]["action_id"] == action1_id
            assert bindings_after_fail[tab1_id]["queue_state"] == "failed"

            # 6. Resuming Action A enqueues the exact same tab1 and finishes on tab1 -> then unbinds tab1 only
            resumed = await client.post(
                f"/api/v1/backlinks/actions/{action1_id}/resume",
                headers=headers,
                json={"enqueue_execution": True},
            )
            assert resumed.status_code == 200
            resume_job = resumed.json()["job"]
            assert json.loads(resume_job["payload_json"]) == {"action_id": action1_id, "tab_id": tab1_id}

            done_res = await worker._execute_job(
                job_id=int(resume_job["id"]),
                job_type="backlink_execute_action",
                payload={"action_id": action1_id, "tab_id": tab1_id},
            )
            assert done_res["status"] == BacklinkActionStatus.SUBMITTED.value
            assert run_calls[2]["tab_id"] == tab1_id
            assert "ALREADY-OPEN persistent live browser tab" in str(run_calls[2]["task_prompt"])
            assert len(fake_mgr.tabs) == 2

            st_final = await client.get("/api/v1/browser/status", headers=headers)
            bindings_final = st_final.json()["tab_bindings"]
            assert tab1_id not in bindings_final
            assert tab2_id in bindings_final
            assert bindings_final[tab2_id]["action_id"] == action2_id
