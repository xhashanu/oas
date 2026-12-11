"""Shared persistent Chromium lifecycle, CDP tab/navigation controls, and screencast bridge."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import subprocess
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import websockets

from oas.config import Settings
from oas.db.models import utcnow
from oas.domain.errors import ConflictError, TabBudgetExhaustedError
from oas.domain.urls import canonical_domain
from oas.infra.browser_proxy_relay import BrowserProxyRelay, ProxyRelayControlServer
from oas.infra.browser_runtime import (
    ensure_browser_harness_env,
    resolve_chromium_executable,
    sanitize_cdp_cookies,
)
from oas.infra.http_safe import resolve_and_validate_host, validate_http_url
from oas.observability import get_logger

logger = get_logger(__name__)

_STALE_LOCK_FILES = ("SingletonLock", "SingletonCookie", "SingletonSocket")
_BLANK_TAB_URLS = frozenset({"about:blank", "chrome://newtab/", "chrome://new-tab-page/"})


class SharedBrowserManager:
    """Manages persistent Chromium liveness, local dev spawning, tab hygiene, and CDP control."""

    def __init__(self, settings: Settings, *, can_spawn_local: bool = True) -> None:
        self._settings = settings
        self._can_spawn_local = can_spawn_local
        self._proc: subprocess.Popen[bytes] | None = None
        self._relay: BrowserProxyRelay | None = None
        self._relay_control: ProxyRelayControlServer | None = None
        self._spawn_lock = asyncio.Lock()

    @property
    def cdp_base_url(self) -> str:
        return self._settings.shared_browser_cdp_url.strip().rstrip("/")

    @property
    def relay_control_url(self) -> str:
        return self._settings.shared_browser_relay_control_url.strip().rstrip("/")

    async def validate_navigation_url(self, url: str) -> str:
        norm_url, host, port = validate_http_url(url)
        await resolve_and_validate_host(host, port)
        return norm_url

    async def probe_cdp_version(self, timeout: float = 2.5) -> dict[str, Any] | None:
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                resp = await client.get(f"{self.cdp_base_url}/json/version")
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        return data
        except Exception:
            return None
        return None

    async def probe_relay_health(self, timeout: float = 2.0) -> dict[str, Any] | None:
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                resp = await client.get(f"{self.relay_control_url}/health")
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict):
                        return data
        except Exception:
            return None
        return None

    async def list_tabs(self, timeout: float = 3.0) -> list[dict[str, Any]]:
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                resp = await client.get(f"{self.cdp_base_url}/json/list")
                if resp.status_code != 200:
                    return []
                raw = resp.json()
        except Exception:
            return []

        if not isinstance(raw, list):
            return []
        tabs: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            if item.get("type") != "page":
                continue
            url = str(item.get("url") or "")
            if url.startswith("devtools://"):
                continue
            tabs.append(
                {
                    "id": str(item.get("id") or ""),
                    "title": str(item.get("title") or "Untitled"),
                    "url": url,
                    "ws_url": str(item.get("webSocketDebuggerUrl") or ""),
                }
            )
        return tabs

    async def ensure_running(self) -> dict[str, Any] | None:
        """Ensure shared Chromium (and local relay in cdp_screencast mode) is running."""
        async with self._spawn_lock:
            version_info = await self.probe_cdp_version()
            if version_info is not None:
                return version_info

            if (
                self._settings.shared_browser_mode != "cdp_screencast"
                or not self._settings.shared_browser_auto_start_local
                or not self._can_spawn_local
            ):
                return None

            await self._ensure_local_relay()
            await self._spawn_local_chromium()
            for _ in range(30):
                await asyncio.sleep(0.25)
                version_info = await self.probe_cdp_version(timeout=1.5)
                if version_info is not None:
                    return version_info
            return None

    async def _ensure_local_relay(self) -> None:
        if await self.probe_relay_health() is not None:
            return

        ctrl_parsed = urlparse(self.relay_control_url)
        ctrl_port = ctrl_parsed.port or 8889
        relay_port = int(self._settings.shared_browser_proxy_relay_port)
        token = (
            self._settings.browser_relay_token.get_secret_value()
            if self._settings.browser_relay_token is not None
            else None
        )
        if self._relay is None:
            self._relay = BrowserProxyRelay(
                host="127.0.0.1",
                port=relay_port,
                require_sync=False,
            )
            await self._relay.start()
        if self._relay_control is None:
            self._relay_control = ProxyRelayControlServer(
                self._relay,
                host="127.0.0.1",
                port=ctrl_port,
                bearer_token=token,
            )
            await self._relay_control.start()

    async def _spawn_local_chromium(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return

        ensure_browser_harness_env()
        exe = resolve_chromium_executable(prefer_full_chrome=True)
        if not exe:
            raise ConflictError("No Chromium/Chrome executable found for shared browser")

        profile_dir = Path(self._settings.shared_browser_profile_dir).resolve()
        profile_dir.mkdir(parents=True, exist_ok=True)
        for lock_name in _STALE_LOCK_FILES:
            lock_path = profile_dir / lock_name
            if lock_path.exists() or lock_path.is_symlink():
                with contextlib.suppress(OSError):
                    lock_path.unlink()

        cdp_parsed = urlparse(self.cdp_base_url)
        cdp_port = cdp_parsed.port or 9222
        relay_port = int(self._settings.shared_browser_proxy_relay_port)
        cmd = [
            exe,
            f"--user-data-dir={profile_dir}",
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={cdp_port}",
            "--window-size=1440,900",
            "--disable-dev-shm-usage",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-session-crashed-bubble",
            f"--proxy-server=http://127.0.0.1:{relay_port}",
            "--proxy-bypass-list=<-loopback>",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "about:blank",
        ]
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        logger.info("shared_local_chromium_started", pid=self._proc.pid, cdp_port=cdp_port)

    async def shutdown(self) -> None:
        if self._proc is not None:
            if self._proc.poll() is None:
                with contextlib.suppress(Exception):
                    self._proc.terminate()
                    await asyncio.to_thread(self._proc.wait, 5)
                if self._proc.poll() is None:
                    with contextlib.suppress(Exception):
                        self._proc.kill()
            self._proc = None
        if self._relay_control is not None:
            await self._relay_control.stop()
            self._relay_control = None
        if self._relay is not None:
            await self._relay.stop()
            self._relay = None

    async def _send_cdp(self, ws_url: str, method: str, **params: Any) -> dict[str, Any]:
        async with websockets.connect(ws_url, max_size=None, open_timeout=5.0) as ws:
            await ws.send(json.dumps({"id": 1, "method": method, "params": params}))
            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
                msg = json.loads(raw)
                if msg.get("id") == 1:
                    if "error" in msg:
                        raise RuntimeError(f"CDP {method} error: {msg['error']}")
                    res = msg.get("result")
                    return res if isinstance(res, dict) else {}

    async def _resolve_tab(self, tab_id: str | None = None) -> dict[str, Any]:
        tabs = await self.list_tabs()
        if not tabs:
            raise ConflictError("Shared browser has no open page tabs")
        if tab_id:
            for t in tabs:
                if t["id"] == tab_id:
                    return t
        return tabs[0]

    async def navigate(self, url: str, *, tab_id: str | None = None) -> dict[str, Any]:
        safe_url = await self.validate_navigation_url(url)
        tab = await self._resolve_tab(tab_id)
        if not tab["ws_url"]:
            raise ConflictError("Target tab exposes no CDP WebSocket URL")
        await self._send_cdp(tab["ws_url"], "Page.navigate", url=safe_url)
        return {"tab_id": tab["id"], "url": safe_url}

    async def open_tab(self, url: str | None = None) -> dict[str, Any]:
        target = "about:blank"
        if url and url.strip() and url.strip() != "about:blank":
            target = await self.validate_navigation_url(url)
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            resp = await client.put(f"{self.cdp_base_url}/json/new?about:blank")
            if resp.status_code >= 400:
                resp = await client.get(f"{self.cdp_base_url}/json/new?about:blank")
            resp.raise_for_status()
            data = resp.json()
        tab = {
            "id": str(data.get("id") or ""),
            "title": str(data.get("title") or "New Tab"),
            "url": str(data.get("url") or "about:blank"),
            "ws_url": str(data.get("webSocketDebuggerUrl") or ""),
        }
        if target != "about:blank" and tab["ws_url"]:
            await self._send_cdp(tab["ws_url"], "Page.navigate", url=target)
            tab["url"] = target
        return tab

    async def activate_tab(self, tab_id: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            resp = await client.get(f"{self.cdp_base_url}/json/activate/{tab_id}")
            resp.raise_for_status()
        return {"tab_id": tab_id, "activated": True}

    async def recycle_tab_to_blank(self, tab_id: str) -> dict[str, Any]:
        """Navigate a tab to about:blank to release its page DOM/timers without exiting Chromium."""
        tab = await self._resolve_tab(tab_id)
        ws_url = str(tab.get("ws_url") or "")
        if ws_url:
            await self._send_cdp(ws_url, "Page.navigate", url="about:blank")
        return {"tab_id": tab["id"], "url": "about:blank", "recycled_to_blank": True}

    async def close_tab(self, tab_id: str) -> dict[str, Any]:
        tabs = await self.list_tabs()
        if len(tabs) <= 1:
            if not tabs:
                return {"tab_id": tab_id, "closed": False, "recycled_to_blank": False}
            final_tab = tabs[0]
            ws_url = str(final_tab.get("ws_url") or "")
            if ws_url and str(final_tab.get("url") or "") not in _BLANK_TAB_URLS:
                with contextlib.suppress(Exception):
                    await self._send_cdp(ws_url, "Page.navigate", url="about:blank")
            return {"tab_id": str(final_tab["id"]), "closed": False, "recycled_to_blank": True}
        if not any(t["id"] == tab_id for t in tabs):
            return {"tab_id": tab_id, "closed": False, "missing": True}
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            resp = await client.get(f"{self.cdp_base_url}/json/close/{tab_id}")
            resp.raise_for_status()
        return {"tab_id": tab_id, "closed": True, "recycled_to_blank": False}

    async def close_tabs_matching_domain(
        self,
        domain: str,
        *,
        protected_tab_ids: set[str] | None = None,
    ) -> list[str]:
        """Close or recycle open CDP tabs whose URL belongs to domain."""
        clean_dom = canonical_domain(domain)
        if not clean_dom:
            return []
        protected = protected_tab_ids or set()
        tabs = await self.list_tabs()
        matched_ids = [
            str(t["id"])
            for t in tabs
            if t.get("id")
            and str(t["id"]) not in protected
            and canonical_domain(str(t.get("url") or "")) == clean_dom
        ]
        closed_ids: list[str] = []
        for tid in matched_ids:
            with contextlib.suppress(Exception):
                await self.close_tab(tid)
                closed_ids.append(tid)
        return closed_ids

    async def reconcile_page_tabs(
        self,
        *,
        protected_tab_ids: set[str] | None = None,
        human_tab_ids: set[str] | None = None,
        active_bot_tab_ids: set[str] | None = None,
        max_bot_tabs: int = 3,
        max_human_tabs: int = 3,
        human_control_active: bool = False,
    ) -> dict[str, Any]:
        """Prune duplicate blank tabs and overflow idle tabs without closing Chromium's last tab."""
        tabs = await self.list_tabs()
        if not tabs:
            return {"closed_ids": [], "recycled_ids": [], "remaining_count": 0}

        protected = set(protected_tab_ids or set())
        human_ids = set(human_tab_ids or set())
        active_bot_ids = set(active_bot_tab_ids or set())
        closed_ids: list[str] = []
        recycled_ids: list[str] = []

        # 1. Close duplicate unbound blank tabs (keep at most 1 blank sentinel across the browser)
        kept_blank = False
        for t in list(tabs):
            tid = str(t.get("id") or "")
            if not tid:
                continue
            url = str(t.get("url") or "about:blank")
            if url in _BLANK_TAB_URLS and tid not in protected and tid not in human_ids and tid not in active_bot_ids:
                if not kept_blank:
                    kept_blank = True
                elif len(tabs) > 1:
                    with contextlib.suppress(Exception):
                        res = await self.close_tab(tid)
                        if res.get("closed"):
                            closed_ids.append(tid)
                            tabs = [x for x in tabs if x.get("id") != tid]

        # 2. If human control is active, leave all human/OAuth tabs untouched
        if not human_control_active and len(human_ids) > max(1, int(max_human_tabs)):
            removable_human = [
                t
                for t in tabs
                if str(t.get("id") or "") in human_ids
                and str(t.get("id") or "") not in protected
                and str(t.get("id") or "") not in active_bot_ids
            ]
            excess_h = len(human_ids) - max(1, int(max_human_tabs))
            for t in removable_human[:excess_h]:
                tid = str(t["id"])
                with contextlib.suppress(Exception):
                    res = await self.close_tab(tid)
                    if res.get("closed"):
                        closed_ids.append(tid)
                        tabs = [x for x in tabs if x.get("id") != tid]
                    elif res.get("recycled_to_blank"):
                        recycled_ids.append(tid)

        # 3. Enforce max_bot_tabs for non-human, non-blank tabs
        bot_candidates = [
            t
            for t in tabs
            if str(t.get("id") or "") not in human_ids
            and not (len(tabs) == 1 and str(t.get("url") or "") in _BLANK_TAB_URLS)
            and str(t.get("url") or "") not in _BLANK_TAB_URLS
        ]
        bot_limit = max(1, int(max_bot_tabs))
        if len(bot_candidates) > bot_limit:
            excess = len(bot_candidates) - bot_limit
            for t in bot_candidates:
                if excess <= 0:
                    break
                tid = str(t.get("id") or "")
                if tid in protected or tid in active_bot_ids:
                    continue
                with contextlib.suppress(Exception):
                    res = await self.close_tab(tid)
                    if res.get("closed"):
                        closed_ids.append(tid)
                        tabs = [x for x in tabs if x.get("id") != tid]
                        excess -= 1
                    elif res.get("recycled_to_blank"):
                        recycled_ids.append(tid)
                        excess -= 1

        return {
            "closed_ids": closed_ids,
            "recycled_ids": recycled_ids,
            "remaining_count": len(tabs),
        }

    async def reload_tab(self, *, tab_id: str | None = None) -> dict[str, Any]:
        tab = await self._resolve_tab(tab_id)
        await self._send_cdp(tab["ws_url"], "Page.reload", ignoreCache=False)
        return {"tab_id": tab["id"], "reloaded": True}

    async def go_back(self, *, tab_id: str | None = None) -> dict[str, Any]:
        tab = await self._resolve_tab(tab_id)
        hist = await self._send_cdp(tab["ws_url"], "Page.getNavigationHistory")
        idx = int(hist.get("currentIndex") or 0)
        entries = list(hist.get("entries") or [])
        if idx > 0 and idx - 1 < len(entries):
            await self._send_cdp(
                tab["ws_url"],
                "Page.navigateToHistoryEntry",
                entryId=int(entries[idx - 1]["id"]),
            )
            return {"tab_id": tab["id"], "moved": True}
        return {"tab_id": tab["id"], "moved": False}

    async def go_forward(self, *, tab_id: str | None = None) -> dict[str, Any]:
        tab = await self._resolve_tab(tab_id)
        hist = await self._send_cdp(tab["ws_url"], "Page.getNavigationHistory")
        idx = int(hist.get("currentIndex") or 0)
        entries = list(hist.get("entries") or [])
        if idx + 1 < len(entries):
            await self._send_cdp(
                tab["ws_url"],
                "Page.navigateToHistoryEntry",
                entryId=int(entries[idx + 1]["id"]),
            )
            return {"tab_id": tab["id"], "moved": True}
        return {"tab_id": tab["id"], "moved": False}

    async def prepare_bot_tab(
        self,
        *,
        target_url: str,
        reuse_url: str | None = None,
        preferred_tab_id: str | None = None,
        excluded_tab_ids: set[str] | None = None,
        max_bot_tabs: int | None = None,
        human_tab_ids: set[str] | None = None,
        active_bot_tab_ids: set[str] | None = None,
        reuse_bot_tab: bool | None = None,
    ) -> dict[str, Any]:
        """Reuse a bound/paused or idle bot tab within the bounded pool without exceeding max_bot_tabs."""
        safe_url = await self.validate_navigation_url(target_url)
        tabs = await self.list_tabs()
        target_dom = canonical_domain(reuse_url or safe_url)
        excluded = set(excluded_tab_ids or set())
        human_ids = set(human_tab_ids or set())
        busy_bot_ids = set(active_bot_tab_ids or set())
        eff_max_bot = max(
            1,
            int(max_bot_tabs if max_bot_tabs is not None else self._settings.shared_browser_max_bot_tabs),
        )
        eff_reuse = (
            bool(reuse_bot_tab)
            if reuse_bot_tab is not None
            else bool(self._settings.shared_browser_reuse_bot_tab)
        )

        if preferred_tab_id:
            for t in tabs:
                if t["id"] == preferred_tab_id:
                    await self.activate_tab(t["id"])
                    return t

        if reuse_url:
            for t in tabs:
                if t["id"] in excluded or t["id"] in human_ids or t["id"] in busy_bot_ids:
                    continue
                if t["url"] == reuse_url or (target_dom and canonical_domain(t["url"]) == target_dom):
                    await self.activate_tab(t["id"])
                    return t

        if target_dom:
            for t in tabs:
                if t["id"] in excluded or t["id"] in human_ids or t["id"] in busy_bot_ids or t["url"] in _BLANK_TAB_URLS:
                    continue
                if canonical_domain(t["url"]) == target_dom:
                    await self.activate_tab(t["id"])
                    return t

        # Prefer reusing any idle about:blank sentinel (which counts as 0 active bot tabs)
        for t in tabs:
            if t["id"] in excluded or t["id"] in human_ids or t["id"] in busy_bot_ids:
                continue
            if t["url"] in _BLANK_TAB_URLS:
                await self.activate_tab(t["id"])
                return t

        # Prune idle overflow / duplicate blank tabs before allocating against budget
        await self.reconcile_page_tabs(
            protected_tab_ids=excluded | human_ids | busy_bot_ids,
            human_tab_ids=human_ids,
            active_bot_tab_ids=busy_bot_ids,
            max_bot_tabs=eff_max_bot,
            max_human_tabs=self._settings.shared_browser_max_human_tabs,
            human_control_active=True,
        )
        tabs = await self.list_tabs()

        # Reuse any idle non-human non-excluded tab if reuse is enabled or pool is near cap
        idle_reusable = [
            t
            for t in tabs
            if t.get("id")
            and t["id"] not in excluded
            and t["id"] not in human_ids
            and t["id"] not in busy_bot_ids
        ]
        if eff_reuse and idle_reusable:
            chosen = idle_reusable[0]
            await self.activate_tab(chosen["id"])
            return chosen

        # Count currently active bot tabs (a single about:blank sentinel counts as 0 active bot tabs)
        active_bot_tabs = [
            t
            for t in tabs
            if t.get("id")
            and t["id"] not in human_ids
            and not (
                len(tabs) == 1
                and str(t.get("url") or "") in _BLANK_TAB_URLS
                and t["id"] not in busy_bot_ids
            )
            and (str(t.get("url") or "") not in _BLANK_TAB_URLS or t["id"] in busy_bot_ids or t["id"] in excluded)
        ]
        if len(active_bot_tabs) >= eff_max_bot:
            if idle_reusable:
                chosen = idle_reusable[0]
                await self.activate_tab(chosen["id"])
                return chosen
            raise TabBudgetExhaustedError(
                f"Bot browser tab budget reached ({len(active_bot_tabs)}/{eff_max_bot} bot tabs in use)",
                next_eligible_at=utcnow() + timedelta(seconds=30),
            )

        new_tab = await self.open_tab("about:blank")
        if new_tab["id"]:
            await self.activate_tab(new_tab["id"])
        return new_tab

    async def export_domain_cookies(
        self,
        *,
        domain: str,
        tab_id: str | None = None,
    ) -> str | None:
        """Export cookies (and matching origin localStorage if open) via CDP."""
        try:
            tab = await self._resolve_tab(tab_id)
        except ConflictError:
            return None
        ws_url = tab.get("ws_url")
        if not ws_url:
            return None

        clean_dom = domain.strip().lower().removeprefix("www.")
        try:
            raw_res = await self._send_cdp(ws_url, "Network.getAllCookies")
            raw_cookies = raw_res.get("cookies") if isinstance(raw_res, dict) else []
            matching = [
                ck
                for ck in (raw_cookies if isinstance(raw_cookies, list) else [])
                if isinstance(ck, dict)
                and (
                    str(ck.get("domain") or "").lstrip(".").lower() == clean_dom
                    or str(ck.get("domain") or "").lstrip(".").lower().endswith(f".{clean_dom}")
                    or clean_dom.endswith("." + str(ck.get("domain") or "").lstrip(".").lower())
                )
            ]
            cookies = sanitize_cdp_cookies(matching)
            local_storage: dict[str, dict[str, str]] = {}
            if canonical_domain(tab.get("url") or "") == clean_dom:
                with contextlib.suppress(Exception):
                    ls_res = await self._send_cdp(
                        ws_url,
                        "Runtime.evaluate",
                        expression=(
                            "(() => { try { return { origin: window.location.origin, "
                            "items: Object.fromEntries(Object.entries(localStorage)) }; } "
                            "catch { return null; } })()"
                        ),
                        returnByValue=True,
                    )
                    val = ((ls_res.get("result") or {}) if isinstance(ls_res, dict) else {}).get("value")
                    if isinstance(val, dict) and isinstance(val.get("origin"), str) and isinstance(val.get("items"), dict):
                        local_storage[val["origin"]] = {str(k): str(v) for k, v in val["items"].items()}
            return json.dumps({"cookies": cookies, "origins": [], "local_storage": local_storage})
        except Exception as exc:
            logger.debug("export_domain_cookies_failed", domain=clean_dom, error=str(exc))
            return None

    async def eval_js(
        self,
        expression: str,
        *,
        tab_id: str | None = None,
        await_promise: bool = False,
    ) -> Any:
        """Evaluate JS expression on the selected tab via CDP Runtime.evaluate."""
        tab = await self._resolve_tab(tab_id)
        ws_url = tab.get("ws_url")
        if not ws_url:
            raise ConflictError("Target tab exposes no CDP WebSocket URL")
        res = await self._send_cdp(
            ws_url,
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=await_promise,
        )
        exc_details = res.get("exceptionDetails")
        if isinstance(exc_details, dict):
            desc = (
                ((exc_details.get("exception") or {}).get("description"))
                or exc_details.get("text")
                or "JS evaluation failed"
            )
            raise RuntimeError(str(desc))
        return (res.get("result") or {}).get("value")

    async def capture_screenshot_bytes(self, *, tab_id: str | None = None) -> bytes | None:
        """Capture JPEG screenshot bytes of the selected tab via CDP."""
        try:
            tab = await self._resolve_tab(tab_id)
            ws_url = tab.get("ws_url")
            if not ws_url:
                return None
            res = await self._send_cdp(ws_url, "Page.captureScreenshot", format="jpeg", quality=75)
            raw_b64 = res.get("data")
            if isinstance(raw_b64, str) and raw_b64:
                return base64.b64decode(raw_b64)
        except Exception as exc:
            logger.debug("shared_browser_screenshot_failed", error=str(exc))
        return None

    async def restore_tab_session(
        self,
        storage_state_json: str | None,
        *,
        tab_id: str | None = None,
        restore_local_storage_only: bool = False,
    ) -> None:
        """Restore sanitized cookies (and matching-origin localStorage) into a shared browser tab."""
        if not storage_state_json or not storage_state_json.strip():
            return
        try:
            parsed = json.loads(storage_state_json)
        except ValueError:
            return
        if not isinstance(parsed, dict):
            return
        tab = await self._resolve_tab(tab_id)
        ws_url = tab.get("ws_url")
        if not ws_url:
            return

        if not restore_local_storage_only:
            raw_cookies = parsed.get("cookies")
            if isinstance(raw_cookies, list) and raw_cookies:
                sanitized = sanitize_cdp_cookies(raw_cookies)
                if sanitized:
                    try:
                        await self._send_cdp(ws_url, "Storage.setCookies", cookies=sanitized)
                    except Exception:
                        for ck in sanitized:
                            with contextlib.suppress(Exception):
                                await self._send_cdp(ws_url, "Storage.setCookies", cookies=[ck])

        ls_map = parsed.get("local_storage")
        if isinstance(ls_map, dict) and ls_map:
            with contextlib.suppress(Exception):
                origin = await self.eval_js("window.location.origin", tab_id=tab["id"])
                if isinstance(origin, str) and origin in ls_map and isinstance(ls_map[origin], dict):
                    kv = ls_map[origin]
                    if kv:
                        script = (
                            "(entries => { for (const [k, v] of Object.entries(entries)) "
                            "{ try { localStorage.setItem(k, v); } catch {} } })("
                            f"{json.dumps(kv)})"
                        )
                        await self.eval_js(script, tab_id=tab["id"])

    async def dispatch_click_xy(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        clicks: int = 1,
        tab_id: str | None = None,
    ) -> None:
        """Dispatch mousePressed + mouseReleased at viewport coordinates (x, y)."""
        tab = await self._resolve_tab(tab_id)
        ws_url = tab["ws_url"]
        await self._send_cdp(
            ws_url,
            "Input.dispatchMouseEvent",
            type="mouseMoved",
            x=float(x),
            y=float(y),
        )
        for _ in range(max(1, clicks)):
            await self._send_cdp(
                ws_url,
                "Input.dispatchMouseEvent",
                type="mousePressed",
                x=float(x),
                y=float(y),
                button=button,
                clickCount=1,
            )
            await self._send_cdp(
                ws_url,
                "Input.dispatchMouseEvent",
                type="mouseReleased",
                x=float(x),
                y=float(y),
                button=button,
                clickCount=1,
            )

    async def dispatch_insert_text(self, text: str, *, tab_id: str | None = None) -> None:
        """Insert text into currently focused element via CDP Input.insertText."""
        tab = await self._resolve_tab(tab_id)
        await self._send_cdp(tab["ws_url"], "Input.insertText", text=text[:4000])

    async def dispatch_press_key(self, key: str, *, tab_id: str | None = None) -> None:
        """Dispatch keyDown + keyUp for key name via CDP Input.dispatchKeyEvent."""
        tab = await self._resolve_tab(tab_id)
        ws_url = tab["ws_url"]
        await self._send_cdp(ws_url, "Input.dispatchKeyEvent", type="keyDown", key=key)
        await self._send_cdp(ws_url, "Input.dispatchKeyEvent", type="keyUp", key=key)

    async def dispatch_scroll(
        self,
        x: float = 400.0,
        y: float = 400.0,
        *,
        delta_x: float = 0.0,
        delta_y: float = 400.0,
        tab_id: str | None = None,
    ) -> None:
        """Dispatch mouseWheel scroll event at (x, y)."""
        tab = await self._resolve_tab(tab_id)
        await self._send_cdp(
            tab["ws_url"],
            "Input.dispatchMouseEvent",
            type="mouseWheel",
            x=float(x),
            y=float(y),
            deltaX=float(delta_x),
            deltaY=float(delta_y),
        )


class CdpScreencastBridge:
    """Bridges one Chromium page tab's CDP Page.startScreencast & Input.* to a client WS."""

    def __init__(
        self,
        *,
        tab_ws_url: str,
        send_client_json: Callable[[dict[str, Any]], Awaitable[None]],
        is_human_control: Callable[[], bool],
    ) -> None:
        self._tab_ws_url = tab_ws_url
        self._send_client_json = send_client_json
        self._is_human_control = is_human_control
        self._cdp_ws: Any = None
        self._cmd_id = 0
        self._stop_event = asyncio.Event()

    async def _send_cdp(self, method: str, **params: Any) -> None:
        if self._cdp_ws is None:
            return
        self._cmd_id += 1
        await self._cdp_ws.send(json.dumps({"id": self._cmd_id, "method": method, "params": params}))

    async def handle_client_input(self, msg: dict[str, Any]) -> None:
        """Forward interactive mouse/keyboard/paste events strictly during human_control."""
        if not self._is_human_control() or self._cdp_ws is None:
            return
        kind = str(msg.get("type") or "")
        if kind == "mouse":
            await self._send_cdp(
                "Input.dispatchMouseEvent",
                type=str(msg.get("eventType") or "mouseMoved"),
                x=float(msg.get("x") or 0),
                y=float(msg.get("y") or 0),
                button=str(msg.get("button") or "left"),
                clickCount=int(msg.get("clickCount") or 1),
                modifiers=int(msg.get("modifiers") or 0),
                deltaX=float(msg.get("deltaX") or 0),
                deltaY=float(msg.get("deltaY") or 0),
            )
        elif kind == "key":
            params: dict[str, Any] = {
                "type": str(msg.get("eventType") or "keyDown"),
                "modifiers": int(msg.get("modifiers") or 0),
            }
            for k in ("key", "code", "text", "unmodifiedText"):
                if msg.get(k) is not None:
                    params[k] = str(msg[k])
            if msg.get("windowsVirtualKeyCode") is not None:
                params["windowsVirtualKeyCode"] = int(msg["windowsVirtualKeyCode"])
            await self._send_cdp("Input.dispatchKeyEvent", **params)
        elif kind == "insertText":
            text = str(msg.get("text") or "")
            if text:
                await self._send_cdp("Input.insertText", text=text[:4000])

    async def run(self) -> None:
        async with websockets.connect(self._tab_ws_url, max_size=None, open_timeout=5.0) as ws:
            self._cdp_ws = ws
            await self._send_cdp("Page.enable")
            await self._send_cdp(
                "Page.startScreencast",
                format="jpeg",
                quality=75,
                maxWidth=1440,
                maxHeight=900,
                everyNthFrame=1,
            )
            try:
                while not self._stop_event.is_set():
                    raw = await ws.recv()
                    msg = json.loads(raw)
                    if msg.get("method") == "Page.screencastFrame":
                        params = msg.get("params") or {}
                        session_id = params.get("sessionId")
                        if session_id is not None:
                            await self._send_cdp("Page.screencastFrameAck", sessionId=int(session_id))
                        await self._send_client_json(
                            {
                                "type": "frame",
                                "data": params.get("data"),
                                "metadata": params.get("metadata") or {},
                            }
                        )
            finally:
                with contextlib.suppress(Exception):
                    await self._send_cdp("Page.stopScreencast")
                self._cdp_ws = None

    def stop(self) -> None:
        self._stop_event.set()
