"""Concurrency-safe job worker pool, lease heartbeat, stale-lease reaper, and outbox relay."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
import uuid
from typing import Any

from oas.container import ServiceContainer
from oas.domain.enums import AccountRole
from oas.domain.errors import (
    BrowserBusyHumanError,
    ConflictError,
    ExternalRateLimitError,
    LlmUnavailableError,
    PolicyDeniedError,
    ProxyUnreachableError,
    QuietHoursError,
    TabBudgetExhaustedError,
)
from oas.infra.site_adapters.git_updater import PatchPlan
from oas.observability import (
    JOB_DURATION_SECONDS,
    JOBS_PROCESSED_TOTAL,
    QUEUE_DEPTH_GAUGE,
    bind_context,
    clear_context,
    get_logger,
)

logger = get_logger(__name__)


class WorkerRuntime:
    """Executes queued background jobs atomically and drains outbox events."""

    def __init__(
        self,
        container: ServiceContainer,
        *,
        concurrency: int = 4,
        worker_prefix: str = "worker",
        poll_interval_seconds: float = 2.0,
        lease_seconds: int = 120,
    ) -> None:
        self._c = container
        self._concurrency = concurrency
        self._worker_id = f"{worker_prefix}-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._poll_interval = poll_interval_seconds
        self._lease_seconds = lease_seconds
        self._stop_event = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    @property
    def worker_id(self) -> str:
        return self._worker_id

    async def start(self) -> None:
        """Start worker coroutines, outbox relay, lease reaper, and heartbeat loop."""
        self._stop_event.clear()
        await self._write_heartbeat()
        for slot in range(self._concurrency):
            self._tasks.append(asyncio.create_task(self._worker_loop(slot)))
        self._tasks.append(asyncio.create_task(self._heartbeat_loop()))
        self._tasks.append(asyncio.create_task(self._reaper_loop()))
        self._tasks.append(asyncio.create_task(self._outbox_loop()))
        self._tasks.append(asyncio.create_task(self._watchdog_loop()))
        if self._c.bus.redis_enabled:
            self._tasks.append(asyncio.create_task(self._config_invalidation_loop()))
        logger.info("worker_runtime_started", worker_id=self._worker_id, concurrency=self._concurrency)

    async def stop(self) -> None:
        """Gracefully cancel all background runtime tasks."""
        self._stop_event.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        logger.info("worker_runtime_stopped", worker_id=self._worker_id)

    async def _write_heartbeat(self) -> None:
        try:
            async with self._c.uow_factory() as uow:
                await uow.workers.upsert_heartbeat(
                    worker_id=self._worker_id,
                    hostname=socket.gethostname(),
                    pid=os.getpid(),
                    concurrency=self._concurrency,
                )
        except Exception as exc:
            logger.warning("worker_heartbeat_failed", error=str(exc))

    async def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(20.0)
            await self._write_heartbeat()

    async def _reaper_loop(self) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(60.0)
            try:
                await self.reap_expired_leases()
            except Exception as exc:
                logger.warning("lease_reaper_error", error=str(exc))
            if self._c.settings.shared_browser_enabled:
                try:
                    await self._c.shared_browser.reconcile_tabs(actor_id=self._worker_id)
                except Exception as exc:
                    logger.warning("browser_tab_reaper_error", error=str(exc))

    async def reap_expired_leases(self) -> int:
        """Requeue or dead-letter jobs whose worker lease has expired."""
        reaped = 0
        async with self._c.uow_factory() as uow:
            expired = await uow.jobs.find_expired_running_jobs()
            for job in expired:
                attempts = int(job["attempts"])
                max_attempts = int(job["max_attempts"])
                delay = min(2**attempts * 60, 3600) if attempts < max_attempts else None
                updated = await uow.jobs.fail_or_requeue_job(
                    int(job["id"]),
                    error_message="Worker lease expired",
                    retry_delay_seconds=delay,
                )
                reaped += 1
                if updated and updated["status"] == "dead_letter":
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "critical",
                            "title": f"Job #{job['id']} Dead-Lettered",
                            "details": f"Type: {job['job_type']} (lease expired after {attempts} attempts)",
                        },
                    )
        return reaped

    async def _outbox_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.drain_outbox_once()
            except Exception as exc:
                logger.warning("outbox_drain_error", error=str(exc))
            await asyncio.sleep(1.0)

    async def drain_outbox_once(self) -> int:
        """Deliver pending outbox events to Redis/WS event bus and Telegram HTTP API."""
        async with self._c.uow_factory() as uow:
            events = await uow.outbox.list_due(limit=50)

        dispatched = 0
        for ev in events:
            ev_id = int(ev["id"])
            ev_type = str(ev["event_type"])
            payload = json.loads(ev["payload_json"])
            ok = True

            if ev_type in {"ws.broadcast", "config.changed", "workspace.needs_reauth"}:
                if ev_type == "config.changed":
                    self._c.config_store.invalidate()
                await self._c.bus.publish("oas:events", {"type": ev_type, "payload": payload})
            elif ev_type == "telegram.alert":
                if self._c.telegram.enabled:
                    ok = await self._c.telegram.send_alert(
                        title=str(payload.get("title") or "OAS Alert"),
                        details=str(payload.get("details") or ""),
                        severity=str(payload.get("severity") or "info"),
                        inline_buttons=payload.get("inline_buttons"),
                    )
                else:
                    logger.warning(
                        "telegram_alert_undelivered",
                        title=str(payload.get("title") or "OAS Alert"),
                        severity=str(payload.get("severity") or "info"),
                    )
                    async with self._c.uow_factory() as uow:
                        existing = await uow.config.get_json("alerts:undelivered")
                        ring = list(existing) if isinstance(existing, list) else []
                        ring.append({"event_id": ev_id, **payload})
                        await uow.config.set_keys(
                            {"alerts:undelivered": ring[-50:]},
                            actor_id=f"worker:{self._worker_id}",
                        )
                        await uow.commit()
                    await self._c.bus.publish(
                        "oas:events", {"type": "alert.undelivered", "payload": payload}
                    )

            async with self._c.uow_factory() as uow:
                if ok:
                    await uow.outbox.mark_dispatched(ev_id)
                    dispatched += 1
                else:
                    await uow.outbox.mark_retry_or_failed(ev_id)
        return dispatched

    async def _watchdog_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._c.watchdog.run_check()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("worker_watchdog_error", error=str(exc))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=900.0)
            except TimeoutError:
                pass

    async def _config_invalidation_loop(self) -> None:
        async with self._c.bus.subscribe("oas:config") as queue:
            while not self._stop_event.is_set():
                await queue.get()
                self._c.config_store.invalidate()

    async def _worker_loop(self, slot: int) -> None:
        slot_id = f"{self._worker_id}#s{slot}"
        while not self._stop_event.is_set():
            try:
                did_work = await self.process_one_job(claimer_id=slot_id)
                if not did_work:
                    await asyncio.sleep(self._poll_interval)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("worker_slot_error", slot=slot_id, error=str(exc))
                await asyncio.sleep(2.0)

    async def process_one_job(self, *, claimer_id: str | None = None) -> bool:
        """Claim and execute a single due job; returns False if queue is empty."""
        actor = claimer_id or self._worker_id
        async with self._c.uow_factory() as uow:
            job = await uow.jobs.claim_next_job(worker_id=actor, lease_seconds=self._lease_seconds)
            counts = await uow.jobs.count_by_status()
            for status_key, count_val in counts.items():
                QUEUE_DEPTH_GAUGE.labels(status=status_key).set(count_val)

        if job is None:
            return False

        job_id = int(job["id"])
        job_type = str(job["job_type"])
        payload = json.loads(job["payload_json"]) if job.get("payload_json") else {}
        bind_context(worker_id=actor, job_id=job_id, job_type=job_type)
        started = time.monotonic()

        async def _lease_keeper() -> None:
            while True:
                await asyncio.sleep(30.0)
                async with self._c.uow_factory() as uow:
                    await uow.jobs.extend_lease(job_id, actor, lease_seconds=self._lease_seconds)

        keeper_task = asyncio.create_task(_lease_keeper())
        try:
            async with self._c.uow_factory() as uow:
                await uow.jobs.add_log(
                    job_id=job_id, level="INFO", message=f"Started {job_type} on {actor}"
                )

            result = await self._execute_job(job_id=job_id, job_type=job_type, payload=payload)
            elapsed = time.monotonic() - started
            JOB_DURATION_SECONDS.labels(job_type=job_type).observe(elapsed)
            JOBS_PROCESSED_TOTAL.labels(job_type=job_type, status="completed").inc()

            async with self._c.uow_factory() as uow:
                completed_job = await uow.jobs.complete_job(job_id, json.dumps(result, default=str))
                await uow.jobs.add_log(
                    job_id=job_id,
                    level="INFO",
                    message=f"Completed in {elapsed:.2f}s",
                    meta_json=json.dumps(result, default=str),
                )
                await uow.outbox.emit("ws.broadcast", {"type": "job.updated", "payload": completed_job})

        except (
            QuietHoursError,
            BrowserBusyHumanError,
            TabBudgetExhaustedError,
            ProxyUnreachableError,
            LlmUnavailableError,
        ) as exc:
            async with self._c.uow_factory() as uow:
                resched_job = await uow.jobs.reschedule_without_penalty(
                    job_id,
                    scheduled_at=exc.next_eligible_at,
                    reason=str(exc),
                )
                await uow.jobs.add_log(
                    job_id=job_id,
                    level="WARNING" if isinstance(exc, ProxyUnreachableError) else "INFO",
                    message=f"Deferred to {exc.next_eligible_at.isoformat()} ({exc.reason})",
                )
                if isinstance(exc, ProxyUnreachableError):
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "warning",
                            "title": "Browser Proxy Unreachable (Fail-Closed)",
                            "details": f"Job #{job_id} ({job_type}) deferred: {exc.reason}",
                        },
                    )
                await uow.outbox.emit(
                    "ws.broadcast", {"type": "job.updated", "payload": resched_job}
                )

        except (PolicyDeniedError, ConflictError) as exc:
            # Non-retryable policy/state conflicts fail immediately
            JOBS_PROCESSED_TOTAL.labels(job_type=job_type, status="failed").inc()
            async with self._c.uow_factory() as uow:
                failed_job = await uow.jobs.fail_or_requeue_job(
                    job_id, error_message=str(exc), retry_delay_seconds=None
                )
                await uow.jobs.add_log(job_id=job_id, level="ERROR", message=str(exc))
                await uow.outbox.emit("ws.broadcast", {"type": "job.updated", "payload": failed_job})

        except Exception as exc:
            attempts = int(job["attempts"])
            max_attempts = int(job["max_attempts"])
            delay: int | None
            if isinstance(exc, ExternalRateLimitError):
                delay = exc.retry_after_seconds
            elif attempts < max_attempts:
                delay = min(2**attempts * 60, 3600)
            else:
                delay = None

            status_label = "retried" if delay is not None else "dead_letter"
            JOBS_PROCESSED_TOTAL.labels(job_type=job_type, status=status_label).inc()

            async with self._c.uow_factory() as uow:
                updated_job = await uow.jobs.fail_or_requeue_job(
                    job_id, error_message=f"{type(exc).__name__}: {exc}", retry_delay_seconds=delay
                )
                await uow.jobs.add_log(
                    job_id=job_id,
                    level="WARNING" if delay is not None else "ERROR",
                    message=f"{type(exc).__name__}: {exc}",
                )
                await uow.outbox.emit("ws.broadcast", {"type": "job.updated", "payload": updated_job})
                if delay is None:
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "critical",
                            "title": f"Job #{job_id} Failed Permanently ({job_type})",
                            "details": str(exc)[:500],
                        },
                    )
        finally:
            keeper_task.cancel()
            await asyncio.gather(keeper_task, return_exceptions=True)
            clear_context()

        return True

    async def _execute_job(
        self, *, job_id: int, job_type: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if job_type == "send_email":
            return await self._c.outreach.execute_send_job(
                draft_id=int(payload["draft_id"]),
                account_id=int(payload["account_id"]) if payload.get("account_id") else None,
                direct_send=False,
                actor_id=f"worker:{self._worker_id}",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "discovery_run":
            return await self._c.discovery.run_queries(
                query_ids=payload.get("query_ids"),
                max_queries=int(payload.get("max_queries", 3)),
                max_results_per_query=int(payload.get("max_results_per_query", 10)),
            )

        if job_type == "inbox_sync":
            account_label = payload.get("account_label")
            if account_label:
                return await self._c.inbox.sync_account(
                    account_label=str(account_label),
                    actor_id=f"worker:{self._worker_id}",
                    correlation_id=f"job:{job_id}",
                )
            async with self._c.uow_factory() as uow:
                active = await uow.workspaces.list_active_syncable()
            outreach_accts = [
                a
                for a in active
                if a.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
            ]
            synced_accounts: list[dict[str, Any]] = []
            for acct in outreach_accts:
                synced_accounts.append(
                    await self._c.inbox.sync_account(
                        account_label=acct.label,
                        actor_id=f"worker:{self._worker_id}",
                        correlation_id=f"job:{job_id}",
                    )
                )
            return {"accounts_synced": len(synced_accounts), "results": synced_accounts}

        if job_type == "metrics_snapshot":
            return await self._c.reporting.capture_daily_snapshot()

        if job_type == "token_health_check":
            return await self._c.workspaces.sweep_token_health(
                refresh_window_minutes=int(payload.get("refresh_window_minutes", 30)),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "warmup_evaluate":
            label_raw = payload.get("account_label")
            return await self._c.outreach.evaluate_warmup_all(
                account_label=str(label_raw) if label_raw else None
            )

        if job_type == "analytics_sync":
            inspect_urls_raw = payload.get("inspect_urls")
            return await self._c.analytics.sync(
                account_label=str(payload["account_label"]) if payload.get("account_label") else None,
                ga4_property_id=str(payload["ga4_property_id"]) if payload.get("ga4_property_id") else None,
                gsc_site_url=str(payload["gsc_site_url"]) if payload.get("gsc_site_url") else None,
                sync_all_in_account=bool(payload.get("sync_all_in_account", False)),
                days_back=int(payload.get("days_back", 5)),
                inspect_limit=int(payload.get("inspect_limit", 20)),
                inspect_urls=[str(u) for u in inspect_urls_raw] if isinstance(inspect_urls_raw, list) else None,
                force=bool(payload.get("force", False)),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "goals_evaluate":
            eval_res = await self._c.goals.evaluate_and_rollover(
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )
            ws_res: dict[str, Any] | None = None
            if payload.get("sync_workspace"):
                ws_res = await self._c.workspace_sync.sync_ops(
                    calendar=True,
                    sheets=True,
                    actor_id=f"worker:{self._worker_id}",
                    actor_scope="worker",
                    correlation_id=f"job:{job_id}",
                )
            return {**eval_res, "workspace_sync": ws_res}

        if job_type == "link_verify":
            if payload.get("backlink_action_id") is not None:
                return await self._c.discovery.verify_backlink_action_link(
                    int(payload["backlink_action_id"]),
                    checkpoint_day=(
                        int(payload["checkpoint_day"])
                        if payload.get("checkpoint_day") is not None
                        else None
                    ),
                    force=bool(payload.get("force", False)),
                    actor_id=f"worker:{self._worker_id}",
                    actor_scope="worker",
                    correlation_id=f"job:{job_id}",
                )
            if payload.get("prospect_id") is not None:
                return await self._c.discovery.verify_won_prospect_link(
                    int(payload["prospect_id"]),
                    checkpoint_day=(
                        int(payload["checkpoint_day"])
                        if payload.get("checkpoint_day") is not None
                        else None
                    ),
                    force=bool(payload.get("force", False)),
                    actor_id=f"worker:{self._worker_id}",
                    actor_scope="worker",
                    correlation_id=f"job:{job_id}",
                )
            won_res = await self._c.discovery.verify_due_won_links(
                limit=int(payload.get("limit", 25)),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )
            action_res = await self._c.discovery.verify_due_backlink_actions(
                limit=int(payload.get("limit", 25)),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )
            return {**won_res, "won_prospects": won_res, "backlink_actions": action_res}

        if job_type == "deploy_pr":
            if payload.get("reply_id") is not None:
                return await self._c.inbox.execute_reply_deploy_job(
                    payload,
                    job_id=job_id,
                    actor_id=f"worker:{self._worker_id}",
                    actor_scope="worker",
                    correlation_id=f"job:{job_id}",
                )
            if "operations" not in payload:
                return {"skipped": True, "reason": "Manual patch operations required for deploy_pr"}
            plan = PatchPlan.model_validate(payload)
            return await self._c.updater.apply_patch_plan(
                plan,
                dry_run=bool(payload.get("dry_run", True)),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "followup_draft_batch":
            return await self._c.drafts.run_followup_draft_batch(
                limit=int(payload.get("limit", 25)),
                template_variant=str(payload.get("template_variant") or "auto"),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "backlink_discover_funnel":
            return await self._c.backlinks.discover_funnel(
                funnel=str(payload.get("funnel") or "directory_launchpad"),
                seed_topic=str(payload.get("seed_topic") or "online converter utilities"),
                limit=int(payload.get("limit", 8)),
                tool_slug=payload.get("tool_slug"),
                discovery_source=str(payload.get("discovery_source") or "auto"),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "backlink_run_automation":
            raw_funnels = payload.get("funnels")
            funnels_list = (
                [str(item) for item in raw_funnels]
                if isinstance(raw_funnels, list) and raw_funnels
                else None
            )
            return await self._c.backlinks.run_automation_cycle(
                funnels=funnels_list,
                seed_topic=str(payload.get("seed_topic") or "online converter utilities"),
                tool_slug=payload.get("tool_slug"),
                limit_per_funnel=int(payload.get("limit_per_funnel", 5)),
                discovery_source=str(payload.get("discovery_source") or "auto"),
                preview_new=payload.get("preview_new"),
                approve_eligible=False,
                execute_approved=payload.get("execute_approved"),
                retry_failed=bool(payload.get("retry_failed", False)),
                actor_id=f"worker:{self._worker_id}",
                actor_scopes={"worker"},
                correlation_id=f"job:{job_id}",
            )

        if job_type == "backlink_execute_action":
            raw_tab_id = payload.get("tab_id")
            return await self._c.backlinks.execute_action(
                int(payload["action_id"]),
                preferred_tab_id=str(raw_tab_id).strip() if raw_tab_id else None,
                actor_id=f"worker:{self._worker_id}",
                actor_scopes={"worker"},
                correlation_id=f"job:{job_id}",
            )

        if job_type == "seo_audit_batch":
            urls_raw = payload.get("urls")
            urls_list = [str(u) for u in urls_raw] if isinstance(urls_raw, list) else None
            return await self._c.seo_audits.run_batch(
                urls=urls_list,
                limit=int(payload["limit"]) if payload.get("limit") is not None else None,
                force=bool(payload.get("force", False)),
                check_internal_links=bool(payload.get("check_internal_links", False)),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "agent_orchestrator_tick":
            return await self._c.orchestrator.tick(
                force=bool(payload.get("force", False)),
                trigger=str(payload.get("trigger") or "worker"),
            )

        if job_type == "agent_task_execute":
            return await self._c.orchestrator.execute_task(int(payload["task_id"]))

        if job_type == "agent_meeting_run":
            parts_raw = payload.get("participant_slugs")
            parts = [str(p) for p in parts_raw] if isinstance(parts_raw, list) else None
            digest = await self._c.orchestrator.get_authority_digest()
            return await self._c.meetings.convene_meeting(
                topic=str(payload.get("topic") or "Authority & Web Presence Sync"),
                participant_slugs=parts,
                called_by=str(payload.get("called_by") or "atlas"),
                authority_digest=digest,
            )

        if job_type == "funnel_check_sweep":
            return await self._c.funnel_checker.run_sweep(limit=int(payload.get("limit", 20)))

        if job_type == "memory_rag_prune":
            deleted = await self._c.memory_rag.prune_expired(
                max_per_domain=int(payload.get("max_per_domain", 25))
            )
            return {"pruned_count": deleted}

        if job_type == "closed_loop_reevaluate":
            return await self._c.closed_loop.evaluate_due_cycles(
                limit=int(payload.get("limit", 30))
            )

        if job_type == "daily_ceo_brief":
            return await self._c.reporting.generate_and_send_daily_ceo_brief(
                send_telegram=bool(payload.get("send_telegram", True))
            )

        if job_type == "outreach_send_dispatch":
            return await self._c.outreach.dispatch_approved_if_ready(
                limit=int(payload.get("limit", 5)),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "backlink_retry_transient":
            return await self._c.backlinks.retry_transient_failures(
                max_retries=int(payload.get("max_retries", 3)),
                actor_id=f"worker:{self._worker_id}",
            )

        if job_type == "db_backup":
            return await self._c.backup.run_daily_backup(
                keep_days=int(payload.get("keep_days", 14)),
            )

        if job_type == "backlink_human_digest":
            return await self._c.backlinks.build_and_send_human_digest()

        raise ValueError(f"Unknown job_type: '{job_type}'")
