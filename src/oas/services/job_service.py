"""Job queue service supporting idempotent enqueue, logs, retry, and safe cancellation."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from oas.db.uow import UoWFactory
from oas.domain.enums import DraftStatus
from oas.domain.errors import ConflictError, NotFoundError


class JobService:
    """Enqueue, inspect, retry, and cancel background jobs."""

    def __init__(self, uow_factory: UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def enqueue(
        self,
        *,
        job_type: str,
        payload: dict[str, Any],
        priority: int = 50,
        scheduled_at: datetime | None = None,
        max_attempts: int = 3,
        idempotency_key: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> tuple[dict[str, Any], bool]:
        async with self._uow_factory() as uow:
            job, created = await uow.jobs.enqueue(
                job_type=job_type,
                payload_json=json.dumps(payload, default=str),
                priority=priority,
                scheduled_at=scheduled_at,
                max_attempts=max_attempts,
                idempotency_key=idempotency_key,
            )
            if created:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="job.enqueued",
                    entity_type="job_queue",
                    entity_id=job["id"],
                    after={"job_type": job_type, "idempotency_key": idempotency_key},
                )
                await uow.outbox.emit("ws.broadcast", {"type": "job.updated", "payload": job})
        return job, created

    async def list_jobs(
        self, *, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.jobs.list_filtered(status=status, limit=limit, offset=offset)

    async def get_job(self, job_id: int) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            job = await uow.jobs.get_by_id(job_id)
            if job is None:
                raise NotFoundError(f"Job #{job_id} not found")
            logs = await uow.jobs.get_logs(job_id)
        return {**job, "logs": logs}

    async def get_logs(self, job_id: int) -> list[dict[str, Any]]:
        async with self._uow_factory() as uow:
            job = await uow.jobs.get_by_id(job_id)
            if job is None:
                raise NotFoundError(f"Job #{job_id} not found")
            return await uow.jobs.get_logs(job_id)

    async def retry_job(
        self,
        job_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            existing = await uow.jobs.get_by_id(job_id)
            if existing is None:
                raise NotFoundError(f"Job #{job_id} not found")
            updated = await uow.jobs.retry_failed(job_id)
            if updated is None:
                raise ConflictError(f"Job #{job_id} is '{existing['status']}' and cannot be retried")
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="job.retried",
                entity_type="job_queue",
                entity_id=job_id,
                before={"status": existing["status"]},
                after={"status": "queued"},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "job.updated", "payload": updated})
        return updated

    async def cancel_job(
        self,
        job_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Cancel a queued job and revert queued_send drafts back to approved."""
        async with self._uow_factory() as uow:
            existing = await uow.jobs.get_by_id(job_id)
            if existing is None:
                raise NotFoundError(f"Job #{job_id} not found")
            cancelled = await uow.jobs.cancel_queued(job_id)
            if cancelled is None:
                raise ConflictError(f"Job #{job_id} is '{existing['status']}' and cannot be cancelled")

            if cancelled["job_type"] == "send_email":
                try:
                    payload = json.loads(cancelled["payload_json"])
                    draft_id = payload.get("draft_id")
                    if isinstance(draft_id, int):
                        await uow.drafts.transition_status(
                            draft_id,
                            expected_status=DraftStatus.QUEUED_SEND.value,
                            new_status=DraftStatus.APPROVED.value,
                        )
                except ValueError:
                    pass

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="job.cancelled",
                entity_type="job_queue",
                entity_id=job_id,
                before={"status": existing["status"]},
                after={"status": "cancelled"},
            )
            await uow.outbox.emit("ws.broadcast", {"type": "job.updated", "payload": cancelled})
        return cancelled
