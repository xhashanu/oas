"""Application service managing shared persistent browser leases, tabs, vault capture, and proxy sync."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    BacklinkActionStatus,
    CredentialAuthMethod,
    CredentialVerificationStatus,
    TargetDomainSiteType,
)
from oas.domain.errors import (
    BrowserBusyHumanError,
    ConflictError,
    NotFoundError,
    ProxyUnreachableError,
    ValidationError,
)
from oas.domain.urls import canonical_domain
from oas.infra.browser_proxy_relay import ProxyUpstreamConfig, probe_proxy_exit_ip
from oas.infra.http_safe import is_ip_unsafe
from oas.infra.redis_client import EventBusClient
from oas.infra.shared_browser_manager import SharedBrowserManager
from oas.infra.vault import VaultCrypto
from oas.observability import get_logger
from oas.services.domain_prospect_service import ensure_target_domain_in_uow

logger = get_logger(__name__)

_PROXY_CONFIG_KEY = "browser_proxy:config"
_PROXY_CREDS_KEY = "browser_proxy:creds_enc"
_BRAND_KIT_CONFIG_KEY = "backlinks:brand_kit"
_ALLOWED_PROXY_PROTOCOLS = frozenset({"http", "https", "socks5", "socks5h"})


def _mask_username(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip()
    if len(s) <= 2:
        return "*" * len(s)
    return s[0] + ("*" * max(2, len(s) - 2)) + s[-1]


class SharedBrowserService:
    """Coordinates exclusive human/bot lease, tab navigation, vault capture, and hot-swappable proxy relay."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        manager: SharedBrowserManager,
        bus: EventBusClient,
        vault: VaultCrypto,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._manager = manager
        self._bus = bus
        self._vault = vault
        self._cancel_events: dict[int, asyncio.Event] = {}
        self._lease_listeners: set[Callable[[dict[str, Any]], Any]] = set()

    @property
    def manager(self) -> SharedBrowserManager:
        return self._manager

    def register_lease_listener(self, cb: Callable[[dict[str, Any]], Any]) -> Callable[[], None]:
        self._lease_listeners.add(cb)

        def _unsub() -> None:
            self._lease_listeners.discard(cb)

        return _unsub

    async def _notify_lease_changed(self, lease: dict[str, Any]) -> None:
        for cb in list(self._lease_listeners):
            with contextlib.suppress(Exception):
                res = cb(lease)
                if asyncio.iscoroutine(res):
                    await res

    def _relay_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self._settings.browser_relay_token is not None:
            tok = self._settings.browser_relay_token.get_secret_value().strip()
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
        return headers

    async def _load_proxy_cfg_and_creds(self) -> tuple[dict[str, Any], str | None, str | None]:
        async with self._uow_factory() as uow:
            raw_cfg = await uow.config.get_json(_PROXY_CONFIG_KEY, default={})
            raw_creds_enc = await uow.config.get_json(_PROXY_CREDS_KEY, default=None)

        cfg_dict: dict[str, Any] = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
        username: str | None = None
        password: str | None = None
        if isinstance(raw_creds_enc, str) and raw_creds_enc.strip():
            with contextlib.suppress(Exception):
                dec = self._vault.decrypt_json(raw_creds_enc.encode("ascii"))
                u = dec.get("username")
                p = dec.get("password")
                username = str(u) if isinstance(u, str) and u else None
                password = str(p) if isinstance(p, str) and p else None
        return cfg_dict, username, password

    def _validate_upstream_host(self, host: str) -> str:
        clean = host.strip()
        if not clean:
            raise ValidationError("Proxy host is required when proxy is enabled")
        if any(ch.isspace() for ch in clean):
            raise ValidationError("Proxy host must not contain whitespace")
        if not self._settings.browser_proxy_allow_local_upstream:
            try:
                ip_obj = ipaddress.ip_address(clean.strip("[]"))
                if is_ip_unsafe(str(ip_obj)):
                    raise ValidationError(
                        "Private/loopback proxy upstream hosts are disabled by OAS_BROWSER_PROXY_ALLOW_LOCAL_UPSTREAM=false"
                    )
            except ValueError:
                if clean.lower() in {"localhost", "host.docker.internal"}:
                    raise ValidationError(
                        "Local proxy upstream hosts are disabled by OAS_BROWSER_PROXY_ALLOW_LOCAL_UPSTREAM=false"
                    ) from None
        return clean

    async def _build_upstream_config(self) -> tuple[ProxyUpstreamConfig, dict[str, Any]]:
        cfg_dict, username, password = await self._load_proxy_cfg_and_creds()
        enabled = bool(cfg_dict.get("enabled", False))
        protocol = str(cfg_dict.get("protocol") or "http").strip().lower()
        if protocol not in _ALLOWED_PROXY_PROTOCOLS:
            protocol = "http"
        host = str(cfg_dict.get("host") or "").strip()
        port = int(cfg_dict.get("port") or 8080)
        bypass = cfg_dict.get("bypass_hosts") or []
        bypass_list = (
            [str(b).strip().lower() for b in bypass if str(b).strip()]
            if isinstance(bypass, list)
            else []
        )
        upstream = ProxyUpstreamConfig(
            enabled=enabled and bool(host),
            fail_closed=bool(cfg_dict.get("fail_closed", True)),
            label=str(cfg_dict.get("label") or ("Mobile/Residential Proxy" if enabled else "Direct")).strip(),
            protocol=protocol,  # type: ignore[arg-type]
            host=host,
            port=max(1, min(65535, port)),
            username=username,
            password=password,
            bypass_hosts=bypass_list,
        )
        return upstream, cfg_dict

    async def ensure_relay_synced(self, *, only_if_unconfigured: bool = False) -> dict[str, Any] | None:
        """Push persisted proxy config to the local/container relay control endpoint (:8889)."""
        health = await self._manager.probe_relay_health()
        if only_if_unconfigured and health is not None and bool(health.get("configured", False)):
            return health

        upstream, _ = await self._build_upstream_config()
        payload = {
            "enabled": upstream.enabled,
            "fail_closed": upstream.fail_closed,
            "label": upstream.label,
            "protocol": upstream.protocol,
            "host": upstream.host,
            "port": upstream.port,
            "username": upstream.username,
            "password": upstream.password,
            "bypass_hosts": upstream.bypass_hosts,
        }

        # Fast path: in-process local relay
        if self._manager._relay is not None:
            self._manager._relay.set_upstream(upstream)
            return self._manager._relay.health_payload()

        if health is None:
            return None

        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.put(
                    f"{self._manager.relay_control_url}/config",
                    json=payload,
                    headers=self._relay_headers(),
                )
                if resp.status_code == 200:
                    data = resp.json()
                    return data if isinstance(data, dict) else None
                logger.warning("browser_relay_sync_failed", status=resp.status_code, body=resp.text[:200])
        except Exception as exc:
            logger.warning("browser_relay_sync_error", error=str(exc))
        return health

    async def get_proxy_config(self) -> dict[str, Any]:
        """Return non-secret proxy config (password masked) plus live relay status."""
        upstream, raw_cfg = await self._build_upstream_config()
        relay_health = await self._manager.probe_relay_health()
        if relay_health is not None and not bool(relay_health.get("configured", False)):
            relay_health = await self.ensure_relay_synced(only_if_unconfigured=True)

        return {
            "enabled": upstream.enabled,
            "fail_closed": upstream.fail_closed,
            "label": upstream.label,
            "protocol": upstream.protocol,
            "host": upstream.host,
            "port": upstream.port,
            "bypass_hosts": upstream.bypass_hosts,
            "has_credentials": bool(upstream.username or upstream.password),
            "username_masked": _mask_username(upstream.username),
            "last_tested_ip": raw_cfg.get("last_tested_ip"),
            "last_tested_at": raw_cfg.get("last_tested_at"),
            "last_test_ok": raw_cfg.get("last_test_ok"),
            "last_test_latency_ms": raw_cfg.get("last_test_latency_ms"),
            "last_test_error": raw_cfg.get("last_test_error"),
            "relay_reachable": relay_health is not None,
            "relay_configured": bool((relay_health or {}).get("configured", False)),
            "relay_mode": (relay_health or {}).get("mode", "offline"),
        }

    async def update_proxy_config(
        self,
        *,
        enabled: bool,
        fail_closed: bool = True,
        label: str | None = None,
        protocol: str = "http",
        host: str = "",
        port: int = 8080,
        username: str | None = None,
        password: str | None = None,
        clear_credentials: bool = False,
        bypass_hosts: list[str] | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        norm_proto = protocol.strip().lower()
        if norm_proto not in _ALLOWED_PROXY_PROTOCOLS:
            raise ValidationError("Proxy protocol must be http, https, socks5, or socks5h")
        if not 1 <= int(port) <= 65535:
            raise ValidationError("Proxy port must be between 1 and 65535")

        clean_host = host.strip()
        if enabled:
            clean_host = self._validate_upstream_host(clean_host)
        elif clean_host:
            clean_host = self._validate_upstream_host(clean_host)

        prev_cfg, prev_user, prev_pass = await self._load_proxy_cfg_and_creds()
        clean_label = (label or prev_cfg.get("label") or ("Mobile Proxy" if enabled else "Direct")).strip()[:80]
        clean_bypass = [b.strip().lower() for b in (bypass_hosts or []) if b and b.strip()]

        if clear_credentials:
            eff_user: str | None = None
            eff_pass: str | None = None
        else:
            eff_user = username.strip() if username is not None and username.strip() else prev_user
            eff_pass = password if password is not None and password != "" else prev_pass

        new_cfg_doc: dict[str, Any] = {
            "enabled": bool(enabled),
            "fail_closed": bool(fail_closed),
            "label": clean_label,
            "protocol": norm_proto,
            "host": clean_host,
            "port": int(port),
            "bypass_hosts": clean_bypass,
            "last_tested_ip": prev_cfg.get("last_tested_ip"),
            "last_tested_at": prev_cfg.get("last_tested_at"),
            "last_test_ok": prev_cfg.get("last_test_ok"),
            "last_test_latency_ms": prev_cfg.get("last_test_latency_ms"),
            "last_test_error": prev_cfg.get("last_test_error"),
        }
        creds_enc: str | None = None
        if eff_user or eff_pass:
            creds_enc = self._vault.encrypt_json(
                {"username": eff_user or "", "password": eff_pass or ""}
            ).decode("ascii")

        async with self._uow_factory() as uow:
            await uow.config.set_json(_PROXY_CONFIG_KEY, new_cfg_doc, actor_id=actor_id)
            await uow.config.set_json(_PROXY_CREDS_KEY, creds_enc, actor_id=actor_id)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="browser_proxy.updated",
                entity_type="system_config",
                entity_id=_PROXY_CONFIG_KEY,
                after={
                    "enabled": bool(enabled),
                    "fail_closed": bool(fail_closed),
                    "protocol": norm_proto,
                    "host": clean_host,
                    "port": int(port),
                    "has_credentials": bool(creds_enc),
                },
            )

        await self.ensure_relay_synced(only_if_unconfigured=False)
        return await self.get_proxy_config()

    async def test_proxy_config(
        self,
        *,
        candidate: dict[str, Any] | None = None,
        actor_id: str = "dashboard:owner",
    ) -> dict[str, Any]:
        """Verify exit IP & latency through candidate or saved proxy without disturbing Chromium tabs."""
        saved_upstream, saved_cfg = await self._build_upstream_config()
        is_saved_test = candidate is None

        if candidate is not None:
            proto = str(candidate.get("protocol") or saved_upstream.protocol).strip().lower()
            if proto not in _ALLOWED_PROXY_PROTOCOLS:
                raise ValidationError("Proxy protocol must be http, https, socks5, or socks5h")
            enabled = bool(candidate.get("enabled", True))
            host = str(candidate.get("host") if candidate.get("host") is not None else saved_upstream.host).strip()
            if enabled:
                host = self._validate_upstream_host(host)
            raw_port = candidate.get("port")
            port = int(raw_port) if raw_port is not None else saved_upstream.port
            if not 1 <= port <= 65535:
                raise ValidationError("Proxy port must be between 1 and 65535")
            clear_creds = bool(candidate.get("clear_credentials", False))
            cand_user = candidate.get("username")
            cand_pass = candidate.get("password")
            eff_user = None if clear_creds else (str(cand_user).strip() if cand_user else saved_upstream.username)
            eff_pass = None if clear_creds else (str(cand_pass) if cand_pass else saved_upstream.password)
            probe_cfg = ProxyUpstreamConfig(
                enabled=enabled,
                fail_closed=bool(candidate.get("fail_closed", True)),
                label=str(candidate.get("label") or saved_upstream.label),
                protocol=proto,  # type: ignore[arg-type]
                host=host,
                port=port,
                username=eff_user,
                password=eff_pass,
                bypass_hosts=[],
            )
        else:
            probe_cfg = saved_upstream

        res = await probe_proxy_exit_ip(probe_cfg, timeout_seconds=12.0)
        tested_at = utcnow().isoformat()
        if is_saved_test or (
            candidate is not None
            and bool(candidate.get("enabled", False)) == saved_upstream.enabled
            and str(candidate.get("host") or "").strip() == saved_upstream.host
            and int(candidate.get("port") or saved_upstream.port) == saved_upstream.port
        ):
            updated_doc = {
                **saved_cfg,
                "last_tested_ip": res.get("exit_ip") or saved_cfg.get("last_tested_ip"),
                "last_tested_at": tested_at,
                "last_test_ok": bool(res.get("ok")),
                "last_test_latency_ms": res.get("latency_ms"),
                "last_test_error": res.get("error"),
            }
            async with self._uow_factory() as uow:
                await uow.config.set_json(_PROXY_CONFIG_KEY, updated_doc, actor_id=actor_id)
        return {**res, "tested_at": tested_at, "mode": "upstream" if probe_cfg.enabled else "direct"}

    async def get_status(self) -> dict[str, Any]:
        """Return browser health, lease state, countdown, tabs, logged-in domains, and proxy summary."""
        version_info: dict[str, Any] | None = None
        tabs: list[dict[str, Any]] = []
        if self._settings.shared_browser_enabled:
            version_info = await self._manager.ensure_running()
            if version_info is not None:
                tabs = await self._manager.list_tabs()

        relay_health = await self._manager.probe_relay_health()
        if relay_health is not None and not bool(relay_health.get("configured", False)):
            relay_health = await self.ensure_relay_synced(only_if_unconfigured=True)

        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=True)
            session_map = await uow.backlink_sessions.list_summaries()

        now = utcnow().replace(tzinfo=None)
        exp = lease.get("expires_at")
        remaining_seconds: int | None = None
        if exp is not None and lease.get("lease_state") != "idle":
            remaining_seconds = max(0, int((exp.replace(tzinfo=None) - now).total_seconds()))

        active_tab = None
        active_tab_id = lease.get("active_tab_id")
        if active_tab_id:
            for t in tabs:
                if t["id"] == active_tab_id:
                    active_tab = t
                    break
        if active_tab is None and tabs:
            active_tab = tabs[0]

        proxy_summary = await self.get_proxy_config()
        logged_in_domains = [
            summary
            for summary in session_map.values()
            if summary.get("logged_in_confirmed") or summary.get("has_storage_state")
        ]

        return {
            "enabled": self._settings.shared_browser_enabled,
            "mode": self._settings.shared_browser_mode,
            "running": version_info is not None,
            "browser_version": (version_info or {}).get("Browser"),
            "lease": {
                **lease,
                "remaining_seconds": remaining_seconds,
            },
            "tabs": [{k: v for k, v in t.items() if k != "ws_url"} for t in tabs],
            "active_tab": {k: v for k, v in active_tab.items() if k != "ws_url"} if active_tab else None,
            "logged_in_domains": logged_in_domains,
            "proxy": proxy_summary,
        }

    async def acquire_human_control(
        self,
        actor_id: str,
        *,
        target_url: str | None = None,
        action_id: int | None = None,
        correlation_id: str = "browser-take-control",
    ) -> dict[str, Any]:
        if not self._settings.shared_browser_enabled:
            raise ConflictError("Shared persistent browser is disabled (OAS_SHARED_BROWSER_ENABLED=false)")

        safe_url: str | None = None
        if target_url and target_url.strip():
            safe_url = await self._manager.validate_navigation_url(target_url.strip())

        version_info = await self._manager.ensure_running()
        if version_info is None:
            raise ConflictError("Shared browser daemon is unreachable")
        await self.ensure_relay_synced(only_if_unconfigured=False)

        async with self._uow_factory() as uow:
            current = await uow.shared_browser.get_state(auto_reclaim=True)

        if current["lease_state"] == "bot_control":
            active_aid = current.get("action_id")
            if active_aid is not None and int(active_aid) in self._cancel_events:
                self._cancel_events[int(active_aid)].set()
            async with self._uow_factory() as uow:
                await uow.shared_browser.request_cancel(
                    action_id=int(active_aid) if active_aid is not None else None
                )
            for _ in range(24):
                await asyncio.sleep(0.25)
                async with self._uow_factory() as uow:
                    st = await uow.shared_browser.get_state(auto_reclaim=True)
                if st["lease_state"] != "bot_control":
                    break

        ttl_seconds = self._settings.shared_browser_human_idle_minutes * 60
        async with self._uow_factory() as uow:
            acquired, lease = await uow.shared_browser.try_acquire(
                lease_state="human_control",
                holder_id=actor_id,
                ttl_seconds=ttl_seconds,
                action_id=action_id,
                force=True,
            )
            if not acquired:
                raise ConflictError("Unable to acquire human_control lease")

        if safe_url:
            tabs = await self._manager.list_tabs()
            dom = canonical_domain(safe_url)
            matched_tab = next(
                (t for t in tabs if dom and canonical_domain(t["url"]) == dom),
                None,
            )
            if matched_tab is not None:
                await self._manager.activate_tab(matched_tab["id"])
                nav_res = await self._manager.navigate(safe_url, tab_id=matched_tab["id"])
            else:
                nav_res = await self._manager.navigate(safe_url)
            async with self._uow_factory() as uow:
                lease = await uow.shared_browser.heartbeat(
                    actor_id,
                    ttl_seconds=ttl_seconds,
                    current_url=nav_res["url"],
                    active_tab_id=nav_res["tab_id"],
                ) or lease

        async with self._uow_factory() as uow:
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="dashboard:write",
                action="shared_browser.take_control",
                entity_type="shared_browser_lease",
                entity_id="1",
                after={"target_url": safe_url, "action_id": action_id},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "browser.lease_updated", "payload": lease})

        await self._notify_lease_changed(lease)
        return await self.get_status()

    async def release_human_control(
        self,
        actor_id: str,
        *,
        save_domain_session: bool = True,
        handoff_action_id: int | None = None,
        correlation_id: str = "browser-release",
    ) -> dict[str, Any]:
        tabs = await self._manager.list_tabs() if self._settings.shared_browser_enabled else []
        async with self._uow_factory() as uow:
            lease_before = await uow.shared_browser.get_state(auto_reclaim=False)

        active_tab = next(
            (t for t in tabs if t["id"] == lease_before.get("active_tab_id")),
            tabs[0] if tabs else None,
        )
        active_url = (active_tab or {}).get("url") or lease_before.get("current_url")
        active_domain = canonical_domain(str(active_url or "")) if active_url else None

        if save_domain_session and active_domain and active_tab is not None:
            raw_state = await self._manager.export_domain_cookies(
                domain=active_domain, tab_id=active_tab["id"]
            )
            if raw_state:
                state_enc = self._vault.encrypt_json({"storage_state": raw_state}).decode("ascii")
                now = utcnow()
                async with self._uow_factory() as uow:
                    await uow.backlink_sessions.upsert_session(
                        target_domain=active_domain,
                        workspace_account_id=None,
                        storage_state_enc=state_enc,
                        profile_synced_at=now,
                        expires_at=now + timedelta(hours=self._settings.browser_use_session_ttl_hours),
                        last_used_at=now,
                    )

        enqueued_job: dict[str, Any] | None = None
        async with self._uow_factory() as uow:
            released = await uow.shared_browser.release(actor_id, force=True)
            if handoff_action_id is not None:
                action = await uow.backlinks.get_by_id(handoff_action_id)
                if action is None:
                    raise NotFoundError(f"BacklinkAction {handoff_action_id} not found")
                if action["status"] in {
                    BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                    BacklinkActionStatus.FAILED.value,
                    BacklinkActionStatus.DISCOVERED.value,
                    BacklinkActionStatus.PENDING_APPROVAL.value,
                }:
                    await uow.backlinks.update_fields(
                        handoff_action_id,
                        status=BacklinkActionStatus.APPROVED.value,
                        needs_human_reason=None,
                        approved_by=actor_id,
                        approved_at=utcnow(),
                        last_paused_url=(
                            str(active_url)
                            if active_url and canonical_domain(str(active_url)) == action["target_domain"]
                            else action.get("last_paused_url")
                        ),
                    )
                await uow.backlinks.append_log(
                    handoff_action_id,
                    {"event": "live_browser_handoff_to_bot", "actor": actor_id, "url": active_url},
                )
                enqueued_job, _ = await uow.jobs.enqueue(
                    job_type="backlink_execute_action",
                    payload_json=json.dumps({"action_id": handoff_action_id}),
                    priority=30,
                    idempotency_key=f"browser_handoff:{handoff_action_id}:{utcnow().strftime('%Y%m%d%H%M%S')}",
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="dashboard:write",
                action="shared_browser.release",
                entity_type="shared_browser_lease",
                entity_id="1",
                after={"handoff_action_id": handoff_action_id},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "browser.lease_updated", "payload": released})

        await self._notify_lease_changed(released)
        status = await self.get_status()
        return {**status, "handoff_job": enqueued_job}

    async def navigate(
        self,
        actor_id: str,
        *,
        action: str,
        url: str | None = None,
        tab_id: str | None = None,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=True)
        if lease["lease_state"] != "human_control":
            raise ConflictError("Click 'Take Control' before navigating or switching tabs")

        await self._manager.ensure_running()
        result: dict[str, Any]
        eff_tab_id = tab_id or lease.get("active_tab_id")
        eff_url: str | None = None

        if action == "goto":
            if not url or not url.strip():
                raise ValidationError("URL is required for goto navigation")
            result = await self._manager.navigate(url.strip(), tab_id=eff_tab_id)
            eff_tab_id = result["tab_id"]
            eff_url = result["url"]
        elif action == "new_tab":
            tab = await self._manager.open_tab(url.strip() if url else None)
            if tab["id"]:
                await self._manager.activate_tab(tab["id"])
            eff_tab_id = tab["id"]
            eff_url = tab["url"]
            result = tab
        elif action == "activate_tab":
            if not tab_id:
                raise ValidationError("tab_id is required")
            result = await self._manager.activate_tab(tab_id)
            eff_tab_id = tab_id
        elif action == "close_tab":
            if not tab_id:
                raise ValidationError("tab_id is required")
            result = await self._manager.close_tab(tab_id)
            tabs = await self._manager.list_tabs()
            eff_tab_id = tabs[0]["id"] if tabs else None
            eff_url = tabs[0]["url"] if tabs else None
        elif action == "back":
            result = await self._manager.go_back(tab_id=eff_tab_id)
        elif action == "forward":
            result = await self._manager.go_forward(tab_id=eff_tab_id)
        elif action == "reload":
            result = await self._manager.reload_tab(tab_id=eff_tab_id)
        else:
            raise ValidationError(f"Unsupported navigation action '{action}'")

        ttl_seconds = self._settings.shared_browser_human_idle_minutes * 60
        async with self._uow_factory() as uow:
            await uow.shared_browser.heartbeat(
                lease.get("holder_id") or actor_id,
                ttl_seconds=ttl_seconds,
                current_url=eff_url,
                active_tab_id=eff_tab_id,
            )
        return {"navigation": result, "status": await self.get_status()}

    async def capture_current_login_to_vault(
        self,
        actor_id: str,
        *,
        platform_name: str | None = None,
        login_email: str | None = None,
        profile_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        domain: str | None = None,
        correlation_id: str = "browser-save-vault",
    ) -> dict[str, Any]:
        tabs = await self._manager.list_tabs() if self._settings.shared_browser_enabled else []
        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=False)

        active_tab = next(
            (t for t in tabs if t["id"] == lease.get("active_tab_id")),
            tabs[0] if tabs else None,
        )
        tab_url = (active_tab or {}).get("url") or lease.get("current_url") or ""
        target_domain = (
            canonical_domain(domain) if domain and domain.strip() else canonical_domain(str(tab_url))
        )
        if not target_domain:
            raise ValidationError("No active website domain found to save into Vault")

        safe_profile_url: str | None = None
        if profile_url and profile_url.strip():
            safe_profile_url = await self._manager.validate_navigation_url(profile_url.strip())
        elif tab_url and str(tab_url).startswith(("http://", "https://")):
            safe_profile_url = str(tab_url)

        raw_state = (
            await self._manager.export_domain_cookies(domain=target_domain, tab_id=active_tab["id"])
            if active_tab is not None
            else None
        )
        state_enc = (
            self._vault.encrypt_json({"storage_state": raw_state}).decode("ascii")
            if raw_state
            else None
        )
        portal_user = (username or login_email or "").strip() or None
        creds_enc = (
            self._vault.encrypt_json(
                {"username": portal_user or "", "password": password or ""}
            ).decode("ascii")
            if password
            else None
        )
        now = utcnow()
        eff_platform = (platform_name or target_domain).strip()[:120]
        eff_email = (login_email or self._settings.owner_email or f"owner@{target_domain}").strip().lower()
        cred_pw_enc = self._vault.encrypt_json({"value": password}) if password else None
        async with self._uow_factory() as uow:
            session_row = await uow.backlink_sessions.upsert_session(
                target_domain=target_domain,
                workspace_account_id=None,
                storage_state_enc=state_enc,
                portal_username=portal_user,
                portal_creds_enc=creds_enc,
                platform_name=eff_platform,
                profile_url=safe_profile_url,
                logged_in_confirmed=True,
                profile_synced_at=now,
                expires_at=now + timedelta(hours=self._settings.browser_use_session_ttl_hours),
                last_used_at=now,
            )
            td = await ensure_target_domain_in_uow(
                uow,
                target_domain,
                site_type=TargetDomainSiteType.DIRECTORY.value,
                display_name=eff_platform,
                activity_at=now,
            )
            assert td is not None
            saved_cred, _ = await uow.portal_credentials.upsert_credential(
                target_domain_id=int(td["id"]),
                domain=target_domain,
                platform_name=eff_platform,
                portal_url=safe_profile_url or f"https://{target_domain}/",
                login_url=tab_url if str(tab_url).startswith(("http://", "https://")) else None,
                profile_url=safe_profile_url,
                auth_method=(
                    CredentialAuthMethod.PASSWORD.value
                    if password
                    else CredentialAuthMethod.EMAIL_OTP.value
                ),
                login_email=eff_email,
                username=portal_user,
                password_enc=cred_pw_enc,
                verification_status=CredentialVerificationStatus.MANUAL_VERIFIED.value,
                login_verified=True,
                verified_by=actor_id,
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="dashboard:write",
                action="backlink_session.vault_captured",
                entity_type="backlink_browser_session",
                entity_id=target_domain,
                after={
                    "platform_name": session_row.get("platform_name"),
                    "logged_in_confirmed": True,
                    "has_storage_state": bool(state_enc),
                    "has_portal_creds": bool(creds_enc),
                    "portal_credential_id": saved_cred["id"],
                },
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "credential.updated", "payload": saved_cred},
            )
        return {
            "target_domain": target_domain,
            "platform_name": session_row.get("platform_name"),
            "profile_url": session_row.get("profile_url"),
            "portal_username": session_row.get("portal_username"),
            "logged_in_confirmed": True,
            "profile_synced_at": session_row.get("profile_synced_at"),
            "has_storage_state": bool(session_row.get("storage_state_enc")),
            "has_portal_creds": bool(session_row.get("portal_creds_enc")),
            "credential_id": saved_cred["id"],
        }

    async def get_domain_context(self, url_or_domain: str | None = None) -> dict[str, Any]:
        """Return Brand Kit, saved domain session, and matching BacklinkActions for the active tab."""
        raw = (url_or_domain or "").strip()
        if not raw and self._settings.shared_browser_enabled:
            tabs = await self._manager.list_tabs()
            if tabs:
                raw = str(tabs[0].get("url") or "")
        domain = canonical_domain(raw) if raw else ""

        async with self._uow_factory() as uow:
            kit = await uow.config.get_json(_BRAND_KIT_CONFIG_KEY, default={})
            if not isinstance(kit, dict) or not kit:
                kit = {
                    "site_name": self._settings.site_name,
                    "site_url": self._settings.site_base_url,
                    "support_email": self._settings.owner_email,
                    "founder_name": self._settings.owner_name,
                }
            sessions = await uow.backlink_sessions.list_summaries([domain] if domain else None)
            td_row = await uow.target_domains.get_by_domain(domain) if domain else None
            creds_list: list[dict[str, Any]] = []
            if domain:
                creds_list, _ = await uow.portal_credentials.list_filtered(domain=domain, limit=25)
            actions, _ = await uow.backlinks.list_filtered(
                search=domain or None,
                limit=25,
                offset=0,
            )

        domain_actions = [
            a
            for a in actions
            if not domain or str(a.get("target_domain") or "").lower() == domain
        ]
        return {
            "domain": domain or None,
            "target_domain": td_row,
            "brand_kit": kit,
            "session": sessions.get(domain) if domain else None,
            "credentials": creds_list,
            "actions": domain_actions,
        }

    async def acquire_bot_lease(self, *, worker_id: str, action_id: int) -> dict[str, Any]:
        """Claim exclusive bot_control lease; defers via BrowserBusyHumanError or ProxyUnreachableError."""
        version_info = await self._manager.ensure_running()
        if version_info is None:
            raise ConflictError("Shared persistent browser is not reachable")

        await self.ensure_relay_synced(only_if_unconfigured=False)
        upstream, _ = await self._build_upstream_config()
        if upstream.enabled and upstream.fail_closed:
            probe = await probe_proxy_exit_ip(upstream, timeout_seconds=8.0)
            if not probe.get("ok"):
                raise ProxyUnreachableError(
                    f"Fail-closed proxy '{upstream.label}' unreachable: {probe.get('error')}",
                    next_eligible_at=utcnow() + timedelta(seconds=60),
                )

        ttl_seconds = self._settings.browser_use_timeout_seconds + 60
        async with self._uow_factory() as uow:
            acquired, lease = await uow.shared_browser.try_acquire(
                lease_state="bot_control",
                holder_id=worker_id,
                ttl_seconds=ttl_seconds,
                action_id=action_id,
            )
            if not acquired:
                state = str(lease.get("lease_state") or "human_control")
                delay_s = 60 if state == "human_control" else 30
                raise BrowserBusyHumanError(
                    f"Shared browser busy ({state}); deferring action #{action_id}",
                    next_eligible_at=utcnow() + timedelta(seconds=delay_s),
                )
            await uow.outbox.emit("ws.broadcast", {"type": "browser.lease_updated", "payload": lease})

        self._cancel_events[action_id] = asyncio.Event()
        await self._notify_lease_changed(lease)
        return lease

    async def is_bot_cancel_requested(self, *, action_id: int) -> bool:
        ev = self._cancel_events.get(action_id)
        if ev is not None and ev.is_set():
            return True
        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=False)
        if bool(lease.get("cancel_requested")) or lease.get("lease_state") == "human_control":
            return True
        return False

    async def release_bot_lease(self, *, worker_id: str, action_id: int) -> None:
        self._cancel_events.pop(action_id, None)
        async with self._uow_factory() as uow:
            released = await uow.shared_browser.release(worker_id, force=False)
            await uow.outbox.emit("ws.broadcast", {"type": "browser.lease_updated", "payload": released})
        await self._notify_lease_changed(released)
