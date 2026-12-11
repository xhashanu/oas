"""Application service managing shared persistent browser leases, tabs, vault capture, and proxy sync."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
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
    SiteAuthState,
    TargetDomainSiteType,
)
from oas.domain.errors import (
    BrowserBusyHumanError,
    ConflictError,
    NotFoundError,
    ProxyUnreachableError,
    TabBudgetExhaustedError,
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
_TAB_BINDINGS_KEY = "shared_browser:tab_bindings"
_ALLOWED_PROXY_PROTOCOLS = frozenset({"http", "https", "socks5", "socks5h"})
_BLANK_TAB_URLS = frozenset({"about:blank", "chrome://newtab/", "chrome://new-tab-page/"})
_TERMINAL_ACTION_STATUSES = frozenset(
    {
        BacklinkActionStatus.SUBMITTED.value,
        BacklinkActionStatus.VERIFIED_LIVE.value,
        BacklinkActionStatus.REJECTED.value,
    }
)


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
        self._tab_bindings_lock = asyncio.Lock()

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
            async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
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

    @staticmethod
    def _sanitize_tab_bindings(raw: Any) -> dict[str, dict[str, Any]]:
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for tid, item in raw.items():
            if isinstance(tid, str) and tid.strip() and isinstance(item, dict) and item.get("action_id") is not None:
                out[tid] = dict(item)
        return out

    @classmethod
    async def _load_tab_bindings_in_uow(cls, uow: Any) -> dict[str, dict[str, Any]]:
        raw = await uow.config.get_json(_TAB_BINDINGS_KEY, default={})
        return cls._sanitize_tab_bindings(raw)

    @classmethod
    async def _save_tab_bindings_in_uow(
        cls,
        uow: Any,
        bindings: dict[str, dict[str, Any]],
        *,
        actor_id: str = "system:shared_browser",
    ) -> dict[str, dict[str, Any]]:
        clean = cls._sanitize_tab_bindings(bindings)
        await uow.config.mutate_json_atomic(
            _TAB_BINDINGS_KEY,
            lambda _cur: dict(clean),
            default={},
            actor_id=actor_id,
        )
        return clean

    async def _mutate_tab_bindings_in_uow(
        self,
        uow: Any,
        mutator: Callable[[dict[str, dict[str, Any]]], None],
        *,
        actor_id: str = "system:shared_browser",
    ) -> dict[str, dict[str, Any]]:
        def _wrapped(cur: Any) -> dict[str, dict[str, Any]]:
            clean = self._sanitize_tab_bindings(cur)
            mutator(clean)
            return self._sanitize_tab_bindings(clean)

        result = await uow.config.mutate_json_atomic(
            _TAB_BINDINGS_KEY,
            _wrapped,
            default={},
            actor_id=actor_id,
        )
        return self._sanitize_tab_bindings(result)

    async def _mutate_tab_bindings(
        self,
        mutator: Callable[[dict[str, dict[str, Any]]], None],
        *,
        actor_id: str = "system:shared_browser",
    ) -> dict[str, dict[str, Any]]:
        async with self._tab_bindings_lock:
            async with self._uow_factory() as uow:
                return await self._mutate_tab_bindings_in_uow(uow, mutator, actor_id=actor_id)

    @staticmethod
    def _upsert_tab_binding_dict(
        bindings: dict[str, dict[str, Any]],
        *,
        tab_id: str,
        action: dict[str, Any],
        queue_state: str,
        launch_url: str | None = None,
    ) -> dict[str, Any]:
        """Bind exactly one live tab_id to one action_id, pruning stale tabs for that action."""
        aid = int(action["id"])
        for old_tid in [
            k for k, v in bindings.items() if int(v.get("action_id") or 0) == aid and k != tab_id
        ]:
            bindings.pop(old_tid, None)
        raw_existing = bindings.get(tab_id)
        existing: dict[str, Any] = raw_existing if isinstance(raw_existing, dict) else {}
        eff_launch = (
            launch_url
            or (str(existing.get("launch_url") or "") or None)
            or str(action.get("last_paused_url") or action["target_url"])
        )
        entry = {
            **existing,
            "tab_id": tab_id,
            "action_id": aid,
            "target_domain": str(action.get("target_domain") or canonical_domain(str(action["target_url"]))),
            "target_url": str(action["target_url"]),
            "launch_url": eff_launch,
            "funnel": str(action["funnel"]),
            "action_type": str(action["action_type"]),
            "needs_human_reason": action.get("needs_human_reason"),
            "status": str(action["status"]),
            "queue_state": queue_state,
        }
        bindings[tab_id] = entry
        return entry

    async def _load_domain_storage_state(self, domain: str | None) -> str | None:
        if not domain:
            return None
        async with self._uow_factory() as uow:
            sess_row = await uow.backlink_sessions.get_latest_for_domain(domain)
        if not sess_row or not sess_row.get("storage_state_enc"):
            return None
        with contextlib.suppress(Exception):
            dec = self._vault.decrypt_json(str(sess_row["storage_state_enc"]).encode("ascii"))
            raw_state = dec.get("storage_state")
            if isinstance(raw_state, str) and raw_state.strip():
                return raw_state
        return None

    async def get_bound_tab_for_action(self, action_id: int) -> dict[str, Any] | None:
        """Return the open tab + binding entry already pinned to action_id, if still alive."""
        async with self._uow_factory() as uow:
            bindings = await self._load_tab_bindings_in_uow(uow)
        bound_tid: str | None = None
        bound_entry: dict[str, Any] | None = None
        for tid, entry in bindings.items():
            if int(entry.get("action_id") or 0) == int(action_id):
                bound_tid = tid
                bound_entry = entry
                break
        if not bound_tid:
            return None
        tabs = await self._manager.list_tabs() if self._settings.shared_browser_enabled else []
        for t in tabs:
            if t.get("id") == bound_tid:
                return {**t, "binding": bound_entry}
        return None

    async def get_other_bound_tab_ids(self, *, action_id: int) -> set[str]:
        """Return tab IDs currently bound to any action other than action_id."""
        async with self._uow_factory() as uow:
            bindings = await self._load_tab_bindings_in_uow(uow)
        return {
            tid
            for tid, entry in bindings.items()
            if entry.get("action_id") is not None and int(entry["action_id"]) != int(action_id)
        }

    async def get_human_bound_tab_ids(self) -> set[str]:
        """Return tab IDs currently assigned to human handoff / awaiting_human / failed resume."""
        async with self._uow_factory() as uow:
            bindings = await self._load_tab_bindings_in_uow(uow)
            lease = await uow.shared_browser.get_state(auto_reclaim=False)
        human_states = {"awaiting_human", "enqueued", "verified"}
        ids = {
            tid
            for tid, entry in bindings.items()
            if str(entry.get("queue_state") or "") in human_states
        }
        if lease.get("lease_state") == "human_control" and lease.get("active_tab_id"):
            ids.add(str(lease["active_tab_id"]))
        return ids

    async def bind_action_tab(
        self,
        *,
        tab_id: str,
        action: dict[str, Any],
        queue_state: str = "bot_running",
        launch_url: str | None = None,
        actor_id: str = "worker:backlinks",
    ) -> dict[str, Any]:
        """Atomically persist the single persistent tab binding for an action."""
        holder: dict[str, dict[str, Any]] = {}

        def _apply(bindings: dict[str, dict[str, Any]]) -> None:
            holder["entry"] = self._upsert_tab_binding_dict(
                bindings,
                tab_id=tab_id,
                action=action,
                queue_state=queue_state,
                launch_url=launch_url,
            )

        await self._mutate_tab_bindings(_apply, actor_id=actor_id)
        return holder["entry"]

    async def prepare_bot_tab_for_action(
        self,
        *,
        action: dict[str, Any],
        preferred_tab_id: str | None = None,
        actor_id: str = "worker:backlinks",
    ) -> dict[str, Any]:
        """Prepare or reuse a persistent tab for action within the configured 3-bot tab budget."""
        action_id = int(action["id"])
        async with self._uow_factory() as uow:
            bindings = await self._load_tab_bindings_in_uow(uow)
            lease = await uow.shared_browser.get_state(auto_reclaim=False)

        eff_preferred = preferred_tab_id
        tabs = await self._manager.list_tabs()
        live_ids = {str(t["id"]) for t in tabs if t.get("id")}
        if eff_preferred is None:
            for tid, entry in bindings.items():
                if int(entry.get("action_id") or 0) == action_id and tid in live_ids:
                    eff_preferred = tid
                    break

        excluded = {
            tid
            for tid, entry in bindings.items()
            if entry.get("action_id") is not None and int(entry["action_id"]) != action_id
        }
        human_states = {"awaiting_human", "enqueued", "verified"}
        human_ids = {
            tid
            for tid, entry in bindings.items()
            if str(entry.get("queue_state") or "") in human_states and tid != eff_preferred
        }
        if lease.get("lease_state") == "human_control" and lease.get("active_tab_id"):
            if str(lease["active_tab_id"]) != eff_preferred:
                human_ids.add(str(lease["active_tab_id"]))
        active_bot_ids = {
            tid
            for tid, entry in bindings.items()
            if str(entry.get("queue_state") or "") == "bot_running"
            and entry.get("action_id") is not None
            and int(entry["action_id"]) != action_id
        }
        if lease.get("lease_state") == "bot_control" and lease.get("active_tab_id"):
            if str(lease["active_tab_id"]) != eff_preferred:
                active_bot_ids.add(str(lease["active_tab_id"]))

        sig = inspect.signature(self._manager.prepare_bot_tab)
        kwargs: dict[str, Any] = {
            "target_url": str(action["target_url"]),
            "reuse_url": str(action.get("last_paused_url") or "") or None,
            "preferred_tab_id": eff_preferred,
        }
        if "excluded_tab_ids" in sig.parameters:
            kwargs["excluded_tab_ids"] = excluded
        if "max_bot_tabs" in sig.parameters:
            kwargs["max_bot_tabs"] = int(self._settings.shared_browser_max_bot_tabs)
        if "human_tab_ids" in sig.parameters:
            kwargs["human_tab_ids"] = human_ids
        if "active_bot_tab_ids" in sig.parameters:
            kwargs["active_bot_tab_ids"] = active_bot_ids
        if "reuse_bot_tab" in sig.parameters:
            kwargs["reuse_bot_tab"] = bool(self._settings.shared_browser_reuse_bot_tab)

        bot_tab = await self._manager.prepare_bot_tab(**kwargs)
        bot_tab_id = str(bot_tab.get("id") or bot_tab.get("tab_id") or "").strip()
        if bot_tab_id:
            await self.bind_action_tab(
                tab_id=bot_tab_id,
                action=action,
                queue_state="bot_running",
                launch_url=str(bot_tab.get("url") or "") or None,
                actor_id=actor_id,
            )
            return {"id": bot_tab_id, "tab_id": bot_tab_id, **bot_tab}
        return bot_tab

    async def _release_unlinked_tab(self, tid: str, *, close_if_surplus: bool = False) -> None:
        """Close duplicate/surplus unlinked tabs or recycle single last tab to about:blank."""
        if not self._settings.shared_browser_enabled:
            return
        tabs = await self._manager.list_tabs()
        if not any(str(t.get("id") or "") == tid for t in tabs):
            return
        other_blank_exists = any(
            str(t.get("id") or "") != tid and str(t.get("url") or "") in _BLANK_TAB_URLS
            for t in tabs
        )
        if len(tabs) > 1 and (close_if_surplus or other_blank_exists):
            with contextlib.suppress(Exception):
                await self._manager.close_tab(tid)
                return
        with contextlib.suppress(Exception):
            await self._manager.recycle_tab_to_blank(tid)

    async def release_bot_tab(
        self,
        tab_id: str,
        *,
        close_if_surplus: bool = True,
        actor_id: str = "system:shared_browser",
    ) -> None:
        """Release a non-action bot tab (e.g. Hermes standalone session) safely without killing Chromium."""
        _ = actor_id
        async with self._uow_factory() as uow:
            bindings = await self._load_tab_bindings_in_uow(uow)
            lease = await uow.shared_browser.get_state(auto_reclaim=False)
        if tab_id in bindings:
            return
        if lease.get("lease_state") == "human_control" and lease.get("active_tab_id") == tab_id:
            return
        await self._release_unlinked_tab(tab_id, close_if_surplus=close_if_surplus)

    async def clear_tab_binding(
        self,
        *,
        tab_id: str | None = None,
        action_id: int | None = None,
        new_queue_state: str | None = None,
        close_if_surplus: bool = False,
        actor_id: str = "worker:backlinks",
    ) -> None:
        """Atomically update or remove a tab<->action binding and recycle/close disposable tabs."""
        removed_tids: list[str] = []

        def _mutate(bindings: dict[str, dict[str, Any]]) -> None:
            for tid in list(bindings.keys()):
                entry = bindings[tid]
                matches_tab = bool(tab_id and tid == tab_id)
                matches_action = bool(
                    action_id is not None and int(entry.get("action_id") or 0) == int(action_id)
                )
                if not (matches_tab or matches_action):
                    continue
                if new_queue_state is not None:
                    entry["queue_state"] = new_queue_state
                else:
                    bindings.pop(tid, None)
                    removed_tids.append(tid)

        await self._mutate_tab_bindings(_mutate, actor_id=actor_id)
        if new_queue_state is None:
            for removed_tid in removed_tids:
                await self._release_unlinked_tab(removed_tid, close_if_surplus=close_if_surplus)

    async def request_cancel_if_running(
        self,
        *,
        action_ids: set[int] | None = None,
        domain: str | None = None,
    ) -> int:
        """Signal cooperative cancellation if bot_control lease matches omitted domain or action IDs."""
        clean_dom = canonical_domain(domain or "")
        aids = {int(x) for x in (action_ids or set())}
        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=False)
        if lease.get("lease_state") != "bot_control":
            return 0
        lease_aid = lease.get("action_id")
        lease_dom = canonical_domain(str(lease.get("current_url") or ""))
        matches_aid = lease_aid is not None and int(lease_aid) in aids
        matches_dom = bool(clean_dom and lease_dom == clean_dom)
        if not (matches_aid or matches_dom):
            return 0
        if lease_aid is not None and int(lease_aid) in self._cancel_events:
            self._cancel_events[int(lease_aid)].set()
        async with self._uow_factory() as uow:
            await uow.shared_browser.request_cancel(
                action_id=int(lease_aid) if lease_aid is not None else None
            )
        return 1

    async def close_tabs_for_domain(
        self,
        domain: str,
        *,
        actor_id: str = "dashboard:owner",
    ) -> list[str]:
        """Unbind and close/recycle all open Chromium tabs associated with an omitted domain."""
        clean_dom = canonical_domain(domain)
        if not clean_dom:
            return []
        unbound_tids: list[str] = []

        def _drop_domain(bindings: dict[str, dict[str, Any]]) -> None:
            for tid, entry in list(bindings.items()):
                entry_dom = canonical_domain(str(entry.get("target_domain") or entry.get("target_url") or ""))
                if entry_dom == clean_dom:
                    bindings.pop(tid, None)
                    unbound_tids.append(tid)

        await self._mutate_tab_bindings(_drop_domain, actor_id=actor_id)
        closed_ids: list[str] = []
        if self._settings.shared_browser_enabled:
            for tid in unbound_tids:
                with contextlib.suppress(Exception):
                    await self._manager.close_tab(tid)
                    closed_ids.append(tid)
            with contextlib.suppress(Exception):
                extra_closed = await self._manager.close_tabs_matching_domain(clean_dom)
                for tid in extra_closed:
                    if tid not in closed_ids:
                        closed_ids.append(tid)
        return closed_ids

    async def reconcile_tabs(self, *, actor_id: str = "system:reaper") -> dict[str, Any]:
        """Prune stale/terminal tab bindings and excess blank/idle tabs while protecting active human sessions."""
        if not self._settings.shared_browser_enabled:
            return {"closed_ids": [], "recycled_ids": [], "remaining_count": 0}
        version_info = await self._manager.probe_cdp_version()
        if version_info is None:
            return {"closed_ids": [], "recycled_ids": [], "remaining_count": 0}
        tabs = await self._manager.list_tabs()
        live_ids = {str(t["id"]) for t in tabs if t.get("id")}

        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=True)
            bindings_snapshot = await self._load_tab_bindings_in_uow(uow)
            terminal_action_ids: set[int] = set()
            for entry in bindings_snapshot.values():
                aid = entry.get("action_id")
                if aid is None:
                    continue
                act = await uow.backlinks.get_by_id(int(aid))
                if act is None or str(act.get("status") or "") in _TERMINAL_ACTION_STATUSES:
                    terminal_action_ids.add(int(aid))

        def _prune_bindings(cur: dict[str, dict[str, Any]]) -> None:
            for tid in list(cur.keys()):
                if live_ids and tid not in live_ids:
                    cur.pop(tid, None)
                    continue
                aid = cur[tid].get("action_id")
                if aid is not None and int(aid) in terminal_action_ids:
                    cur.pop(tid, None)

        bindings_after = await self._mutate_tab_bindings(_prune_bindings, actor_id=actor_id)
        human_states = {"awaiting_human", "enqueued", "verified"}
        human_tab_ids = {
            tid
            for tid, entry in bindings_after.items()
            if str(entry.get("queue_state") or "") in human_states
        }
        active_bot_tab_ids = {
            tid
            for tid, entry in bindings_after.items()
            if str(entry.get("queue_state") or "") == "bot_running"
        }
        protected_tab_ids: set[str] = set()
        if lease.get("active_tab_id"):
            protected_tab_ids.add(str(lease["active_tab_id"]))
        human_active = lease.get("lease_state") == "human_control"
        if human_active:
            protected_tab_ids |= human_tab_ids
            # Preserve any extra manually opened OAuth/login popups while human_control is active
            for t in tabs:
                tid = str(t.get("id") or "")
                if tid and tid not in active_bot_tab_ids:
                    protected_tab_ids.add(tid)

        reconciled = await self._manager.reconcile_page_tabs(
            protected_tab_ids=protected_tab_ids | active_bot_tab_ids,
            human_tab_ids=human_tab_ids,
            active_bot_tab_ids=active_bot_tab_ids,
            max_bot_tabs=int(self._settings.shared_browser_max_bot_tabs),
            max_human_tabs=int(self._settings.shared_browser_max_human_tabs),
            human_control_active=human_active,
        )
        return {**reconciled, "human_control_active": human_active}

    async def get_status(self, *, _version_info: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return browser health, lease state, countdown, tabs, bindings, logged-in domains, and proxy summary."""
        version_info: dict[str, Any] | None = _version_info
        tabs: list[dict[str, Any]] = []
        if self._settings.shared_browser_enabled:
            if version_info is None:
                version_info = await self._manager.probe_cdp_version()
            if version_info is not None:
                tabs = await self._manager.list_tabs()

        relay_health = await self._manager.probe_relay_health()
        if relay_health is not None and not bool(relay_health.get("configured", False)):
            relay_health = await self.ensure_relay_synced(only_if_unconfigured=True)

        live_tab_ids = {t["id"] for t in tabs if t.get("id")}
        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=True)
            session_map = await uow.backlink_sessions.list_summaries()
            bindings_raw = await self._load_tab_bindings_in_uow(uow)
            stale_tids: set[str] = set()
            action_updates: dict[str, tuple[str | None, str | None]] = {}
            if version_info is not None and live_tab_ids:
                for tid in list(bindings_raw.keys()):
                    if tid not in live_tab_ids:
                        stale_tids.add(tid)
            for tid, entry in list(bindings_raw.items()):
                if tid in stale_tids:
                    continue
                aid = entry.get("action_id")
                if aid is None:
                    continue
                act = await uow.backlinks.get_by_id(int(aid))
                if act is None or str(act.get("status") or "") in _TERMINAL_ACTION_STATUSES:
                    stale_tids.add(tid)
                    continue
                if entry.get("status") != act.get("status") or entry.get("needs_human_reason") != act.get("needs_human_reason"):
                    action_updates[tid] = (
                        str(act.get("status") or "") or None,
                        str(act.get("needs_human_reason") or "") or None,
                    )

        if stale_tids or action_updates:
            def _sync_status_bindings(cur: dict[str, dict[str, Any]]) -> None:
                for stid in stale_tids:
                    cur.pop(stid, None)
                for utid, (st_val, nh_reason) in action_updates.items():
                    if utid in cur:
                        cur[utid]["status"] = st_val
                        cur[utid]["needs_human_reason"] = nh_reason

            bindings = await self._mutate_tab_bindings(_sync_status_bindings, actor_id="system:shared_browser")
        else:
            bindings = bindings_raw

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

        human_states = {"awaiting_human", "enqueued", "verified"}
        human_bound_ids = {
            tid for tid, entry in bindings.items() if str(entry.get("queue_state") or "") in human_states
        }
        if lease.get("lease_state") == "human_control" and active_tab and active_tab.get("id"):
            if str(bindings.get(str(active_tab["id"]), {}).get("queue_state") or "") != "bot_running":
                human_bound_ids.add(str(active_tab["id"]))
        active_bot_ids = {
            tid for tid, entry in bindings.items() if str(entry.get("queue_state") or "") == "bot_running"
        }
        bot_tabs_open = sum(
            1
            for t in tabs
            if t.get("id")
            and str(t["id"]) not in human_bound_ids
            and not (
                len(tabs) == 1
                and str(t.get("url") or "") in _BLANK_TAB_URLS
                and str(t["id"]) not in active_bot_ids
            )
            and (str(t.get("url") or "") not in _BLANK_TAB_URLS or str(t["id"]) in active_bot_ids)
        )
        human_tabs_open = sum(1 for t in tabs if t.get("id") and str(t["id"]) in human_bound_ids)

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
            "tab_bindings": bindings,
            "tab_budget": {
                "bot_tabs_open": bot_tabs_open,
                "human_tabs_open": human_tabs_open,
                "max_bot_tabs": int(self._settings.shared_browser_max_bot_tabs),
                "max_human_tabs": int(self._settings.shared_browser_max_human_tabs),
                "total_tabs_open": len(tabs),
            },
            "logged_in_domains": logged_in_domains,
            "proxy": proxy_summary,
        }

    async def acquire_human_control(
        self,
        actor_id: str,
        *,
        target_url: str | None = None,
        action_id: int | None = None,
        tab_id: str | None = None,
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
            bindings = await self._load_tab_bindings_in_uow(uow)
            action_row = await uow.backlinks.get_by_id(int(action_id)) if action_id is not None else None

        tabs = await self._manager.list_tabs()
        live_by_id = {str(t["id"]): t for t in tabs if t.get("id")}
        target_tab: dict[str, Any] | None = None
        if tab_id and tab_id in live_by_id:
            target_tab = live_by_id[tab_id]
        elif action_id is not None:
            for tid, entry in bindings.items():
                if int(entry.get("action_id") or 0) == int(action_id) and tid in live_by_id:
                    target_tab = live_by_id[tid]
                    break

        if target_tab is None and safe_url:
            dom = canonical_domain(safe_url)
            active_tid = str(current.get("active_tab_id") or "")
            if active_tid and active_tid in live_by_id:
                active_candidate = live_by_id[active_tid]
                bound_aid = (bindings.get(active_tid) or {}).get("action_id")
                if (
                    dom
                    and canonical_domain(str(active_candidate.get("url") or "")) == dom
                    and (bound_aid is None or action_id is None or int(bound_aid) == int(action_id))
                ):
                    target_tab = active_candidate
            if target_tab is None and dom:
                # Prefer an unbound tab on this domain before checking any remaining matching tab
                target_tab = next(
                    (
                        t
                        for t in tabs
                        if t.get("id") not in bindings and canonical_domain(str(t.get("url") or "")) == dom
                    ),
                    None,
                ) or next(
                    (
                        t
                        for t in tabs
                        if canonical_domain(str(t.get("url") or "")) == dom
                        and (
                            action_id is None
                            or (bindings.get(str(t.get("id") or "")) or {}).get("action_id") is None
                            or int((bindings.get(str(t.get("id") or "")) or {}).get("action_id") or 0)
                            == int(action_id)
                        )
                    ),
                    None,
                )
        elif target_tab is None and not safe_url:
            active_tid = str(current.get("active_tab_id") or "")
            if active_tid and active_tid in live_by_id:
                target_tab = live_by_id[active_tid]
            else:
                target_tab = next((t for t in tabs if t.get("active")), tabs[0] if tabs else None)

        res_tab_id: str | None = None
        res_url: str | None = None
        if target_tab is not None:
            res_tab_id = str(target_tab["id"])
            if tab_id or action_id is not None or safe_url:
                await self._manager.activate_tab(res_tab_id)
            cur_tab_url = str(target_tab.get("url") or "")
            if safe_url and (not cur_tab_url or cur_tab_url in _BLANK_TAB_URLS):
                storage_state_json = await self._load_domain_storage_state(canonical_domain(safe_url))
                if storage_state_json:
                    await self._manager.restore_tab_session(storage_state_json, tab_id=res_tab_id)
                nav_res = await self._manager.navigate(safe_url, tab_id=res_tab_id)
                if storage_state_json:
                    await self._manager.restore_tab_session(
                        storage_state_json, tab_id=res_tab_id, restore_local_storage_only=True
                    )
                res_url = str(nav_res.get("url") or safe_url)
            else:
                res_url = cur_tab_url or safe_url or None
        elif safe_url:
            storage_state_json = await self._load_domain_storage_state(canonical_domain(safe_url))
            if not tabs:
                nav_res = await self._manager.navigate(safe_url)
                res_tab_id = str(nav_res.get("tab_id") or "") or None
                res_url = str(nav_res.get("url") or safe_url)
            else:
                blank_tab = next(
                    (
                        t
                        for t in tabs
                        if t.get("id")
                        and str(t["id"]) not in bindings
                        and str(t.get("url") or "") in _BLANK_TAB_URLS
                    ),
                    None,
                )
                if blank_tab is not None:
                    res_tab_id = str(blank_tab["id"])
                else:
                    max_human = max(1, int(self._settings.shared_browser_max_human_tabs))
                    bot_ids = {
                        tid
                        for tid, entry in bindings.items()
                        if str(entry.get("queue_state") or "") == "bot_running"
                    }
                    human_open = [t for t in tabs if t.get("id") and str(t["id"]) not in bot_ids]
                    if len(human_open) >= max_human:
                        raise TabBudgetExhaustedError(
                            f"Human browser tab limit ({max_human}) reached; close a tab or select an existing tab.",
                            next_eligible_at=utcnow() + timedelta(seconds=15),
                        )
                    opened = await self._manager.open_tab("about:blank")
                    res_tab_id = str(opened["id"])
                await self._manager.activate_tab(res_tab_id)
                if storage_state_json:
                    await self._manager.restore_tab_session(storage_state_json, tab_id=res_tab_id)
                nav_res = await self._manager.navigate(safe_url, tab_id=res_tab_id)
                if storage_state_json:
                    await self._manager.restore_tab_session(
                        storage_state_json, tab_id=res_tab_id, restore_local_storage_only=True
                    )
                res_url = str(nav_res.get("url") or safe_url)

        if res_tab_id or res_url:
            async with self._uow_factory() as uow:
                lease = await uow.shared_browser.heartbeat(
                    actor_id,
                    ttl_seconds=ttl_seconds,
                    current_url=res_url,
                    active_tab_id=res_tab_id,
                ) or lease
            if action_row is not None and res_tab_id:
                def _attach_human_binding(fresh_bindings: dict[str, dict[str, Any]]) -> None:
                    self._upsert_tab_binding_dict(
                        fresh_bindings,
                        tab_id=res_tab_id,
                        action=action_row,
                        queue_state="awaiting_human",
                        launch_url=res_url,
                    )

                await self._mutate_tab_bindings(_attach_human_binding, actor_id=actor_id)

        async with self._uow_factory() as uow:
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="dashboard:write",
                action="shared_browser.take_control",
                entity_type="shared_browser_lease",
                entity_id="1",
                after={"target_url": res_url or safe_url, "action_id": action_id, "tab_id": res_tab_id},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "browser.lease_updated", "payload": lease})

        await self._notify_lease_changed(lease)
        return await self.get_status(_version_info=version_info)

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
            bindings_before = await self._load_tab_bindings_in_uow(uow)

        live_by_id = {str(t["id"]): t for t in tabs if t.get("id")}
        bound_handoff_tab: dict[str, Any] | None = None
        if handoff_action_id is not None:
            for tid, entry in bindings_before.items():
                if int(entry.get("action_id") or 0) == int(handoff_action_id) and tid in live_by_id:
                    bound_handoff_tab = live_by_id[tid]
                    break

        active_tab = bound_handoff_tab or next(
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
                        logged_in_confirmed=True,
                        profile_synced_at=now,
                        expires_at=now + timedelta(hours=self._settings.browser_use_session_ttl_hours),
                        last_used_at=now,
                    )
                    td_rel = await ensure_target_domain_in_uow(uow, active_domain, activity_at=now)
                    if td_rel is not None and td_rel.get("status") != "suppressed":
                        await uow.target_domains.update_fields(
                            int(td_rel["id"]),
                            auth_state=SiteAuthState.LOGGED_IN.value,
                            auto_run_supported=True,
                            blocked_reason=None,
                            auth_checked_at=now,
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
                handoff_payload: dict[str, Any] = {"action_id": handoff_action_id}
                if active_tab and active_tab.get("id"):
                    handoff_payload["tab_id"] = str(active_tab["id"])
                enqueued_job, _ = await uow.jobs.enqueue(
                    job_type="backlink_execute_action",
                    payload_json=json.dumps(handoff_payload),
                    priority=30,
                    idempotency_key=f"browser_handoff:{handoff_action_id}:{utcnow().strftime('%Y%m%d%H%M%S')}",
                )
            await uow.jobs.wake_deferred_jobs("backlink_execute_action")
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

        if handoff_action_id is not None and action is not None and active_tab and active_tab.get("id"):
            handoff_tid = str(active_tab["id"])
            handoff_action = {
                **action,
                "status": BacklinkActionStatus.APPROVED.value,
                "needs_human_reason": None,
            }

            def _upsert_handoff_rel(cur: dict[str, dict[str, Any]]) -> None:
                self._upsert_tab_binding_dict(
                    cur,
                    tab_id=handoff_tid,
                    action=handoff_action,
                    queue_state="enqueued",
                    launch_url=str(active_url) if active_url else None,
                )

            await self._mutate_tab_bindings(_upsert_handoff_rel, actor_id=actor_id)

        await self._notify_lease_changed(released)
        status = await self.get_status()
        return {**status, "handoff_job": enqueued_job}

    async def load_human_queue(
        self,
        actor_id: str,
        *,
        statuses: list[str] | tuple[str, ...] = (BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,),
        action_ids: list[int] | None = None,
        limit: int = 20,
        correlation_id: str = "browser-load-human-queue",
    ) -> dict[str, Any]:
        """Open/reuse one persistent browser tab per action needing human control and bind tab_id->action_id."""
        if not self._settings.shared_browser_enabled:
            raise ConflictError("Shared persistent browser is disabled (OAS_SHARED_BROWSER_ENABLED=false)")

        allowed_statuses = [str(s).strip() for s in statuses if str(s).strip()] or [
            BacklinkActionStatus.NEEDS_HUMAN_ACTION.value
        ]
        max_human_tabs = max(1, int(self._settings.shared_browser_max_human_tabs))
        bound_limit = max(1, min(max_human_tabs, int(limit)))

        candidates: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        async with self._uow_factory() as uow:
            if action_ids:
                for raw_aid in action_ids:
                    row = await uow.backlinks.get_by_id(int(raw_aid))
                    if row is None:
                        continue
                    aid = int(row["id"])
                    if aid not in seen_ids:
                        seen_ids.add(aid)
                        candidates.append(row)
            else:
                for st in allowed_statuses:
                    rows, _ = await uow.backlinks.list_filtered(status=st, limit=bound_limit)
                    for row in rows:
                        aid = int(row["id"])
                        if aid not in seen_ids:
                            seen_ids.add(aid)
                            candidates.append(row)

        candidates = [
            row
            for row in sorted(candidates, key=lambda r: int(r["id"]))
            if str(row.get("target_url") or "").startswith(("http://", "https://"))
        ][:bound_limit]

        if not candidates:
            return {
                "loaded_count": 0,
                "tabs": [],
                "status": await self.get_status(),
            }

        await self.acquire_human_control(actor_id, correlation_id=correlation_id)
        tabs = await self._manager.list_tabs()
        async with self._uow_factory() as uow:
            bindings = await self._load_tab_bindings_in_uow(uow)

        live_by_id = {t["id"]: t for t in tabs if t.get("id")}
        for tid in list(bindings.keys()):
            if tid not in live_by_id:
                bindings.pop(tid, None)

        used_tab_ids: set[str] = set()
        human_states = {"awaiting_human", "enqueued", "verified"}
        existing_human_tids = {
            tid
            for tid, entry in bindings.items()
            if tid in live_by_id and str(entry.get("queue_state") or "") in human_states
        }
        blank_tabs = [
            t
            for t in tabs
            if t.get("id") and t.get("url") in _BLANK_TAB_URLS
        ]
        loaded_items: list[dict[str, Any]] = []

        for act in candidates:
            aid = int(act["id"])
            dom = str(act.get("target_domain") or canonical_domain(str(act["target_url"])))
            already_bound = any(
                int(b.get("action_id") or 0) == aid and tid in live_by_id for tid, b in bindings.items()
            )
            if not already_bound and len(existing_human_tids | used_tab_ids) >= max_human_tabs:
                break
            launch_url = str(act.get("last_paused_url") or act["target_url"]).strip()
            try:
                safe_launch = await self._manager.validate_navigation_url(launch_url)
            except Exception as exc:
                logger.warning("load_human_queue_skip_unsafe_url", action_id=aid, url=launch_url, error=str(exc))
                continue

            storage_state_json: str | None = None
            async with self._uow_factory() as uow:
                sess_row = await uow.backlink_sessions.get_latest_for_domain(dom)
            if sess_row and sess_row.get("storage_state_enc"):
                with contextlib.suppress(Exception):
                    dec = self._vault.decrypt_json(str(sess_row["storage_state_enc"]).encode("ascii"))
                    raw_state = dec.get("storage_state")
                    if isinstance(raw_state, str) and raw_state.strip():
                        storage_state_json = raw_state

            # 1. Reuse existing bound tab for this action if still open
            chosen_tab: dict[str, Any] | None = None
            for tid, b in bindings.items():
                if int(b.get("action_id") or 0) == aid and tid in live_by_id and tid not in used_tab_ids:
                    chosen_tab = live_by_id[tid]
                    break
            # 2. Else reuse an unbound open tab already on this domain
            if chosen_tab is None:
                for t in tabs:
                    tid = str(t.get("id") or "")
                    if not tid or tid in used_tab_ids or tid in bindings:
                        continue
                    if dom and canonical_domain(str(t.get("url") or "")) == dom:
                        chosen_tab = t
                        break
            # 3. Else reuse an about:blank tab or open a dedicated tab
            if chosen_tab is not None:
                tab_id = str(chosen_tab["id"])
                if chosen_tab.get("url") in {"about:blank", "chrome://newtab/", "chrome://new-tab-page/"}:
                    if storage_state_json:
                        await self._manager.restore_tab_session(storage_state_json, tab_id=tab_id)
                    await self._manager.navigate(safe_launch, tab_id=tab_id)
                    if storage_state_json:
                        await self._manager.restore_tab_session(
                            storage_state_json, tab_id=tab_id, restore_local_storage_only=True
                        )
            else:
                if blank_tabs:
                    chosen_tab = blank_tabs.pop(0)
                    tab_id = str(chosen_tab["id"])
                    if storage_state_json:
                        await self._manager.restore_tab_session(storage_state_json, tab_id=tab_id)
                    await self._manager.navigate(safe_launch, tab_id=tab_id)
                else:
                    chosen_tab = await self._manager.open_tab("about:blank")
                    tab_id = str(chosen_tab["id"])
                    if storage_state_json:
                        await self._manager.restore_tab_session(storage_state_json, tab_id=tab_id)
                    await self._manager.navigate(safe_launch, tab_id=tab_id)
                if storage_state_json:
                    await self._manager.restore_tab_session(
                        storage_state_json, tab_id=tab_id, restore_local_storage_only=True
                    )

            used_tab_ids.add(tab_id)
            for old_tid in [k for k, v in bindings.items() if int(v.get("action_id") or 0) == aid and k != tab_id]:
                bindings.pop(old_tid, None)
            binding_entry = {
                "tab_id": tab_id,
                "action_id": aid,
                "target_domain": dom,
                "target_url": str(act["target_url"]),
                "launch_url": safe_launch,
                "funnel": str(act["funnel"]),
                "action_type": str(act["action_type"]),
                "needs_human_reason": act.get("needs_human_reason"),
                "status": str(act["status"]),
                "queue_state": "awaiting_human",
            }
            bindings[tab_id] = binding_entry
            loaded_items.append(binding_entry)

        ttl_seconds = self._settings.shared_browser_human_idle_minutes * 60
        first_item = loaded_items[0] if loaded_items else None
        if first_item is not None:
            await self._manager.activate_tab(first_item["tab_id"])
        loaded_entries_by_tid = {str(item["tab_id"]): dict(item) for item in loaded_items}
        stale_missing_tids = {tid for tid in list(bindings.keys()) if tid not in live_by_id}

        def _commit_loaded(cur: dict[str, dict[str, Any]]) -> None:
            for stid in stale_missing_tids:
                cur.pop(stid, None)
            for tid, entry in loaded_entries_by_tid.items():
                aid = int(entry["action_id"])
                for old_tid in [
                    k for k, v in cur.items() if int(v.get("action_id") or 0) == aid and k != tid
                ]:
                    cur.pop(old_tid, None)
                cur[tid] = entry

        await self._mutate_tab_bindings(_commit_loaded, actor_id=actor_id)
        async with self._uow_factory() as uow:
            lease_after = None
            if first_item is not None:
                lease_after = await uow.shared_browser.heartbeat(
                    actor_id,
                    ttl_seconds=ttl_seconds,
                    current_url=first_item["launch_url"],
                    active_tab_id=first_item["tab_id"],
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="dashboard:write",
                action="shared_browser.load_human_queue",
                entity_type="shared_browser_lease",
                entity_id="1",
                after={"loaded_count": len(loaded_items), "action_ids": [i["action_id"] for i in loaded_items]},
            )
            if lease_after is not None:
                await uow.outbox.emit("ws.broadcast", {"type": "browser.lease_updated", "payload": lease_after})
                await self._notify_lease_changed(lease_after)

        return {
            "loaded_count": len(loaded_items),
            "tabs": loaded_items,
            "status": await self.get_status(),
        }

    async def complete_tab_handoff(
        self,
        actor_id: str,
        *,
        tab_id: str,
        action_id: int | None = None,
        save_domain_session: bool = True,
        enqueue_execution: bool = True,
        auto_advance: bool = True,
        release_if_queue_empty: bool = False,
        correlation_id: str = "browser-tab-handoff",
    ) -> dict[str, Any]:
        """Mark one verified tab done, save its session, enqueue exact-tab agent takeover, and advance."""
        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=True)
            bindings = await self._load_tab_bindings_in_uow(uow)
        if lease["lease_state"] != "human_control":
            raise ConflictError("Click 'Take Control' before marking a browser tab done")

        binding = bindings.get(tab_id)
        eff_action_id = int(action_id) if action_id is not None else (
            int(binding["action_id"]) if binding and binding.get("action_id") is not None else None
        )
        if eff_action_id is None:
            raise ValidationError(f"No BacklinkAction is bound to browser tab '{tab_id}'")

        async with self._uow_factory() as uow:
            action = await uow.backlinks.get_by_id(eff_action_id)
        if action is None:
            raise NotFoundError(f"BacklinkAction #{eff_action_id} not found")

        tabs = await self._manager.list_tabs()
        live_by_id = {t["id"]: t for t in tabs if t.get("id")}
        tab_info = live_by_id.get(tab_id)
        tab_url = str((tab_info or {}).get("url") or (binding or {}).get("launch_url") or action["target_url"])
        target_domain = str(action["target_domain"])

        safe_tab_url: str | None = None
        if tab_url.startswith(("http://", "https://")):
            with contextlib.suppress(Exception):
                safe_tab_url = await self._manager.validate_navigation_url(tab_url)

        if save_domain_session and tab_info is not None:
            raw_state = await self._manager.export_domain_cookies(domain=target_domain, tab_id=tab_id)
            if raw_state:
                state_enc = self._vault.encrypt_json({"storage_state": raw_state}).decode("ascii")
                now = utcnow()
                async with self._uow_factory() as uow:
                    await uow.backlink_sessions.upsert_session(
                        target_domain=target_domain,
                        workspace_account_id=None,
                        storage_state_enc=state_enc,
                        logged_in_confirmed=True,
                        profile_synced_at=now,
                        expires_at=now + timedelta(hours=self._settings.browser_use_session_ttl_hours),
                        last_used_at=now,
                    )
                    td_row = await ensure_target_domain_in_uow(uow, target_domain, activity_at=now)
                    if td_row is not None and td_row.get("status") != "suppressed":
                        await uow.target_domains.update_fields(
                            int(td_row["id"]),
                            auth_state=SiteAuthState.LOGGED_IN.value,
                            auto_run_supported=True,
                            blocked_reason=None,
                            auth_checked_at=now,
                        )

        eff_paused_url = (
            safe_tab_url
            if safe_tab_url and canonical_domain(safe_tab_url) == target_domain
            else (action.get("last_paused_url") or action["target_url"])
        )
        now = utcnow()
        enqueued_job: dict[str, Any] | None = None
        async with self._uow_factory() as uow:
            updated_action = action
            if action["status"] in {
                BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                BacklinkActionStatus.FAILED.value,
                BacklinkActionStatus.DISCOVERED.value,
                BacklinkActionStatus.PENDING_APPROVAL.value,
            }:
                updated_action = await uow.backlinks.update_fields(
                    eff_action_id,
                    status=BacklinkActionStatus.APPROVED.value,
                    needs_human_reason=None,
                    approved_by=actor_id,
                    approved_at=now,
                    last_paused_url=eff_paused_url,
                ) or action
            await uow.backlinks.append_log(
                eff_action_id,
                {
                    "event": "human_verified_tab_enqueued",
                    "actor": actor_id,
                    "tab_id": tab_id,
                    "url": safe_tab_url or eff_paused_url,
                },
            )
            if enqueue_execution:
                enqueued_job, _ = await uow.jobs.enqueue(
                    job_type="backlink_execute_action",
                    payload_json=json.dumps({"action_id": eff_action_id, "tab_id": tab_id}),
                    priority=30,
                    idempotency_key=f"browser_tab_handoff:{eff_action_id}:{tab_id}:{now.strftime('%Y%m%d%H%M%S')}",
                )
            new_binding_entry = {
                **(binding or {}),
                "tab_id": tab_id,
                "action_id": eff_action_id,
                "target_domain": target_domain,
                "target_url": str(action["target_url"]),
                "launch_url": safe_tab_url or str(eff_paused_url),
                "funnel": str(action["funnel"]),
                "action_type": str(action["action_type"]),
                "needs_human_reason": None,
                "status": str(updated_action.get("status") or BacklinkActionStatus.APPROVED.value),
                "queue_state": "enqueued" if enqueue_execution else "verified",
            }
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope="dashboard:write",
                action="backlink_action.tab_handoff_enqueued",
                entity_type="backlink_action",
                entity_id=eff_action_id,
                after={"tab_id": tab_id, "job_id": enqueued_job["id"] if enqueued_job else None},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated_action},
            )

        bindings = await self._mutate_tab_bindings(
            lambda cur: cur.__setitem__(tab_id, new_binding_entry),
            actor_id=actor_id,
        )

        remaining = [
            b
            for tid, b in bindings.items()
            if b.get("queue_state") == "awaiting_human" and tid in live_by_id
        ]
        next_tab_id: str | None = None
        if auto_advance and remaining:
            next_entry = remaining[0]
            next_tab_id = str(next_entry["tab_id"])
            await self._manager.activate_tab(next_tab_id)
            next_url = str(live_by_id[next_tab_id].get("url") or next_entry.get("launch_url") or "")
            ttl_seconds = self._settings.shared_browser_human_idle_minutes * 60
            async with self._uow_factory() as uow:
                hb = await uow.shared_browser.heartbeat(
                    lease.get("holder_id") or actor_id,
                    ttl_seconds=ttl_seconds,
                    current_url=next_url or None,
                    active_tab_id=next_tab_id,
                )
            if hb is not None:
                await self._notify_lease_changed(hb)
        elif release_if_queue_empty and not remaining:
            rel_status = await self.release_human_control(
                actor_id,
                save_domain_session=False,
                correlation_id=correlation_id,
            )
            return {
                "action": updated_action,
                "job": enqueued_job,
                "next_tab_id": None,
                "remaining_count": 0,
                "status": rel_status,
            }

        return {
            "action": updated_action,
            "job": enqueued_job,
            "next_tab_id": next_tab_id,
            "remaining_count": len(remaining),
            "status": await self.get_status(),
        }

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
            tabs = await self._manager.list_tabs()
            async with self._uow_factory() as uow:
                bindings = await self._load_tab_bindings_in_uow(uow)
            bot_running_ids = {
                tid
                for tid, entry in bindings.items()
                if str(entry.get("queue_state") or "") == "bot_running"
            }
            human_open = [t for t in tabs if t.get("id") and str(t["id"]) not in bot_running_ids]
            max_human = max(1, int(self._settings.shared_browser_max_human_tabs))
            if len(human_open) >= max_human:
                raise TabBudgetExhaustedError(
                    f"Human browser tab limit ({max_human}) reached; close a tab before opening another.",
                    next_eligible_at=utcnow() + timedelta(seconds=15),
                )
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
            tabs = await self._manager.list_tabs()
            matched = next((t for t in tabs if t["id"] == tab_id), None)
            if matched:
                eff_url = matched.get("url") or None
        elif action == "close_tab":
            if not tab_id:
                raise ValidationError("tab_id is required")
            result = await self._manager.close_tab(tab_id)
            tabs = await self._manager.list_tabs()
            eff_tab_id = tabs[0]["id"] if tabs else None
            eff_url = tabs[0]["url"] if tabs else None
            def _drop_closed_tab(cur: dict[str, dict[str, Any]]) -> None:
                cur.pop(tab_id, None)

            await self._mutate_tab_bindings(_drop_closed_tab, actor_id=actor_id)
        elif action == "back":
            result = await self._manager.go_back(tab_id=eff_tab_id)
            tabs = await self._manager.list_tabs()
            matched = next((t for t in tabs if eff_tab_id and t["id"] == eff_tab_id), None)
            if matched:
                eff_url = matched.get("url") or None
        elif action == "forward":
            result = await self._manager.go_forward(tab_id=eff_tab_id)
            tabs = await self._manager.list_tabs()
            matched = next((t for t in tabs if eff_tab_id and t["id"] == eff_tab_id), None)
            if matched:
                eff_url = matched.get("url") or None
        elif action == "reload":
            result = await self._manager.reload_tab(tab_id=eff_tab_id)
            tabs = await self._manager.list_tabs()
            matched = next((t for t in tabs if eff_tab_id and t["id"] == eff_tab_id), None)
            if matched:
                eff_url = matched.get("url") or None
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
        return {"navigation": result, "status": await self.get_status(_version_info={"Browser": "Chrome"})}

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
            if td.get("status") != "suppressed":
                await uow.target_domains.update_fields(
                    int(td["id"]),
                    auth_state=SiteAuthState.LOGGED_IN.value,
                    auto_run_supported=True,
                    blocked_reason=None,
                    auth_checked_at=now,
                )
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

    async def get_domain_context(
        self,
        url_or_domain: str | None = None,
        *,
        tab_id: str | None = None,
    ) -> dict[str, Any]:
        """Return Brand Kit, saved domain session, bound action, and matching BacklinkActions for the active tab."""
        raw = (url_or_domain or "").strip()
        if not raw and self._settings.shared_browser_enabled:
            tabs = await self._manager.list_tabs()
            if tabs:
                matched = next((t for t in tabs if tab_id and t["id"] == tab_id), None)
                raw = str((matched or tabs[0]).get("url") or "")
        url_domain = canonical_domain(raw) if raw else ""

        async with self._uow_factory() as uow:
            lease = await uow.shared_browser.get_state(auto_reclaim=False)
            bindings = await self._load_tab_bindings_in_uow(uow)
            eff_tab_id = tab_id or lease.get("active_tab_id")
            bound_entry = bindings.get(str(eff_tab_id)) if eff_tab_id else None
            bound_action: dict[str, Any] | None = None
            if bound_entry and bound_entry.get("action_id") is not None:
                bound_action = await uow.backlinks.get_by_id(int(bound_entry["action_id"]))

            domain = str(bound_action["target_domain"]) if bound_action is not None else url_domain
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
        if bound_action is not None:
            domain_actions = [
                bound_action,
                *[a for a in domain_actions if int(a["id"]) != int(bound_action["id"])],
            ]
        return {
            "domain": domain or None,
            "target_domain": td_row,
            "brand_kit": kit,
            "session": sessions.get(domain) if domain else None,
            "credentials": creds_list,
            "actions": domain_actions,
            "bound_action": bound_action,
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
