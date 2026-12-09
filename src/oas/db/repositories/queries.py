"""Repository for discovery search queries."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select, update

from oas.db.models import QueryItem, utcnow
from oas.db.repositories.base import BaseRepository


class QueryRepository(BaseRepository):
    """Manage discovery search query queue and scheduling cadence."""

    async def get_by_id(self, query_id: int) -> dict[str, Any] | None:
        row = await self.session.get(QueryItem, query_id)
        return self._model_to_dict(row) if row is not None else None

    async def get_by_text(self, query_text: str) -> dict[str, Any] | None:
        stmt = select(QueryItem).where(QueryItem.query_text == query_text.strip())
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def list_all(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        stmt = select(QueryItem)
        if enabled_only:
            stmt = stmt.where(QueryItem.enabled.is_(True))
        stmt = stmt.order_by(QueryItem.priority.desc(), QueryItem.next_run_at.asc(), QueryItem.id.asc())
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def get_due_queries(self, limit: int) -> list[dict[str, Any]]:
        now = utcnow()
        stmt = (
            select(QueryItem)
            .where(QueryItem.enabled.is_(True), QueryItem.next_run_at <= now)
            .order_by(QueryItem.priority.desc(), QueryItem.next_run_at.asc(), QueryItem.id.asc())
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def create(
        self,
        *,
        query_text: str,
        category: str = "broken_link",
        provider_hint: str | None = None,
        priority: int = 50,
        enabled: bool = True,
        cadence_hours: int = 168,
    ) -> dict[str, Any]:
        item = QueryItem(
            query_text=query_text.strip(),
            category=category,
            provider_hint=provider_hint,
            priority=priority,
            enabled=enabled,
            cadence_hours=cadence_hours,
        )
        self.session.add(item)
        await self.session.flush()
        return self._model_to_dict(item)

    async def seed_if_absent(self, query_text: str, category: str = "broken_link", priority: int = 50) -> bool:
        existing = (
            await self.session.execute(
                select(QueryItem.id).where(QueryItem.query_text == query_text.strip())
            )
        ).first()
        if existing is not None:
            return False
        await self.create(query_text=query_text, category=category, priority=priority)
        return True

    async def update_fields(self, query_id: int, **values: Any) -> dict[str, Any] | None:
        stmt = (
            update(QueryItem)
            .where(QueryItem.id == query_id)
            .values(**values)
            .returning(QueryItem)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def mark_run_completed(self, query_id: int, prospects_added: int) -> None:
        row = await self.session.get(QueryItem, query_id)
        if row is None:
            return
        now = utcnow()
        row.last_run_at = now
        row.next_run_at = now + timedelta(hours=row.cadence_hours)
        row.total_runs += 1
        row.prospects_found += prospects_added
        await self.session.flush()

    async def delete_by_id(self, query_id: int) -> bool:
        res = await self.session.execute(delete(QueryItem).where(QueryItem.id == query_id))
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def count_enabled(self) -> int:
        stmt = select(func.count(QueryItem.id)).where(QueryItem.enabled.is_(True))
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    @staticmethod
    def _model_to_dict(model: QueryItem) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in QueryItem.__table__.columns}
