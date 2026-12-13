"""Real dependency health probes for /health/live and /health/ready."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import text

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.infra.browser_use_adapter import BrowserUseAdapter
from oas.infra.lychee_adapter import LycheeAdapter
from oas.infra.pagespeed_client import PageSpeedClient
from oas.infra.redis_client import EventBusClient
from oas.infra.search_providers import SearchRouter
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.infra.spa_renderer import SpaRenderer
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
        pagespeed_client: PageSpeedClient | None = None,
        spa_renderer: SpaRenderer | None = None,
        lychee: LycheeAdapter | None = None,
        browser_use: BrowserUseAdapter | None = None,
        search_router: SearchRouter | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._bus = bus
        self._catalog = catalog
        self._config_service = config_service
        self._pagespeed = pagespeed_client
        self._spa = spa_renderer
        self._lychee = lychee
        self._browser_use = browser_use
        self._search = search_router

    async def readiness(self, *, probe_external_catalog: bool = True) -> tuple[bool, dict[str, Any]]:
        """Execute live dependency probes; returns (is_ready, payload)."""
        db_ok = False
        db_error: str | None = None
        active_workers: list[dict[str, Any]] = []
        job_counts: dict[str, int] = {}
        pending_drafts = 0
        unhandled_replies = 0
        undelivered_alerts_count = 0
        scheduler_alive = False
        workspace_summary: list[dict[str, Any]] = []

        try:
            since_24h = utcnow() - timedelta(hours=24)
            async with self._uow_factory() as uow:
                await uow.session.execute(text("SELECT 1"))
                await uow.session.execute(text("SELECT 1 FROM agent_task_cycles LIMIT 0"))
                db_ok = True
                active_workers = await uow.workers.list_active(stale_after_seconds=90)
                sched_workers = await uow.workers.list_active(stale_after_seconds=300)
                scheduler_alive = any(
                    str(w.get("worker_id") or "").startswith("scheduler-") for w in sched_workers
                )
                undelivered_raw = await uow.config.get_json("alerts:undelivered")
                if isinstance(undelivered_raw, list):
                    undelivered_alerts_count = len(undelivered_raw)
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

        catalog_status = (
            await self._catalog.ping()
            if probe_external_catalog
            else {"status": "deferred_db_first"}
        )
        runtime_cfg = await self._config_service.get_runtime_config()
        psi_status = (
            await self._pagespeed.get_quota_status()
            if self._pagespeed is not None
            else {"enabled": False, "used": 0, "daily_limit": self._settings.pagespeed_daily_limit, "remaining": 0}
        )
        spa_available = self._spa.is_available() if self._spa is not None else False
        browser_use_available = (
            self._browser_use.is_available() if self._browser_use is not None else False
        )
        browser_llm_info = (
            self._browser_use.describe_llm_config()
            if self._browser_use is not None
            else {"configured": False, "provider": "unconfigured", "model": "", "source": "unconfigured"}
        )
        browser_llm_probe = (
            await self._browser_use.probe_llm_health()
            if self._browser_use is not None
            else {"ok": False}
        )
        lychee_bin = (
            self._lychee.resolve_binary()
            if self._lychee is not None
            else shutil.which(self._settings.lychee_bin)
        )
        lychee_status: dict[str, Any] = {
            "available": lychee_bin is not None,
            "mode": "rust_cli" if lychee_bin is not None else "safe_http_fallback",
            "binary": lychee_bin,
        }
        repo_path_cfg: Path | None = self._settings.repo_path
        git_bin = shutil.which("git")
        git_repo_ok = bool(
            git_bin
            and repo_path_cfg is not None
            and repo_path_cfg.is_dir()
            and (repo_path_cfg / ".git").exists()
        )
        git_repo_status: dict[str, Any] = {
            "configured": repo_path_cfg is not None,
            "ready": git_repo_ok,
            "git_binary": git_bin is not None,
            "path": str(repo_path_cfg) if repo_path_cfg is not None else None,
        }

        payload: dict[str, Any] = {
            "status": "ready" if db_ok else "unavailable",
            "version": "2.0.0",
            "components": {
                "primary_db": "ok" if db_ok else f"error: {db_error}",
                "redis": redis_status,
                "catalog": catalog_status,
                "active_workers": len(active_workers),
                "scheduler_alive": scheduler_alive,
                "search_providers": (
                    self._search.configured_providers if self._search is not None else []
                ),
                "undelivered_alerts_count": undelivered_alerts_count,
                "telegram_alerts": "configured" if self._settings.telegram_bot_token else "disabled",
                "playwright_spa": "available" if spa_available else "not_installed",
                "browser_use": {
                    "available": browser_use_available,
                    "enabled": runtime_cfg.browser_use_enabled,
                    "driver": runtime_cfg.browser_use_driver,
                    "daily_limit": runtime_cfg.browser_use_daily_limit,
                    "provider": browser_llm_info.get("provider"),
                    "model": browser_llm_info.get("model"),
                    "llm_configured": bool(browser_llm_info.get("configured")),
                    "llm_reachable": bool(browser_llm_probe.get("ok")),
                    "llm_source": browser_llm_info.get("source"),
                    "shared_browser_enabled": self._settings.shared_browser_enabled,
                },
                "pagespeed_v5": psi_status,
                "lychee": lychee_status,
                "git_repo": git_repo_status,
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
