"""Autonomous pipeline watchdog detecting stalls, dead schedulers, LLM outages & auth failures."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.infra.browser_use_adapter import BrowserUseAdapter
from oas.infra.search_providers import SearchRouter
from oas.observability import get_logger
from oas.services.config_service import ConfigService

logger = get_logger(__name__)

_THROTTLE_HOURS = 6


class WatchdogService:
    """Worker-resident health monitor issuing throttled alerts and optional deadman pings."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        config_service: ConfigService,
        browser_use: BrowserUseAdapter,
        search_router: SearchRouter,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._config = config_service
        self._browser_use = browser_use
        self._search = search_router

    async def run_check(self) -> dict[str, Any]:
        """Evaluate system liveness and emit throttled alerts (max 1 per 6h per code)."""
        now = utcnow()
        now_naive = now.replace(tzinfo=None)
        cfg = await self._config.get_runtime_config()
        issues: list[dict[str, str]] = []

        async with self._uow_factory() as uow:
            all_workers = await uow.workers.list_active(stale_after_seconds=300)
            sched_alive = any(
                str(w.get("worker_id") or "").startswith("scheduler-") for w in all_workers
            )
            if not sched_alive:
                issues.append(
                    {
                        "code": "SCHEDULER_STALE",
                        "severity": "critical",
                        "title": "OAS Scheduler Heartbeat Missing",
                        "details": "No scheduler-* heartbeat seen in the last 5 minutes.",
                    }
                )

            if cfg.funnel_auto_discover_enabled:
                auto_jobs, _ = await uow.jobs.list_filtered(
                    job_type="backlink_run_automation", status="completed", limit=1
                )
                orch_jobs, _ = await uow.jobs.list_filtered(
                    job_type="agent_orchestrator_tick", status="completed", limit=1
                )
                latest_at = None
                for j in [*auto_jobs, *orch_jobs]:
                    comp = j.get("completed_at")
                    if comp is not None:
                        comp_n = comp.replace(tzinfo=None)
                        if latest_at is None or comp_n > latest_at:
                            latest_at = comp_n
                if latest_at is not None and (now_naive - latest_at) > timedelta(hours=8):
                    issues.append(
                        {
                            "code": "PIPELINE_STALLED",
                            "severity": "warning",
                            "title": "Autonomous Pipeline Stalled (>8h)",
                            "details": f"Last completed automation/orchestrator job was at {latest_at.isoformat()} UTC.",
                        }
                    )

            _, dead_total = await uow.jobs.list_filtered(status="dead_letter", limit=5)
            if dead_total > 0:
                issues.append(
                    {
                        "code": "DEAD_LETTER_JOBS",
                        "severity": "warning",
                        "title": f"{dead_total} Dead-Letter Job(s) Present",
                        "details": "Inspect job_queue dead_letter entries in Jobs view.",
                    }
                )

            accts = await uow.workspaces.list_all()
            reauth_labels = [a.label for a in accts if a.status == "needs_reauth"]
            if reauth_labels:
                issues.append(
                    {
                        "code": "WORKSPACE_NEEDS_REAUTH",
                        "severity": "critical",
                        "title": "Google Workspace Re-Auth Required",
                        "details": f"Accounts needing re-auth: {', '.join(reauth_labels)}",
                    }
                )

        if cfg.browser_use_enabled:
            llm_probe = await self._browser_use.probe_llm_health()
            if not llm_probe.get("ok"):
                issues.append(
                    {
                        "code": "BROWSER_LLM_DOWN",
                        "severity": "warning",
                        "title": "Browser-Use LLM Unreachable",
                        "details": str(llm_probe.get("reason") or "LLM health probe failed"),
                    }
                )

        if not self._search.configured_providers:
            issues.append(
                {
                    "code": "SEARCH_UNCONFIGURED",
                    "severity": "warning",
                    "title": "Google CSE Search Unconfigured",
                    "details": "Set OAS_GOOGLE_CSE_API_KEY and OAS_GOOGLE_CSE_CX for organic discovery.",
                }
            )

        emitted: list[str] = []
        throttled: list[str] = []
        async with self._uow_factory() as uow:
            for item in issues:
                code = item["code"]
                key = f"watchdog:last_alert:{code}"
                last_raw = await uow.config.get_json(key)
                should_emit = True
                if last_raw:
                    try:
                        from datetime import datetime

                        last_dt = datetime.fromisoformat(str(last_raw)).replace(tzinfo=None)
                        if (now_naive - last_dt) < timedelta(hours=_THROTTLE_HOURS):
                            should_emit = False
                    except ValueError:
                        should_emit = True
                if should_emit:
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": item["severity"],
                            "title": item["title"],
                            "details": item["details"],
                            "code": code,
                        },
                    )
                    await uow.config.set_keys({key: now.isoformat()}, actor_id="worker:watchdog")
                    emitted.append(code)
                else:
                    throttled.append(code)
            await uow.commit()

        deadman_pinged = False
        if not issues and self._settings.deadman_ping_url:
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    await client.get(self._settings.deadman_ping_url)
                deadman_pinged = True
            except Exception as exc:
                logger.warning("watchdog_deadman_ping_failed", error=str(exc))

        return {
            "checked_at": now.isoformat(),
            "issues": [i["code"] for i in issues],
            "emitted": emitted,
            "throttled": throttled,
            "deadman_pinged": deadman_pinged,
        }
