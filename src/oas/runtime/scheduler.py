"""Leader-elected native cron scheduler dispatching idempotent OAS and agent jobs."""

from __future__ import annotations

import asyncio
import os
import socket
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from oas.container import ServiceContainer
from oas.db.models import utcnow
from oas.domain.enums import AccountRole
from oas.observability import get_logger
from oas.runtime.default_schedules import DEFAULT_NATIVE_SPECS, ScheduledJobSpec

logger = get_logger(__name__)


def _parse_cron_field(field: str, *, min_val: int, max_val: int, is_dow: bool = False) -> set[int]:
    """Parse a single 5-field cron token supporting *, */step, a-b, a-b/step, and lists."""
    values: set[int] = set()
    for part in field.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"Empty cron token in '{field}'")
        if "/" in token:
            base, step_raw = token.split("/", 1)
            step = int(step_raw)
            if step <= 0:
                raise ValueError(f"Cron step must be > 0 in '{token}'")
        else:
            base = token
            step = 1

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            lo_raw, hi_raw = base.split("-", 1)
            start, end = int(lo_raw), int(hi_raw)
        else:
            val = int(base)
            if is_dow and val == 7:
                val = 0
            if val < min_val or val > max_val:
                raise ValueError(f"Cron value {val} out of bounds [{min_val}, {max_val}]")
            values.add(val)
            continue

        if start > end or start < min_val or end > (7 if is_dow else max_val):
            raise ValueError(f"Invalid cron range '{base}'")
        for v in range(start, end + 1, step):
            values.add(0 if (is_dow and v == 7) else v)
    return values


def cron_matches(expr: str, dt: datetime) -> bool:
    """Return True if naive/UTC datetime matches a standard 5-field UTC cron expression."""
    parts = expr.strip().split()
    if len(parts) != 5:
        raise ValueError(f"Expected 5-field cron expression, got: '{expr}'")
    utc_dt = dt.astimezone(UTC) if dt.tzinfo is not None else dt

    minutes = _parse_cron_field(parts[0], min_val=0, max_val=59)
    hours = _parse_cron_field(parts[1], min_val=0, max_val=23)
    doms = _parse_cron_field(parts[2], min_val=1, max_val=31)
    months = _parse_cron_field(parts[3], min_val=1, max_val=12)
    dows = _parse_cron_field(parts[4], min_val=0, max_val=6, is_dow=True)

    # Convert Python weekday (Mon=0..Sun=6) -> standard cron dow (Sun=0..Sat=6)
    cron_dow = (utc_dt.weekday() + 1) % 7
    dom_wild = parts[2].strip() == "*"
    dow_wild = parts[4].strip() == "*"

    if utc_dt.minute not in minutes or utc_dt.hour not in hours or utc_dt.month not in months:
        return False
    if dom_wild and dow_wild:
        return True
    if dom_wild:
        return cron_dow in dows
    if dow_wild:
        return utc_dt.day in doms
    # Standard POSIX cron semantics: match if either dom or dow matches when both are restricted
    return (utc_dt.day in doms) or (cron_dow in dows)


def load_scheduler_specs(cron_file: Path | None = None) -> list[ScheduledJobSpec]:
    """Return built-in native OAS cron schedules."""
    _ = cron_file
    return list(DEFAULT_NATIVE_SPECS)


def _slot_key(granularity: str, dt: datetime) -> str:
    utc_dt = dt.astimezone(UTC) if dt.tzinfo is not None else dt
    if granularity == "minute":
        return utc_dt.strftime("%Y%m%dT%H%M")
    if granularity == "hour":
        return utc_dt.strftime("%Y%m%dT%H")
    if granularity == "week":
        return utc_dt.strftime("%GW%V")
    return utc_dt.strftime("%Y%m%d")


def _resolve_due_fire_time(
    spec: ScheduledJobSpec, ref_now: datetime
) -> tuple[datetime | None, bool]:
    """Return (due_dt, is_catchup) with anti-thundering-herd bounds and brief freshness cutoffs."""
    cur_min = ref_now.replace(second=0, microsecond=0)
    if cron_matches(spec.cron, cur_min):
        return cur_min, False

    if spec.slot_granularity == "minute":
        return None, False

    lookback_minutes = {
        "hour": 120,
        "day": 1560,
        "week": 11520,
    }.get(spec.slot_granularity, 120)

    for offset in range(1, lookback_minutes + 1):
        cand = cur_min - timedelta(minutes=offset)
        if cron_matches(spec.cron, cand):
            if spec.job_type in {"daily_ceo_brief", "backlink_human_digest"} and (
                cur_min - cand
            ) > timedelta(hours=2):
                return None, False
            return cand, True
    return None, False


class SchedulerRuntime:
    """Redis-leader-elected native cron dispatcher for OAS and autonomous agents."""

    def __init__(
        self,
        container: ServiceContainer,
        *,
        cron_file: Path | None = None,
        poll_interval_seconds: float = 30.0,
        ttl_seconds: int = 45,
        leader_key: str = "oas:leader:scheduler",
    ) -> None:
        self._c = container
        self._specs = load_scheduler_specs(cron_file)
        self._poll_interval = max(1.0, poll_interval_seconds)
        self._ttl_seconds = max(10, ttl_seconds)
        self._leader_key = leader_key
        self._scheduler_id = f"scheduler-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._last_tick_minute: str | None = None
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def scheduler_id(self) -> str:
        return self._scheduler_id

    async def start(self) -> None:
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop())
        logger.info("scheduler_runtime_started", scheduler_id=self._scheduler_id)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await self._c.bus.release_leader(self._leader_key, self._scheduler_id)
        logger.info("scheduler_runtime_stopped", scheduler_id=self._scheduler_id)

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.exception("scheduler_tick_error", error=str(exc))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._poll_interval)
            except TimeoutError:
                pass

    async def tick(
        self,
        now_utc: datetime | None = None,
        *,
        force_due: bool = False,
    ) -> dict[str, Any]:
        """Attempt leader acquisition and dispatch due native OAS & agent jobs."""
        ref_now = (now_utc or utcnow()).replace(tzinfo=None)
        is_leader = await self._c.bus.try_acquire_or_renew_leader(
            self._leader_key, self._scheduler_id, ttl_seconds=self._ttl_seconds
        )
        if not is_leader:
            return {
                "status": "standby_not_leader",
                "leader": False,
                "scheduler_id": self._scheduler_id,
                "enqueued": [],
            }

        minute_key = ref_now.strftime("%Y-%m-%dT%H:%M")
        if not force_due and self._last_tick_minute == minute_key:
            return {
                "status": "already_ticked_minute",
                "leader": True,
                "minute": minute_key,
                "enqueued": [],
            }
        self._last_tick_minute = minute_key

        async with self._c.uow_factory() as uow:
            await uow.workers.upsert_heartbeat(
                worker_id=self._scheduler_id,
                hostname=socket.gethostname(),
                pid=os.getpid(),
                concurrency=0,
            )
            active_accounts = await uow.workspaces.list_active_syncable()

        outreach_accts = [
            a
            for a in active_accounts
            if a.account_role in {AccountRole.OUTREACH.value, AccountRole.BOTH.value}
        ]
        ops_accts = [
            a
            for a in active_accounts
            if a.account_role in {AccountRole.WORKSPACE_OPS.value, AccountRole.BOTH.value}
        ]

        dispatched: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        catchup_idx = 0

        for spec in self._specs:
            if force_due:
                due_dt: datetime = ref_now.replace(second=0, microsecond=0)
                is_catchup = False
            else:
                maybe_due, is_catchup = _resolve_due_fire_time(spec, ref_now)
                if maybe_due is None:
                    continue
                due_dt = maybe_due

            slot = _slot_key(spec.slot_granularity, due_dt)
            sched_at: datetime | None = None
            if is_catchup:
                sched_at = ref_now + timedelta(seconds=45 * catchup_idx)
                catchup_idx += 1

            if spec.job_type == "inbox_sync":
                if not outreach_accts:
                    skipped.append({"job_type": "inbox_sync", "reason": "no_active_outreach_account"})
                    continue
                for acct in outreach_accts:
                    idem = f"sched:inbox_sync:{acct.label}:{slot}"
                    job, created = await self._c.jobs.enqueue(
                        job_type="inbox_sync",
                        payload={"account_label": acct.label},
                        priority=spec.priority,
                        scheduled_at=sched_at,
                        idempotency_key=idem,
                        actor_id=f"scheduler:{self._scheduler_id}",
                        actor_scope="worker",
                        correlation_id=idem,
                    )
                    dispatched.append(
                        {
                            "job_type": "inbox_sync",
                            "account_label": acct.label,
                            "job_id": job["id"],
                            "created": created,
                            "idempotency_key": idem,
                            "catchup": is_catchup,
                        }
                    )
                continue

            if spec.job_type == "analytics_sync" and not ops_accts:
                skipped.append({"job_type": "analytics_sync", "reason": "no_active_ops_account"})
                continue

            if spec.job_type == "backlink_run_automation":
                cfg_svc = getattr(self._c, "config", None)
                if cfg_svc is not None:
                    cfg = await cfg_svc.get_runtime_config()
                    if not getattr(cfg, "funnel_auto_discover_enabled", True):
                        skipped.append(
                            {
                                "job_type": "backlink_run_automation",
                                "reason": "funnel_auto_discover_disabled",
                            }
                        )
                        continue

            idem = f"sched:{spec.job_type}:{slot}"
            job, created = await self._c.jobs.enqueue(
                job_type=spec.job_type,
                payload=dict(spec.payload),
                priority=spec.priority,
                scheduled_at=sched_at,
                idempotency_key=idem,
                actor_id=f"scheduler:{self._scheduler_id}",
                actor_scope="worker",
                correlation_id=idem,
            )
            dispatched.append(
                {
                    "job_type": spec.job_type,
                    "job_id": job["id"],
                    "created": created,
                    "idempotency_key": idem,
                    "catchup": is_catchup,
                }
            )

        return {
            "status": "ticked",
            "leader": True,
            "scheduler_id": self._scheduler_id,
            "at_utc": ref_now.isoformat(),
            "force_due": force_due,
            "enqueued": dispatched,
            "skipped": skipped,
        }
