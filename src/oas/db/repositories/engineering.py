"""Repositories for unified bug reports and codebase PR tracking."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from oas.db.models import BugReport, CodebasePr, utcnow
from oas.db.repositories.base import BaseRepository


class BugReportRepository(BaseRepository):
    """Persistence and GitHub Issue sync for bug_reports."""

    async def create(self, bug: BugReport) -> dict[str, Any]:
        self.session.add(bug)
        await self.session.flush()
        return self._model_to_dict(bug)

    async def get_by_id(self, bug_id: int) -> dict[str, Any] | None:
        row = await self.session.get(BugReport, bug_id)
        return self._model_to_dict(row) if row is not None else None

    async def get_by_github_issue_number(self, issue_number: int) -> dict[str, Any] | None:
        stmt = select(BugReport).where(BugReport.github_issue_number == issue_number)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def has_open_anomaly_for_url(self, affected_url: str, *, source: str = "gsc_anomaly") -> bool:
        stmt = (
            select(BugReport.id)
            .where(
                BugReport.affected_url == affected_url,
                BugReport.source == source,
                BugReport.status.in_(["open", "triaged", "in_progress", "pr_opened"]),
            )
            .limit(1)
        )
        return (await self.session.execute(stmt)).first() is not None

    async def list_filtered(
        self,
        *,
        source: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if source and source != "all":
            filters.append(BugReport.source == source)
        if severity and severity != "all":
            filters.append(BugReport.severity == severity)
        if status and status != "all":
            filters.append(BugReport.status == status)

        stmt = (
            select(BugReport, CodebasePr.github_url.label("linked_pr_url"), CodebasePr.pr_number.label("linked_pr_number"))
            .outerjoin(CodebasePr, BugReport.linked_pr_id == CodebasePr.id)
            .where(*filters)
            .order_by(BugReport.created_at.desc(), BugReport.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(BugReport.id)).where(*filters)
        rows = (await self.session.execute(stmt)).all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        items: list[dict[str, Any]] = []
        for row in rows:
            d = self._model_to_dict(row[0])
            d["linked_pr_url"] = row[1]
            d["linked_pr_number"] = row[2]
            items.append(d)
        return items, total

    async def update_fields(self, bug_id: int, **values: Any) -> dict[str, Any] | None:
        values["updated_at"] = utcnow()
        stmt = (
            update(BugReport)
            .where(BugReport.id == bug_id)
            .values(**values)
            .returning(BugReport)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def upsert_from_github(
        self,
        *,
        issue_number: int,
        issue_url: str,
        title: str,
        description: str,
        severity: str,
        status: str,
        created_by: str,
    ) -> tuple[dict[str, Any], bool]:
        existing = (
            await self.session.execute(
                select(BugReport).where(BugReport.github_issue_number == issue_number)
            )
        ).scalar_one_or_none()
        now = utcnow()
        if existing is None:
            try:
                async with self.session.begin_nested():
                    row = BugReport(
                        title=title[:255],
                        description=description,
                        source="github",
                        severity=severity,
                        status=status,
                        github_issue_number=issue_number,
                        github_issue_url=issue_url,
                        created_by=created_by[:120],
                        created_at=now,
                        updated_at=now,
                    )
                    self.session.add(row)
                    await self.session.flush()
                    return self._model_to_dict(row), True
            except IntegrityError:
                existing = (
                    await self.session.execute(
                        select(BugReport).where(BugReport.github_issue_number == issue_number)
                    )
                ).scalar_one()

        existing.title = title[:255]
        if description:
            existing.description = description
        existing.github_issue_url = issue_url
        if status == "resolved" and existing.status != "wontfix":
            existing.status = "resolved"
        elif status == "open" and existing.status == "resolved":
            existing.status = "open"
        existing.updated_at = now
        await self.session.flush()
        return self._model_to_dict(existing), False

    async def resolve_for_merged_pr(self, pr_id: int) -> int:
        stmt = (
            update(BugReport)
            .where(
                BugReport.linked_pr_id == pr_id,
                BugReport.status.in_(["open", "triaged", "in_progress", "pr_opened"]),
            )
            .values(status="resolved", updated_at=utcnow())
        )
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    async def count_resolved_since(self, since: datetime) -> int:
        stmt = select(func.count(BugReport.id)).where(
            BugReport.status == "resolved",
            BugReport.updated_at >= since,
        )
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    @staticmethod
    def _model_to_dict(model: BugReport) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in BugReport.__table__.columns}


class CodebasePrRepository(BaseRepository):
    """Persistence and GitHub PR sync for codebase_prs."""

    async def get_by_id(self, pr_id: int) -> dict[str, Any] | None:
        row = await self.session.get(CodebasePr, pr_id)
        return self._model_to_dict(row) if row is not None else None

    async def get_by_repo_and_number(self, repo: str, pr_number: int) -> dict[str, Any] | None:
        stmt = select(CodebasePr).where(
            CodebasePr.repo == repo, CodebasePr.pr_number == pr_number
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def list_filtered(
        self,
        *,
        status: str | None = None,
        source: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if status and status != "all":
            filters.append(CodebasePr.status == status)
        if source and source != "all":
            filters.append(CodebasePr.source == source)

        stmt = (
            select(CodebasePr)
            .where(*filters)
            .order_by(CodebasePr.updated_at.desc(), CodebasePr.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(CodebasePr.id)).where(*filters)
        rows = (await self.session.execute(stmt)).scalars().all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        return [self._model_to_dict(r) for r in rows], total

    async def upsert_pr(
        self,
        *,
        repo: str,
        pr_number: int,
        title: str,
        branch_name: str,
        status: str,
        github_url: str,
        source: str = "github",
        changed_pages_count: int | None = None,
        linked_goal_id: int | None = None,
        merged_at: datetime | None = None,
    ) -> tuple[dict[str, Any], bool]:
        existing = (
            await self.session.execute(
                select(CodebasePr).where(
                    CodebasePr.repo == repo, CodebasePr.pr_number == pr_number
                )
            )
        ).scalar_one_or_none()
        now = utcnow()
        if existing is None:
            try:
                async with self.session.begin_nested():
                    row = CodebasePr(
                        repo=repo,
                        pr_number=pr_number,
                        title=title[:500],
                        branch_name=branch_name[:255],
                        status=status,
                        changed_pages_count=changed_pages_count or 0,
                        github_url=github_url,
                        source=source,
                        linked_goal_id=linked_goal_id,
                        merged_at=merged_at,
                        created_at=now,
                        updated_at=now,
                    )
                    self.session.add(row)
                    await self.session.flush()
                    return self._model_to_dict(row), True
            except IntegrityError:
                existing = (
                    await self.session.execute(
                        select(CodebasePr).where(
                            CodebasePr.repo == repo, CodebasePr.pr_number == pr_number
                        )
                    )
                ).scalar_one()

        existing.title = title[:500]
        existing.branch_name = branch_name[:255]
        existing.status = status
        existing.github_url = github_url
        if changed_pages_count is not None:
            existing.changed_pages_count = changed_pages_count
        if linked_goal_id is not None:
            existing.linked_goal_id = linked_goal_id
        if merged_at is not None:
            existing.merged_at = merged_at
        existing.updated_at = now
        await self.session.flush()
        return self._model_to_dict(existing), False

    async def count_merged_since(self, since: datetime) -> int:
        stmt = select(func.count(CodebasePr.id)).where(
            CodebasePr.status == "merged",
            func.coalesce(CodebasePr.merged_at, CodebasePr.updated_at) >= since,
        )
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    @staticmethod
    def _model_to_dict(model: CodebasePr) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in CodebasePr.__table__.columns}
