"""Repository for keyword research ideas."""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select, update

from oas.db.keyword_models import KeywordIdeaDB, KeywordMetricDB
from oas.db.repositories.base import BaseRepository


class KeywordIdeasRepository(BaseRepository):
    """Typed data access for keyword research ideas and metrics snapshots."""

    async def list_ideas(
        self,
        *,
        status: str | None = None,
        seed_keyword: str | None = None,
        category: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if status and status != "all":
            filters.append(KeywordIdeaDB.status == status)
        if seed_keyword:
            filters.append(KeywordIdeaDB.seed_keyword == seed_keyword.strip())
        if category:
            filters.append(KeywordIdeaDB.category == category.strip())
        if search:
            term = f"%{search.strip()}%"
            filters.append(
                KeywordIdeaDB.keyword.ilike(term)
                | KeywordIdeaDB.seed_keyword.ilike(term)
            )

        stmt = (
            select(KeywordIdeaDB)
            .where(*filters)
            .order_by(KeywordIdeaDB.created_at.desc(), KeywordIdeaDB.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(KeywordIdeaDB.id)).where(*filters)

        rows = list((await self.session.execute(stmt)).scalars().all())
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        return [self._model_to_dict(r) for r in rows], total

    async def get_by_id(self, idea_id: int) -> dict[str, Any] | None:
        stmt = select(KeywordIdeaDB).where(KeywordIdeaDB.id == idea_id)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def create(self, idea: KeywordIdeaDB) -> dict[str, Any]:
        self.session.add(idea)
        await self.session.flush()
        return self._model_to_dict(idea)

    async def update_fields(self, idea_id: int, **values: Any) -> dict[str, Any] | None:
        from oas.db.models import utcnow

        values["updated_at"] = utcnow()
        stmt = (
            update(KeywordIdeaDB)
            .where(KeywordIdeaDB.id == idea_id)
            .values(**values)
            .returning(KeywordIdeaDB)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def delete_by_id(self, idea_id: int) -> bool:
        res = await self.session.execute(
            delete(KeywordIdeaDB).where(KeywordIdeaDB.id == idea_id)
        )
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def upsert_metric(self, metric: KeywordMetricDB) -> dict[str, Any]:
        self.session.add(metric)
        await self.session.flush()
        return self._model_to_dict(metric)

    @staticmethod
    def _model_to_dict(model: Any) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in model.__table__.columns}
