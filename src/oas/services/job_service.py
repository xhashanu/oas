"""Job queue service supporting idempotent enqueue, logs, retry, and safe cancellation."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any

from oas.db.models import utcnow
from oas.db.uow import AsyncUnitOfWork, UoWFactory
from oas.domain.enums import (
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    DraftStatus,
    ProspectStatus,
    SuppressionEntryType,
    SuppressionReason,
)
from oas.domain.errors import ConflictError, NotFoundError

_GH_REPO_URL_RE = re.compile(
    r"https?://(?:api\.github\.com/repos|github\.com)/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
)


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

    async def reconcile_errors(
        self,
        *,
        dry_run: bool = False,
        include_all_failed_jobs: bool = True,
        acknowledge_tasks: bool = True,
        actor_id: str = "system",
        actor_scope: str = "ops",
        correlation_id: str = "reconcile-errors",
    ) -> dict[str, Any]:
        """Reconcile failed/dead-letter jobs, split-brain drafts, blocked GitHub actions, and failed tasks."""
        reconciled_jobs: list[dict[str, Any]] = []
        cancelled_job_ids: list[int] = []
        reconciled_draft_ids: list[int] = []
        reconciled_backlink_ids: list[int] = []
        added_cooldown_funnels: list[str] = []
        ack_task_ids: list[int] = []
        closed_cycle_ids: list[int] = []
        need_github_cooldown = False

        async with self._uow_factory() as uow:
            failed_jobs, _ = await uow.jobs.list_filtered(status="failed", limit=500)
            dead_jobs, _ = await uow.jobs.list_filtered(status="dead_letter", limit=500)
            error_jobs = [*failed_jobs, *dead_jobs]

            for job in error_jobs:
                job_id = int(job["id"])
                job_type = str(job.get("job_type") or "")
                err = str(job.get("error_message") or job.get("last_error") or "")
                payload = _safe_json_dict(job.get("payload_json"))
                reason: str | None = None

                if job_type == "send_email":
                    did = payload.get("draft_id")
                    if isinstance(did, int):
                        reason = await self._reconcile_send_email_job(
                            uow,
                            job_id=job_id,
                            draft_id=did,
                            err=err,
                            include_all_failed=include_all_failed_jobs,
                            dry_run=dry_run,
                            reconciled_draft_ids=reconciled_draft_ids,
                        )
                    elif include_all_failed_jobs:
                        reason = "cleared_failed_send_job"

                elif job_type == "backlink_execute_action":
                    aid = payload.get("action_id")
                    reason, gh_blocked = await self._reconcile_backlink_job(
                        uow,
                        job_id=job_id,
                        action_id=aid if isinstance(aid, int) else None,
                        err=err,
                        include_all_failed=include_all_failed_jobs,
                        dry_run=dry_run,
                        reconciled_backlink_ids=reconciled_backlink_ids,
                    )
                    if gh_blocked:
                        need_github_cooldown = True

                elif include_all_failed_jobs:
                    reason = "cleared_terminal_error"

                if reason is not None:
                    reconciled_jobs.append(
                        {
                            "job_id": job_id,
                            "job_type": job_type,
                            "previous_status": str(job.get("status") or ""),
                            "reason": reason,
                        }
                    )
                    cancelled_job_ids.append(job_id)
                    if not dry_run:
                        result_meta = json.dumps(
                            {
                                "reconciled": True,
                                "reconciled_by": actor_id,
                                "reconciled_reason": reason,
                                "previous_status": job.get("status"),
                                "previous_error": err[:300],
                            }
                        )
                        updated_job = await uow.jobs.cancel_terminal_error_job(
                            job_id, result_json=result_meta
                        )
                        if updated_job is not None:
                            await uow.outbox.emit(
                                "ws.broadcast", {"type": "job.updated", "payload": updated_job}
                            )

            await self._reconcile_orphaned_queued_drafts(
                uow, dry_run=dry_run, reconciled_draft_ids=reconciled_draft_ids
            )

            if need_github_cooldown:
                added = await self._ensure_github_awesome_cooldown(uow, dry_run=dry_run)
                if added:
                    added_cooldown_funnels.append(BacklinkFunnel.GITHUB_AWESOME.value)

            if acknowledge_tasks:
                if dry_run:
                    failed_tasks = await uow.agents.list_tasks(status="failed", limit=500)
                    ack_task_ids = [int(t["id"]) for t in failed_tasks]
                else:
                    ack_task_ids = await uow.agents.acknowledge_failed_tasks()
                    closed_cycle_ids = await uow.agents.finalize_orphaned_cycles_for_failed_tasks()

            summary_payload = {
                "dry_run": dry_run,
                "reconciled_jobs": reconciled_jobs,
                "cancelled_job_ids": cancelled_job_ids,
                "reconciled_draft_ids": sorted(set(reconciled_draft_ids)),
                "reconciled_backlink_ids": sorted(set(reconciled_backlink_ids)),
                "added_cooldown_funnels": added_cooldown_funnels,
                "acknowledged_task_ids": ack_task_ids,
                "closed_cycle_ids": closed_cycle_ids,
                "summary": {
                    "jobs_cleared": len(cancelled_job_ids),
                    "drafts_reconciled": len(set(reconciled_draft_ids)),
                    "backlinks_reconciled": len(set(reconciled_backlink_ids)),
                    "tasks_acknowledged": len(ack_task_ids),
                    "cycles_closed": len(closed_cycle_ids),
                },
            }

            if dry_run:
                await uow.rollback()
            elif (
                cancelled_job_ids
                or reconciled_draft_ids
                or reconciled_backlink_ids
                or ack_task_ids
                or closed_cycle_ids
            ):
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="ops.reconcile_errors",
                    entity_type="job_queue",
                    entity_id="reconcile",
                    after=summary_payload["summary"],
                )
                await uow.outbox.emit(
                    "ws.broadcast",
                    {"type": "jobs.reconciled", "payload": summary_payload["summary"]},
                )

        return summary_payload

    async def _reconcile_send_email_job(
        self,
        uow: AsyncUnitOfWork,
        *,
        job_id: int,
        draft_id: int,
        err: str,
        include_all_failed: bool,
        dry_run: bool,
        reconciled_draft_ids: list[int],
    ) -> str | None:
        email_row = await uow.outreach.get_by_draft_id(draft_id)
        draft = await uow.drafts.get_by_id(draft_id)
        has_conflict_err = "non-retryable emails_sent row" in err

        if email_row is not None:
            es_status = str(email_row.get("status") or "")
            if es_status == "sent":
                if draft is not None and draft["status"] in {
                    DraftStatus.APPROVED.value,
                    DraftStatus.QUEUED_SEND.value,
                }:
                    reconciled_draft_ids.append(draft_id)
                    if not dry_run:
                        await uow.drafts.transition_status(
                            draft_id,
                            expected_status=str(draft["status"]),
                            new_status=DraftStatus.SENT.value,
                        )
                        prospect = await uow.prospects.get_by_id(int(draft["prospect_id"]))
                        if prospect is not None and prospect["status"] in {
                            ProspectStatus.DISCOVERED.value,
                            ProspectStatus.NEEDS_REVIEW.value,
                            ProspectStatus.QUALIFIED.value,
                            ProspectStatus.DRAFTED.value,
                        }:
                            await uow.prospects.update_fields(
                                int(prospect["id"]), status=ProspectStatus.CONTACTED.value
                            )
                return "email_already_sent"

            if es_status in {"bounced_hard", "bounced_soft"}:
                if draft is not None and draft["status"] in {
                    DraftStatus.APPROVED.value,
                    DraftStatus.QUEUED_SEND.value,
                    DraftStatus.SENT.value,
                }:
                    reconciled_draft_ids.append(draft_id)
                    if not dry_run:
                        await uow.drafts.transition_status(
                            draft_id,
                            expected_status=str(draft["status"]),
                            new_status=DraftStatus.FAILED.value,
                        )
                        if es_status == "bounced_hard":
                            await uow.prospects.update_fields(
                                int(draft["prospect_id"]),
                                status=ProspectStatus.SUPPRESSED.value,
                            )
                            recipient = str(email_row.get("to_email") or "").strip().lower()
                            if recipient:
                                await uow.suppression.upsert_entry(
                                    entry_type=SuppressionEntryType.EMAIL.value,
                                    value=recipient,
                                    reason=SuppressionReason.HARD_BOUNCE.value,
                                    source_ref=f"reconcile:job:{job_id}",
                                )
                return f"email_{es_status}"

            if es_status == "sending":
                reconciled_draft_ids.append(draft_id)
                if not dry_run:
                    await uow.outreach.mark_failed(
                        int(email_row["id"]),
                        f"Reconciled stale sending lock from job #{job_id}: {err[:220]}",
                    )
                    if draft is not None and draft["status"] == DraftStatus.QUEUED_SEND.value:
                        await uow.drafts.transition_status(
                            draft_id,
                            expected_status=DraftStatus.QUEUED_SEND.value,
                            new_status=DraftStatus.FAILED.value,
                        )
                return "stale_sending_recovered"

        if not (has_conflict_err or include_all_failed):
            return None

        if draft is not None and draft["status"] == DraftStatus.QUEUED_SEND.value:
            has_active = await uow.jobs.has_active_send_job_for_draft(draft_id)
            if not has_active:
                reconciled_draft_ids.append(draft_id)
                if not dry_run:
                    target_status = (
                        DraftStatus.FAILED.value
                        if email_row is not None and email_row.get("status") == "failed"
                        else DraftStatus.APPROVED.value
                    )
                    await uow.drafts.transition_status(
                        draft_id,
                        expected_status=DraftStatus.QUEUED_SEND.value,
                        new_status=target_status,
                    )
        return "reconciled_failed_send_job"

    async def _reconcile_backlink_job(
        self,
        uow: AsyncUnitOfWork,
        *,
        job_id: int,
        action_id: int | None,
        err: str,
        include_all_failed: bool,
        dry_run: bool,
        reconciled_backlink_ids: list[int],
    ) -> tuple[str | None, bool]:
        lower_err = err.lower()
        is_gh_403 = (
            "403" in err
            or "github_fork_" in lower_err
            or "github_api_forbidden" in lower_err
            or "forking is disabled" in lower_err
        )
        is_terminal_block = (
            "404" in err
            or "github_repo_not_found" in lower_err
            or "github_repo_archived" in lower_err
            or "robots" in lower_err
        )
        action = await uow.backlinks.get_by_id(action_id) if action_id is not None else None
        action_payload = _safe_json_dict(action.get("payload_json")) if action else {}
        is_gh_action = (
            action is not None
            and (
                str(action.get("funnel") or "") == BacklinkFunnel.GITHUB_AWESOME.value
                or str(action.get("action_type") or "") == BacklinkActionType.GITHUB_PR.value
            )
        )

        if is_gh_403 and (is_gh_action or action is None):
            if action is not None and action_id is not None:
                handoff_url, _instructions = _build_github_manual_handoff(action, err)
                if str(action.get("status") or "") in {
                    BacklinkActionStatus.APPROVED.value,
                    BacklinkActionStatus.FAILED.value,
                }:
                    reconciled_backlink_ids.append(action_id)
                    if not dry_run:
                        updated_payload = {
                            **action_payload,
                            "manual_edit_url": handoff_url,
                            "fork_error": err[:300] or "GitHub /forks returned 403 Forbidden",
                        }
                        await uow.backlinks.update_fields(
                            action_id,
                            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                            needs_human_reason="github_fork_forbidden",
                            last_paused_url=handoff_url,
                            payload_json=json.dumps(updated_payload),
                        )
                        await uow.backlinks.append_log(
                            action_id,
                            {
                                "step": "reconcile",
                                "job_id": job_id,
                                "status": "needs_human_action",
                                "detail": "Job moved GitHub PR action to needs_human_action (403 Forbidden)",
                            },
                        )
            return "github_fork_403_handoff", True

        if is_terminal_block:
            if action is not None and action_id is not None:
                if str(action.get("status") or "") not in {
                    BacklinkActionStatus.VERIFIED_LIVE.value,
                    BacklinkActionStatus.SUBMITTED.value,
                    BacklinkActionStatus.REJECTED.value,
                }:
                    reconciled_backlink_ids.append(action_id)
                    if not dry_run:
                        updated_payload = {
                            **action_payload,
                            "terminal_error": err[:300] or "Target blocked or unavailable",
                        }
                        await uow.backlinks.update_fields(
                            action_id,
                            status=BacklinkActionStatus.REJECTED.value,
                            needs_human_reason="terminal_target_blocked",
                            last_paused_url=None,
                            payload_json=json.dumps(updated_payload),
                        )
                        await uow.backlinks.append_log(
                            action_id,
                            {
                                "step": "reconcile",
                                "job_id": job_id,
                                "status": "rejected",
                                "detail": "Rejected blocked or unavailable target",
                            },
                        )
            return "terminal_target_blocked", False

        if not include_all_failed:
            return None, False

        if action is not None and action_id is not None:
            if str(action.get("status") or "") == BacklinkActionStatus.APPROVED.value:
                reconciled_backlink_ids.append(action_id)
                if not dry_run:
                    updated_payload = {
                        **action_payload,
                        "reconciled_error": err[:300] or f"Failed in job #{job_id}",
                    }
                    await uow.backlinks.update_fields(
                        action_id,
                        status=BacklinkActionStatus.FAILED.value,
                        needs_human_reason="reconciled_failed_job",
                        payload_json=json.dumps(updated_payload),
                    )
                    await uow.backlinks.append_log(
                        action_id,
                        {
                            "step": "reconcile",
                            "job_id": job_id,
                            "status": "failed",
                            "detail": "Marked stuck approved action as failed",
                        },
                    )
        return "cleared_failed_backlink_job", False

    async def _reconcile_orphaned_queued_drafts(
        self,
        uow: AsyncUnitOfWork,
        *,
        dry_run: bool,
        reconciled_draft_ids: list[int],
    ) -> None:
        queued_drafts, _ = await uow.drafts.list_filtered(
            status=DraftStatus.QUEUED_SEND.value, active_only=True, limit=500
        )
        for draft in queued_drafts:
            did = int(draft["id"])
            if await uow.jobs.has_active_send_job_for_draft(did):
                continue
            email_row = await uow.outreach.get_by_draft_id(did)
            reconciled_draft_ids.append(did)
            if dry_run:
                continue
            if email_row is not None and email_row.get("status") == "sent":
                await uow.drafts.transition_status(
                    did,
                    expected_status=DraftStatus.QUEUED_SEND.value,
                    new_status=DraftStatus.SENT.value,
                )
            elif email_row is not None and email_row.get("status") in {"bounced_hard", "bounced_soft"}:
                await uow.drafts.transition_status(
                    did,
                    expected_status=DraftStatus.QUEUED_SEND.value,
                    new_status=DraftStatus.FAILED.value,
                )
            elif email_row is not None and email_row.get("status") == "sending":
                await uow.outreach.mark_failed(
                    int(email_row["id"]),
                    "Reconciled orphaned sending lock without an active send_email job",
                )
                await uow.drafts.transition_status(
                    did,
                    expected_status=DraftStatus.QUEUED_SEND.value,
                    new_status=DraftStatus.FAILED.value,
                )
            else:
                next_status = (
                    DraftStatus.FAILED.value
                    if email_row is not None and email_row.get("status") == "failed"
                    else DraftStatus.APPROVED.value
                )
                await uow.drafts.transition_status(
                    did,
                    expected_status=DraftStatus.QUEUED_SEND.value,
                    new_status=next_status,
                )

    async def _ensure_github_awesome_cooldown(
        self, uow: AsyncUnitOfWork, *, dry_run: bool
    ) -> bool:
        existing = await uow.agents.list_context_entries(categories=["funnel_cooldown"], limit=25)
        for entry in existing:
            meta = _safe_json_dict(entry.get("payload_json"))
            if meta.get("funnel") == BacklinkFunnel.GITHUB_AWESOME.value:
                return False
        if dry_run:
            return True
        await uow.agents.add_context_entry(
            author_agent_slug="forge",
            category="funnel_cooldown",
            summary_text=(
                "GitHub fork API returned 403 Forbidden; pause automated github_awesome PR dispatch for 24h "
                "and complete queued actions via manual GitHub PR handoff."
            ),
            payload_json=json.dumps(
                {
                    "funnel": BacklinkFunnel.GITHUB_AWESOME.value,
                    "reason": "github_fork_403_reconciled",
                    "cooldown_hours": 24,
                }
            ),
            importance=9,
            expires_at=utcnow() + timedelta(hours=24),
        )
        return True

    async def reconcile_failed_tasks(
        self,
        *,
        dry_run: bool = False,
        task_ids: list[int] | None = None,
        actor_id: str = "system",
        actor_scope: str = "ops",
        correlation_id: str = "reconcile-tasks",
    ) -> dict[str, Any]:
        """Acknowledge failed AgentTask rows as resolved_failed and close orphaned cycles."""
        async with self._uow_factory() as uow:
            if dry_run:
                failed_tasks = await uow.agents.list_tasks(status="failed", limit=500)
                if task_ids is not None:
                    id_set = set(task_ids)
                    ack_ids = [int(t["id"]) for t in failed_tasks if int(t["id"]) in id_set]
                else:
                    ack_ids = [int(t["id"]) for t in failed_tasks]
                closed_cycle_ids: list[int] = []
                await uow.rollback()
            else:
                ack_ids = await uow.agents.acknowledge_failed_tasks(task_ids=task_ids)
                closed_cycle_ids = await uow.agents.finalize_orphaned_cycles_for_failed_tasks()
                if ack_ids or closed_cycle_ids:
                    await uow.audit.record(
                        correlation_id=correlation_id,
                        actor_id=actor_id,
                        actor_scope=actor_scope,
                        action="agent.tasks.reconciled",
                        entity_type="agent_task",
                        entity_id="reconcile",
                        after={
                            "acknowledged_task_ids": ack_ids,
                            "closed_cycle_ids": closed_cycle_ids,
                        },
                    )
                    await uow.outbox.emit(
                        "ws.broadcast",
                        {
                            "type": "agent.tasks.reconciled",
                            "payload": {
                                "acknowledged_task_ids": ack_ids,
                                "closed_cycle_ids": closed_cycle_ids,
                            },
                        },
                    )
        return {
            "dry_run": dry_run,
            "acknowledged_task_ids": ack_ids,
            "closed_cycle_ids": closed_cycle_ids,
            "summary": {
                "tasks_acknowledged": len(ack_ids),
                "cycles_closed": len(closed_cycle_ids),
            },
        }


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _build_github_manual_handoff(action: dict[str, Any], err: str) -> tuple[str | None, str]:
    target_url = str(action.get("target_url") or "")
    payload = _safe_json_dict(action.get("payload_json"))
    match = _GH_REPO_URL_RE.search(target_url) or _GH_REPO_URL_RE.search(err)
    repo_slug = match.group(1).removesuffix(".git") if match else None
    handoff_url = action.get("last_paused_url") or payload.get("manual_edit_url")
    if not isinstance(handoff_url, str) or not handoff_url:
        if repo_slug:
            branch = str(payload.get("default_branch") or "main")
            file_path = str(
                payload.get("file_path") or payload.get("target_file_path") or "README.md"
            ).lstrip("/")
            handoff_url = f"https://github.com/{repo_slug}/edit/{branch}/{file_path}"
        elif target_url:
            handoff_url = target_url
        else:
            handoff_url = None
    instructions = (
        f"Automated GitHub fork failed ({err[:180] or '403 Forbidden'}). "
        "Open the target repository in GitHub while signed in, fork/edit the list markdown manually, and open the PR."
    )
    return handoff_url, instructions
