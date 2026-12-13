"""Repositories for atomic worker job claiming, lease management, logs, and heartbeats."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text, update

from oas.db.models import JobLog, JobQueue, WorkerHeartbeat, utcnow
from oas.db.repositories.base import BaseRepository


class JobRepository(BaseRepository):
    """Concurrency-safe job queue operations for SQLite and PostgreSQL."""

    async def get_by_id(self, job_id: int) -> dict[str, Any] | None:
        row = await self.session.get(JobQueue, job_id)
        return self._model_to_dict(row) if row is not None else None

    async def get_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        stmt = select(JobQueue).where(JobQueue.idempotency_key == key)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def cas_update_result_json(
        self,
        job_id: int,
        *,
        expected_result_json: str,
        new_result_json: str,
    ) -> bool:
        """Atomically swap job_queue.result_json via compare-and-set to prevent concurrent approvals."""
        stmt = (
            update(JobQueue)
            .where(
                JobQueue.id == job_id,
                JobQueue.status == "completed",
                JobQueue.result_json == expected_result_json,
            )
            .values(result_json=new_result_json)
            .returning(JobQueue.id)
        )
        row_id = (await self.session.execute(stmt)).scalar_one_or_none()
        return row_id is not None

    async def enqueue(
        self,
        *,
        job_type: str,
        payload_json: str,
        priority: int = 50,
        scheduled_at: datetime | None = None,
        max_attempts: int = 3,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Enqueue a job idempotently; returns (job_dict, created)."""
        if idempotency_key:
            existing = await self.get_by_idempotency_key(idempotency_key)
            if existing is not None:
                return existing, False

        job = JobQueue(
            job_type=job_type,
            idempotency_key=idempotency_key,
            payload_json=payload_json,
            priority=priority,
            scheduled_at=scheduled_at or utcnow(),
            max_attempts=max_attempts,
            status="queued",
        )
        self.session.add(job)
        await self.session.flush()
        return self._model_to_dict(job), True

    async def get_latest_scheduled_at(self, job_type: str) -> datetime | None:
        """Return latest scheduled_at among queued/running jobs of a given type."""
        stmt = select(func.max(JobQueue.scheduled_at)).where(
            JobQueue.job_type == job_type,
            JobQueue.status.in_(["queued", "running"]),
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_latest_scheduled_at_by_account(
        self, job_type: str = "send_email"
    ) -> dict[int, datetime]:
        """Return latest scheduled_at per account_id for queued/running send jobs."""
        import json

        stmt = select(JobQueue.payload_json, JobQueue.scheduled_at).where(
            JobQueue.job_type == job_type,
            JobQueue.status.in_(["queued", "running"]),
        )
        rows = (await self.session.execute(stmt)).all()
        latest: dict[int, datetime] = {}
        for payload_json, sched_at in rows:
            if sched_at is None:
                continue
            try:
                payload = json.loads(payload_json)
            except ValueError:
                continue
            raw_aid = payload.get("account_id")
            if raw_aid is None:
                continue
            aid = int(raw_aid)
            prev = latest.get(aid)
            if prev is None or sched_at > prev:
                latest[aid] = sched_at
        return latest

    async def claim_next_job(
        self, *, worker_id: str, lease_seconds: int = 120
    ) -> dict[str, Any] | None:
        """Atomically claim the highest-priority due job with zero double-execution risk."""
        now = utcnow()
        lease_until = now + timedelta(seconds=lease_seconds)
        bind = self.session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else "sqlite"

        if dialect_name == "postgresql":
            stmt = text(
                """
                WITH candidate AS (
                    SELECT id
                    FROM job_queue
                    WHERE status = 'queued' AND scheduled_at <= :now
                    ORDER BY priority DESC, scheduled_at ASC, id ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE job_queue
                SET status = 'running',
                    claimed_by = :worker_id,
                    attempts = attempts + 1,
                    started_at = :now,
                    lease_expires_at = :lease_until
                FROM candidate
                WHERE job_queue.id = candidate.id
                RETURNING job_queue.*
                """
            )
            res = await self.session.execute(
                stmt, {"worker_id": worker_id, "now": now, "lease_until": lease_until}
            )
            row = res.mappings().first()
            return dict(row) if row is not None else None

        for _ in range(5):
            cand_stmt = (
                select(JobQueue.id)
                .where(JobQueue.status == "queued", JobQueue.scheduled_at <= now)
                .order_by(JobQueue.priority.desc(), JobQueue.scheduled_at.asc(), JobQueue.id.asc())
                .limit(1)
            )
            candidate_id = (await self.session.execute(cand_stmt)).scalar_one_or_none()
            if candidate_id is None:
                return None

            upd = (
                update(JobQueue)
                .where(JobQueue.id == candidate_id, JobQueue.status == "queued")
                .values(
                    status="running",
                    claimed_by=worker_id,
                    attempts=JobQueue.attempts + 1,
                    started_at=now,
                    lease_expires_at=lease_until,
                )
                .returning(JobQueue)
            )
            row_model = (await self.session.execute(upd)).scalar_one_or_none()
            if row_model is not None:
                return self._model_to_dict(row_model)
        return None

    async def extend_lease(self, job_id: int, worker_id: str, lease_seconds: int = 120) -> bool:
        lease_until = utcnow() + timedelta(seconds=lease_seconds)
        stmt = (
            update(JobQueue)
            .where(
                JobQueue.id == job_id,
                JobQueue.status == "running",
                JobQueue.claimed_by == worker_id,
            )
            .values(lease_expires_at=lease_until)
        )
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def complete_job(self, job_id: int, result_json: str) -> dict[str, Any] | None:
        stmt = (
            update(JobQueue)
            .where(JobQueue.id == job_id)
            .values(
                status="completed",
                completed_at=utcnow(),
                lease_expires_at=None,
                result_json=result_json,
                error_message=None,
            )
            .returning(JobQueue)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def fail_or_requeue_job(
        self,
        job_id: int,
        *,
        error_message: str,
        retry_delay_seconds: int | None,
    ) -> dict[str, Any] | None:
        """Requeue with backoff when retry_delay_seconds is provided, else mark failed/dead_letter."""
        job = await self.session.get(JobQueue, job_id)
        if job is None:
            return None

        now = utcnow()
        if retry_delay_seconds is not None and job.attempts < job.max_attempts:
            new_status = "queued"
            next_sched = now + timedelta(seconds=retry_delay_seconds)
            completed = None
        else:
            new_status = "dead_letter" if job.attempts >= job.max_attempts else "failed"
            next_sched = job.scheduled_at
            completed = now

        stmt = (
            update(JobQueue)
            .where(JobQueue.id == job_id)
            .values(
                status=new_status,
                scheduled_at=next_sched,
                completed_at=completed,
                lease_expires_at=None,
                claimed_by=None,
                error_message=error_message[:2000],
            )
            .returning(JobQueue)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def reschedule_without_penalty(
        self,
        job_id: int,
        *,
        scheduled_at: datetime,
        reason: str,
    ) -> dict[str, Any] | None:
        """Requeue a deferred job (e.g. quiet hours) without burning retry attempts."""
        job = await self.session.get(JobQueue, job_id)
        if job is None:
            return None
        next_attempts = max(0, int(job.attempts) - 1)
        stmt = (
            update(JobQueue)
            .where(JobQueue.id == job_id)
            .values(
                status="queued",
                attempts=next_attempts,
                scheduled_at=scheduled_at,
                completed_at=None,
                lease_expires_at=None,
                claimed_by=None,
                error_message=reason[:2000],
            )
            .returning(JobQueue)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def wake_deferred_jobs(self, job_type: str) -> int:
        """Reset scheduled_at to now for deferred queued jobs so workers claim them immediately."""
        now = utcnow()
        stmt = (
            update(JobQueue)
            .where(
                JobQueue.job_type == job_type,
                JobQueue.status == "queued",
                JobQueue.scheduled_at > now,
            )
            .values(scheduled_at=now)
        )
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    async def find_expired_running_jobs(self) -> list[dict[str, Any]]:
        now = utcnow()
        stmt = select(JobQueue).where(
            JobQueue.status == "running",
            JobQueue.lease_expires_at.is_not(None),
            JobQueue.lease_expires_at < now,
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def list_filtered(
        self,
        *,
        status: str | None = None,
        job_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if status and status != "all":
            filters.append(JobQueue.status == status)
        if job_type and job_type != "all":
            filters.append(JobQueue.job_type == job_type)
        stmt = (
            select(JobQueue)
            .where(*filters)
            .order_by(JobQueue.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(JobQueue.id)).where(*filters)
        rows = (await self.session.execute(stmt)).scalars().all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        return [self._model_to_dict(r) for r in rows], total

    async def count_by_status(self) -> dict[str, int]:
        stmt = select(JobQueue.status, func.count(JobQueue.id)).group_by(JobQueue.status)
        rows = (await self.session.execute(stmt)).all()
        return {str(status): int(cnt) for status, cnt in rows}

    async def cancel_queued(self, job_id: int) -> dict[str, Any] | None:
        stmt = (
            update(JobQueue)
            .where(JobQueue.id == job_id, JobQueue.status == "queued")
            .values(status="cancelled", completed_at=utcnow())
            .returning(JobQueue)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def retry_failed(self, job_id: int) -> dict[str, Any] | None:
        stmt = (
            update(JobQueue)
            .where(JobQueue.id == job_id, JobQueue.status.in_(["failed", "dead_letter", "cancelled"]))
            .values(
                status="queued",
                attempts=0,
                scheduled_at=utcnow(),
                completed_at=None,
                lease_expires_at=None,
                claimed_by=None,
                error_message=None,
            )
            .returning(JobQueue)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def cancel_terminal_error_job(
        self, job_id: int, *, result_json: str
    ) -> dict[str, Any] | None:
        """Archive a failed or dead_letter job as cancelled while preserving result metadata."""
        stmt = (
            update(JobQueue)
            .where(JobQueue.id == job_id, JobQueue.status.in_(["failed", "dead_letter"]))
            .values(
                status="cancelled",
                completed_at=utcnow(),
                lease_expires_at=None,
                claimed_by=None,
                result_json=result_json,
            )
            .returning(JobQueue)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def cancel_queued_send_jobs_for_drafts(self, draft_ids: list[int]) -> int:
        """Cancel queued send_email jobs whose payload references any cancelled draft_id."""
        if not draft_ids:
            return 0
        stmt = select(JobQueue).where(
            JobQueue.job_type == "send_email",
            JobQueue.status == "queued",
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        target_set = set(draft_ids)
        cancelled = 0
        import json

        for job in rows:
            try:
                payload = json.loads(job.payload_json)
            except ValueError:
                continue
            if payload.get("draft_id") in target_set:
                job.status = "cancelled"
                job.completed_at = utcnow()
                cancelled += 1
        if cancelled:
            await self.session.flush()
        return cancelled

    async def has_running_send_job_for_account(self, account_id: int) -> bool:
        import json

        stmt = select(JobQueue).where(
            JobQueue.job_type == "send_email",
            JobQueue.status == "running",
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        for job in rows:
            try:
                payload = json.loads(job.payload_json)
            except ValueError:
                continue
            if payload.get("account_id") == account_id:
                return True
        return False

    async def has_active_send_job_for_draft(
        self,
        draft_id: int,
        *,
        statuses: tuple[str, ...] = ("queued", "running"),
    ) -> bool:
        import json

        stmt = select(JobQueue).where(
            JobQueue.job_type == "send_email",
            JobQueue.status.in_(list(statuses)),
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        for job in rows:
            try:
                payload = json.loads(job.payload_json)
            except ValueError:
                continue
            if isinstance(payload, dict) and payload.get("draft_id") == draft_id:
                return True
        return False

    async def cancel_queued_send_jobs_for_account(self, account_id: int) -> list[int]:
        """Cancel queued send_email jobs targeting account_id and return affected draft IDs."""
        import json

        stmt = select(JobQueue).where(
            JobQueue.job_type == "send_email",
            JobQueue.status == "queued",
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        affected_drafts: list[int] = []
        for job in rows:
            try:
                payload = json.loads(job.payload_json)
            except ValueError:
                continue
            if payload.get("account_id") == account_id:
                job.status = "cancelled"
                job.completed_at = utcnow()
                did = payload.get("draft_id")
                if isinstance(did, int):
                    affected_drafts.append(did)
        if affected_drafts:
            await self.session.flush()
        return affected_drafts

    async def cancel_queued_for_domain_entities(
        self,
        *,
        draft_ids: list[int] | None = None,
        action_ids: list[int] | None = None,
    ) -> int:
        """Cancel queued send_email and backlink_* jobs referencing any cancelled draft or action ID."""
        d_set = {int(x) for x in (draft_ids or [])}
        a_set = {int(x) for x in (action_ids or [])}
        if not d_set and not a_set:
            return 0
        import json

        stmt = select(JobQueue).where(JobQueue.status == "queued")
        rows = (await self.session.execute(stmt)).scalars().all()
        now = utcnow()
        cancelled = 0
        for job in rows:
            try:
                payload = json.loads(job.payload_json)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            did = payload.get("draft_id")
            aid = payload.get("action_id")
            if (d_set and isinstance(did, int) and did in d_set) or (
                a_set and isinstance(aid, int) and aid in a_set
            ):
                job.status = "cancelled"
                job.completed_at = now
                cancelled += 1
        if cancelled:
            await self.session.flush()
        return cancelled

    async def add_log(
        self,
        *,
        job_id: int,
        level: str,
        message: str,
        meta_json: str | None = None,
    ) -> dict[str, Any]:
        log = JobLog(job_id=job_id, level=level, message=message, meta_json=meta_json)
        self.session.add(log)
        await self.session.flush()
        return {col.name: getattr(log, col.name) for col in JobLog.__table__.columns}

    async def get_logs(self, job_id: int, limit: int = 200) -> list[dict[str, Any]]:
        stmt = (
            select(JobLog)
            .where(JobLog.job_id == job_id)
            .order_by(JobLog.id.asc())
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [{col.name: getattr(r, col.name) for col in JobLog.__table__.columns} for r in rows]

    @staticmethod
    def _model_to_dict(model: JobQueue) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in JobQueue.__table__.columns}


class WorkerHeartbeatRepository(BaseRepository):
    """Track active worker processes across hosts/containers."""

    async def upsert_heartbeat(self, *, worker_id: str, hostname: str, pid: int, concurrency: int) -> None:
        now = utcnow()
        existing = await self.session.get(WorkerHeartbeat, worker_id)
        if existing is None:
            self.session.add(
                WorkerHeartbeat(
                    worker_id=worker_id,
                    hostname=hostname,
                    pid=pid,
                    concurrency=concurrency,
                    started_at=now,
                    last_seen_at=now,
                )
            )
        else:
            existing.last_seen_at = now
            existing.hostname = hostname
            existing.pid = pid
            existing.concurrency = concurrency
        await self.session.flush()

    async def list_active(self, stale_after_seconds: int = 90) -> list[dict[str, Any]]:
        cutoff = utcnow() - timedelta(seconds=stale_after_seconds)
        stmt = select(WorkerHeartbeat).where(WorkerHeartbeat.last_seen_at >= cutoff)
        rows = (await self.session.execute(stmt)).scalars().all()
        return [
            {col.name: getattr(r, col.name) for col in WorkerHeartbeat.__table__.columns}
            for r in rows
        ]
