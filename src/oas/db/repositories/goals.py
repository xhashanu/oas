"""Repository for Growth OS daily, weekly, and milestone goals."""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import delete, func, select, update

from oas.db.models import GrowthGoal, utcnow
from oas.db.repositories.base import BaseRepository


class GoalRepository(BaseRepository):
    """CRUD, evaluation updates, and recurring rollover queries for growth_goals."""

    async def create(self, goal: GrowthGoal) -> dict[str, Any]:
        self.session.add(goal)
        await self.session.flush()
        return self._model_to_dict(goal)

    async def get_by_id(self, goal_id: int) -> dict[str, Any] | None:
        row = await self.session.get(GrowthGoal, goal_id)
        return self._model_to_dict(row) if row is not None else None

    async def list_filtered(
        self,
        *,
        cadence: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if cadence and cadence != "all":
            filters.append(GrowthGoal.cadence == cadence)
        if status and status != "all":
            filters.append(GrowthGoal.status == status)

        stmt = (
            select(GrowthGoal)
            .where(*filters)
            .order_by(
                GrowthGoal.status.asc(),
                GrowthGoal.period_end.asc(),
                GrowthGoal.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(GrowthGoal.id)).where(*filters)
        rows = (await self.session.execute(stmt)).scalars().all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        return [self._model_to_dict(r) for r in rows], total

    async def list_active_goals(self) -> list[dict[str, Any]]:
        stmt = (
            select(GrowthGoal)
            .where(GrowthGoal.status == "active")
            .order_by(GrowthGoal.period_end.asc(), GrowthGoal.id.asc())
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def list_for_workspace_sync(self, *, limit: int = 100) -> list[dict[str, Any]]:
        stmt = (
            select(GrowthGoal)
            .where(GrowthGoal.status.in_(["active", "achieved", "missed"]))
            .order_by(GrowthGoal.period_end.desc(), GrowthGoal.id.desc())
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def exists_recurring_for_period(
        self,
        *,
        title: str,
        cadence: str,
        metric_key: str | None,
        period_start: date,
    ) -> bool:
        filters: list[Any] = [
            GrowthGoal.title == title,
            GrowthGoal.cadence == cadence,
            GrowthGoal.period_start == period_start,
        ]
        if metric_key is not None:
            filters.append(GrowthGoal.metric_key == metric_key)
        stmt = select(GrowthGoal.id).where(*filters).limit(1)
        return (await self.session.execute(stmt)).first() is not None

    async def get_by_metric_keys(self, metric_keys: tuple[str, ...]) -> dict[str, Any] | None:
        """Return most recent GrowthGoal matching any given metric_key regardless of status."""
        if not metric_keys:
            return None
        stmt = (
            select(GrowthGoal)
            .where(GrowthGoal.metric_key.in_(metric_keys))
            .order_by(GrowthGoal.id.desc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def exists_by_metric_key(self, metric_keys: tuple[str, ...]) -> bool:
        return (await self.get_by_metric_keys(metric_keys)) is not None

    async def update_fields(self, goal_id: int, **values: Any) -> dict[str, Any] | None:
        values["updated_at"] = utcnow()
        stmt = (
            update(GrowthGoal)
            .where(GrowthGoal.id == goal_id)
            .values(**values)
            .returning(GrowthGoal)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def delete_by_id(self, goal_id: int) -> bool:
        res = await self.session.execute(delete(GrowthGoal).where(GrowthGoal.id == goal_id))
        return int(getattr(res, "rowcount", 0) or 0) > 0

    @staticmethod
    def _model_to_dict(model: GrowthGoal) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in GrowthGoal.__table__.columns}
