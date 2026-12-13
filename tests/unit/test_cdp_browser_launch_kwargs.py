"""Unit test ensuring Browser('chromium') never receives forbidden captcha_solver kwarg."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

from oas.config import Settings
from oas.infra.browser_use_adapter import build_scrubbed_subprocess_env
from oas.infra.cdp_browser_driver import CdpBrowserDriver


async def test_cdp_browser_chromium_omits_captcha_solver_and_sets_env_off(
    test_settings: Settings, tmp_path: Path
) -> None:
    captured_args: list[tuple[tuple[object, ...], dict[str, object]]] = []

    class _FakeBrowser:
        def __init__(self, *args: object, **kwargs: object) -> None:
            if "captcha_solver" in kwargs:
                raise ValueError("Browser('chromium') does not take captcha_solver=")
            captured_args.append((args, kwargs))

        async def start(self) -> None:
            return None

    fake_mod = ModuleType("browser_use")
    fake_mod.Browser = _FakeBrowser  # type: ignore[attr-defined]

    driver = CdpBrowserDriver(
        settings=test_settings,
        uow_factory=MagicMock(),
        browser_use=MagicMock(),
    )
    with (
        patch.dict(sys.modules, {"browser_use": fake_mod}),
        patch("oas.infra.cdp_browser_driver.ensure_vendor_sys_path"),
        patch("oas.infra.cdp_browser_driver.resolve_chromium_executable", return_value="chrome"),
    ):
        await driver._create_isolated_browser(
            headless=True,
            profile_dir=tmp_path / "prof",
            allowed_domains=["example.org"],
        )

    assert len(captured_args) == 1
    assert "captcha_solver" not in captured_args[0][1]

    env = build_scrubbed_subprocess_env(provider="openai", llm_api_key="sk-test", llm_base_url="https://api.openai.com/v1")
    assert env["BU_CAPTCHA_SOLVER"] == "off"
