"""Tests for anti-thundering-herd catch-up scheduling and scheduler heartbeat."""

from __future__ import annotations

from datetime import datetime, timedelta

from oas.container import ServiceContainer
from oas.runtime.scheduler import SchedulerRuntime


async def test_scheduler_catchup_staggered_once_skips_minutes_and_stale_briefs(
    container: ServiceContainer,
) -> None:
    sched = SchedulerRuntime(container)
    # 05:37 UTC on a Monday:
    # - 02:00 UTC discovery_crawl is 3h37m old -> caught up (1 slot, staggered)
    # - 03:30 UTC daily_ceo_brief is 2h07m old (>2h) -> skipped
    # - 04:00 UTC backlink_human_digest is 1h37m old (<=2h) -> caught up
    # - */10 inbox_sync / */15 closed_loop / */20 outreach_send_dispatch -> not caught up
    now_dt = datetime(2026, 12, 14, 5, 37)
    res1 = await sched.tick(now_utc=now_dt)
    assert res1["status"] == "ticked"

    enqueued_types = {e["job_type"] for e in res1["enqueued"]}
    assert "discovery_run" in enqueued_types
    assert "backlink_human_digest" in enqueued_types
    assert "daily_ceo_brief" not in enqueued_types
    assert "closed_loop_reevaluate" not in enqueued_types
    assert "outreach_send_dispatch" not in enqueued_types

    created_true = [e for e in res1["enqueued"] if e["created"]]
    assert len(created_true) >= 2

    # Scheduler heartbeat was recorded
    async with container.uow_factory() as uow:
        workers = await uow.workers.list_active(stale_after_seconds=60)
        assert any(w["worker_id"] == sched.scheduler_id for w in workers)
        # Check catch-up jobs were staggered
        jobs, _ = await uow.jobs.list_filtered(status="queued", limit=50)
        catchup_scheds = sorted(
            j["scheduled_at"] for j in jobs if j["job_type"] in {"discovery_run", "backlink_human_digest"}
        )
        assert len(catchup_scheds) == 2
        assert (catchup_scheds[1] - catchup_scheds[0]) >= timedelta(seconds=45)

    # A second tick 1 minute later must deduplicate all already-caught-up slots (created=False)
    res2 = await sched.tick(now_utc=now_dt + timedelta(minutes=1))
    recreated = [e for e in res2["enqueued"] if e["created"] and e["job_type"] != "inbox_sync"]
    assert recreated == []
