"""Native OAS cron schedules for autonomous multi-agent and operational loops."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ScheduledJobSpec:
    """Native cron job specification mapped to job_queue."""

    name: str
    cron: str
    job_type: str
    slot_granularity: str  # "minute" | "hour" | "day" | "week"
    priority: int
    payload: dict[str, Any]


DEFAULT_NATIVE_SPECS: tuple[ScheduledJobSpec, ...] = (
    ScheduledJobSpec(
        name="inbox_delta_sync",
        cron="*/10 * * * *",
        job_type="inbox_sync",
        slot_granularity="minute",
        priority=80,
        payload={},
    ),
    ScheduledJobSpec(
        name="agent_orchestrator_tick",
        cron="0 */2 * * *",
        job_type="agent_orchestrator_tick",
        slot_granularity="hour",
        priority=75,
        payload={"trigger": "scheduled_2h"},
    ),
    ScheduledJobSpec(
        name="agent_weekly_strategy_meeting",
        cron="0 3 * * 1",
        job_type="agent_meeting_run",
        slot_granularity="week",
        priority=65,
        payload={
            "topic": "Weekly Growth CEO Sprint Review — 100k MAU Pace & Channel ROI",
            "participant_slugs": ["atlas", "sage", "forge", "scout"],
            "called_by": "atlas",
        },
    ),
    ScheduledJobSpec(
        name="daily_ceo_brief",
        cron="30 3 * * *",
        job_type="daily_ceo_brief",
        slot_granularity="day",
        priority=72,
        payload={"send_telegram": True},
    ),
    ScheduledJobSpec(
        name="funnel_check_sweep",
        cron="45 2 * * *",
        job_type="funnel_check_sweep",
        slot_granularity="day",
        priority=60,
        payload={"limit": 20},
    ),
    ScheduledJobSpec(
        name="memory_rag_prune",
        cron="15 4 * * 0",
        job_type="memory_rag_prune",
        slot_granularity="week",
        priority=40,
        payload={"max_per_domain": 25},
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
        slot_granularity="hour",
        priority=55,
        payload={
            "seed_topic": "auto",
            "limit_per_funnel": 4,
            "discovery_source": "auto",
            "retry_failed": False,
        },
    ),
    ScheduledJobSpec(
        name="closed_loop_reevaluate",
        cron="*/15 * * * *",
        job_type="closed_loop_reevaluate",
        slot_granularity="minute",
        priority=70,
        payload={"limit": 30},
    ),
    ScheduledJobSpec(
        name="token_health_sweep",
        cron="0 */6 * * *",
        job_type="token_health_check",
        slot_granularity="hour",
        priority=75,
        payload={"refresh_window_minutes": 60},
    ),
    ScheduledJobSpec(
        name="warmup_daily_evaluate",
        cron="40 1 * * *",
        job_type="warmup_evaluate",
        slot_granularity="day",
        priority=55,
        payload={},
    ),
    ScheduledJobSpec(
        name="followup_draft_sweep",
        cron="15 10 * * *",
        job_type="followup_draft_batch",
        slot_granularity="day",
        priority=60,
        payload={"limit": 25, "template_variant": "auto"},
    ),
    ScheduledJobSpec(
        name="outreach_send_dispatch",
        cron="*/20 * * * *",
        job_type="outreach_send_dispatch",
        slot_granularity="minute",
        priority=70,
        payload={"limit": 5},
    ),
    ScheduledJobSpec(
        name="backlink_retry_transient",
        cron="20 */4 * * *",
        job_type="backlink_retry_transient",
        slot_granularity="hour",
        priority=50,
        payload={"max_retries": 3},
    ),
    ScheduledJobSpec(
        name="db_daily_backup",
        cron="20 0 * * *",
        job_type="db_backup",
        slot_granularity="day",
        priority=45,
        payload={"keep_days": 14},
    ),
    ScheduledJobSpec(
        name="backlink_human_digest",
        cron="0 4 * * *",
        job_type="backlink_human_digest",
        slot_granularity="day",
        priority=65,
        payload={},
    ),
)
