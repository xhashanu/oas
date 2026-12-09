"""Repository for closed-loop SEO PR baseline & +14d / +28d lift tracking."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from oas.db.models import CodebasePr, GrowthGoal, SeoPrLift, utcnow
from oas.db.repositories.base import BaseRepository


class SeoPrLiftRepository(BaseRepository):
    """Persist and query closed-loop GSC merge baselines and post-merge lift metrics."""

    async def create_or_get(
        self,
        *,
        codebase_pr_id: int,
        page_url: str,
        seo_audit_id: int | None = None,
        goal_id: int | None = None,
        opportunity_type: str = "seo_audit",
    ) -> dict[str, Any]:
        existing = (
            await self.session.execute(
                select(SeoPrLift).where(
                    SeoPrLift.codebase_pr_id == codebase_pr_id,
                    SeoPrLift.page_url == page_url,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            if seo_audit_id is not None and existing.seo_audit_id is None:
                existing.seo_audit_id = seo_audit_id
            if goal_id is not None and existing.goal_id is None:
                existing.goal_id = goal_id
            existing.updated_at = utcnow()
            await self.session.flush()
            return self._model_to_dict(existing)

        now = utcnow()
        try:
            async with self.session.begin_nested():
                row = SeoPrLift(
                    codebase_pr_id=codebase_pr_id,
                    seo_audit_id=seo_audit_id,
                    goal_id=goal_id,
                    page_url=page_url,
                    opportunity_type=opportunity_type,
                    status="pending_merge",
                    created_at=now,
                    updated_at=now,
                )
                self.session.add(row)
                await self.session.flush()
                return self._model_to_dict(row)
        except IntegrityError:
            found = (
                await self.session.execute(
                    select(SeoPrLift).where(
                        SeoPrLift.codebase_pr_id == codebase_pr_id,
                        SeoPrLift.page_url == page_url,
                    )
                )
            ).scalar_one()
            return self._model_to_dict(found)

    async def list_for_pr(self, codebase_pr_id: int) -> list[dict[str, Any]]:
        rows = (
            await self.session.execute(
                select(SeoPrLift)
                .where(SeoPrLift.codebase_pr_id == codebase_pr_id)
                .order_by(SeoPrLift.id.asc())
            )
        ).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def list_pending_baseline(self) -> list[dict[str, Any]]:
        rows = (
            await self.session.execute(
                select(SeoPrLift)
                .where(SeoPrLift.status == "pending_merge", SeoPrLift.merged_at.is_not(None))
                .order_by(SeoPrLift.merged_at.asc(), SeoPrLift.id.asc())
            )
        ).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def list_due_for_evaluation(self) -> list[dict[str, Any]]:
        rows = (
            await self.session.execute(
                select(SeoPrLift)
                .where(
                    SeoPrLift.status.in_(["baseline_captured", "d14_evaluated"]),
                    SeoPrLift.merged_at.is_not(None),
                )
                .order_by(SeoPrLift.merged_at.asc(), SeoPrLift.id.asc())
            )
        ).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def list_filtered(
        self,
        *,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if status and status != "all":
            filters.append(SeoPrLift.status == status)

        stmt = (
            select(
                SeoPrLift,
                CodebasePr.pr_number.label("pr_number"),
                CodebasePr.title.label("pr_title"),
                CodebasePr.github_url.label("pr_url"),
                CodebasePr.status.label("pr_status"),
                GrowthGoal.title.label("goal_title"),
                GrowthGoal.status.label("goal_status"),
            )
            .join(CodebasePr, SeoPrLift.codebase_pr_id == CodebasePr.id)
            .outerjoin(GrowthGoal, SeoPrLift.goal_id == GrowthGoal.id)
            .where(*filters)
            .order_by(SeoPrLift.updated_at.desc(), SeoPrLift.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(SeoPrLift.id)).where(*filters)
        rows = (await self.session.execute(stmt)).all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        items: list[dict[str, Any]] = []
        for row in rows:
            d = self._model_to_dict(row[0])
            d["pr_number"] = row[1]
            d["pr_title"] = row[2]
            d["pr_url"] = row[3]
            d["pr_status"] = row[4]
            d["goal_title"] = row[5]
            d["goal_status"] = row[6]
            items.append(d)
        return items, total

    async def get_latest_by_pr_ids(self, pr_ids: list[int]) -> dict[int, dict[str, Any]]:
        if not pr_ids:
            return {}
        rows = (
            await self.session.execute(
                select(SeoPrLift)
                .where(SeoPrLift.codebase_pr_id.in_(pr_ids))
                .order_by(SeoPrLift.id.desc())
            )
        ).scalars().all()
        out: dict[int, dict[str, Any]] = {}
        for r in rows:
            if r.codebase_pr_id not in out:
                out[r.codebase_pr_id] = self._model_to_dict(r)
        return out

    async def update_fields(self, lift_id: int, **values: Any) -> dict[str, Any] | None:
        values["updated_at"] = utcnow()
        stmt = (
            update(SeoPrLift)
            .where(SeoPrLift.id == lift_id)
            .values(**values)
            .returning(SeoPrLift)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def mark_merged_if_pending(self, pr_id: int, merged_at: datetime) -> int:
        stmt = (
            update(SeoPrLift)
            .where(SeoPrLift.codebase_pr_id == pr_id, SeoPrLift.merged_at.is_(None))
            .values(merged_at=merged_at, updated_at=utcnow())
        )
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    @staticmethod
    def _model_to_dict(model: SeoPrLift) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in SeoPrLift.__table__.columns}
