"""Engineering service managing bug reports, codebase PRs, and GitHub Issues/PRs sync."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any

from oas.config import Settings
from oas.db.models import BugReport
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    BugSeverity,
    BugSource,
    BugStatus,
    CodebasePrSource,
    GoalCadence,
    GoalType,
)
from oas.domain.errors import ConflictError, NotFoundError, ValidationError
from oas.infra.github_sync import GitHubSyncClient
from oas.services.goal_service import GoalService
from oas.services.sync_guard import SyncGuard, SyncOutcome

if TYPE_CHECKING:
    from oas.services.analytics_service import AnalyticsService


class EngineeringService:
    """Unified bug queue, GitHub Issues/PRs sync, and goal linkage."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        github_sync: GitHubSyncClient,
        goal_service: GoalService,
        sync_guard: SyncGuard | None = None,
        analytics_service: AnalyticsService | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._github = github_sync
        self._goals = goal_service
        self._sync_guard = sync_guard
        self._analytics = analytics_service

    async def list_bugs(
        self,
        *,
        source: str = "all",
        severity: str = "all",
        status: str = "all",
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.bugs.list_filtered(
                source=source, severity=severity, status=status, limit=limit, offset=offset
            )

    async def create_bug(
        self,
        *,
        title: str,
        description: str,
        severity: BugSeverity = BugSeverity.MEDIUM,
        source: BugSource = BugSource.MANUAL,
        affected_url: str | None = None,
        push_to_github: bool = False,
        actor_id: str = "owner",
        actor_scope: str = "dashboard:write",
        correlation_id: str = "bug-create",
    ) -> dict[str, Any]:
        clean_title = title.strip()
        if not clean_title:
            raise ValidationError("Bug title must not be empty")
        clean_desc = description.strip() or clean_title

        gh_issue_number: int | None = None
        gh_issue_url: str | None = None
        if push_to_github:
            body_md = clean_desc
            if affected_url:
                body_md = f"{body_md}\n\nAffected URL: {affected_url}"
            created_gh = await self._github.create_issue(
                title=clean_title,
                body=body_md,
                labels=["bug", severity.value],
            )
            gh_issue_number = int(created_gh["issue_number"])
            gh_issue_url = str(created_gh["issue_url"])

        async with self._uow_factory() as uow:
            bug = await uow.bugs.create(
                BugReport(
                    title=clean_title[:255],
                    description=clean_desc,
                    source=source.value,
                    severity=severity.value,
                    status=BugStatus.OPEN.value,
                    affected_url=affected_url.strip() if affected_url else None,
                    github_issue_number=gh_issue_number,
                    github_issue_url=gh_issue_url,
                    created_by=actor_id[:120],
                )
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="bug.created",
                entity_type="bug_report",
                entity_id=bug["id"],
                after=bug,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "bug.updated", "payload": bug})
        return bug

    async def update_bug(
        self,
        bug_id: int,
        updates: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        allowed = {"title", "description", "severity", "status", "affected_url", "linked_pr_id"}
        clean = {k: v for k, v in updates.items() if k in allowed}
        if "status" in clean:
            BugStatus(str(clean["status"]))
        if "severity" in clean:
            BugSeverity(str(clean["severity"]))

        async with self._uow_factory() as uow:
            existing = await uow.bugs.get_by_id(bug_id)
            if existing is None:
                raise NotFoundError(f"Bug report #{bug_id} not found")
            updated = await uow.bugs.update_fields(bug_id, **clean)
            assert updated is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="bug.updated",
                entity_type="bug_report",
                entity_id=bug_id,
                before=existing,
                after=updated,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "bug.updated", "payload": updated})
        return updated

    async def push_bug_to_github(
        self,
        bug_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            bug = await uow.bugs.get_by_id(bug_id)
            if bug is None:
                raise NotFoundError(f"Bug report #{bug_id} not found")
            if bug.get("github_issue_number"):
                raise ConflictError(
                    f"Bug #{bug_id} is already linked to GitHub Issue #{bug['github_issue_number']}"
                )

        body_md = str(bug["description"])
        if bug.get("affected_url"):
            body_md = f"{body_md}\n\nAffected URL: {bug['affected_url']}"
        body_md = f"{body_md}\n\nOAS Bug ID: #{bug_id} (source: {bug['source']})"

        created_gh = await self._github.create_issue(
            title=str(bug["title"]),
            body=body_md,
            labels=["bug", str(bug["severity"])],
        )

        async with self._uow_factory() as uow:
            updated = await uow.bugs.update_fields(
                bug_id,
                github_issue_number=int(created_gh["issue_number"]),
                github_issue_url=str(created_gh["issue_url"]),
            )
            assert updated is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="bug.pushed_github",
                entity_type="bug_report",
                entity_id=bug_id,
                after=created_gh,
            )
            await uow.outbox.emit("ws.broadcast", {"type": "bug.updated", "payload": updated})
        return updated

    async def link_bug_to_goal(
        self,
        bug_id: int,
        *,
        cadence: GoalCadence = GoalCadence.WEEKLY,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        bug = await self._get_bug_or_raise(bug_id)
        return await self._goals.create_goal(
            title=f"Fix bug #{bug_id}: {str(bug['title'])[:180]}",
            description=str(bug["description"]),
            cadence=cadence,
            goal_type=GoalType.BUG_FIX,
            target_value=1.0,
            current_value=1.0 if bug["status"] == "resolved" else 0.0,
            unit="bug",
            linked_entity_type="bug_report",
            linked_entity_id=bug_id,
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )

    async def _get_bug_or_raise(self, bug_id: int) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            bug = await uow.bugs.get_by_id(bug_id)
            if bug is None:
                raise NotFoundError(f"Bug report #{bug_id} not found")
            return bug

    async def list_prs(
        self,
        *,
        status: str = "all",
        source: str = "all",
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            rows, total = await uow.prs.list_filtered(
                status=status, source=source, limit=limit, offset=offset
            )
            lift_by_pr = await uow.pr_lift.get_latest_by_pr_ids([int(r["id"]) for r in rows])
        for row in rows:
            row["seo_lift"] = lift_by_pr.get(int(row["id"]))
        return rows, total

    async def record_updater_pr(
        self,
        *,
        repo: str,
        pr_number: int,
        title: str,
        branch_name: str,
        status: str,
        changed_pages_count: int,
        github_url: str,
        linked_goal_id: int | None = None,
        bug_report_id: int | None = None,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            pr_row, _ = await uow.prs.upsert_pr(
                repo=repo,
                pr_number=pr_number,
                title=title,
                branch_name=branch_name,
                status=status,
                changed_pages_count=changed_pages_count,
                github_url=github_url,
                source=CodebasePrSource.OAS_UPDATER.value,
                linked_goal_id=linked_goal_id,
            )
            if bug_report_id is not None:
                await uow.bugs.update_fields(
                    bug_report_id,
                    linked_pr_id=int(pr_row["id"]),
                    status=BugStatus.PR_OPENED.value,
                )
            await uow.outbox.emit("ws.broadcast", {"type": "pr.updated", "payload": pr_row})
            return pr_row

    async def sync_github(
        self,
        *,
        labels: list[str] | None = None,
        force: bool = False,
        actor_id: str = "system",
        actor_scope: str = "agent:mcp",
        correlation_id: str = "github-sync",
    ) -> dict[str, Any]:
        """Bi-directionally sync GitHub Issues & PRs with 24h cooldown and ETag 304 support."""
        SyncGuard.assert_force_allowed(force, actor_scope)
        if not self._github.is_configured:
            return {
                "synced": False,
                "reason": "OAS_GITHUB_REPO and OAS_GITHUB_TOKEN not configured",
                "issues_created": 0,
                "issues_updated": 0,
                "prs_created": 0,
                "prs_updated": 0,
                "bugs_resolved": 0,
            }

        repo_name = self._settings.github_repo or "unknown"
        resource_key = f"github:{repo_name}"

        async def _execute_github_sync(state: dict[str, Any] | None) -> SyncOutcome:
            prev_etags: dict[str, str] = {}
            raw_etag = state.get("last_etag") if state else None
            if isinstance(raw_etag, str) and raw_etag.strip():
                try:
                    parsed = json.loads(raw_etag)
                    if isinstance(parsed, dict):
                        prev_etags = {str(k): str(v) for k, v in parsed.items() if v}
                except ValueError:
                    prev_etags = {"issues": raw_etag.strip()}

            issues_key = (
                "issues"
                if not labels
                else f"issues:{','.join(sorted(lb.strip() for lb in labels if lb.strip()))}"
            )
            issues, new_issues_etag, issues_304 = await self._github.list_issues_conditional(
                labels=labels, if_none_match=prev_etags.get(issues_key)
            )
            pulls, new_pulls_etag, pulls_304 = await self._github.list_pulls_conditional(
                if_none_match=prev_etags.get("pulls")
            )

            issues_created = 0
            issues_updated = 0
            prs_created = 0
            prs_updated = 0
            bugs_resolved = 0

            merged_prs_for_baseline: list[tuple[int, datetime, list[str]]] = []
            async with self._uow_factory() as uow:
                if not issues_304:
                    for item in issues:
                        _, created = await uow.bugs.upsert_from_github(
                            issue_number=int(item["issue_number"]),
                            issue_url=str(item["issue_url"]),
                            title=str(item["title"]),
                            description=str(item["description"]),
                            severity=str(item["severity"]),
                            status=str(item["status"]),
                            created_by=str(item["created_by"]),
                        )
                        if created:
                            issues_created += 1
                        else:
                            issues_updated += 1

                if not pulls_304:
                    for pr in pulls:
                        pr_row, created = await uow.prs.upsert_pr(
                            repo=repo_name,
                            pr_number=int(pr["pr_number"]),
                            title=str(pr["title"]),
                            branch_name=str(pr["branch_name"]),
                            status=str(pr["status"]),
                            github_url=str(pr["github_url"]),
                            source=CodebasePrSource.GITHUB.value,
                            merged_at=pr.get("merged_at"),
                        )
                        if created:
                            prs_created += 1
                        else:
                            prs_updated += 1
                        if pr["status"] == "merged":
                            pr_id_int = int(pr_row["id"])
                            bugs_resolved += await uow.bugs.resolve_for_merged_pr(pr_id_int)
                            merged_ts = pr_row.get("merged_at") or pr.get("merged_at")
                            if merged_ts is not None:
                                await uow.pr_lift.mark_merged_if_pending(pr_id_int, merged_ts)
                                audit_urls = [u for _aid, u in await uow.seo_audits.list_urls_for_pr(pr_id_int)]
                                lift_urls = [str(r["page_url"]) for r in await uow.pr_lift.list_for_pr(pr_id_int)]
                                combined_urls = list(dict.fromkeys([*lift_urls, *audit_urls]))
                                if combined_urls:
                                    merged_prs_for_baseline.append((pr_id_int, merged_ts, combined_urls))

                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="github.synced",
                    entity_type="github_repo",
                    entity_id=repo_name,
                    after={
                        "not_modified": issues_304 and pulls_304,
                        "issues_not_modified": issues_304,
                        "pulls_not_modified": pulls_304,
                        "issues_created": issues_created,
                        "issues_updated": issues_updated,
                        "prs_created": prs_created,
                        "prs_updated": prs_updated,
                        "bugs_resolved": bugs_resolved,
                    },
                )
                if not (issues_304 and pulls_304):
                    await uow.outbox.emit(
                        "ws.broadcast",
                        {
                            "type": "github.synced",
                            "payload": {
                                "issues_created": issues_created,
                                "prs_created": prs_created,
                                "prs_updated": prs_updated,
                            },
                        },
                    )

            baselines_captured = 0
            if self._analytics is not None and merged_prs_for_baseline:
                for pr_id_int, merged_ts, urls_for_pr in merged_prs_for_baseline:
                    captured = await self._analytics.capture_pr_merge_baseline(
                        pr_id=pr_id_int,
                        merged_at=merged_ts,
                        page_urls=urls_for_pr,
                    )
                    baselines_captured += sum(
                        1 for r in captured if r.get("status") == "baseline_captured"
                    )

            next_etags = dict(prev_etags)
            if new_issues_etag:
                next_etags[issues_key] = new_issues_etag
            if new_pulls_etag:
                next_etags["pulls"] = new_pulls_etag
            serialized_etags = json.dumps(next_etags, separators=(",", ":"))
            if len(serialized_etags) > 255:
                compact = {k: v for k, v in next_etags.items() if k in {issues_key, "pulls"}}
                serialized_etags = json.dumps(compact, separators=(",", ":"))[:255]

            return SyncOutcome(
                payload={
                    "synced": True,
                    "not_modified": issues_304 and pulls_304,
                    "issues_not_modified": issues_304,
                    "pulls_not_modified": pulls_304,
                    "repo": repo_name,
                    "issues_created": issues_created,
                    "issues_updated": issues_updated,
                    "prs_created": prs_created,
                    "prs_updated": prs_updated,
                    "bugs_resolved": bugs_resolved,
                    "baselines_captured": baselines_captured,
                },
                etag=serialized_etags if next_etags else None,
            )

        if self._sync_guard is None:
            return (await _execute_github_sync(None)).payload

        res = await self._sync_guard.execute(
            resource_key,
            cooldown_seconds=self._settings.sync_cooldown_github_hours * 3600,
            force=force,
            actor_scope=actor_scope,
            runner=_execute_github_sync,
        )
        if res.get("skipped"):
            res.setdefault("repo", repo_name)
            res.setdefault("issues_created", 0)
            res.setdefault("issues_updated", 0)
            res.setdefault("prs_created", 0)
            res.setdefault("prs_updated", 0)
            res.setdefault("bugs_resolved", 0)
        return res
