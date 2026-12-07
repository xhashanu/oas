"""Programmatic updater service enforcing PR page guardrails and isolated git worktrees."""

from __future__ import annotations

from typing import Any

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.domain.errors import PolicyDeniedError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext
from oas.infra.redis_client import EventBusClient
from oas.infra.site_adapters.git_updater import GitUpdaterAdapter, PatchPlan
from oas.observability import GUARDRAIL_DENIALS_TOTAL
from oas.services.config_service import ConfigService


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
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        cfg = await self._config_service.get_runtime_config()
        unique_files = {op.relative_path for op in plan.operations}
        changed_count = max(len(plan.affected_urls), len(unique_files))

        decision = GuardrailPolicyEngine.evaluate(
            "deploy.pr_create",
            PolicyContext(
                actor_id=actor_id,
                changed_pages_count=changed_count,
                target_branch=plan.branch_name,
            ),
            cfg,
        )
        if not decision.allowed:
            GUARDRAIL_DENIALS_TOTAL.labels(action="deploy.pr_create", code=decision.code).inc()
            raise PolicyDeniedError(decision.code, decision.reason)

        draft_pr = cfg.autonomy_tier.value == "tier1"
        result = await self._git.execute_plan(plan, dry_run=dry_run, draft_pr=draft_pr)

        if not dry_run and self._settings.site_cache_prefix:
            await self._bus.delete_prefix(self._settings.site_cache_prefix)

        async with self._uow_factory() as uow:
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
