"""Unit tests for sandboxed BrowserUseAdapter and scrubbed subprocess isolation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from oas.config import Settings
from oas.container import ServiceContainer
from oas.domain.backlink_payload import normalize_and_upgrade_payload
from oas.domain.errors import SSRFBlockedError
from oas.infra._browser_use_runner import (
    BrowserUseStructuredOutput,
    MilestoneProgressTracker,
    _build_strict_browser_guide,
    _extract_structured_fallback,
    register_milestone_tools,
)
from oas.infra.browser_use_adapter import (
    BrowserActionResult,
    BrowserUseAdapter,
    build_scrubbed_subprocess_env,
    resolve_browser_llm_config,
)
from oas.infra.http_safe import resolve_and_validate_host as real_resolve_and_validate_host


def test_build_scrubbed_subprocess_env_strips_all_oas_secrets() -> None:
    dirty_env = {
        "PATH": "/usr/bin",
        "HOME": "/home/worker",
        "OAS_API_KEY": "sk-secret-master",
        "OAS_AGENT_KEY": "sk-secret-agent",
        "OAS_VAULT_KEY": "fernet-secret",
        "OAS_GITHUB_TOKEN": "ghp_secret",
        "OAS_DATABASE_URL": "sqlite+aiosqlite:///prod.db",
        "GOOGLE_API_KEY": "leaked-default-key",
        "OPENAI_API_KEY": "leaked-openai-key",
    }
    env = build_scrubbed_subprocess_env(
        provider="gemini",
        llm_api_key="gemini-only-key",
        source_env=dirty_env,
    )
    assert env["GOOGLE_API_KEY"] == "gemini-only-key"
    assert env["BROWSER_USE_AUTO_LOGIN"] == "false"
    assert env["ANONYMIZED_TELEMETRY"] == "false"
    assert not any(k.startswith("OAS_") for k in env)
    assert "OPENAI_API_KEY" not in env


def test_resolve_screenshot_path_blocks_traversal(test_settings: Settings, tmp_path: Path) -> None:
    test_settings.backlink_screenshots_dir = tmp_path / "shots"
    adapter = BrowserUseAdapter(settings=test_settings)
    safe = adapter.resolve_screenshot_path("../evil/action_9.png")
    assert safe.parent == (tmp_path / "shots").resolve()
    assert safe.name == "action_9.png"


async def test_browser_use_adapter_blocks_ssrf_and_sanitizes_output(
    test_settings: Settings,
    tmp_path: Path,
) -> None:
    test_settings.browser_use_enabled = True
    test_settings.llm_api_key = test_settings.api_key  # type: ignore[assignment]
    test_settings.backlink_screenshots_dir = tmp_path / "shots"
    adapter = BrowserUseAdapter(settings=test_settings)

    with pytest.raises(SSRFBlockedError):
        await adapter.run_task(
            action_id=1,
            target_url="http://127.0.0.1:8766/admin",
            task_prompt="test",
        )

    with pytest.raises(SSRFBlockedError):
        await adapter.run_task(
            action_id=2,
            target_url="file:///etc/passwd",
            task_prompt="test",
        )

    captured_calls: list[dict[str, Any]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            spec = json.loads((input or b"{}").decode("utf-8"))
            captured_calls[-1]["spec"] = spec
            shot_p = Path(spec["screenshot_path"])
            shot_p.parent.mkdir(parents=True, exist_ok=True)
            shot_p.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
            out = {
                "available": True,
                "success": True,
                "submitted": True,
                "needs_human_action": True,
                "human_reason": "captcha",
                "extracted_url": "http://169.254.169.254/latest/meta-data",
                "detected_fields": ["name", "url"],
                "requires_reciprocal_link": False,
                "summary": "Hit captcha gate",
                "judgement": {"success": False, "captcha": True, "prompt_injection": False},
                "screenshot_path": str(shot_p),
                "steps_taken": 4,
                "cost_usd": 0.0021,
                "error": None,
            }
            return json.dumps(out).encode("utf-8"), b""

    async def _fake_exec(*cmd: str, **kwargs: Any) -> _FakeProc:
        captured_calls.append({"cmd": cmd, "env": kwargs.get("env"), "cwd": kwargs.get("cwd")})
        return _FakeProc()

    async def _fake_resolve(host: str, port: int) -> str:
        if host == "example.org":
            return "93.184.216.34"
        return await real_resolve_and_validate_host(host, port)

    with (
        patch.object(BrowserUseAdapter, "is_available", return_value=True),
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", side_effect=_fake_resolve),
        patch.object(asyncio, "create_subprocess_exec", side_effect=_fake_exec),
    ):
        res = await adapter.run_task(
            action_id=77,
            target_url="https://example.org/submit",
            task_prompt="Submit site",
            dry_run=False,
        )

    assert len(captured_calls) == 1
    sub_env = captured_calls[0]["env"]
    assert sub_env["BROWSER_USE_AUTO_LOGIN"] == "false"
    assert not any(k.startswith("OAS_") for k in sub_env)
    assert captured_calls[0]["spec"]["allowed_domains"] == ["example.org", "*.example.org"]
    assert res.needs_human_action is True
    assert res.human_reason == "captcha"
    # Unsafe metadata IP extracted_url must be sanitized away post-run
    assert res.extracted_url is None
    assert res.screenshot_path == "action_77.png"
    assert res.steps_taken == 4
    assert res.cost_usd == pytest.approx(0.0021)


def test_runner_build_llm_ollama_and_judgement_normalization() -> None:
    from oas.infra._browser_use_runner import (
        _build_llm,
        _normalize_ollama_v1_url,
        _serialize_judgement,
    )

    assert _normalize_ollama_v1_url("http://127.0.0.1:11434") == "http://127.0.0.1:11434/v1"
    ollama_llm = _build_llm("ollama", "qwen2.5:7b", "http://127.0.0.1:11434")
    assert ollama_llm.model == "qwen2.5:7b"

    # browser-use==1.0.12 ChatGoogle must construct cleanly without unexpected temperature kwarg
    gemini_llm = _build_llm("gemini", "gemini-2.5-flash", None)
    assert gemini_llm.model == "gemini-2.5-flash"

    norm = _serialize_judgement(
        {
            "success": False,
            "bot_block_or_captcha_detected": True,
            "prompt_injection_detected": True,
            "reasoning": "Cloudflare gate detected",
        }
    )
    assert norm is not None
    assert norm["captcha"] is True
    assert norm["prompt_injection"] is True


async def test_browser_use_strict_env_llm_key_and_agent_discover(
    test_settings: Settings,
    tmp_path: Path,
) -> None:
    test_settings.browser_use_enabled = True
    test_settings.browser_use_llm_api_key = None
    test_settings.llm_api_key = None
    test_settings.browser_use_llm_provider = "gemini"
    test_settings.backlink_screenshots_dir = tmp_path / "shots"
    adapter = BrowserUseAdapter(settings=test_settings)

    async def _fake_resolve(host: str, port: int) -> str:
        if host in {"example.org", "alternativeto.net"}:
            return "93.184.216.34"
        return await real_resolve_and_validate_host(host, port)

    # Without .env LLM key, strictly reject instead of falling back to Playwright or os.environ
    with (
        patch.dict("os.environ", {"GOOGLE_API_KEY": "ambient-env-ignored"}, clear=False),
        patch.object(BrowserUseAdapter, "is_agent_available", return_value=True),
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", side_effect=_fake_resolve),
    ):
        missing_res = await adapter.run_task(
            action_id=87,
            target_url="https://example.org/submit",
            task_prompt="Fill site details",
            dry_run=True,
        )
        missing_disc = await adapter.discover_with_browser(
            queries=["free tool directory submit"],
            limit=5,
        )

    assert missing_res.success is False
    assert missing_res.human_reason == "missing_llm_key"
    assert ".env" in (missing_res.error or "")
    assert missing_disc["success"] is False
    assert ".env" in (missing_disc["error"] or "")

    # With .env LLM key set, strictly execute agent_task & agent_discover (no Playwright fallback)
    test_settings.llm_api_key = test_settings.api_key  # type: ignore[assignment]
    specs: list[dict[str, Any]] = []

    class _FakeAgentProc:
        returncode = 0

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            spec = json.loads((input or b"{}").decode("utf-8"))
            specs.append(spec)
            if spec.get("action") == "agent_discover":
                return (
                    json.dumps(
                        {
                            "available": True,
                            "success": True,
                            "discovered": [
                                {"url": "https://alternativeto.net/software/add/", "title": "AlternativeTo"},
                                {"url": "http://127.0.0.1:8080/internal", "title": "Unsafe Local"},
                            ],
                        }
                    ).encode("utf-8"),
                    b"",
                )
            shot_p = Path(spec["screenshot_path"])
            shot_p.parent.mkdir(parents=True, exist_ok=True)
            shot_p.write_bytes(b"\x89PNG\r\n\x1a\nagent")
            return (
                json.dumps(
                    {
                        "available": True,
                        "success": True,
                        "submitted": False,
                        "needs_human_action": False,
                        "detected_fields": ["name", "url", "description"],
                        "requires_reciprocal_link": False,
                        "summary": "Filled form in browser-use LLM agent preview",
                        "judgement": {"success": True, "captcha": False, "prompt_injection": False},
                        "screenshot_path": str(shot_p),
                        "steps_taken": 2,
                        "cost_usd": 0.001,
                    }
                ).encode("utf-8"),
                b"",
            )

    async def _fake_exec(*cmd: str, **kwargs: Any) -> _FakeAgentProc:
        return _FakeAgentProc()

    with (
        patch.object(BrowserUseAdapter, "is_agent_available", return_value=True),
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", side_effect=_fake_resolve),
        patch.object(asyncio, "create_subprocess_exec", side_effect=_fake_exec),
    ):
        run_res = await adapter.run_task(
            action_id=88,
            target_url="https://example.org/submit",
            task_prompt="Fill site details",
            dry_run=True,
            form_data={"site_name": "Toolbox24", "site_url": "https://toolbox24.org"},
        )
        disc_res = await adapter.discover_with_browser(
            queries=["free tool directory submit"],
            limit=5,
        )

    assert specs[0]["action"] == "agent_task"
    assert specs[1]["action"] == "agent_discover"
    assert run_res.success is True
    assert run_res.detected_fields == ["name", "url", "description"]
    assert disc_res["success"] is True
    assert len(disc_res["discovered"]) == 1
    assert disc_res["discovered"][0]["url"] == "https://alternativeto.net/software/add/"


def test_browser_runtime_vendor_paths_and_chromium_fallback(tmp_path: Path) -> None:
    import os

    from oas.infra.browser_runtime import (
        ensure_vendor_sys_path,
        resolve_chromium_executable,
        vendor_python_paths,
    )

    vpaths = vendor_python_paths()
    assert any(p.name == "browser-use" for p in vpaths)
    ensure_vendor_sys_path()

    # Simulate stale default Playwright path where a different chromium revision directory exists
    fake_cache = tmp_path / "ms-playwright"
    fake_exe = (
        fake_cache
        / "chromium_headless_shell-1243"
        / "chrome-headless-shell-win64"
        / "chrome-headless-shell.exe"
    )
    fake_exe.parent.mkdir(parents=True, exist_ok=True)
    fake_exe.write_bytes(b"stub-exe")

    resolved = resolve_chromium_executable(
        default_path=str(fake_cache / "chromium_headless_shell-9999" / "missing.exe"),
        prefer_full_chrome=False,
        root=tmp_path,
        env={"PLAYWRIGHT_BROWSERS_PATH": str(fake_cache)},
    )
    assert resolved == str(fake_exe)

    sub_env = build_scrubbed_subprocess_env(
        provider="gemini",
        llm_api_key=None,
        source_env={"PATH": os.environ.get("PATH", ""), "OAS_API_KEY": "secret"},
    )
    assert "vendor" in sub_env.get("PYTHONPATH", "").lower()
    assert not any(k.startswith("OAS_") for k in sub_env)


def test_browser_use_native_chromium_and_agent_construction() -> None:
    from browser_use import Agent, Browser, Tools

    from oas.infra._browser_use_runner import (
        BrowserUseStructuredOutput,
        _build_llm,
        _build_strict_browser_guide,
    )
    from oas.infra.browser_runtime import ensure_vendor_sys_path, resolve_chromium_executable

    ensure_vendor_sys_path()
    exe = resolve_chromium_executable(prefer_full_chrome=False)
    browser = Browser(
        "chromium",
        headless=True,
        executable_path=exe,
        allowed_domains=["example.org", "*.example.org"],
        keep_alive=True,
        block_ip_addresses=True,
    )
    tools = Tools()

    @tools.action("Poll Google Workspace Gmail for an email OTP code or verification link")
    async def fetch_workspace_verification_otp(hint: str = "") -> str:
        return f"none:{hint}"

    llm = _build_llm("ollama", "qwen2.5:7b", None)
    guide = _build_strict_browser_guide(
        otp_enabled=True,
        otp_email="support@toolbox24.org",
        has_portal_password=False,
        dry_run=True,
    )
    agent = Agent(
        task="Inspect form",
        llm=llm,
        browser=browser,
        tools=tools,
        extend_system_message=guide,
        output_model_schema=BrowserUseStructuredOutput,
    )
    assert browser.kind == "chromium"
    assert "fetch_workspace_verification_otp" in agent.extend_system_message


def test_sanitize_cdp_cookies_strips_unsupported_fields() -> None:
    from oas.infra.browser_runtime import sanitize_cdp_cookies

    raw = [
        {
            "name": "cf_clearance",
            "value": "abc",
            "domain": ".example.org",
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "sameSite": "None",
            "expires": -1,
            "size": 15,
            "session": True,
            "partitionKey": {"topLevelSite": "https://example.org"},
        },
        {"name": "", "value": "ignored", "domain": ".example.org"},
    ]
    cleaned = sanitize_cdp_cookies(raw)
    assert len(cleaned) == 1
    assert cleaned[0] == {
        "name": "cf_clearance",
        "value": "abc",
        "domain": ".example.org",
        "path": "/",
        "secure": True,
        "httpOnly": True,
        "sameSite": "None",
    }


def test_resolve_browser_llm_config_inherits_nvidia_nim_from_oas_llm_env(
    test_settings: Settings,
) -> None:
    cfg = test_settings.model_copy(
        update={
            "browser_use_llm_provider": "auto",
            "browser_use_llm_model": "",
            "browser_use_llm_api_key": None,
            "browser_use_llm_base_url": None,
            "llm_api_key": SecretStr("nvapi-test-secret"),
            "llm_base_url": "https://integrate.api.nvidia.com/v1",
            "llm_model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        }
    )
    resolved = resolve_browser_llm_config(cfg)
    assert resolved.configured is True
    assert resolved.provider == "openai"
    assert resolved.model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert resolved.base_url == "https://integrate.api.nvidia.com/v1"
    assert resolved.api_key == "nvapi-test-secret"
    assert resolved.source == "oas_llm_env"


def test_resolve_browser_llm_config_explicit_browser_use_overrides_oas_llm(
    test_settings: Settings,
) -> None:
    cfg = test_settings.model_copy(
        update={
            "browser_use_llm_provider": "gemini",
            "browser_use_llm_model": "gemini-2.5-flash",
            "browser_use_llm_api_key": SecretStr("AIzaSyTestOverrideKey"),
            "browser_use_llm_base_url": None,
            "llm_api_key": SecretStr("nvapi-should-not-override"),
            "llm_base_url": "https://integrate.api.nvidia.com/v1",
            "llm_model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        }
    )
    resolved = resolve_browser_llm_config(cfg)
    assert resolved.configured is True
    assert resolved.provider == "gemini"
    assert resolved.model == "gemini-2.5-flash"
    assert resolved.api_key == "AIzaSyTestOverrideKey"
    assert resolved.source == "browser_use_env"


def test_resolve_browser_llm_config_rejects_mismatched_provider_and_env_key(
    test_settings: Settings,
) -> None:
    cfg = test_settings.model_copy(
        update={
            "browser_use_llm_provider": "gemini",
            "browser_use_llm_model": "gemini-2.5-flash",
            "browser_use_llm_api_key": None,
            "browser_use_llm_base_url": None,
            "llm_api_key": SecretStr("nvapi-nvidia-key-only"),
            "llm_base_url": "https://integrate.api.nvidia.com/v1",
            "llm_model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        }
    )
    resolved = resolve_browser_llm_config(cfg)
    assert resolved.configured is False
    assert resolved.api_key is None
    assert resolved.source == "unconfigured"
    assert resolved.error is not None and "conflicts" in resolved.error


def test_runner_extract_structured_fallback_parses_markdown_json() -> None:
    raw_text = (
        "Completed inspection:\n```json\n"
        '{"submitted": false, "needs_human_action": false, "summary": "Form ready", '
        '"detected_fields": ["name", "url"]}\n```'
    )
    parsed = _extract_structured_fallback(raw_text, BrowserUseStructuredOutput)
    assert parsed["summary"] == "Form ready"
    assert parsed["detected_fields"] == ["name", "url"]
    assert _extract_structured_fallback("plain text without json", BrowserUseStructuredOutput) == {}


async def test_browser_use_adapter_includes_tab_id_in_subprocess_spec(
    test_settings: Settings,
) -> None:
    import json

    from oas.infra.browser_use_adapter import BrowserUseAdapter

    cfg = test_settings.model_copy(
        update={
            "browser_use_enabled": True,
            "browser_use_llm_provider": "openai",
            "browser_use_llm_model": "gpt-4o-mini",
            "browser_use_llm_api_key": SecretStr("sk-test-123"),
        }
    )
    adapter = BrowserUseAdapter(settings=cfg)
    captured_specs: list[dict[str, object]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
            assert input is not None
            captured_specs.append(json.loads(input.decode("utf-8")))
            payload = {
                "submitted": True,
                "needs_human_action": False,
                "summary": "Submitted on pinned tab",
                "steps_taken": 2,
                "cost_usd": 0.01,
            }
            return (json.dumps(payload).encode("utf-8"), b"")

        def kill(self) -> None:
            pass

        async def wait(self) -> int:
            return 0

    async def _fake_exec(*args: object, **kwargs: object) -> _FakeProc:
        return _FakeProc()

    with (
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
    ):
        res = await adapter.run_task(
            action_id=101,
            target_url="https://example.org/submit",
            task_prompt="Submit site",
            dry_run=False,
            cdp_url="http://127.0.0.1:9222",
            shared_browser=True,
            tab_id="TAB_PINNED_99",
        )

    assert res.submitted is True
    assert len(captured_specs) == 1
    assert captured_specs[0]["shared_browser"] is True
    assert captured_specs[0]["tab_id"] == "TAB_PINNED_99"


def test_resolve_browser_harness_env_overrides_unwritable_paths(tmp_path: Path) -> None:
    import os

    from oas.infra.browser_runtime import _socket_path_fits, resolve_browser_harness_env

    # A regular file blocking /.config simulates an unwritable/read-only home or parent dir cross-platform.
    blocked_home = tmp_path / "blocked_home"
    blocked_home.write_text("not-a-directory", encoding="utf-8")
    blocked_runtime = blocked_home / ".config" / "browser-harness" / "runtime"

    app_root = tmp_path / "app"
    app_root.mkdir()

    resolved = resolve_browser_harness_env(
        root=app_root,
        env={
            "HOME": str(blocked_home),
            "BH_HOME": str(blocked_home / ".config" / "browser-harness"),
            "BH_RUNTIME_DIR": str(blocked_runtime),
            "XDG_CONFIG_HOME": str(blocked_home / ".config"),
        },
    )

    for key in (
        "BH_HOME",
        "BH_CONFIG_DIR",
        "BH_RUNTIME_DIR",
        "BH_TMP_DIR",
        "BH_AGENT_WORKSPACE",
        "BROWSER_USE_CONFIG_DIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
    ):
        p = Path(resolved[key])
        assert p.is_dir(), f"{key} directory was not created: {p}"
        assert blocked_home not in p.parents and p != blocked_home

    custom_rt = tmp_path / "rt"
    custom_home = tmp_path / "custom-bh"
    preserved = resolve_browser_harness_env(
        root=app_root,
        env={
            "BH_HOME": str(custom_home),
            "BH_RUNTIME_DIR": str(custom_rt),
        },
    )
    assert Path(preserved["BH_HOME"]) == custom_home.resolve()
    assert Path(preserved["BH_RUNTIME_DIR"]) == custom_rt.resolve()

    short_dir = Path("/tmp/oas-bh-u1000/rt")
    long_dir = Path("/" + ("very_long_segment/" * 6) + "rt")
    with patch.object(os, "name", "posix"):
        assert _socket_path_fits(short_dir) is True
        assert _socket_path_fits(long_dir) is False


def test_browser_harness_spawnlock_works_with_unwritable_home_in_subprocess(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    blocked_home = tmp_path / "ro_home"
    blocked_home.write_text("readonly-sentinel", encoding="utf-8")

    scrubbed = build_scrubbed_subprocess_env(
        provider="gemini",
        llm_api_key="test-key",
        source_env={
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "TMP": os.environ.get("TMP", str(tmp_path)),
            "TEMP": os.environ.get("TEMP", str(tmp_path)),
            "TMPDIR": os.environ.get("TMPDIR", ""),
            "HOME": str(blocked_home),
            "USERPROFILE": str(blocked_home),
            "OAS_API_KEY": "secret-should-not-leak",
            "OAS_PLAYWRIGHT_EXECUTABLE_PATH": "/opt/chromium/chrome",
        },
    )
    assert "OAS_API_KEY" not in scrubbed
    assert scrubbed["PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"] == "/opt/chromium/chrome"

    script = (
        "import oas.infra._browser_use_runner; "
        "from browser_harness import _ipc as ipc, admin; "
        "from browser_use.browser.browser import _check_socket_path; "
        "from browser_use.config import CONFIG; "
        "_check_socket_path('bu99571362'); "
        "lock = admin._spawn_lock('bu99571362'); "
        "lock.__enter__(); "
        "lock.__exit__(None, None, None); "
        "print(str(lock.path)); "
        "print(str(CONFIG.BROWSER_USE_CONFIG_DIR))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        env=scrubbed,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}"
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 2
    lock_path = Path(lines[0])
    bu_cfg_dir = Path(lines[1])
    assert lock_path.name == "bu-bu99571362.spawnlock"
    assert lock_path.is_file()
    assert lock_path.parent.resolve() == Path(scrubbed["BH_RUNTIME_DIR"]).resolve()
    assert bu_cfg_dir.resolve() == Path(scrubbed["BROWSER_USE_CONFIG_DIR"]).resolve()
    assert blocked_home not in lock_path.parents
    assert blocked_home not in bu_cfg_dir.parents


def test_build_strict_browser_guide_persistent_tab_rule_for_shared_browser() -> None:
    guide_shared = _build_strict_browser_guide(
        otp_enabled=False,
        otp_email="",
        has_portal_password=False,
        dry_run=False,
        shared_browser=True,
    )
    guide_isolated = _build_strict_browser_guide(
        otp_enabled=False,
        otp_email="",
        has_portal_password=False,
        dry_run=False,
        shared_browser=False,
    )
    assert "PERSISTENT JOB TAB RULE" in guide_shared
    assert "NEVER call new_tab()" in guide_shared
    assert "PERSISTENT JOB TAB RULE" not in guide_isolated


async def test_milestone_tools_complete_task_stops_cleanly_and_parses_result(
    migrated_settings: Settings,
    tmp_path: Path,
) -> None:
    from browser_use import Tools

    progress_path = tmp_path / "progress.json"
    auth_events: list[dict[str, Any]] = []
    tracker = MilestoneProgressTracker(progress_path, auth_events=auth_events)
    tools = Tools()
    register_milestone_tools(tools, tracker)

    fn_map = {tool.function.__name__: tool.function for tool in tools.functions}
    rec_fn = fn_map["record_progress"]
    done_fn = fn_map["complete_task"]

    rec_res = await rec_fn(
        stage="logged_in",
        auth_method="google_sso",
        username="tania",
        notes="Signed in via Google",
    )
    assert "stage=logged_in" in str(rec_res.extracted_content)
    assert not tracker.completion_event.is_set()

    done_res = await done_fn(
        result_url="https://pypi.org/user/toolbox24/",
        profile_url="https://pypi.org/user/toolbox24/",
        auth_method="google_sso",
        username="tania",
        backlink_placed=True,
        summary="Profile saved with https://toolbox24.org",
    )
    assert done_res.stop_signal is True
    assert tracker.completion_event.is_set()
    saved = json.loads(progress_path.read_text(encoding="utf-8"))
    assert saved["completed"] is True
    assert saved["stage"] == "completed"
    assert saved["profile_url"] == "https://pypi.org/user/toolbox24/"

    # Verify BrowserUseAdapter.run_task parses completed runner JSON cleanly
    migrated_settings.browser_use_enabled = True
    migrated_settings.browser_use_llm_api_key = SecretStr("test-key")
    migrated_settings.backlink_screenshots_dir = tmp_path / "shots"
    migrated_settings.shared_browser_profile_dir = tmp_path / "profiles"

    v2 = normalize_and_upgrade_payload(
        {},
        funnel="brand_profile",
        target_url="https://pypi.org/manage/account/",
        default_email="tania@toolbox24.me",
    )

    async def _fake_invoke_runner(**kwargs: Any) -> tuple[int, str, str, str | None, bool]:
        stdout_payload = {
            "available": True,
            "success": True,
            "submitted": True,
            "needs_human_action": False,
            "extracted_url": saved["result_url"],
            "result_url": saved["result_url"],
            "profile_url": saved["profile_url"],
            "auth_method_used": "google_sso",
            "username_used": "tania",
            "backlink_placed": True,
            "rescued_from_checkpoint": False,
            "milestones": saved["milestones"],
            "summary": "Completed via complete_task",
            "steps_taken": 4,
            "cost_usd": 0.0,
        }
        return 0, json.dumps(stdout_payload), "", None, False

    adapter = BrowserUseAdapter(settings=migrated_settings)
    with (
        patch.object(BrowserUseAdapter, "is_available", return_value=True),
        patch.object(BrowserUseAdapter, "_invoke_runner", side_effect=_fake_invoke_runner),
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
    ):
        res: BrowserActionResult = await adapter.run_task(
            action_id=101,
            target_url="https://pypi.org/manage/account/",
            task_prompt="Profile task",
            payload_v2=v2,
            dry_run=False,
        )

    assert res.success is True
    assert res.submitted is True
    assert res.extracted_url == "https://pypi.org/user/toolbox24/"
    assert res.profile_url == "https://pypi.org/user/toolbox24/"
    assert res.auth_method_used == "google_sso"
    assert res.username_used == "tania"
    assert res.backlink_placed is True
    assert len(res.milestones) == 2


async def test_timeout_after_profile_saved_rescues_and_commits_db_atomically(
    container: ServiceContainer,
    migrated_settings: Settings,
    tmp_path: Path,
) -> None:
    migrated_settings.browser_use_enabled = True
    migrated_settings.browser_use_llm_api_key = SecretStr("test-key")
    migrated_settings.backlink_screenshots_dir = tmp_path / "shots"
    migrated_settings.shared_browser_profile_dir = tmp_path / "profiles"

    with patch("oas.services.backlink_funnel_service.resolve_and_validate_host", return_value="93.184.216.34"):
        created = await container.backlinks.create_manual_action(
            funnel="brand_profile",
            action_type="profile_create",
            target_url="https://example.com/settings/profile",
            payload={"tool_slug": "oas-backlink-funnels"},
            actor_id="dashboard:owner",
            actor_scope="admin:*",
            correlation_id="test-timeout-rescue-create",
        )
        action_id = int(created["action"]["id"])
        await container.backlinks.approve_action(
            action_id,
            enqueue_execution=False,
            actor_id="dashboard:owner",
            actor_scopes={"admin:*"},
            correlation_id="test-timeout-rescue-approve",
        )

    async def _timeout_after_profile_saved(**kwargs: Any) -> tuple[int, str, str, str | None, bool]:
        tracker = MilestoneProgressTracker(tmp_path / "cp_profile.json")
        tracker.record_progress(stage="logged_in", auth_method="google_sso", username="toolbox24")
        tracker.record_progress(
            stage="profile_saved",
            auth_method="google_sso",
            username="toolbox24",
            profile_url="https://example.com/u/toolbox24",
            result_url="https://example.com/u/toolbox24",
        )
        kwargs["progress_out"].update(tracker.state)
        kwargs["state_out_ref"]["storage_state_json"] = json.dumps({"cookies": [{"name": "sid", "value": "1"}]})
        raise TimeoutError("subprocess hung trying to leave site")

    with (
        patch("oas.services.backlink_funnel_service.resolve_and_validate_host", return_value="93.184.216.34"),
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
        patch.object(BrowserUseAdapter, "is_available", return_value=True),
        patch.object(container.backlinks._browser_use, "_invoke_runner", side_effect=_timeout_after_profile_saved),
    ):
        executed = await container.backlinks.execute_action(
            action_id,
            actor_id="worker:backlinks",
            actor_scopes={"admin:*"},
            correlation_id="test-timeout-rescue-exec",
        )

    assert executed["status"] == "submitted"
    assert executed["result_url"] == "https://example.com/u/toolbox24"
    assert executed["payload"]["rescued_from_timeout"] is True
    assert executed["payload"]["profile_url"] == "https://example.com/u/toolbox24"

    async with container.uow_factory() as uow:
        cred = await uow.portal_credentials.find_by_backlink_action_id(action_id)
        assert cred is not None
        assert cred["username"] == "toolbox24"
        assert cred["auth_method"] == "oauth"
        assert executed["payload"]["auth_method_used"] == "google_sso"
        assert cred["profile_url"] == "https://example.com/u/toolbox24"

        sess = await uow.backlink_sessions.get_latest_for_domain("example.com")
        assert sess is not None
        assert sess["logged_in_confirmed"] is True

        dom = await uow.target_domains.get_by_domain("example.com")
        assert dom is not None
        assert dom["auth_state"] == "logged_in"

        jobs, _ = await uow.jobs.list_filtered(limit=50)
        action_jobs = [
            json.loads(j["payload_json"])
            for j in jobs
            if j.get("job_type") == "link_verify"
            and json.loads(j["payload_json"]).get("backlink_action_id") == action_id
        ]
        days = sorted(int(p["checkpoint_day"]) for p in action_jobs)
        assert days == [3, 14, 30]


async def test_timeout_after_logged_in_persists_session_and_domain_auth_state(
    container: ServiceContainer,
    migrated_settings: Settings,
    tmp_path: Path,
) -> None:
    migrated_settings.browser_use_enabled = True
    migrated_settings.browser_use_llm_api_key = SecretStr("test-key")
    migrated_settings.backlink_screenshots_dir = tmp_path / "shots"
    migrated_settings.shared_browser_profile_dir = tmp_path / "profiles"

    with patch("oas.services.backlink_funnel_service.resolve_and_validate_host", return_value="93.184.216.34"):
        created = await container.backlinks.create_manual_action(
            funnel="brand_profile",
            action_type="profile_create",
            target_url="https://login-first.example.org/manage/account/",
            payload={},
            actor_id="dashboard:owner",
            actor_scope="admin:*",
            correlation_id="test-timeout-login-create",
        )
        action_id = int(created["action"]["id"])
        await container.backlinks.approve_action(
            action_id,
            enqueue_execution=False,
            actor_id="dashboard:owner",
            actor_scopes={"admin:*"},
            correlation_id="test-timeout-login-approve",
        )

    async def _timeout_after_login(**kwargs: Any) -> tuple[int, str, str, str | None, bool]:
        tracker = MilestoneProgressTracker(tmp_path / "cp_login.json")
        tracker.record_progress(stage="logged_in", auth_method="google_sso", username="toolbox24")
        kwargs["progress_out"].update(tracker.state)
        kwargs["state_out_ref"]["storage_state_json"] = json.dumps({"cookies": [{"name": "auth", "value": "ok"}]})
        raise TimeoutError("timed out before opening profile settings")

    with (
        patch("oas.services.backlink_funnel_service.resolve_and_validate_host", return_value="93.184.216.34"),
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
        patch.object(BrowserUseAdapter, "is_available", return_value=True),
        patch.object(container.backlinks._browser_use, "_invoke_runner", side_effect=_timeout_after_login),
    ):
        executed = await container.backlinks.execute_action(
            action_id,
            actor_id="worker:backlinks",
            actor_scopes={"admin:*"},
            correlation_id="test-timeout-login-exec",
        )

    assert executed["status"] == "needs_human_action"
    assert executed["needs_human_reason"] == "timeout"

    async with container.uow_factory() as uow:
        sess = await uow.backlink_sessions.get_latest_for_domain("login-first.example.org")
        assert sess is not None
        assert sess["logged_in_confirmed"] is True

        dom = await uow.target_domains.get_by_domain("login-first.example.org")
        assert dom is not None
        assert dom["auth_state"] == "logged_in"

        cred = await uow.portal_credentials.find_latest_model_for_domain("login-first.example.org")
        assert cred is not None
        assert cred.username == "toolbox24"


@pytest.mark.asyncio
async def test_tier1_ultrafast_success_does_not_escalate(tmp_path: Path) -> None:
    from oas.infra.browser_use_adapter import _default_model_for_provider
    from oas.infra.llm_gateway import BudgetCheckResult, estimate_cost_usd

    assert _default_model_for_provider("browser_use") == "bu-ultrafast"
    assert estimate_cost_usd("bu-ultrafast", input_tokens=1_000_000, cached_tokens=0, output_tokens=1_000_000) == 1.44
    assert estimate_cost_usd("bu-fast", input_tokens=1_000_000, cached_tokens=0, output_tokens=1_000_000) == 0.72

    settings = Settings(
        data_dir=tmp_path,
        browser_use_enabled=True,
        browser_use_llm_provider="browser_use",
        browser_use_llm_api_key="bu_test_key",
    )
    mock_gw = MagicMock()
    mock_gw.check_budget = AsyncMock(
        return_value=BudgetCheckResult(True, None, 0, 100000, 0.0, 5.0, 0, 50000)
    )
    mock_gw.record_external_usage = AsyncMock()
    adapter = BrowserUseAdapter(settings=settings, llm_gateway=mock_gw)

    captured_specs: list[dict[str, object]] = []

    async def _fake_invoke(**kwargs: object) -> tuple[int, str, str, str | None, bool]:
        spec = kwargs["spec"]
        assert isinstance(spec, dict)
        captured_specs.append(spec)
        payload = {
            "available": True,
            "success": True,
            "submitted": True,
            "needs_human_action": False,
            "needs_escalation": False,
            "extracted_url": "https://dir.example.org/profile/me",
            "result_url": "https://dir.example.org/profile/me",
            "steps_taken": 4,
            "input_tokens": 1200,
            "cached_tokens": 200,
            "output_tokens": 150,
            "cost_usd": 0.004,
            "model": "bu-ultrafast",
        }
        return 0, json.dumps(payload), "", "{}", False

    with (
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
        patch.object(BrowserUseAdapter, "is_agent_available", return_value=True),
        patch.object(adapter, "_invoke_runner", side_effect=_fake_invoke),
    ):
        res = await adapter.run_task(
            action_id=101,
            target_url="https://dir.example.org/submit",
            task_prompt="Submit listing",
            dry_run=False,
        )

    assert len(captured_specs) == 1
    assert captured_specs[0]["mode"] == "ultrafast"
    assert captured_specs[0]["use_vision"] is False
    assert captured_specs[0]["judge"] is False
    assert res.success is True
    assert res.tier_used == "tier1_ultrafast"
    assert res.escalation_reason is None
    mock_gw.record_external_usage.assert_awaited_once()


@pytest.mark.asyncio
async def test_tier1_escalates_to_tier2_same_tab_and_records_both_tiers(tmp_path: Path) -> None:
    from oas.infra.llm_gateway import BudgetCheckResult

    settings = Settings(
        data_dir=tmp_path,
        browser_use_enabled=True,
        browser_use_llm_provider="browser_use",
        browser_use_llm_api_key="bu_test_key",
        browser_use_escalation_enabled=True,
        browser_use_escalation_model="bu-4.0",
        browser_use_escalation_max_steps=6,
    )
    mock_gw = MagicMock()
    mock_gw.check_budget = AsyncMock(
        return_value=BudgetCheckResult(True, None, 0, 100000, 0.0, 5.0, 0, 50000)
    )
    mock_gw.record_external_usage = AsyncMock()
    adapter = BrowserUseAdapter(settings=settings, llm_gateway=mock_gw)

    captured_specs: list[dict[str, object]] = []

    async def _fake_invoke(**kwargs: object) -> tuple[int, str, str, str | None, bool]:
        spec = kwargs["spec"]
        assert isinstance(spec, dict)
        captured_specs.append(spec)
        if len(captured_specs) == 1:
            progress_out = kwargs.get("progress_out")
            if isinstance(progress_out, dict):
                progress_out.update(
                    {
                        "stage": "logged_in",
                        "auth_method": "password",
                        "username": "toolbox24",
                        "milestones": [{"stage": "logged_in"}],
                    }
                )
            return (
                0,
                json.dumps(
                    {
                        "available": True,
                        "success": False,
                        "submitted": False,
                        "needs_human_action": False,
                        "needs_escalation": True,
                        "escalation_reason": "step_budget_exhausted",
                        "last_paused_url": "https://dir.example.org/settings/profile",
                        "steps_taken": 8,
                        "input_tokens": 2000,
                        "cached_tokens": 0,
                        "output_tokens": 300,
                        "cost_usd": 0.006,
                        "model": "bu-ultrafast",
                    }
                ),
                "",
                '{"cookies": [{"name": "sid", "value": "abc"}]}',
                False,
            )
        return (
            0,
            json.dumps(
                {
                    "available": True,
                    "success": True,
                    "submitted": True,
                    "needs_human_action": False,
                    "extracted_url": "https://dir.example.org/u/toolbox24",
                    "result_url": "https://dir.example.org/u/toolbox24",
                    "steps_taken": 3,
                    "input_tokens": 5000,
                    "cached_tokens": 500,
                    "output_tokens": 400,
                    "cost_usd": 0.045,
                    "model": "bu-4.0",
                }
            ),
            "",
            '{"cookies": [{"name": "sid", "value": "abc"}]}',
            False,
        )

    with (
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
        patch.object(BrowserUseAdapter, "is_agent_available", return_value=True),
        patch.object(adapter, "_invoke_runner", side_effect=_fake_invoke),
    ):
        res = await adapter.run_task(
            action_id=102,
            target_url="https://dir.example.org/submit",
            task_prompt="Register and add profile URL",
            dry_run=False,
            cdp_url="http://127.0.0.1:9222",
            shared_browser=True,
            tab_id="TAB_PERSISTENT_1",
        )

    assert len(captured_specs) == 2
    assert captured_specs[0]["mode"] == "ultrafast"
    assert captured_specs[0]["use_vision"] is False
    assert captured_specs[1]["mode"] == "default"
    assert captured_specs[1]["use_vision"] is True
    assert captured_specs[1]["model"] == "bu-4.0"
    assert captured_specs[1]["tab_id"] == "TAB_PERSISTENT_1"
    assert captured_specs[1]["cdp_url"] == "http://127.0.0.1:9222"
    assert "logged_in" in str(captured_specs[1].get("escalation_context") or "")
    assert res.success is True
    assert res.tier_used == "tier2_escalated"
    assert res.escalation_reason == "step_budget_exhausted"
    assert res.steps_taken == 11
    assert res.cost_usd == 0.051
    assert mock_gw.record_external_usage.await_count == 2


@pytest.mark.asyncio
async def test_no_escalation_on_captcha_or_budget_denial(tmp_path: Path) -> None:
    from oas.infra.llm_gateway import BudgetCheckResult

    settings = Settings(
        data_dir=tmp_path,
        browser_use_enabled=True,
        browser_use_llm_provider="browser_use",
        browser_use_llm_api_key="bu_test_key",
        browser_use_escalation_enabled=True,
    )
    mock_gw = MagicMock()
    mock_gw.check_budget = AsyncMock(
        return_value=BudgetCheckResult(True, None, 0, 100000, 0.0, 5.0, 0, 50000)
    )
    mock_gw.record_external_usage = AsyncMock()
    adapter = BrowserUseAdapter(settings=settings, llm_gateway=mock_gw)

    calls = 0

    async def _captcha_invoke(**kwargs: object) -> tuple[int, str, str, str | None, bool]:
        nonlocal calls
        calls += 1
        return (
            0,
            json.dumps(
                {
                    "available": True,
                    "success": False,
                    "submitted": False,
                    "needs_human_action": True,
                    "human_reason": "captcha",
                    "needs_escalation": False,
                    "steps_taken": 2,
                    "model": "bu-ultrafast",
                }
            ),
            "",
            None,
            False,
        )

    with (
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
        patch.object(BrowserUseAdapter, "is_agent_available", return_value=True),
        patch.object(adapter, "_invoke_runner", side_effect=_captcha_invoke),
    ):
        res = await adapter.run_task(
            action_id=103,
            target_url="https://dir.example.org/submit",
            task_prompt="Submit",
            dry_run=False,
        )
    assert calls == 1
    assert res.needs_human_action is True
    assert res.human_reason == "captcha"

    # Now verify budget denial stops Tier 2 escalation cleanly
    mock_gw.check_budget = AsyncMock(
        side_effect=[
            BudgetCheckResult(True, None, 0, 100000, 0.0, 5.0, 0, 50000),
            BudgetCheckResult(False, "daily USD cap reached", 90000, 100000, 5.1, 5.0, 40000, 50000),
        ]
    )
    calls = 0

    async def _needs_esc_invoke(**kwargs: object) -> tuple[int, str, str, str | None, bool]:
        nonlocal calls
        calls += 1
        return (
            0,
            json.dumps(
                {
                    "available": True,
                    "success": False,
                    "submitted": False,
                    "needs_human_action": False,
                    "needs_escalation": True,
                    "escalation_reason": "empty_ax_or_dom",
                    "steps_taken": 3,
                    "model": "bu-ultrafast",
                }
            ),
            "",
            None,
            False,
        )

    with (
        patch("oas.infra.browser_use_adapter.resolve_and_validate_host", return_value="93.184.216.34"),
        patch.object(BrowserUseAdapter, "is_agent_available", return_value=True),
        patch.object(adapter, "_invoke_runner", side_effect=_needs_esc_invoke),
    ):
        res_budget = await adapter.run_task(
            action_id=104,
            target_url="https://dir.example.org/submit",
            task_prompt="Submit",
            dry_run=False,
        )
    assert calls == 1
    assert res_budget.needs_human_action is True
    assert res_budget.human_reason == "llm_budget_exceeded"


def test_ax_secret_guard_and_mode_resolution() -> None:
    from oas.infra._browser_use_runner import _install_ax_secret_guard, _resolve_attempt_mode

    assert _resolve_attempt_mode("auto", attempt_vision=False, model="bu-ultrafast") == "ultrafast"
    assert _resolve_attempt_mode("auto", attempt_vision=True, model="bu-ultrafast") == "default"
    assert _resolve_attempt_mode("default", attempt_vision=False, model="bu-ultrafast") == "default"

    _install_ax_secret_guard()
    from browser_use.ax import AxHelpers

    dummy = object.__new__(AxHelpers)
    with pytest.raises(ValueError, match="type_secret"):
        dummy.type(42, "<secret:portal_password>")


@pytest.mark.asyncio
async def test_direct_tier2_routing_for_social_post_and_domain_gotcha(
    container: ServiceContainer,
) -> None:
    from oas.infra.browser_use_adapter import BrowserActionResult

    seen_start_tiers: list[str] = []

    async def _fake_run_task(**kwargs: object) -> BrowserActionResult:
        seen_start_tiers.append(str(kwargs.get("start_tier")))
        return BrowserActionResult(
            available=True,
            success=True,
            submitted=True,
            extracted_url="https://dev.to/toolbox24/post",
            result_url="https://dev.to/toolbox24/post",
            tier_used="tier2_direct",
        )

    payload_social = normalize_and_upgrade_payload(
        {"site_type": "social_post", "target_action_url": "https://dev.to/new"},
        target_url="https://dev.to/new",
        funnel="social_post",
    )

    with patch.object(container.backlinks._browser_use, "run_task", side_effect=_fake_run_task):
        await container.backlinks._run_browser_with_session(
            action={
                "id": 201,
                "target_domain": "dev.to",
                "target_url": "https://dev.to/new",
                "funnel": "social_post",
            },
            cfg=await container.config.get_runtime_config(),
            task_prompt="Publish post",
            form_data={},
            dry_run=True,
            payload_v2=payload_social,
        )

    assert seen_start_tiers == ["tier2_direct"]



