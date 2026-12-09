"""Leader-elected fallback cron scheduler dispatching idempotent OAS jobs when Hermes is offline."""

from __future__ import annotations

import asyncio
import os
import socket
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from oas.container import ServiceContainer
from oas.db.models import utcnow
from oas.domain.enums import AccountRole
from oas.observability import get_logger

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


@dataclass(frozen=True)
class ScheduledJobSpec:
    """Fallback cron job specification mapped to job_queue."""

    name: str
    cron: str
    job_type: str
    slot_granularity: str  # "minute" | "day" | "week"
    priority: int
    payload: dict[str, Any]


DEFAULT_FALLBACK_SPECS: tuple[ScheduledJobSpec, ...] = (
    ScheduledJobSpec(
        name="inbox_delta_sync",
        cron="*/10 * * * *",
        job_type="inbox_sync",
        slot_granularity="minute",
        priority=80,
        payload={},
    ),
    ScheduledJobSpec(
        name="analytics_daily_sync",
        cron="30 1 * * *",
        job_type="analytics_sync",
        slot_granularity="day",
        priority=60,
        payload={"days_back": 5, "inspect_limit": 20, "force": False},
    ),
    ScheduledJobSpec(
        name="metrics_snapshot",
        cron="35 1 * * *",
        job_type="metrics_snapshot",
        slot_granularity="day",
        priority=55,
        payload={"force": False},
    ),
    ScheduledJobSpec(
        name="goals_daily_evaluate_and_rollover",
        cron="50 1 * * *",
        job_type="goals_evaluate",
        slot_granularity="day",
        priority=60,
        payload={"sync_workspace": False},
    ),
    ScheduledJobSpec(
        name="discovery_crawl",
        cron="0 2 * * *",
        job_type="discovery_run",
        slot_granularity="day",
        priority=70,
        payload={"max_queries": 5},
    ),
    ScheduledJobSpec(
        name="post_win_link_verify",
        cron="15 3 * * *",
        job_type="link_verify",
        slot_granularity="day",
        priority=50,
        payload={"limit": 25},
    ),
    ScheduledJobSpec(
        name="weekly_seo_audit_batch",
        cron="0 4 * * 1",
        job_type="seo_audit_batch",
        slot_granularity="week",
        priority=50,
        payload={"limit": 5, "check_internal_links": True, "force": False},
    ),
    ScheduledJobSpec(
        name="backlinks_funnel_automation",
        cron="30 */6 * * *",
        job_type="backlink_run_automation",
        slot_granularity="day",
        priority=55,
        payload={
            "seed_topic": "online converter utilities",
            "limit_per_funnel": 4,
            "discovery_source": "auto",
            "retry_failed": False,
        },
    ),
)

_CRON_ID_TO_JOB_TYPE: dict[str, str] = {
    "inbox_delta_sync": "inbox_sync",
    "discovery_crawl": "discovery_run",
    "analytics_daily_sync": "analytics_sync",
    "metrics_snapshot": "metrics_snapshot",
    "goals_daily_evaluate_and_rollover": "goals_evaluate",
    "weekly_seo_audit_batch": "seo_audit_batch",
    "post_win_link_verify": "link_verify",
    "backlinks_funnel_automation": "backlink_run_automation",
}


def load_scheduler_specs(cron_file: Path | None = None) -> list[ScheduledJobSpec]:
    """Load cron schedules from hermes/cron.yaml overlaid onto built-in fallback specs."""
    specs_by_name: dict[str, ScheduledJobSpec] = {s.name: s for s in DEFAULT_FALLBACK_SPECS}
    if cron_file is not None and cron_file.exists():
        raw = yaml.safe_load(cron_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("jobs"), list):
            for entry in raw["jobs"]:
                if not isinstance(entry, dict):
                    continue
                job_id = str(entry.get("id") or "").strip()
                sched = str(entry.get("schedule") or "").strip()
                if job_id not in specs_by_name or not sched:
                    continue
                base = specs_by_name[job_id]
                raw_args = entry.get("arguments")
                args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
                raw_sub_payload = args.get("payload")
                payload_src: dict[str, Any] = (
                    raw_sub_payload if isinstance(raw_sub_payload, dict) else args
                )
                cleaned_payload = {
                    k: v
                    for k, v in payload_src.items()
                    if k != "idempotency_key"
                }
                specs_by_name[job_id] = ScheduledJobSpec(
                    name=base.name,
                    cron=sched,
                    job_type=_CRON_ID_TO_JOB_TYPE[job_id],
                    slot_granularity=base.slot_granularity,
                    priority=base.priority,
                    payload=cleaned_payload or base.payload,
                )
    return list(specs_by_name.values())


def _slot_key(granularity: str, dt: datetime) -> str:
    utc_dt = dt.astimezone(UTC) if dt.tzinfo is not None else dt
    if granularity == "minute":
        return utc_dt.strftime("%Y%m%dT%H%M")
    if granularity == "week":
        return utc_dt.strftime("%GW%V")
    return utc_dt.strftime("%Y%m%d")


class SchedulerRuntime:
    """Redis-leader-elected fallback cron dispatcher with passive Hermes stand-down."""

    def __init__(
        self,
        container: ServiceContainer,
        *,
        cron_file: Path | None = None,
        poll_interval_seconds: float = 30.0,
        ttl_seconds: int = 45,
        ignore_hermes: bool = False,
        leader_key: str = "oas:leader:scheduler",
    ) -> None:
        self._c = container
        self._specs = load_scheduler_specs(cron_file)
        self._poll_interval = max(1.0, poll_interval_seconds)
        self._ttl_seconds = max(10, ttl_seconds)
        self._ignore_hermes = ignore_hermes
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

    async def _get_last_hermes_at(self) -> datetime | None:
        redis_ts = await self._c.bus.get_hermes_last_seen()
        async with self._c.uow_factory() as uow:
            db_ts = await uow.config.get_hermes_last_seen()
        if redis_ts is not None and db_ts is not None:
            return max(redis_ts, db_ts)
        return redis_ts or db_ts

    async def tick(
        self,
        now_utc: datetime | None = None,
        *,
        force_due: bool = False,
        ignore_hermes: bool | None = None,
    ) -> dict[str, Any]:
        """Attempt leader acquisition, respect Hermes heartbeat grace, and dispatch due jobs."""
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

        eff_ignore = self._ignore_hermes if ignore_hermes is None else ignore_hermes
        if not eff_ignore:
            last_hermes = await self._get_last_hermes_at()
            grace_mins = self._c.settings.scheduler_hermes_grace_minutes
            if (
                last_hermes is not None
                and grace_mins > 0
                and (ref_now - last_hermes) < timedelta(minutes=grace_mins)
            ):
                logger.info(
                    "scheduler_standing_down_hermes_active",
                    last_hermes_at=last_hermes.isoformat(),
                    grace_minutes=grace_mins,
                )
                return {
                    "status": "standby_hermes_active",
                    "leader": True,
                    "last_hermes_at": last_hermes.isoformat(),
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

        for spec in self._specs:
            if not force_due and not cron_matches(spec.cron, ref_now):
                continue

            slot = _slot_key(spec.slot_granularity, ref_now)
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
