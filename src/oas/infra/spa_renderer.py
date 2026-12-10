"""Optional SSRF-hardened Headless Chromium SPA renderer using Playwright."""

from __future__ import annotations

import asyncio
import importlib.util
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from oas.domain.errors import SSRFBlockedError
from oas.infra.http_safe import resolve_and_validate_host, validate_http_url
from oas.observability import get_logger

logger = get_logger(__name__)

_ABORT_RESOURCE_TYPES = frozenset({"media", "font"})
_MAX_SUBREQUESTS_PER_PAGE = 60


@dataclass
class SpaRenderResult:
    """Rendered post-hydration DOM and browser timing telemetry."""

    available: bool
    final_url: str
    rendered_html: str | None = None
    console_errors: list[str] = field(default_factory=list)
    subrequests_count: int = 0
    blocked_subrequests: int = 0
    lcp_ms: float | None = None
    cls: float | None = None
    error: str | None = None


class SpaRenderer:
    """Concurrency-bounded, SSRF-guarded optional Playwright Chromium renderer."""

    def __init__(self, *, timeout_ms: int = 15000) -> None:
        self._timeout_ms = max(2000, int(timeout_ms))
        self._semaphore = asyncio.Semaphore(1)

    @staticmethod
    def is_available() -> bool:
        """Return True if the optional `playwright` package is installed."""
        return importlib.util.find_spec("playwright") is not None

    async def render_url(self, url: str) -> SpaRenderResult:
        """Render URL in headless Chromium with SSRF route filtering and bounded timeouts."""
        _, host, port = validate_http_url(url)
        await resolve_and_validate_host(host, port)

        if not self.is_available():
            return SpaRenderResult(
                available=False,
                final_url=url,
                error="Playwright is not installed (install optional extra `pip install 'oas[spa]'` + `playwright install chromium`)",
            )

        from playwright.async_api import async_playwright

        from oas.infra.browser_runtime import (
            ensure_browser_harness_env,
            resolve_chromium_executable,
        )

        ensure_browser_harness_env()

        async with self._semaphore:
            console_errors: list[str] = []
            subrequests = 0
            blocked = 0
            browser = None
            context = None
            try:
                async with async_playwright() as p:
                    exe_path = resolve_chromium_executable(
                        p.chromium.executable_path,
                        prefer_full_chrome=False,
                    )
                    launch_kwargs: dict[str, Any] = {
                        "headless": True,
                        "args": ["--no-sandbox", "--disable-dev-shm-usage"],
                    }
                    if exe_path:
                        launch_kwargs["executable_path"] = exe_path
                    browser = await p.chromium.launch(**launch_kwargs)
                    context = await browser.new_context(
                        user_agent="OAS-SpaAuditor/2.0 (+https://toolbox24.org)",
                        viewport={"width": 1280, "height": 800},
                    )
                    page = await context.new_page()
                    page.set_default_timeout(self._timeout_ms)
                    page.on(
                        "console",
                        lambda msg: console_errors.append(msg.text)
                        if msg.type == "error" and len(console_errors) < 20
                        else None,
                    )

                    async def _route_guard(route: Any) -> None:
                        nonlocal subrequests, blocked
                        req = route.request
                        req_url = str(req.url)
                        parsed = urlparse(req_url)
                        if parsed.scheme.lower() not in {"http", "https"}:
                            blocked += 1
                            await route.abort()
                            return
                        if req.resource_type in _ABORT_RESOURCE_TYPES:
                            await route.abort()
                            return
                        subrequests += 1
                        if subrequests > _MAX_SUBREQUESTS_PER_PAGE:
                            blocked += 1
                            await route.abort()
                            return
                        try:
                            _, r_host, r_port = validate_http_url(req_url)
                            await resolve_and_validate_host(r_host, r_port)
                        except SSRFBlockedError:
                            blocked += 1
                            await route.abort()
                            return
                        except Exception:
                            blocked += 1
                            await route.abort()
                            return
                        await route.continue_()

                    await page.route("**/*", _route_guard)
                    await page.goto(url, wait_until="load", timeout=self._timeout_ms)
                    try:
                        await page.wait_for_load_state("networkidle", timeout=3000)
                    except Exception:
                        pass

                    rendered_html = await page.content()
                    final_url = page.url or url
                    perf = await page.evaluate(
                        """() => {
                            try {
                                const nav = performance.getEntriesByType('navigation')[0];
                                return {
                                    ttfb_ms: nav ? Math.round(nav.responseStart - nav.requestStart) : null,
                                    dom_complete_ms: nav ? Math.round(nav.domComplete) : null,
                                };
                            } catch (e) {
                                return {};
                            }
                        }"""
                    )
                    lcp_ms = None
                    if isinstance(perf, dict) and perf.get("dom_complete_ms") is not None:
                        lcp_ms = float(perf["dom_complete_ms"])

                    return SpaRenderResult(
                        available=True,
                        final_url=final_url,
                        rendered_html=rendered_html,
                        console_errors=console_errors,
                        subrequests_count=subrequests,
                        blocked_subrequests=blocked,
                        lcp_ms=lcp_ms,
                    )
            except SSRFBlockedError:
                raise
            except Exception as exc:
                logger.warning("spa_render_failed", url=url, error=str(exc))
                return SpaRenderResult(
                    available=True,
                    final_url=url,
                    console_errors=console_errors,
                    subrequests_count=subrequests,
                    blocked_subrequests=blocked,
                    error=f"{type(exc).__name__}: {exc}",
                )
            finally:
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass
                if browser is not None:
                    try:
                        await browser.close()
                    except Exception:
                        pass
