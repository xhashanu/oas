"""Unit tests for Live Browser WS ticket/RBAC auth, noVNC port switching, CDP input gating, and takeover cancel."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from oas.config import Settings
from oas.container import ServiceContainer
from oas.infra.browser_use_adapter import BrowserUseAdapter, build_scrubbed_subprocess_env
from oas.infra.http_safe import resolve_and_validate_host as real_resolve_and_validate_host
from oas.infra.shared_browser_manager import CdpScreencastBridge, SharedBrowserManager
from oas.transport.api.app import create_app


async def test_browser_rest_and_ws_block_agent_key_and_invalid_tickets(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    migrated_settings.shared_browser_enabled = True
    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        for method, path in (
            ("GET", "/api/v1/browser/status"),
            ("POST", "/api/v1/browser/take-control"),
            ("GET", "/api/v1/browser/proxy"),
            ("PUT", "/api/v1/browser/proxy"),
        ):
            r = await client.request(method, path, headers=agent_headers, json={})
            assert r.status_code == 403

    # WS /ws/browser/live rejects missing/invalid tickets with 4401 and agent-scoped tickets with 4403
    with TestClient(app) as tc:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with tc.websocket_connect("/ws/browser/live?ticket=invalid-ticket"):
                pass
        assert exc_info.value.code == 4401

        agent_principal = container.auth.authenticate_api_key(
            migrated_settings.agent_key.get_secret_value()
        )
        assert agent_principal is not None
        agent_ticket = await container.auth.issue_ws_ticket(agent_principal)
        with pytest.raises(WebSocketDisconnect) as exc_info2:
            with tc.websocket_connect(f"/ws/browser/live?ticket={agent_ticket}"):
                pass
        assert exc_info2.value.code == 4403


async def test_novnc_routes_to_readonly_vs_interactive_upstream(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    migrated_settings.shared_browser_enabled = True
    migrated_settings.shared_browser_mode = "novnc_proxy"
    migrated_settings.shared_browser_vnc_ws_url = "ws://127.0.0.1:6080/websockify"
    migrated_settings.shared_browser_vnc_readonly_ws_url = "ws://127.0.0.1:6081/websockify"
    app = create_app(migrated_settings, container=container)

    captured_urls: list[str] = []

    class _FakeUpstreamWS:
        def __init__(self, url: str) -> None:
            self.url = url

        async def __aenter__(self) -> _FakeUpstreamWS:
            captured_urls.append(self.url)
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def send(self, data: Any) -> None:
            return None

        def __aiter__(self) -> _FakeUpstreamWS:
            return self

        async def __anext__(self) -> bytes:
            await asyncio.sleep(0.05)
            raise StopAsyncIteration

    dash_principal = container.auth.authenticate_api_key(
        migrated_settings.dashboard_key.get_secret_value()
    )
    assert dash_principal is not None

    with patch("oas.transport.api.ws.websockets.connect", side_effect=lambda url, **kw: _FakeUpstreamWS(url)):
        with TestClient(app) as tc:
            # 1. Idle state -> must connect to :6081 (-viewonly)
            t1 = await container.auth.issue_ws_ticket(dash_principal)
            with tc.websocket_connect(f"/ws/browser/live?ticket={t1}"):
                pass
            assert captured_urls[-1] == "ws://127.0.0.1:6081/websockify"

            # 2. human_control state -> must connect to :6080 (interactive)
            async with container.uow_factory() as uow:
                await uow.shared_browser.try_acquire(
                    lease_state="human_control",
                    holder_id=dash_principal.sub,
                    ttl_seconds=900,
                )
            t2 = await container.auth.issue_ws_ticket(dash_principal)
            with tc.websocket_connect(f"/ws/browser/live?ticket={t2}"):
                pass
            assert captured_urls[-1] == "ws://127.0.0.1:6080/websockify"


async def test_cdp_screencast_bridge_drops_input_when_not_human_control() -> None:
    sent_cdp: list[dict[str, Any]] = []
    human_active = False

    class _FakeCdpWs:
        async def send(self, raw: str) -> None:
            sent_cdp.append(json.loads(raw))

    bridge = CdpScreencastBridge(
        tab_ws_url="ws://127.0.0.1:9222/page/1",
        send_client_json=AsyncMock(),
        is_human_control=lambda: human_active,
    )
    bridge._cdp_ws = _FakeCdpWs()

    # Bot control / observer -> input dropped
    await bridge.handle_client_input(
        {"type": "mouse", "eventType": "mousePressed", "x": 100, "y": 200}
    )
    await bridge.handle_client_input({"type": "insertText", "text": "hello"})
    assert sent_cdp == []

    # Human control -> input forwarded
    human_active = True
    await bridge.handle_client_input(
        {"type": "mouse", "eventType": "mousePressed", "x": 100, "y": 200}
    )
    await bridge.handle_client_input({"type": "insertText", "text": "hello"})
    assert [m["method"] for m in sent_cdp] == ["Input.dispatchMouseEvent", "Input.insertText"]


async def test_pause_and_take_over_terminates_runner_subprocess_and_scrubs_env(
    test_settings: Settings,
    tmp_path: Path,
) -> None:
    test_settings.browser_use_enabled = True
    test_settings.llm_api_key = test_settings.api_key  # type: ignore[assignment]
    test_settings.backlink_screenshots_dir = tmp_path / "shots"
    adapter = BrowserUseAdapter(settings=test_settings)

    terminated = False

    class _SlowProc:
        returncode = -15

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            await asyncio.sleep(30)
            return b"{}", b""

        def terminate(self) -> None:
            nonlocal terminated
            terminated = True

        def kill(self) -> None:
            return None

        async def wait(self) -> int:
            return -15

    async def _fake_resolve(host: str, port: int) -> str:
        if host == "example.org":
            return "93.184.216.34"
        return await real_resolve_and_validate_host(host, port)

    checks = 0

    async def _cancel_soon() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 1

    with (
        patch.object(BrowserUseAdapter, "is_available", return_value=True),
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", side_effect=_fake_resolve),
        patch.object(asyncio, "create_subprocess_exec", new=AsyncMock(return_value=_SlowProc())),
    ):
        res = await adapter.run_task(
            action_id=55,
            target_url="https://example.org/submit",
            task_prompt="Submit",
            dry_run=False,
            cdp_url="http://127.0.0.1:9222",
            shared_browser=True,
            cancel_check=_cancel_soon,
        )

    assert terminated is True
    assert res.needs_human_action is True
    assert res.human_reason == "owner_takeover"

    scrubbed = build_scrubbed_subprocess_env(
        provider="gemini",
        llm_api_key="test-key",
        source_env={"PATH": "/bin", "OAS_VAULT_KEY": "secret", "OAS_BROWSER_RELAY_TOKEN": "tok"},
    )
    assert not any(k.startswith("OAS_") for k in scrubbed)


async def test_shared_browser_manager_probes_before_spawning(test_settings: Settings) -> None:
    mgr = SharedBrowserManager(test_settings, can_spawn_local=True)
    with (
        patch.object(
            mgr,
            "probe_cdp_version",
            new=AsyncMock(return_value={"Browser": "Chrome/132.0"}),
        ),
        patch.object(mgr, "_spawn_local_chromium", new=AsyncMock()) as spawn_mock,
    ):
        info = await mgr.ensure_running()
        assert info == {"Browser": "Chrome/132.0"}
        spawn_mock.assert_not_awaited()
