"""Direct CDP / browser_use.Browser session controller for Hermes MCP (zero Playwright)."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.domain.errors import (
    ConflictError,
    NotFoundError,
    PolicyDeniedError,
    SSRFBlockedError,
    ValidationError,
)
from oas.domain.models import RuntimeConfig
from oas.infra.browser_runtime import (
    current_url_cdp,
    ensure_vendor_sys_path,
    export_cdp_session_state,
    resolve_chromium_executable,
    restore_cdp_local_storage,
    restore_cdp_session_state,
)
from oas.infra.browser_use_adapter import BrowserUseAdapter
from oas.infra.http_safe import resolve_and_validate_host, validate_http_url
from oas.infra.politeness import DomainPolitenessLimiter
from oas.infra.shared_browser_manager import SharedBrowserManager
from oas.infra.workspace_otp_broker import (
    DEFAULT_AUTH_ALLOWED_DOMAINS,
    OtpBrokerSession,
    WorkspaceOtpBroker,
)
from oas.observability import get_logger
from oas.services.shared_browser_service import SharedBrowserService

if TYPE_CHECKING:
    from oas.infra.gmail_client import WorkspaceApiClient

logger = get_logger(__name__)

_CAPTCHA_TEXT_RE = re.compile(
    r"(recaptcha|hcaptcha|turnstile|cf-challenge|verify you are human|i am not a robot|arkoselabs|geetest|funcaptcha)",
    re.IGNORECASE,
)
_CAPTCHA_SELECTOR_RE = re.compile(
    r"(recaptcha|g-recaptcha|h-captcha|hcaptcha|cf-turnstile|turnstile|captcha|arkose|geetest)",
    re.IGNORECASE,
)
_RECIPROCAL_TEXT_RE = re.compile(
    r"(reciprocal link|link back to us|add our badge|badge code|return link|must link back)",
    re.IGNORECASE,
)
_ALLOWED_ACTIONS = frozenset({"goto", "fill", "select", "click", "press", "scroll", "wait"})
_SAFE_KEYS = frozenset(
    {
        "Enter",
        "Tab",
        "Escape",
        "Backspace",
        "Delete",
        "Space",
        "ArrowDown",
        "ArrowUp",
        "ArrowLeft",
        "ArrowRight",
        "Home",
        "End",
    }
)

_INSPECT_DOM_JS = r"""
(() => {
  const cap = (s, n) => (s || "").replace(/\s+/g, " ").trim().slice(0, n);
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 || rect.height > 0 || el.tagName === "OPTION";
  };
  const cssEscape = (val) => {
    if (window.CSS && typeof window.CSS.escape === "function") {
      return window.CSS.escape(val);
    }
    return String(val).replace(/[^a-zA-Z0-9_-]/g, (c) => "\\" + c);
  };
  const buildSelector = (el) => {
    if (el.id) {
      const byId = "#" + cssEscape(el.id);
      if (document.querySelectorAll(byId).length === 1) return byId;
    }
    const tag = el.tagName.toLowerCase();
    const nameAttr = el.getAttribute("name");
    if (nameAttr) {
      const safeName = nameAttr.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
      const byName = `${tag}[name="${safeName}"]`;
      if (document.querySelectorAll(byName).length === 1) return byName;
    }
    const testId = el.getAttribute("data-testid") || el.getAttribute("data-test");
    if (testId) {
      const safeTid = testId.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
      const byTid = `[data-testid="${safeTid}"]`;
      if (document.querySelectorAll(byTid).length === 1) return byTid;
    }
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body && parts.length < 5) {
      let part = cur.tagName.toLowerCase();
      if (cur.id) {
        part = "#" + cssEscape(cur.id);
        parts.unshift(part);
        break;
      }
      const parent = cur.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter((c) => c.tagName === cur.tagName);
        if (siblings.length > 1) {
          part += `:nth-of-type(${siblings.indexOf(cur) + 1})`;
        }
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(" > ") || tag;
  };
  const getLabel = (el) => {
    if (el.labels && el.labels.length > 0) {
      return cap(Array.from(el.labels).map((l) => l.innerText || l.textContent).join(" "), 100);
    }
    const aria = el.getAttribute("aria-label") || el.getAttribute("title") || "";
    if (aria.trim()) return cap(aria, 100);
    const parentLabel = el.closest("label");
    if (parentLabel) return cap(parentLabel.innerText || parentLabel.textContent, 100);
    if (el.tagName === "BUTTON" || el.tagName === "A") return cap(el.innerText || el.textContent, 100);
    return "";
  };

  const captchaSignals = [];
  const captchaSelectors = [
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha"]',
    'iframe[src*="turnstile"]',
    '.g-recaptcha',
    '.h-captcha',
    '.cf-turnstile',
    '#cf-challenge-running',
    '[data-sitekey]'
  ];
  for (const sel of captchaSelectors) {
    if (document.querySelector(sel)) captchaSignals.push(sel);
  }

  const fields = [];
  const controls = document.querySelectorAll('input, textarea, select, button, a[role="button"], [role="button"]');
  for (const el of controls) {
    if (fields.length >= 50) break;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || (tag === "button" ? "button" : tag)).toLowerCase();
    if (tag === "input" && type === "hidden") continue;
    if (!isVisible(el)) continue;
    const isPassword = type === "password";
    const rawVal = typeof el.value === "string" ? el.value : "";
    const entry = {
      tag,
      type,
      name: el.getAttribute("name") || null,
      id: el.id || null,
      placeholder: el.getAttribute("placeholder") || null,
      label: getLabel(el) || null,
      selector: buildSelector(el),
      required: Boolean(el.required || el.getAttribute("aria-required") === "true"),
      disabled: Boolean(el.disabled),
      value_preview: isPassword ? (rawVal ? "***" : "") : cap(rawVal, 80),
    };
    if (tag === "select") {
      entry.options = Array.from(el.options || []).slice(0, 25).map((opt) => ({
        value: String(opt.value || ""),
        text: cap(opt.textContent || "", 60),
      }));
    }
    fields.push(entry);
  }

  const links = [];
  for (const a of document.querySelectorAll("a[href]")) {
    if (links.length >= 20) break;
    if (!isVisible(a)) continue;
    const href = a.href || a.getAttribute("href") || "";
    if (!href || href.startsWith("javascript:")) continue;
    const text = cap(a.innerText || a.textContent || a.getAttribute("aria-label"), 80);
    if (!text) continue;
    links.push({ text, href, selector: buildSelector(a) });
  }

  const bodyText = document.body ? (document.body.innerText || "") : "";
  return {
    url: window.location.href || "",
    title: document.title || "",
    ready_state: document.readyState || "",
    text_excerpt: cap(bodyText, 4000),
    captcha_signals: captchaSignals,
    fields,
    links,
  };
})()
"""


def _normalize_host(value: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        parsed = urlparse(raw)
        host = parsed.hostname or ""
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0]
    return host.strip().lower().rstrip(".")


def _expand_allowed_domain(domain_or_host: str) -> set[str]:
    host = _normalize_host(domain_or_host)
    if not host:
        return set()
    items = {host}
    if host.startswith("www.") and host.count(".") >= 2:
        items.add(host[4:])
    return items


def _is_domain_allowed(host: str, allowed_domains: set[str]) -> bool:
    clean = _normalize_host(host)
    if not clean:
        return False
    for allowed in allowed_domains:
        dom = _normalize_host(allowed)
        if not dom:
            continue
        if clean == dom or clean.endswith(f".{dom}"):
            return True
    return False


@dataclass
class HermesBrowserSession:
    """In-memory handle tracking an active Hermes-controlled CDP session."""

    session_id: str
    mode: str
    target_url: str
    target_domain: str
    allowed_domains: set[str]
    action_id: int | None = None
    workspace_account_id: int | None = None
    tab_id: str | None = None
    worker_id: str | None = None
    browser: Any = None
    temp_profile_dir: Path | None = None
    headless: bool = True
    steps_taken: int = 0
    created_at: float = field(default_factory=time.monotonic)
    last_activity_at: float = field(default_factory=time.monotonic)
    last_url: str = ""
    captcha_detected: bool = False
    otp_started_at_epoch: float = field(default_factory=time.time)
    otp_broker_session: OtpBrokerSession | None = None
    closed: bool = False


class HermesBrowserDriver:
    """Allows Hermes MCP agents to drive Chromium directly over CDP with OAS guardrails."""

    MAX_ACTIVE_SESSIONS = 3
    IDLE_TIMEOUT_SECONDS = 600.0

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        browser_use: BrowserUseAdapter,
        politeness: DomainPolitenessLimiter | None = None,
        shared_browser_manager: SharedBrowserManager | None = None,
        shared_browser_service: SharedBrowserService | None = None,
        gmail_client: WorkspaceApiClient | None = None,
        otp_broker: WorkspaceOtpBroker | None = None,
        isolated_browser_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._browser_use = browser_use
        self._politeness = politeness
        self._shared_browser_manager = shared_browser_manager
        self._shared_browser_service = shared_browser_service
        self._gmail_client = gmail_client
        self._otp_broker = otp_broker
        self._isolated_browser_factory = isolated_browser_factory
        self._sessions: dict[str, HermesBrowserSession] = {}

    async def _validate_url(self, url: str, *, allowed_domains: set[str]) -> tuple[str, str]:
        normalized_url, host, port = validate_http_url(url)
        await resolve_and_validate_host(host, port)
        norm_host = _normalize_host(host)
        if not _is_domain_allowed(norm_host, allowed_domains):
            raise PolicyDeniedError(
                "DOMAIN_NOT_ALLOWED",
                f"Target host '{norm_host}' is outside session allowed_domains",
                status_code=403,
            )
        if self._politeness is not None:
            await self._politeness.wait_turn(normalized_url)
        return normalized_url, norm_host

    def _get_active_session(self, session_id: str) -> HermesBrowserSession:
        session = self._sessions.get(session_id)
        if session is None or session.closed:
            raise NotFoundError(f"Hermes browser session '{session_id}' not found or already closed")
        return session

    async def _prune_idle_sessions(self) -> None:
        now = time.monotonic()
        stale_ids = [
            sid
            for sid, sess in self._sessions.items()
            if sess.closed or (now - sess.last_activity_at) > self.IDLE_TIMEOUT_SECONDS
        ]
        for sid in stale_ids:
            try:
                await self.close_session(sid, capture_proof=False)
            except Exception as exc:
                logger.warning("hermes_idle_session_prune_failed", session_id=sid, error=str(exc))

    async def _is_paused_by_owner(self, session: HermesBrowserSession) -> bool:
        if session.mode != "shared" or self._shared_browser_service is None:
            return False
        return await self._shared_browser_service.is_bot_cancel_requested(
            action_id=session.action_id or 0
        )

    async def _eval_js(
        self, session: HermesBrowserSession, expression: str, *, await_promise: bool = False
    ) -> Any:
        if session.mode == "shared":
            if self._shared_browser_manager is None:
                raise ConflictError("SharedBrowserManager unavailable")
            return await self._shared_browser_manager.eval_js(
                expression,
                tab_id=session.tab_id,
                await_promise=await_promise,
            )
        if session.browser is None:
            raise ConflictError("Isolated browser handle is not running")
        resp = await asyncio.to_thread(
            session.browser._cdp(),  # noqa: SLF001
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=await_promise,
        )
        if isinstance(resp, dict) and resp.get("exceptionDetails"):
            details = resp["exceptionDetails"]
            msg = details.get("text") or "JS evaluation error"
            raise RuntimeError(str(msg))
        result = resp.get("result") if isinstance(resp, dict) else {}
        if isinstance(result, dict):
            return result.get("value")
        return None

    async def _navigate(self, session: HermesBrowserSession, url: str) -> str:
        normalized_url, _ = await self._validate_url(url, allowed_domains=session.allowed_domains)
        if session.mode == "shared":
            if self._shared_browser_manager is None:
                raise ConflictError("SharedBrowserManager unavailable")
            nav = await self._shared_browser_manager.navigate(
                normalized_url,
                tab_id=session.tab_id,
            )
            current = str(nav.get("url") or normalized_url)
            session.last_url = current
            return current

        if session.browser is None:
            raise ConflictError("Isolated browser handle is not running")
        await asyncio.to_thread(
            session.browser._cdp(),  # noqa: SLF001
            "Page.navigate",
            url=normalized_url,
        )
        await asyncio.sleep(0.5)
        isolated_url = await current_url_cdp(session.browser)
        session.last_url = isolated_url or normalized_url
        return session.last_url

    async def _capture_screenshot_bytes(self, session: HermesBrowserSession) -> bytes | None:
        if session.mode == "shared":
            if self._shared_browser_manager is None:
                return None
            return await self._shared_browser_manager.capture_screenshot_bytes(
                tab_id=session.tab_id
            )
        if session.browser is None:
            return None
        return await asyncio.to_thread(session.browser._screenshot, 10.0)  # noqa: SLF001

    async def _export_session_state(self, session: HermesBrowserSession) -> str | None:
        if session.mode == "shared":
            if self._shared_browser_manager is None:
                return None
            return await self._shared_browser_manager.export_domain_cookies(
                domain=session.target_domain,
                tab_id=session.tab_id,
            )
        if session.browser is None:
            return None
        return await export_cdp_session_state(session.browser)

    async def _create_isolated_browser(
        self,
        *,
        headless: bool,
        profile_dir: Path,
        allowed_domains: list[str],
    ) -> Any:
        if self._isolated_browser_factory is not None:
            browser = self._isolated_browser_factory(
                headless=headless,
                user_data_dir=str(profile_dir),
                allowed_domains=allowed_domains,
            )
            if hasattr(browser, "start"):
                await browser.start()
            return browser

        ensure_vendor_sys_path()
        from browser_use import Browser

        executable = resolve_chromium_executable(prefer_full_chrome=not headless)
        browser = Browser(
            "chromium",
            headless=headless,
            executable_path=executable,
            user_data_dir=str(profile_dir),
            allowed_domains=allowed_domains,
            keep_alive=True,
            block_ip_addresses=True,
            captcha_solver=False,
        )
        await browser.start()
        return browser

    async def open_session(
        self,
        *,
        url: str,
        action_id: int | None = None,
        target_domain: str | None = None,
        runtime_config: RuntimeConfig | None = None,
        storage_state_json: str | None = None,
        workspace_account_id: int | None = None,
        extra_allowed_domains: list[str] | None = None,
    ) -> dict[str, Any]:
        """Open a guarded CDP browser session (shared Live Browser or isolated Chromium)."""
        if runtime_config is not None and not runtime_config.browser_use_enabled:
            raise PolicyDeniedError(
                "BROWSER_USE_DISABLED",
                "Browser automation is disabled in RuntimeConfig",
                status_code=403,
            )

        await self._prune_idle_sessions()
        eff_max_sessions = max(
            1,
            min(self.MAX_ACTIVE_SESSIONS, int(self._settings.shared_browser_max_bot_tabs)),
        )
        if len(self._sessions) >= eff_max_sessions:
            raise ConflictError(
                f"Maximum concurrent Hermes browser sessions ({eff_max_sessions}) reached; close an existing session first"
            )

        normalized_url, url_host, port = validate_http_url(url)
        await resolve_and_validate_host(url_host, port)
        norm_url_host = _normalize_host(url_host)
        norm_target_domain = _normalize_host(target_domain) if target_domain else norm_url_host
        allowed_domains = _expand_allowed_domain(norm_target_domain)
        allowed_domains.update(dom.lower() for dom in DEFAULT_AUTH_ALLOWED_DOMAINS)
        for extra in extra_allowed_domains or []:
            allowed_domains.update(_expand_allowed_domain(extra))
        if not _is_domain_allowed(norm_url_host, allowed_domains):
            raise PolicyDeniedError(
                "DOMAIN_NOT_ALLOWED",
                f"Target host '{norm_url_host}' is outside session allowed_domains",
                status_code=403,
            )

        if self._politeness is not None:
            await self._politeness.wait_turn(normalized_url)

        session_id = uuid.uuid4().hex[:12]
        headless = (
            bool(runtime_config.browser_use_headless)
            if runtime_config is not None
            else bool(self._settings.browser_use_headless)
        )
        use_shared = bool(
            self._settings.shared_browser_enabled
            and self._shared_browser_service is not None
            and self._shared_browser_manager is not None
        )

        session = HermesBrowserSession(
            session_id=session_id,
            mode="shared" if use_shared else "isolated",
            target_url=normalized_url,
            target_domain=norm_target_domain,
            allowed_domains=allowed_domains,
            action_id=action_id,
            workspace_account_id=workspace_account_id,
            headless=headless,
            last_url=normalized_url,
        )

        if use_shared:
            assert self._shared_browser_service is not None
            assert self._shared_browser_manager is not None
            worker_id = f"bot:hermes:{session_id}"
            await self._shared_browser_service.acquire_bot_lease(
                worker_id=worker_id,
                action_id=action_id or 0,
            )
            session.worker_id = worker_id
            try:
                excluded_tab_ids = {
                    s.tab_id for s in self._sessions.values() if not s.closed and s.tab_id
                }
                other_bound = await self._shared_browser_service.get_other_bound_tab_ids(
                    action_id=action_id or 0
                )
                human_tab_ids = await self._shared_browser_service.get_human_bound_tab_ids()
                excluded_tab_ids |= other_bound
                try:
                    prep_params: set[str] = set(
                        inspect.signature(self._shared_browser_manager.prepare_bot_tab).parameters
                    )
                except (TypeError, ValueError):
                    prep_params = set()
                prep_kwargs: dict[str, Any] = {"target_url": normalized_url}
                if "excluded_tab_ids" in prep_params:
                    prep_kwargs["excluded_tab_ids"] = excluded_tab_ids
                if "max_bot_tabs" in prep_params:
                    prep_kwargs["max_bot_tabs"] = eff_max_sessions
                if "human_tab_ids" in prep_params:
                    prep_kwargs["human_tab_ids"] = human_tab_ids
                if "active_bot_tab_ids" in prep_params:
                    prep_kwargs["active_bot_tab_ids"] = {
                        s.tab_id for s in self._sessions.values() if not s.closed and s.tab_id
                    }
                if "reuse_bot_tab" in prep_params:
                    prep_kwargs["reuse_bot_tab"] = bool(self._settings.shared_browser_reuse_bot_tab)
                tab_info = await self._shared_browser_manager.prepare_bot_tab(**prep_kwargs)
                session.tab_id = str(tab_info.get("id") or "") or None
                if storage_state_json:
                    await self._shared_browser_manager.restore_tab_session(
                        storage_state_json,
                        tab_id=session.tab_id,
                    )
                    await self._shared_browser_manager.navigate(
                        normalized_url,
                        tab_id=session.tab_id,
                    )
                    await self._shared_browser_manager.restore_tab_session(
                        storage_state_json,
                        tab_id=session.tab_id,
                        restore_local_storage_only=True,
                    )
                    await self._shared_browser_manager.navigate(
                        normalized_url,
                        tab_id=session.tab_id,
                    )
            except Exception:
                if session.tab_id and self._shared_browser_service is not None:
                    try:
                        await self._shared_browser_service.release_bot_tab(
                            session.tab_id,
                            close_if_surplus=True,
                            actor_id=worker_id,
                        )
                    except Exception:
                        pass
                await self._shared_browser_service.release_bot_lease(
                    worker_id=worker_id,
                    action_id=action_id or 0,
                )
                raise
        else:
            temp_dir = Path(tempfile.mkdtemp(prefix=f"oas_hermes_{session_id}_"))
            session.temp_profile_dir = temp_dir
            try:
                browser = await self._create_isolated_browser(
                    headless=headless,
                    profile_dir=temp_dir,
                    allowed_domains=sorted(allowed_domains),
                )
                session.browser = browser
                if storage_state_json:
                    await restore_cdp_session_state(browser, storage_state_json)
                await self._navigate(session, normalized_url)
                if storage_state_json:
                    await restore_cdp_local_storage(browser, storage_state_json)
                    await self._navigate(session, normalized_url)
            except Exception:
                await self._teardown_isolated_session(session)
                raise

        self._sessions[session_id] = session
        initial_view = await self.inspect_session(session_id, capture_screenshot=False)
        return {
            "session_id": session_id,
            "mode": session.mode,
            "action_id": action_id,
            "target_domain": norm_target_domain,
            "allowed_domains": sorted(allowed_domains),
            "url": initial_view.get("url") or normalized_url,
            "title": initial_view.get("title") or "",
            "captcha_detected": bool(initial_view.get("captcha_detected")),
            "fields_count": len(initial_view.get("fields") or []),
            "fields": initial_view.get("fields") or [],
            "text_excerpt": initial_view.get("text_excerpt") or "",
        }

    async def inspect_session(
        self, session_id: str, *, capture_screenshot: bool = False
    ) -> dict[str, Any]:
        """Inspect current page DOM, interactive controls, and anti-bot indicators."""
        session = self._get_active_session(session_id)
        session.last_activity_at = time.monotonic()

        if await self._is_paused_by_owner(session):
            return {
                "ok": False,
                "session_id": session_id,
                "paused_by_owner": True,
                "needs_human_reason": "owner_takeover",
                "message": "Owner took control in Live Browser; stop driving and close session cleanly.",
            }

        raw = await self._eval_js(session, _INSPECT_DOM_JS)
        data = raw if isinstance(raw, dict) else {}
        url = str(data.get("url") or session.last_url or session.target_url)
        title = str(data.get("title") or "")
        text_excerpt = str(data.get("text_excerpt") or "")
        captcha_signals = list(data.get("captcha_signals") or [])
        text_hit = _CAPTCHA_TEXT_RE.search(f"{title}\n{text_excerpt}")
        if text_hit:
            captcha_signals.append(f"text:{text_hit.group(1).lower()}")

        captcha_detected = bool(captcha_signals)
        session.captcha_detected = captcha_detected
        session.last_url = url

        screenshot_path: str | None = None
        if capture_screenshot:
            png_bytes = await self._capture_screenshot_bytes(session)
            if png_bytes:
                dest = self._browser_use.resolve_screenshot_path(f"hermes_{session_id}.png")
                dest.write_bytes(png_bytes)
                screenshot_path = dest.name

        return {
            "ok": True,
            "session_id": session_id,
            "mode": session.mode,
            "url": url,
            "title": title,
            "ready_state": str(data.get("ready_state") or ""),
            "captcha_detected": captcha_detected,
            "captcha_signals": captcha_signals,
            "requires_reciprocal_link": bool(_RECIPROCAL_TEXT_RE.search(text_excerpt)),
            "fields": list(data.get("fields") or []),
            "links": list(data.get("links") or []),
            "text_excerpt": text_excerpt,
            "screenshot_path": screenshot_path,
            "steps_taken": session.steps_taken,
        }

    async def _element_is_captcha(self, session: HermesBrowserSession, selector: str) -> bool:
        if _CAPTCHA_SELECTOR_RE.search(selector):
            return True
        js = f"""
        (() => {{
          const el = document.querySelector({json.dumps(selector)});
          if (!el) return false;
          const marker = [
            el.tagName || "",
            el.id || "",
            el.className || "",
            el.getAttribute("src") || "",
            el.getAttribute("title") || "",
            el.getAttribute("aria-label") || ""
          ].join(" ").toLowerCase();
          if (/(recaptcha|hcaptcha|turnstile|captcha|arkose|geetest)/.test(marker)) return true;
          return Boolean(el.closest('.g-recaptcha, .h-captcha, .cf-turnstile, [class*="captcha"], [id*="captcha"]'));
        }})()
        """
        try:
            return bool(await self._eval_js(session, js))
        except Exception:
            return False

    async def act(
        self,
        session_id: str,
        *,
        action: str,
        selector: str | None = None,
        value: str | None = None,
        x: int | None = None,
        y: int | None = None,
        key: str | None = None,
        url: str | None = None,
        wait_seconds: float = 1.0,
    ) -> dict[str, Any]:
        """Perform one guarded browser interaction on the active Hermes session."""
        norm_action = (action or "").strip().lower()
        if norm_action not in _ALLOWED_ACTIONS:
            raise ValidationError(
                f"Unsupported browser action '{action}'. Allowed: {sorted(_ALLOWED_ACTIONS)}"
            )

        session = self._get_active_session(session_id)
        session.last_activity_at = time.monotonic()

        if await self._is_paused_by_owner(session):
            return {
                "ok": False,
                "session_id": session_id,
                "paused_by_owner": True,
                "needs_human_reason": "owner_takeover",
                "message": "Owner took control in Live Browser; halt automation immediately.",
            }

        if selector and norm_action in {"click", "fill", "select"}:
            if await self._element_is_captcha(session, selector):
                session.captcha_detected = True
                return {
                    "ok": False,
                    "session_id": session_id,
                    "action": norm_action,
                    "captcha_detected": True,
                    "blocked_reason": "captcha_interaction_forbidden",
                    "needs_human_reason": "captcha",
                    "message": "Refused to interact with CAPTCHA/anti-bot widget; close session with outcome='needs_human'.",
                }

        details: dict[str, Any] = {}
        ok = True

        if norm_action == "goto":
            if not url or not url.strip():
                raise ValidationError("Action 'goto' requires 'url'")
            landed = await self._navigate(session, url.strip())
            details = {"url": landed}

        elif norm_action == "fill":
            if not selector or value is None:
                raise ValidationError("Action 'fill' requires both 'selector' and 'value'")
            js = f"""
            (() => {{
              const el = document.querySelector({json.dumps(selector)});
              if (!el) return {{ found: false }};
              el.focus();
              const proto = el.tagName === "TEXTAREA"
                ? window.HTMLTextAreaElement.prototype
                : window.HTMLInputElement.prototype;
              const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
              if (setter) setter.call(el, {json.dumps(value)});
              else el.value = {json.dumps(value)};
              el.dispatchEvent(new Event("input", {{ bubbles: true }}));
              el.dispatchEvent(new Event("change", {{ bubbles: true }}));
              const isPwd = (el.getAttribute("type") || "").toLowerCase() === "password";
              return {{ found: true, tag: el.tagName.toLowerCase(), preview: isPwd ? "***" : String(el.value || "").slice(0, 80) }};
            }})()
            """
            res = await self._eval_js(session, js)
            if not isinstance(res, dict) or not res.get("found"):
                ok = False
                details = {"error": f"Element not found for selector '{selector}'"}
            else:
                details = res

        elif norm_action == "select":
            if not selector or value is None:
                raise ValidationError("Action 'select' requires both 'selector' and 'value'")
            js = f"""
            (() => {{
              const el = document.querySelector({json.dumps(selector)});
              if (!el || el.tagName !== "SELECT") return {{ found: false }};
              const target = {json.dumps(value)}.toLowerCase();
              let matched = false;
              for (const opt of Array.from(el.options || [])) {{
                if ((opt.value || "").toLowerCase() === target || (opt.textContent || "").trim().toLowerCase() === target) {{
                  el.value = opt.value;
                  matched = true;
                  break;
                }}
              }}
              if (!matched) return {{ found: true, matched: false }};
              el.dispatchEvent(new Event("input", {{ bubbles: true }}));
              el.dispatchEvent(new Event("change", {{ bubbles: true }}));
              return {{ found: true, matched: true, value: el.value }};
            }})()
            """
            res = await self._eval_js(session, js)
            if not isinstance(res, dict) or not res.get("found") or not res.get("matched"):
                ok = False
                details = res if isinstance(res, dict) else {"error": "Select failed"}
            else:
                details = res

        elif norm_action == "click":
            if x is not None and y is not None:
                await self._dispatch_click_xy(session, float(x), float(y))
                details = {"x": int(x), "y": int(y)}
            elif selector:
                js = f"""
                (() => {{
                  const el = document.querySelector({json.dumps(selector)});
                  if (!el) return {{ found: false }};
                  el.scrollIntoView({{ block: "center", inline: "nearest" }});
                  const rect = el.getBoundingClientRect();
                  el.click();
                  return {{
                    found: true,
                    tag: el.tagName.toLowerCase(),
                    cx: Math.round(rect.left + rect.width / 2),
                    cy: Math.round(rect.top + rect.height / 2)
                  }};
                }})()
                """
                res = await self._eval_js(session, js)
                if not isinstance(res, dict) or not res.get("found"):
                    ok = False
                    details = {"error": f"Element not found for selector '{selector}'"}
                else:
                    details = res
            else:
                raise ValidationError("Action 'click' requires either 'selector' or ('x', 'y')")

        elif norm_action == "press":
            press_key = (key or "Enter").strip()
            if press_key not in _SAFE_KEYS and len(press_key) > 16:
                raise ValidationError(f"Unsupported key '{press_key}'")
            await self._dispatch_press_key(session, press_key)
            details = {"key": press_key}

        elif norm_action == "scroll":
            try:
                delta_y = int(value) if value is not None else 600
            except ValueError as exc:
                raise ValidationError("Action 'scroll' value must be an integer pixel delta") from exc
            await self._eval_js(session, f"window.scrollBy(0, {delta_y});")
            details = {"delta_y": delta_y}

        elif norm_action == "wait":
            bounded = max(0.1, min(10.0, float(wait_seconds)))
            await asyncio.sleep(bounded)
            details = {"waited_seconds": bounded}

        session.steps_taken += 1
        post_check = await self._eval_js(
            session,
            """(() => ({
              url: window.location.href || "",
              title: document.title || "",
              text: document.body ? (document.body.innerText || "").slice(0, 1500) : "",
              has_captcha: Boolean(document.querySelector('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], .g-recaptcha, .h-captcha, .cf-turnstile, #cf-challenge-running'))
            }))()""",
        )
        post = post_check if isinstance(post_check, dict) else {}
        current_url = str(post.get("url") or session.last_url)
        title = str(post.get("title") or "")
        text_snip = str(post.get("text") or "")
        captcha_detected = bool(
            post.get("has_captcha") or _CAPTCHA_TEXT_RE.search(f"{title}\n{text_snip}")
        )
        session.last_url = current_url
        session.captcha_detected = session.captcha_detected or captcha_detected

        return {
            "ok": ok,
            "session_id": session_id,
            "action": norm_action,
            "steps_taken": session.steps_taken,
            "current_url": current_url,
            "title": title,
            "captcha_detected": session.captcha_detected,
            "details": details,
        }

    async def _dispatch_click_xy(self, session: HermesBrowserSession, x: float, y: float) -> None:
        if session.mode == "shared":
            if self._shared_browser_manager is None:
                raise ConflictError("SharedBrowserManager unavailable")
            await self._shared_browser_manager.dispatch_click_xy(x, y, tab_id=session.tab_id)
            return
        if session.browser is None:
            raise ConflictError("Isolated browser handle is not running")
        await asyncio.to_thread(
            session.browser._cdp(),  # noqa: SLF001
            "Input.dispatchMouseEvent",
            type="mousePressed",
            x=x,
            y=y,
            button="left",
            clickCount=1,
        )
        await asyncio.to_thread(
            session.browser._cdp(),  # noqa: SLF001
            "Input.dispatchMouseEvent",
            type="mouseReleased",
            x=x,
            y=y,
            button="left",
            clickCount=1,
        )

    async def _dispatch_press_key(self, session: HermesBrowserSession, key: str) -> None:
        if session.mode == "shared":
            if self._shared_browser_manager is None:
                raise ConflictError("SharedBrowserManager unavailable")
            await self._shared_browser_manager.dispatch_press_key(key, tab_id=session.tab_id)
            return
        if session.browser is None:
            raise ConflictError("Isolated browser handle is not running")
        await asyncio.to_thread(
            session.browser._cdp(),  # noqa: SLF001
            "Input.dispatchKeyEvent",
            type="keyDown",
            key=key,
        )
        await asyncio.to_thread(
            session.browser._cdp(),  # noqa: SLF001
            "Input.dispatchKeyEvent",
            type="keyUp",
            key=key,
        )

    async def fetch_otp(
        self,
        session_id: str,
        *,
        hint: str = "",
        runtime_config: RuntimeConfig | None = None,
    ) -> dict[str, Any]:
        """Poll Workspace Gmail OTP/verification link via scoped WorkspaceOtpBroker."""
        session = self._get_active_session(session_id)
        session.last_activity_at = time.monotonic()

        if runtime_config is not None and not runtime_config.browser_use_otp_enabled:
            return {
                "ok": False,
                "found": False,
                "session_id": session_id,
                "reason": "otp_disabled",
                "message": "Workspace OTP retrieval is disabled in RuntimeConfig.",
            }

        broker = self._otp_broker
        if broker is None:
            if self._gmail_client is None:
                return {
                    "ok": False,
                    "found": False,
                    "session_id": session_id,
                    "reason": "workspace_otp_unavailable",
                    "message": "Workspace Gmail client is unavailable for OTP retrieval.",
                }
            broker = WorkspaceOtpBroker(
                uow_factory=self._uow_factory,
                gmail_client=self._gmail_client,
            )

        otp_session = session.otp_broker_session
        if otp_session is None:
            preferred_label = (
                runtime_config.browser_use_otp_account_label
                if runtime_config is not None
                else None
            )
            account = await broker.resolve_otp_account(preferred_label=preferred_label)
            if account is None:
                return {
                    "ok": False,
                    "found": False,
                    "session_id": session_id,
                    "reason": "no_active_otp_account",
                    "message": "No active Workspace account with gmail.readonly scope found.",
                }
            session.workspace_account_id = getattr(account, "id", session.workspace_account_id)
            otp_session = OtpBrokerSession(
                action_id=session.action_id or 0,
                account=account,
                target_domain=session.target_domain,
                allowed_domains=set(session.allowed_domains),
                auth_allowed_domains=set(DEFAULT_AUTH_ALLOWED_DOMAINS),
                bearer_token=uuid.uuid4().hex,
                started_at_epoch=session.otp_started_at_epoch,
                max_polls=10,
                max_hits=2,
            )
            session.otp_broker_session = otp_session

        res = await broker.poll_once(otp_session, hint=hint, initial_delay_seconds=0)
        verify_url = res.get("verify_url")
        if res.get("status") == "off_domain_verify_url" or res.get("off_domain_verify_url"):
            return {
                "ok": False,
                "found": False,
                "session_id": session_id,
                "off_domain_verify_url": True,
                "reason": "off_domain_verify_url",
                "message": "Blocked off-domain verification link returned by OTP message.",
            }
        if isinstance(verify_url, str) and verify_url.strip():
            try:
                _, vhost, vport = validate_http_url(verify_url)
                await resolve_and_validate_host(vhost, vport)
            except SSRFBlockedError:
                return {
                    "ok": False,
                    "found": False,
                    "session_id": session_id,
                    "off_domain_verify_url": True,
                    "reason": "off_domain_verify_url",
                    "message": "Verification URL failed SSRF validation.",
                }
            allowed_with_auth = set(session.allowed_domains) | {
                d.lower() for d in DEFAULT_AUTH_ALLOWED_DOMAINS
            }
            if not _is_domain_allowed(vhost, allowed_with_auth):
                return {
                    "ok": False,
                    "found": False,
                    "session_id": session_id,
                    "off_domain_verify_url": True,
                    "reason": "off_domain_verify_url",
                    "message": f"Blocked off-domain verification URL host '{vhost}'.",
                }

        return {
            "ok": True,
            "session_id": session_id,
            "workspace_account_id": session.workspace_account_id,
            **res,
        }

    async def _teardown_isolated_session(self, session: HermesBrowserSession) -> None:
        if session.browser is not None:
            try:
                await session.browser.close()
            except Exception:
                try:
                    await session.browser.kill()
                except Exception:
                    pass
            session.browser = None
        if session.temp_profile_dir is not None and session.temp_profile_dir.exists():
            shutil.rmtree(session.temp_profile_dir, ignore_errors=True)
            session.temp_profile_dir = None

    async def close_session(
        self, session_id: str, *, capture_proof: bool = True
    ) -> dict[str, Any]:
        """Export session state & screenshot, release leases/Chromium, and return session summary."""
        session = self._sessions.get(session_id)
        if session is None:
            raise NotFoundError(f"Hermes browser session '{session_id}' not found")
        if session.closed:
            return {
                "session_id": session_id,
                "mode": session.mode,
                "target_domain": session.target_domain,
                "last_url": session.last_url,
                "steps_taken": session.steps_taken,
                "screenshot_path": None,
                "storage_state_json": None,
                "workspace_account_id": session.workspace_account_id,
                "captcha_detected": session.captcha_detected,
                "already_closed": True,
            }

        session.closed = True
        screenshot_name: str | None = None
        storage_state_json: str | None = None
        last_url = session.last_url

        try:
            try:
                if session.mode == "isolated" and session.browser is not None:
                    cur = await current_url_cdp(session.browser)
                    if cur:
                        last_url = cur
                elif session.mode == "shared" and self._shared_browser_manager is not None:
                    cur_val = await self._eval_js(session, "window.location.href || ''")
                    if isinstance(cur_val, str) and cur_val.strip():
                        last_url = cur_val.strip()
            except Exception:
                pass

            if capture_proof:
                try:
                    png = await self._capture_screenshot_bytes(session)
                    if png:
                        fname = (
                            f"action_{session.action_id}.png"
                            if session.action_id is not None
                            else f"hermes_{session_id}.png"
                        )
                        dest = self._browser_use.resolve_screenshot_path(fname)
                        dest.write_bytes(png)
                        screenshot_name = dest.name
                except Exception as exc:
                    logger.warning(
                        "hermes_close_screenshot_failed", session_id=session_id, error=str(exc)
                    )

            try:
                storage_state_json = await self._export_session_state(session)
            except Exception as exc:
                logger.warning(
                    "hermes_close_state_export_failed", session_id=session_id, error=str(exc)
                )
        finally:
            self._sessions.pop(session_id, None)
            if session.mode == "shared" and self._shared_browser_service is not None:
                still_used_by_hermes = any(
                    not s.closed and s.tab_id == session.tab_id for s in self._sessions.values()
                )
                if session.tab_id and not still_used_by_hermes:
                    try:
                        await self._shared_browser_service.release_bot_tab(
                            session.tab_id,
                            close_if_surplus=True,
                            actor_id=session.worker_id or f"bot:hermes:{session_id}",
                        )
                    except Exception as exc:
                        logger.warning(
                            "hermes_close_release_tab_failed",
                            session_id=session_id,
                            tab_id=session.tab_id,
                            error=str(exc),
                        )
                await self._shared_browser_service.release_bot_lease(
                    worker_id=session.worker_id or f"bot:hermes:{session_id}",
                    action_id=session.action_id or 0,
                )
            elif session.mode == "isolated":
                await self._teardown_isolated_session(session)

        return {
            "session_id": session_id,
            "mode": session.mode,
            "action_id": session.action_id,
            "target_domain": session.target_domain,
            "last_url": last_url,
            "steps_taken": session.steps_taken,
            "screenshot_path": screenshot_name,
            "storage_state_json": storage_state_json,
            "workspace_account_id": session.workspace_account_id,
            "captcha_detected": session.captcha_detected,
        }

    async def close_all(self) -> None:
        """Close all open Hermes browser sessions cleanly during container shutdown."""
        for sid in list(self._sessions.keys()):
            try:
                await self.close_session(sid, capture_proof=False)
            except Exception as exc:
                logger.warning("hermes_close_all_error", session_id=sid, error=str(exc))
