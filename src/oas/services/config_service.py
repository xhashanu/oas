"""Dynamic runtime configuration and global outbound kill-switch service."""

from __future__ import annotations

from typing import Any

from oas.config import DynamicConfigStore, Settings
from oas.db.uow import UoWFactory
from oas.domain.models import RuntimeConfig
from oas.infra.redis_client import EventBusClient


class ConfigService:
    """Read, validate, update, and broadcast DB-backed RuntimeConfig."""

    def __init__(
        self,
        uow_factory: UoWFactory,
        store: DynamicConfigStore,
        bus: EventBusClient,
        settings: Settings | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._store = store
        self._bus = bus
        self._settings = settings

    async def get_runtime_config(self) -> RuntimeConfig:
        """Return cached RuntimeConfig or load fresh snapshot from system_config."""
        cached = self._store.get_cached()
        if cached is not None:
            return cached

        async with self._uow_factory() as uow:
            raw, version = await uow.config.get_all()
            if self._settings is not None:
                if "require_verified_to_send" not in raw:
                    raw["require_verified_to_send"] = self._settings.verify_require_verified_to_send
                if "allow_risky_catchall" not in raw:
                    raw["allow_risky_catchall"] = self._settings.verify_allow_risky_catchall
                if "allow_high_confidence_mailto_guess" not in raw:
                    raw["allow_high_confidence_mailto_guess"] = (
                        self._settings.verify_allow_high_confidence_mailto_guess
                    )
                if "min_guess_deliverability_score" not in raw:
                    raw["min_guess_deliverability_score"] = (
                        self._settings.verify_min_guess_deliverability_score
                    )
                for cfg_key in (
                    "browser_use_enabled",
                    "browser_use_driver",
                    "browser_use_headless",
                    "browser_use_otp_enabled",
                    "browser_use_otp_account_label",
                    "browser_use_allow_password_signup",
                    "browser_use_daily_limit",
                    "funnel_auto_discover_enabled",
                    "funnel_auto_preview_enabled",
                    "funnel_auto_execute_approved",
                    "funnel_auto_run_logged_in_only",
                    "funnel_allow_public_no_login_auto",
                    "shared_browser_max_bot_tabs",
                    "shared_browser_max_human_tabs",
                    "shared_browser_tab_idle_ttl_seconds",
                    "shared_browser_reuse_bot_tab",
                    "onpage_daily_edit_cap",
                    "backlink_daily_directory_cap",
                ):
                    if cfg_key not in raw:
                        raw[cfg_key] = getattr(self._settings, cfg_key)
                if "autonomy_tier" not in raw and self._settings.autonomy_mode is not None:
                    raw["autonomy_tier"] = self._settings.autonomy_mode.value
        raw["version"] = version
        cfg = RuntimeConfig.model_validate(raw)
        self._store.set_cached(cfg)
        return cfg

    async def update_config(
        self,
        updates: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> RuntimeConfig:
        """Validate updates against RuntimeConfig, persist, audit, and invalidate caches."""
        async with self._uow_factory() as uow:
            current_raw, current_ver = await uow.config.get_all()
            current_raw["version"] = current_ver
            before_cfg = RuntimeConfig.model_validate(current_raw)

            merged = {**current_raw, **updates}
            validated = RuntimeConfig.model_validate(merged)

            new_ver = await uow.config.set_keys(updates, actor_id=actor_id)
            after_cfg = validated.model_copy(update={"version": new_ver})

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="config.updated",
                entity_type="system_config",
                entity_id=str(new_ver),
                before=before_cfg.model_dump(mode="json"),
                after=after_cfg.model_dump(mode="json"),
            )
            await uow.outbox.emit(
                "config.changed",
                {"version": new_ver, "updates": updates, "updated_by": actor_id},
            )

        self._store.invalidate()
        self._store.set_cached(after_cfg)
        await self._bus.publish("oas:config", {"type": "config.invalidated", "version": new_ver})
        return after_cfg

    async def pause_outbound(
        self,
        *,
        reason: str,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> RuntimeConfig:
        cfg = await self.update_config(
            {"outbound_paused": True, "pause_reason": reason},
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )
        async with self._uow_factory() as uow:
            await uow.outbox.emit(
                "telegram.alert",
                {"severity": "warning", "title": "Outbound Paused", "details": reason, "actor": actor_id},
            )
        return cfg

    async def resume_outbound(
        self,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> RuntimeConfig:
        cfg = await self.update_config(
            {"outbound_paused": False, "pause_reason": None},
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )
        async with self._uow_factory() as uow:
            await uow.outbox.emit(
                "telegram.alert",
                {"severity": "info", "title": "Outbound Resumed", "details": f"Resumed by {actor_id}"},
            )
        return cfg
