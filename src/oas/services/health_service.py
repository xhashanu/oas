"""Real dependency health probes for /health/live and /health/ready."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import text

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.infra.redis_client import EventBusClient
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.services.config_service import ConfigService


class HealthService:
    """Actively probe Primary DB, Redis, Catalog DB, Workers, and Workspace Accounts."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        bus: EventBusClient,
        catalog: SiteCatalogAdapter,
        config_service: ConfigService,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._bus = bus
        self._catalog = catalog
        self._config_service = config_service

    async def readiness(self) -> tuple[bool, dict[str, Any]]:
        """Execute live dependency probes; returns (is_ready, payload)."""
        db_ok = False
        db_error: str | None = None
        active_workers: list[dict[str, Any]] = []
        job_counts: dict[str, int] = {}
        pending_drafts = 0
        unhandled_replies = 0
        workspace_summary: list[dict[str, Any]] = []

        try:
            since_24h = utcnow() - timedelta(hours=24)
            async with self._uow_factory() as uow:
                await uow.session.execute(text("SELECT 1"))
                db_ok = True
                active_workers = await uow.workers.list_active(stale_after_seconds=90)
                job_counts = await uow.jobs.count_by_status()
                pending_drafts = await uow.drafts.count_pending()
                unhandled_replies = await uow.replies.count_unhandled()
                for acct in await uow.workspaces.list_all():
                    sent_24h = await uow.outreach.count_sent_since(
                        workspace_account_id=acct.id, since=since_24h
                    )
                    workspace_summary.append(
                        {
                            "label": acct.label,
                            "role": acct.account_role,
                            "status": acct.status,
                            "warmup_phase": acct.warmup_phase,
                            "sent_last_24h": sent_24h,
                            "daily_cap": acct.daily_cap,
                        }
                    )
        except Exception as exc:
            db_ok = False
            db_error = str(exc)

        redis_status: str
        if not self._bus.redis_enabled:
            redis_status = "disabled"
        else:
            redis_status = "ok" if await self._bus.ping() else "error"

        catalog_status = await self._catalog.ping()
        runtime_cfg = await self._config_service.get_runtime_config()

        payload: dict[str, Any] = {
            "status": "ready" if db_ok else "unavailable",
            "version": "2.0.0",
            "components": {
                "primary_db": "ok" if db_ok else f"error: {db_error}",
                "redis": redis_status,
                "catalog": catalog_status,
                "active_workers": len(active_workers),
                "telegram_alerts": "configured" if self._settings.telegram_bot_token else "disabled",
            },
            "controls": {
                "outbound_paused": runtime_cfg.outbound_paused,
                "pause_reason": runtime_cfg.pause_reason,
                "autonomy_tier": runtime_cfg.autonomy_tier.value,
            },
            "metrics": {
                "pending_drafts": pending_drafts,
                "unhandled_replies": unhandled_replies,
                "job_counts": job_counts,
                "workspaces": workspace_summary,
            },
        }
        return db_ok, payload
