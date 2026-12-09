"""Programmatic updater service enforcing PR page guardrails and isolated git worktrees."""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Any

from oas.config import Settings
from oas.db.models import BugReport, utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import BugStatus, CodebasePrSource
from oas.domain.errors import ConflictError, NotFoundError, PolicyDeniedError, ValidationError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext
from oas.infra.redis_client import EventBusClient
from oas.infra.site_adapters.git_updater import GitUpdaterAdapter, PatchOperation, PatchPlan
from oas.observability import GUARDRAIL_DENIALS_TOTAL
from oas.services.config_service import ConfigService

_SENSITIVE_TOP_DIRS = frozenset({".git", ".github", "migrations", "db", "database"})
_SENSITIVE_FILENAMES = frozenset(
    {
        ".htaccess",
        "composer.json",
        "composer.lock",
        "package.json",
        "package-lock.json",
        "pyproject.toml",
        "alembic.ini",
    }
)


def is_sensitive_reply_patch_path(relative_path: str) -> bool:
    """Return True if relative_path touches secrets, workflows, config, auth, or DB manifests."""
    norm = relative_path.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    if not norm:
        return True
    parts = [p.lower() for p in PurePosixPath(norm).parts]
    if ".." in parts:
        return True
    if parts[0] in _SENSITIVE_TOP_DIRS:
        return True
    filename = parts[-1]
    if filename in _SENSITIVE_FILENAMES:
        return True
    if any(p.startswith(".env") for p in parts):
        return True
    if any(p == "config" or p.startswith("config.") for p in parts):
        return True
    if any(
        tok in p
        for p in parts
        for tok in ("secret", "credential", "auth", "dockerfile", "nginx")
    ):
        return True
    if filename.endswith((".pem", ".key")):
        return True
    return False


def validate_reply_patch_paths(operations: list[PatchOperation]) -> None:
    """Block reply-driven/synthesized PatchPlan operations targeting sensitive repo paths."""
    for op in operations:
        if is_sensitive_reply_patch_path(op.relative_path):
            raise PolicyDeniedError(
                "UNSAFE_SYNTHESIZED_PATH",
                f"Reply patch operation targeting sensitive path '{op.relative_path}' is blocked",
                status_code=403,
            )


class UpdaterService:
    """Validate PatchPlans against tier PR limits, run dry-runs, and create PRs."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        config_service: ConfigService,
        git_adapter: GitUpdaterAdapter,
        bus: EventBusClient,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._config_service = config_service
        self._git = git_adapter
        self._bus = bus

    async def apply_patch_plan(
        self,
        plan: PatchPlan,
        *,
        dry_run: bool = True,
        bug_report_id: int | None = None,
        goal_id: int | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        cfg = await self._config_service.get_runtime_config()
        unique_files = {op.relative_path for op in plan.operations}
        changed_count = max(len(plan.affected_urls), len(unique_files))

        root_seo_names = ("robots.txt", "llms.txt", "ai-catalog.json")
        allowed_root_seo = list(root_seo_names)
        public_dir = (
            (self._settings.site_public_dir or "").strip().replace("\\", "/").strip("./")
        )
        if public_dir and public_dir != ".":
            allowed_root_seo.extend(f"{public_dir}/{name}" for name in root_seo_names)
        pr_validation_passed = bool(plan.operations) and all(
            not is_sensitive_reply_patch_path(op.relative_path) for op in plan.operations
        )

        decision = GuardrailPolicyEngine.evaluate(
            "deploy.pr_create",
            PolicyContext(
                actor_id=actor_id,
                changed_pages_count=changed_count,
                target_branch=plan.branch_name,
                pr_file_paths=sorted(unique_files),
                allowed_root_seo_paths=allowed_root_seo,
                pr_validation_passed=pr_validation_passed,
            ),
            cfg,
        )
        if not decision.allowed:
            GUARDRAIL_DENIALS_TOTAL.labels(action="deploy.pr_create", code=decision.code).inc()
            raise PolicyDeniedError(decision.code, decision.reason)

        draft_pr = bool(decision.details.get("draft_pr", cfg.autonomy_tier.value == "tier1"))
        result = await self._git.execute_plan(plan, dry_run=dry_run, draft_pr=draft_pr)

        if not dry_run and self._settings.site_cache_prefix:
            await self._bus.delete_prefix(self._settings.site_cache_prefix)

        eff_bug_id = bug_report_id if bug_report_id is not None else plan.bug_report_id
        eff_goal_id = goal_id if goal_id is not None else plan.goal_id

        async with self._uow_factory() as uow:
            if not dry_run and result.get("pr_url"):
                pr_number = int(result.get("pr_number") or 0)
                if pr_number > 0:
                    pr_row, _ = await uow.prs.upsert_pr(
                        repo=self._settings.github_repo or "local",
                        pr_number=pr_number,
                        title=plan.title,
                        branch_name=plan.branch_name,
                        status="draft" if draft_pr else "open",
                        changed_pages_count=changed_count,
                        github_url=str(result["pr_url"]),
                        source=CodebasePrSource.OAS_UPDATER.value,
                        linked_goal_id=eff_goal_id,
                    )
                    result["codebase_pr_id"] = pr_row["id"]
                    if eff_bug_id is not None:
                        existing_bug = await uow.session.get(BugReport, eff_bug_id)
                        if existing_bug is not None:
                            await uow.bugs.update_fields(
                                eff_bug_id,
                                linked_pr_id=int(pr_row["id"]),
                                status=BugStatus.PR_OPENED.value,
                            )
                    await uow.outbox.emit("ws.broadcast", {"type": "pr.updated", "payload": pr_row})

            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="updater.dry_run" if dry_run else "updater.pr_created",
                entity_type="patch_plan",
                entity_id=plan.branch_name,
                after=result,
            )
            if not dry_run:
                await uow.outbox.emit(
                    "telegram.alert",
                    {
                        "severity": "info",
                        "title": f"PR Created: {plan.title}",
                        "details": str(result.get("pr_url") or plan.branch_name),
                    },
                )
        return result

    @staticmethod
    def _assert_owner_pr_scope(actor_scopes: set[str]) -> None:
        if "admin:*" not in actor_scopes and "dashboard:write" not in actor_scopes:
            raise PolicyDeniedError(
                "OWNER_APPROVAL_REQUIRED",
                "Approving or rejecting patch PRs requires dashboard:write or admin:* scope",
                status_code=403,
            )

    async def approve_pending_patch_job(
        self,
        job_id: int,
        *,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Atomically transition pending_owner_approval -> approving -> approved and push PR."""
        self._assert_owner_pr_scope(actor_scopes)
        actor_scope_str = ",".join(sorted(actor_scopes))

        async with self._uow_factory() as uow:
            job = await uow.jobs.get_by_id(job_id)
            if job is None:
                raise NotFoundError(f"Job #{job_id} not found")
            if job.get("status") != "completed":
                raise ConflictError(f"Job #{job_id} status is '{job.get('status')}', not 'completed'")
            raw_json = str(job.get("result_json") or "")
            try:
                parsed = json.loads(raw_json)
            except ValueError as exc:
                raise ValidationError(f"Job #{job_id} result_json is invalid JSON") from exc
            if not isinstance(parsed, dict) or parsed.get("approval_status") != "pending_owner_approval":
                curr = parsed.get("approval_status") if isinstance(parsed, dict) else None
                raise ConflictError(
                    f"Job #{job_id} is not awaiting owner PR approval (state: '{curr}')"
                )
            plan_raw = parsed.get("plan")
            if not isinstance(plan_raw, dict):
                raise ValidationError(f"Job #{job_id} missing PatchPlan payload")

            plan = PatchPlan.model_validate(plan_raw)
            validate_reply_patch_paths(plan.operations)

            approving_payload = {
                **parsed,
                "approval_status": "approving",
                "approving_by": actor_id,
            }
            approving_json = json.dumps(approving_payload, default=str)
            swapped = await uow.jobs.cas_update_result_json(
                job_id, expected_result_json=raw_json, new_result_json=approving_json
            )
            if not swapped:
                raise ConflictError(f"Job #{job_id} was already claimed or updated concurrently")

        try:
            live_res = await self.apply_patch_plan(
                plan,
                dry_run=False,
                actor_id=actor_id,
                actor_scope=actor_scope_str,
                correlation_id=correlation_id,
            )
        except Exception as exc:
            reverted_payload = {
                **parsed,
                "approval_status": "pending_owner_approval",
                "last_approve_error": str(exc)[:500],
            }
            async with self._uow_factory() as uow:
                await uow.jobs.cas_update_result_json(
                    job_id,
                    expected_result_json=approving_json,
                    new_result_json=json.dumps(reverted_payload, default=str),
                )
            raise

        approved_at = utcnow().isoformat()
        final_payload = {
            **parsed,
            "approval_status": "approved",
            "approved_by": actor_id,
            "approved_at": approved_at,
            "pr_result": live_res,
        }
        final_json = json.dumps(final_payload, default=str)
        async with self._uow_factory() as uow:
            await uow.jobs.cas_update_result_json(
                job_id, expected_result_json=approving_json, new_result_json=final_json
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope_str,
                action="patch_plan.approved",
                entity_type="job_queue",
                entity_id=job_id,
                after={"branch": plan.branch_name, "pr_url": live_res.get("pr_url")},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {
                    "type": "patch_plan.updated",
                    "payload": {
                        "job_id": job_id,
                        "approval_status": "approved",
                        "approved_by": actor_id,
                        **live_res,
                    },
                },
            )
        return {"job_id": job_id, "approval_status": "approved", **live_res}

    async def reject_pending_patch_job(
        self,
        job_id: int,
        *,
        reason: str = "Rejected by owner",
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Atomically reject a dry-run pending PatchPlan job."""
        self._assert_owner_pr_scope(actor_scopes)
        actor_scope_str = ",".join(sorted(actor_scopes))

        async with self._uow_factory() as uow:
            job = await uow.jobs.get_by_id(job_id)
            if job is None:
                raise NotFoundError(f"Job #{job_id} not found")
            if job.get("status") != "completed":
                raise ConflictError(f"Job #{job_id} status is '{job.get('status')}', not 'completed'")
            raw_json = str(job.get("result_json") or "")
            try:
                parsed = json.loads(raw_json)
            except ValueError as exc:
                raise ValidationError(f"Job #{job_id} result_json is invalid JSON") from exc
            if not isinstance(parsed, dict) or parsed.get("approval_status") != "pending_owner_approval":
                curr = parsed.get("approval_status") if isinstance(parsed, dict) else None
                raise ConflictError(
                    f"Job #{job_id} is not awaiting owner PR approval (state: '{curr}')"
                )

            rejected_payload = {
                **parsed,
                "approval_status": "rejected",
                "rejected_by": actor_id,
                "rejected_at": utcnow().isoformat(),
                "rejection_reason": reason.strip()[:500],
            }
            swapped = await uow.jobs.cas_update_result_json(
                job_id,
                expected_result_json=raw_json,
                new_result_json=json.dumps(rejected_payload, default=str),
            )
            if not swapped:
                raise ConflictError(f"Job #{job_id} was already claimed or updated concurrently")
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope_str,
                action="patch_plan.rejected",
                entity_type="job_queue",
                entity_id=job_id,
                after={"reason": reason.strip()[:500]},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {
                    "type": "patch_plan.updated",
                    "payload": {
                        "job_id": job_id,
                        "approval_status": "rejected",
                        "rejected_by": actor_id,
                        "reason": reason.strip()[:500],
                    },
                },
            )
        return {"job_id": job_id, "approval_status": "rejected", "reason": reason.strip()[:500]}
