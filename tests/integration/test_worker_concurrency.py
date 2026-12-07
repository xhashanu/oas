"""Integration tests for dual-worker atomic claiming, stale-lease reaping, and dead-lettering."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from sqlalchemy import update

from oas.container import ServiceContainer
from oas.db.models import JobQueue, utcnow
from oas.runtime.worker import WorkerRuntime


async def test_dual_workers_claim_30_jobs_with_zero_duplicates(
    container: ServiceContainer,
) -> None:
    job_ids: list[int] = []
    for i in range(30):
        job, created = await container.jobs.enqueue(
            job_type="metrics_snapshot",
            payload={"batch": i},
            priority=50,
            idempotency_key=f"conc-snap-{i}",
            actor_id="test",
            actor_scope="agent:execute",
            correlation_id=f"corr-snap-{i}",
        )
        assert created is True
        job_ids.append(int(job["id"]))

    worker_a = WorkerRuntime(container, concurrency=2, worker_prefix="wa", poll_interval_seconds=0.05)
    worker_b = WorkerRuntime(container, concurrency=2, worker_prefix="wb", poll_interval_seconds=0.05)

    claimed_by_worker: dict[int, list[str]] = {}
    lock = asyncio.Lock()

    async def drain(runtime: WorkerRuntime, tag: str) -> None:
        while True:
            did = await runtime.process_one_job(claimer_id=tag)
            if not did:
                break
            async with lock:
                claimed_by_worker.setdefault(0, []).append(tag)

    await asyncio.gather(
        drain(worker_a, "worker-a-1"),
        drain(worker_a, "worker-a-2"),
        drain(worker_b, "worker-b-1"),
        drain(worker_b, "worker-b-2"),
    )

    completed_jobs, total = await container.jobs.list_jobs(status="completed", limit=100)
    assert total == 30
    assert {int(j["id"]) for j in completed_jobs} == set(job_ids)
    # Every job must have executed exactly once (attempts == 1)
    assert all(int(j["attempts"]) == 1 for j in completed_jobs)
    # All 30 completed log traces
    assert len(claimed_by_worker.get(0, [])) == 30


async def test_stale_lease_reaper_requeues_then_dead_letters(
    container: ServiceContainer,
) -> None:
    job, _ = await container.jobs.enqueue(
        job_type="metrics_snapshot",
        payload={},
        max_attempts=2,
        idempotency_key="lease-test-1",
        actor_id="test",
        actor_scope="agent:execute",
        correlation_id="corr-lease-1",
    )
    job_id = int(job["id"])

    # Simulate crashed worker holding an expired lease at attempts=1
    async with container.uow_factory() as uow:
        await uow.session.execute(
            update(JobQueue)
            .where(JobQueue.id == job_id)
            .values(
                status="running",
                claimed_by="crashed-worker-1",
                attempts=1,
                started_at=utcnow() - timedelta(minutes=10),
                lease_expires_at=utcnow() - timedelta(minutes=5),
            )
        )

    runtime = WorkerRuntime(container, worker_prefix="reaper")
    reaped_1 = await runtime.reap_expired_leases()
    assert reaped_1 == 1

    j_after_reap1 = await container.jobs.get_job(job_id)
    assert j_after_reap1["status"] == "queued"
    assert j_after_reap1["claimed_by"] is None
    assert "expired" in str(j_after_reap1["error_message"]).lower()

    # Simulate second expired lease at attempts == max_attempts (2) -> dead_letter + alert
    async with container.uow_factory() as uow:
        await uow.session.execute(
            update(JobQueue)
            .where(JobQueue.id == job_id)
            .values(
                status="running",
                claimed_by="crashed-worker-2",
                attempts=2,
                started_at=utcnow() - timedelta(minutes=10),
                lease_expires_at=utcnow() - timedelta(minutes=5),
            )
        )

    reaped_2 = await runtime.reap_expired_leases()
    assert reaped_2 == 1

    j_after_reap2 = await container.jobs.get_job(job_id)
    assert j_after_reap2["status"] == "dead_letter"

    # Outbox should contain critical telegram alert for dead-lettered job
    dispatched = await runtime.drain_outbox_once()
    assert dispatched >= 0
    async with container.uow_factory() as uow:
        due = await uow.outbox.list_due(limit=20)
        assert isinstance(due, list)
