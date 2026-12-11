"""Unit tests for HermesBrowserDriver CDP control, SSRF/domain gates, OTP broker, and Tier 1 RBAC."""

from __future__ import annotations

import ast
import base64
import ipaddress
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from oas.config import DynamicConfigStore, Settings
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.models import Base
from oas.db.uow import make_uow_factory
from oas.domain.enums import BacklinkActionStatus, BacklinkActionType, BacklinkFunnel
from oas.domain.errors import ConflictError, PolicyDeniedError, SSRFBlockedError
from oas.domain.urls import canonical_domain, canonical_url_key
from oas.infra import hermes_browser_driver as driver_mod
from oas.infra.browser_use_adapter import BrowserUseAdapter
from oas.infra.hermes_browser_driver import HermesBrowserDriver
from oas.infra.http_safe import is_ip_unsafe
from oas.infra.politeness import DomainPolitenessLimiter
from oas.infra.redis_client import EventBusClient
from oas.infra.vault import VaultCrypto
from oas.services.backlink_funnel_service import BacklinkFunnelService
from oas.services.config_service import ConfigService


class _FakeIsolatedBrowser:
    """In-memory browser_use.Browser stand-in answering CDP JSON calls cleanly."""

    def __init__(self, *, inspect_payload: dict[str, Any] | None = None) -> None:
        self.started = False
        self.closed = False
        self.cdp_calls: list[tuple[str, dict[str, Any]]] = []
        self.current_url = "https://example.com/submit"
        self.inspect_payload = inspect_payload or {
            "url": "https://example.com/submit",
            "title": "Submit Tool",
            "ready_state": "complete",
            "text_excerpt": "Submit your developer tool for review.",
            "captcha_signals": [],
            "fields": [
                {
                    "tag": "input",
                    "type": "text",
                    "name": "tool_name",
                    "id": "tool_name",
                    "placeholder": "Tool Name",
                    "label": "Tool Name",
                    "selector": "#tool_name",
                    "required": True,
                    "disabled": False,
                    "value_preview": "",
                }
            ],
            "links": [],
        }

    async def start(self) -> dict[str, str]:
        self.started = True
        return {"status": "ok"}

    async def close(self) -> list[Path]:
        self.closed = True
        return []

    async def kill(self) -> list[Path]:
        self.closed = True
        return []

    def _screenshot(self, timeout: float = 10.0) -> bytes:
        _ = timeout
        # Minimal 1x1 PNG bytes
        return base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        )

    def _cdp(self) -> Any:
        def call(method: str, **params: Any) -> dict[str, Any]:
            self.cdp_calls.append((method, params))
            if method == "Page.navigate":
                self.current_url = str(params.get("url") or self.current_url)
                self.inspect_payload["url"] = self.current_url
                return {"frameId": "main"}
            if method == "Runtime.evaluate":
                expr = str(params.get("expression") or "")
                if "captcha_signals" in expr:
                    return {"result": {"value": dict(self.inspect_payload)}}
                if "window.location.href || ''" in expr:
                    return {"result": {"value": self.current_url}}
                if "localStorage" in expr:
                    return {"result": {"value": '{"seen":"1"}'}}
                if "has_captcha" in expr:
                    return {
                        "result": {
                            "value": {
                                "url": self.current_url,
                                "title": self.inspect_payload.get("title", ""),
                                "text": self.inspect_payload.get("text_excerpt", ""),
                                "has_captcha": bool(self.inspect_payload.get("captcha_signals")),
                            }
                        }
                    }
                if "querySelector(" in expr and "closest(" in expr:
                    return {"result": {"value": False}}
                if "querySelector(" in expr and "el.click()" in expr:
                    return {"result": {"value": {"found": True, "tag": "button", "cx": 10, "cy": 20}}}
                return {"result": {"value": {"found": True, "tag": "input", "preview": "Toolbox24"}}}
            if method in {"Network.getCookies", "Storage.getCookies"}:
                return {
                    "cookies": [
                        {
                            "name": "session_id",
                            "value": "hermes_tok",
                            "domain": "example.com",
                            "path": "/",
                            "expires": 1999999999,
                            "httpOnly": True,
                            "secure": True,
                            "sameSite": "Lax",
                        }
                    ]
                }
            return {}

        return call


def _patch_offline_ssrf_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fake_resolve(host: str, port: int) -> str:
        _ = port
        try:
            ip_obj = ipaddress.ip_address(host.strip("[]"))
            if is_ip_unsafe(str(ip_obj)):
                raise SSRFBlockedError(f"Blocked unsafe IP target: {host}")
            return str(ip_obj)
        except ValueError:
            if host.lower() in {"localhost", "internal.local"}:
                raise SSRFBlockedError(f"Blocked unsafe host: {host}") from None
            return "93.184.216.34"

    monkeypatch.setattr(driver_mod, "resolve_and_validate_host", _fake_resolve)


@pytest.mark.asyncio
async def test_hermes_browser_driver_has_zero_playwright() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    src_path = repo_root / "src" / "oas" / "infra" / "hermes_browser_driver.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert not any("playwright" in name.lower() for name in imported)


@pytest.mark.asyncio
async def test_hermes_browser_driver_blocks_ssrf_and_external_domains(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_offline_ssrf_resolver(monkeypatch)
    fake_browser = _FakeIsolatedBrowser()
    engine = create_db_engine(test_settings.database_url)
    session_factory = create_session_factory(engine)
    uow_factory = make_uow_factory(session_factory)
    adapter = BrowserUseAdapter(settings=test_settings)
    driver = HermesBrowserDriver(
        settings=test_settings,
        uow_factory=uow_factory,
        browser_use=adapter,
        politeness=DomainPolitenessLimiter(min_interval_seconds=0.0),
        isolated_browser_factory=lambda **_kw: fake_browser,
    )

    try:
        for bad_url in (
            "http://127.0.0.1:8080/admin",
            "http://169.254.169.254/latest/meta-data/",
            "file:///etc/passwd",
        ):
            with pytest.raises(SSRFBlockedError):
                await driver.open_session(url=bad_url)

        with pytest.raises(PolicyDeniedError) as exc_open:
            await driver.open_session(
                url="https://evil.com/phish",
                target_domain="example.com",
            )
        assert exc_open.value.code == "DOMAIN_NOT_ALLOWED"

        opened = await driver.open_session(
            url="https://example.com/submit",
            target_domain="example.com",
        )
        sid = opened["session_id"]
        assert fake_browser.started is True

        with pytest.raises(PolicyDeniedError) as exc_goto:
            await driver.act(sid, action="goto", url="https://evil.com/redirect")
        assert exc_goto.value.code == "DOMAIN_NOT_ALLOWED"

        closed = await driver.close_session(sid, capture_proof=True)
        assert closed["screenshot_path"] == f"hermes_{sid}.png"
        assert fake_browser.closed is True
    finally:
        await driver.close_all()
        await engine.dispose()


@pytest.mark.asyncio
async def test_hermes_browser_driver_blocks_captcha_interaction(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_offline_ssrf_resolver(monkeypatch)
    fake_browser = _FakeIsolatedBrowser(
        inspect_payload={
            "url": "https://example.com/submit",
            "title": "Submit Tool",
            "ready_state": "complete",
            "text_excerpt": "Please complete the verification widget below.",
            "captcha_signals": [".g-recaptcha"],
            "fields": [],
            "links": [],
        }
    )
    engine = create_db_engine(test_settings.database_url)
    uow_factory = make_uow_factory(create_session_factory(engine))
    driver = HermesBrowserDriver(
        settings=test_settings,
        uow_factory=uow_factory,
        browser_use=BrowserUseAdapter(settings=test_settings),
        politeness=DomainPolitenessLimiter(min_interval_seconds=0.0),
        isolated_browser_factory=lambda **_kw: fake_browser,
    )

    try:
        opened = await driver.open_session(url="https://example.com/submit")
        sid = opened["session_id"]
        assert opened["captcha_detected"] is True

        act_res = await driver.act(sid, action="click", selector="iframe[src*='recaptcha']")
        assert act_res["ok"] is False
        assert act_res["captcha_detected"] is True
        assert act_res["blocked_reason"] == "captcha_interaction_forbidden"
        assert act_res["needs_human_reason"] == "captcha"

        click_calls = [
            call for call in fake_browser.cdp_calls if call[0] == "Input.dispatchMouseEvent"
        ]
        assert click_calls == []
    finally:
        await driver.close_all()
        await engine.dispose()


@pytest.mark.asyncio
async def test_hermes_browser_driver_fetch_otp_and_blocks_off_domain_verify_url(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_offline_ssrf_resolver(monkeypatch)
    fake_browser = _FakeIsolatedBrowser()
    engine = create_db_engine(test_settings.database_url)
    uow_factory = make_uow_factory(create_session_factory(engine))

    mock_broker = MagicMock()
    mock_broker.resolve_otp_account = AsyncMock(
        return_value=SimpleNamespace(
            account_id=42,
            id=42,
            label="ops-primary",
            email_address="ops@toolbox24.org",
        )
    )
    mock_broker.poll_once = AsyncMock(
        side_effect=[
            {"found": True, "verify_url": "https://evil-phish.example/verify?t=abc"},
            {"found": True, "otp_code": "482910"},
        ]
    )

    driver = HermesBrowserDriver(
        settings=test_settings,
        uow_factory=uow_factory,
        browser_use=BrowserUseAdapter(settings=test_settings),
        politeness=DomainPolitenessLimiter(min_interval_seconds=0.0),
        otp_broker=mock_broker,
        isolated_browser_factory=lambda **_kw: fake_browser,
    )

    try:
        opened = await driver.open_session(url="https://example.com/register")
        sid = opened["session_id"]

        bad_otp = await driver.fetch_otp(sid, hint="example.com")
        assert bad_otp["ok"] is False
        assert bad_otp["found"] is False
        assert bad_otp["off_domain_verify_url"] is True

        good_otp = await driver.fetch_otp(sid, hint="example.com")
        assert good_otp["ok"] is True
        assert good_otp["found"] is True
        assert good_otp["otp_code"] == "482910"
    finally:
        await driver.close_all()
        await engine.dispose()


@pytest.mark.asyncio
async def test_hermes_browser_finish_enforces_tier1_approval_and_persists_state(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_offline_ssrf_resolver(monkeypatch)
    engine = create_db_engine(test_settings.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)
    uow_factory = make_uow_factory(session_factory)
    bus = EventBusClient()
    config_service = ConfigService(uow_factory, DynamicConfigStore(), bus, test_settings)
    vault = VaultCrypto([test_settings.vault_key.get_secret_value().encode("ascii")])
    adapter = BrowserUseAdapter(settings=test_settings)

    browsers: list[_FakeIsolatedBrowser] = []

    def _make_browser(**_kw: Any) -> _FakeIsolatedBrowser:
        inst = _FakeIsolatedBrowser()
        browsers.append(inst)
        return inst

    driver = HermesBrowserDriver(
        settings=test_settings,
        uow_factory=uow_factory,
        browser_use=adapter,
        politeness=DomainPolitenessLimiter(min_interval_seconds=0.0),
        isolated_browser_factory=_make_browser,
    )
    svc = BacklinkFunnelService(
        settings=test_settings,
        uow_factory=uow_factory,
        config_service=config_service,
        search_router=MagicMock(),
        http_client=MagicMock(),
        lychee=MagicMock(),
        catalog=MagicMock(),
        browser_use=adapter,
        github_sync=MagicMock(),
        hermes_browser=driver,
        politeness=DomainPolitenessLimiter(min_interval_seconds=0.0),
        vault=vault,
    )

    try:
        async with uow_factory() as uow:
            action, _ = await uow.backlinks.create_or_get(
                funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
                target_url="https://example.com/submit",
                canonical_url_key=canonical_url_key("https://example.com/submit"),
                target_domain=canonical_domain("https://example.com/submit"),
                status=BacklinkActionStatus.PENDING_APPROVAL.value,
                payload={"tool_name": "Toolbox24"},
            )
            action_id = int(action["id"])

        opened = await svc.hermes_browser_open(action_id=action_id, actor_id="mcp:hermes")
        sid = str(opened["session_id"])

        with pytest.raises(PolicyDeniedError) as exc_rbac:
            await svc.hermes_browser_finish(
                sid,
                outcome="submitted",
                actor_id="mcp:hermes",
                actor_scopes={"agent:mcp"},
            )
        assert exc_rbac.value.code == "BACKLINK_APPROVAL_REQUIRED"
        assert browsers[0].closed is True

        still_pending = await svc.get_action(action_id)
        assert still_pending["status"] == BacklinkActionStatus.PENDING_APPROVAL.value

        await svc.approve_action(
            action_id,
            enqueue_execution=False,
            actor_id="dashboard:owner",
            actor_scopes={"admin:*"},
            correlation_id="test-approve",
        )

        opened2 = await svc.hermes_browser_open(action_id=action_id, actor_id="mcp:hermes")
        sid2 = str(opened2["session_id"])
        act2 = await svc.hermes_browser_act(sid2, action="fill", selector="#tool_name", value="Toolbox24")
        assert act2["ok"] is True

        done = await svc.hermes_browser_finish(
            sid2,
            outcome="submitted",
            result_url="https://example.com/listing/toolbox24",
            summary="Submitted directory form",
            detected_fields=["tool_name"],
            actor_id="mcp:hermes",
            actor_scopes={"agent:mcp"},
        )
        assert done["outcome"] == "submitted"
        assert done["session_saved"] is True
        assert done["screenshot_path"] == f"action_{action_id}.png"
        assert adapter.resolve_screenshot_path(f"action_{action_id}.png").is_file()

        final_action = await svc.get_action(action_id)
        assert final_action["status"] == BacklinkActionStatus.SUBMITTED.value
        assert final_action["result_url"] == "https://example.com/listing/toolbox24"

        async with uow_factory() as uow:
            sess_row = await uow.backlink_sessions.get_latest_for_domain("example.com")
        assert sess_row is not None
        assert sess_row["storage_state_enc"]
        decrypted_blob = vault.decrypt_json(sess_row["storage_state_enc"])
        assert "session_id" in json.dumps(decrypted_blob)
        loaded_state, _, _ = await svc._load_domain_session(
            target_domain="example.com",
            workspace_account_id=None,
        )
        assert loaded_state is not None
        assert json.loads(loaded_state)["cookies"][0]["name"] == "session_id"
    finally:
        await driver.close_all()
        await bus.close()
        await engine.dispose()


async def test_hermes_browser_driver_caps_sessions_and_releases_shared_bot_tab(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "hermes_cap.db"
    engine = create_db_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    uow_factory = make_uow_factory(create_session_factory(engine))
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{db_path}",
        app_secret="test-secret-hermes-cap",
        shared_browser_enabled=True,
        shared_browser_max_bot_tabs=1,
    )
    fake_shared_mgr = SimpleNamespace(
        prepare_bot_tab=AsyncMock(return_value={"id": "bot-tab-1", "url": "https://example.com/1"}),
        navigate=AsyncMock(return_value={"url": "https://example.com/1"}),
        restore_tab_session=AsyncMock(),
        eval_js=AsyncMock(
            return_value={
                "url": "https://example.com/1",
                "title": "Submit Tool",
                "captcha_signals": [],
                "fields": [],
                "text_excerpt": "Ready",
            }
        ),
        export_domain_cookies=AsyncMock(return_value=None),
        capture_screenshot_bytes=AsyncMock(return_value=None),
    )
    fake_shared_svc = SimpleNamespace(
        acquire_bot_lease=AsyncMock(return_value={"lease_state": "bot_control"}),
        release_bot_lease=AsyncMock(),
        is_bot_cancel_requested=AsyncMock(return_value=False),
        get_other_bound_tab_ids=AsyncMock(return_value=set()),
        get_human_bound_tab_ids=AsyncMock(return_value=set()),
        release_bot_tab=AsyncMock(return_value={"closed": True}),
    )

    driver = HermesBrowserDriver(
        settings=settings,
        uow_factory=uow_factory,
        browser_use=BrowserUseAdapter(settings=settings),
        shared_browser_manager=fake_shared_mgr,  # type: ignore[arg-type]
        shared_browser_service=fake_shared_svc,  # type: ignore[arg-type]
    )
    try:
        with patch.object(
            driver_mod, "resolve_and_validate_host", new=AsyncMock(return_value="93.184.216.34")
        ):
            s1 = await driver.open_session(url="https://example.com/1")
            assert s1["mode"] == "shared"
            assert driver._sessions[s1["session_id"]].tab_id == "bot-tab-1"

            # While max_bot_tabs=1 slot is occupied, opening a second concurrent session fails fast
            with pytest.raises(ConflictError, match="Maximum concurrent Hermes browser sessions"):
                await driver.open_session(url="https://example.com/2")

            # Closing session 1 releases shared bot tab + bot lease, allowing the next session
            await driver.close_session(s1["session_id"])
            fake_shared_svc.release_bot_tab.assert_awaited_once()
            fake_shared_svc.release_bot_lease.assert_awaited_once()

            s2 = await driver.open_session(url="https://example.com/2")
            assert s2["mode"] == "shared"
    finally:
        await driver.close_all()
        await engine.dispose()
