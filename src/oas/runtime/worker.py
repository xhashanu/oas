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
from oas.domain.errors import ConflictError, ExternalRateLimitError, PolicyDeniedError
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

            async with self._c.uow_factory() as uow:
                if ok:
                    await uow.outbox.mark_dispatched(ev_id)
                    dispatched += 1
                else:
                    await uow.outbox.mark_retry_or_failed(ev_id)
        return dispatched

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
            return await self._c.inbox.sync_account(
                account_label=str(payload["account_label"]),
                actor_id=f"worker:{self._worker_id}",
                correlation_id=f"job:{job_id}",
            )

        if job_type == "metrics_snapshot":
            return await self._c.reporting.capture_daily_snapshot()

        if job_type == "deploy_pr":
            if "operations" not in payload:
                return {"skipped": True, "reason": "Manual patch operations required for reply suggestion"}
            plan = PatchPlan.model_validate(payload)
            return await self._c.updater.apply_patch_plan(
                plan,
                dry_run=bool(payload.get("dry_run", True)),
                actor_id=f"worker:{self._worker_id}",
                actor_scope="worker",
                correlation_id=f"job:{job_id}",
            )

        raise ValueError(f"Unknown job_type: '{job_type}'")
