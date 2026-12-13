"""Tests for LlmUnavailableError deferral, transient retries, and atomic SQLite backups."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, patch

from oas.container import ServiceContainer
from oas.domain.enums import BacklinkActionStatus, BacklinkActionType, BacklinkFunnel
from oas.domain.errors import LlmUnavailableError
from oas.infra.browser_use_adapter import BrowserActionResult, is_transient_llm_error
from oas.runtime.worker import WorkerRuntime
from oas.services.backup_service import BackupService


async def test_transient_llm_error_defers_job_and_recovers_failed_actions(
    container: ServiceContainer,
) -> None:
    assert is_transient_llm_error("ModelConnectionError: [WinError 1225] refused") is True
    assert is_transient_llm_error("captcha_wall_detected") is False

    with patch(
        "oas.services.backlink_funnel_service.resolve_and_validate_host",
        new=AsyncMock(return_value=[]),
    ):
        created = await container.backlinks.create_manual_action(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://example-dir.org/submit",
            status=BacklinkActionStatus.APPROVED.value,
            actor_id="dashboard:owner",
            actor_scope="outreach:approve",
        )
    aid = int(created["action"]["id"])

    # _commit_browser_outcome must raise LlmUnavailableError instead of saving needs_human_action
    bad_res = BrowserActionResult(
        available=True,
        success=False,
        needs_human_action=True,
        human_reason="ModelConnectionError: ConnectionRefusedError [WinError 1225]",
        error="ModelConnectionError: [WinError 1225]",
    )
    try:
        await container.backlinks._commit_browser_outcome(
            created["action"],
            created["action"]["payload"],
            bad_res,
        )
        raise AssertionError("Expected LlmUnavailableError")
    except LlmUnavailableError:
        pass

    # Enqueue a worker job that hits LlmUnavailableError -> rescheduled without penalty
    async with container.uow_factory() as uow:
        job, _ = await uow.jobs.enqueue(
            job_type="backlink_execute_action",
            payload_json=json.dumps({"action_id": aid}),
            idempotency_key=f"llm-defer-{aid}",
        )
        await uow.commit()

    worker = WorkerRuntime(container, concurrency=1)
    with patch.object(
        container.backlinks,
        "execute_action",
        new=AsyncMock(side_effect=LlmUnavailableError("LLM down", next_eligible_at=created["action"]["created_at"])),
    ):
        assert await worker.process_one_job() is True

    async with container.uow_factory() as uow:
        j_after = await uow.jobs.get_by_id(int(job["id"]))
        assert j_after is not None
        assert j_after["status"] == "queued"
        assert int(j_after["attempts"]) == 0

    # retry_transient_failures resets transient needs_human_action while skipping CAPTCHA
    with patch(
        "oas.services.backlink_funnel_service.resolve_and_validate_host",
        new=AsyncMock(return_value=[]),
    ):
        cap_row = await container.backlinks.create_manual_action(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://captcha-dir.org/submit",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
            actor_id="dashboard:owner",
            actor_scope="outreach:approve",
        )
    async with container.uow_factory() as uow:
        await uow.backlinks.update_fields(
            aid,
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
            needs_human_reason="ModelConnectionError: WinError 1225",
        )
        await uow.backlinks.update_fields(
            int(cap_row["action"]["id"]),
            needs_human_reason="captcha_wall_detected",
        )
        await uow.commit()

    retry_res = await container.backlinks.retry_transient_failures(max_retries=3)
    assert aid in retry_res["retried_ids"]
    assert retry_res["skipped_permanent"] >= 1


async def test_atomic_sqlite_backup_creates_verified_snapshot(
    container: ServiceContainer, tmp_path: Path
) -> None:
    backup_dir = tmp_path / "backups"
    svc = BackupService(settings=container.settings, backups_dir=backup_dir)
    res = await svc.run_daily_backup(keep_days=14)
    assert res["skipped"] is False
    assert res["quick_check"] == "ok"
    snap = Path(res["backup_path"])
    assert snap.exists()
    conn = sqlite3.connect(str(snap))
    try:
        chk = conn.execute("PRAGMA quick_check").fetchone()
        assert chk is not None and chk[0] == "ok"
    finally:
        conn.close()
