"""Tests for watchdog alert throttling, undelivered alert ring, and safe outreach no-op."""

from __future__ import annotations

from oas.container import ServiceContainer
from oas.runtime.worker import WorkerRuntime


async def test_watchdog_throttling_and_undelivered_alert_ring(
    container: ServiceContainer,
) -> None:
    # First watchdog pass emits alerts (e.g. SCHEDULER_STALE, SEARCH_UNCONFIGURED)
    r1 = await container.watchdog.run_check()
    assert "SCHEDULER_STALE" in r1["issues"]
    assert "SCHEDULER_STALE" in r1["emitted"]

    # Second pass immediately after must throttle identical alert codes (6h window)
    r2 = await container.watchdog.run_check()
    assert "SCHEDULER_STALE" in r2["throttled"]
    assert "SCHEDULER_STALE" not in r2["emitted"]

    # Draining outbox with Telegram disabled saves alerts to alerts:undelivered instead of dropping
    worker = WorkerRuntime(container, concurrency=1)
    dispatched = await worker.drain_outbox_once()
    assert dispatched >= 1

    async with container.uow_factory() as uow:
        ring = await uow.config.get_json("alerts:undelivered")
        assert isinstance(ring, list)
        assert len(ring) >= 1


async def test_outreach_send_dispatch_clean_noop(container: ServiceContainer) -> None:
    res = await container.outreach.dispatch_approved_if_ready(limit=5)
    assert res["skipped"] is True
    assert res["queued"] == 0
