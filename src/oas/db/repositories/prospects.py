"""Repository for outreach prospects."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Executable, delete, func, select, update

from oas.db.models import Prospect, utcnow
from oas.db.repositories.base import BaseRepository


class ProspectRepository(BaseRepository):
    """Typed data access for prospects."""

    async def get_by_id(self, prospect_id: int) -> dict[str, Any] | None:
        stmt = select(Prospect).where(Prospect.id == prospect_id)
        return await self._row_to_dict(stmt)

    async def get_model(self, prospect_id: int) -> Prospect | None:
        return await self.session.get(Prospect, prospect_id)

    async def find_by_target_and_broken(
        self, target_url: str, broken_url: str | None
    ) -> dict[str, Any] | None:
        stmt = select(Prospect).where(
            Prospect.target_url == target_url,
            Prospect.broken_url == broken_url,
        )
        return await self._row_to_dict(stmt)

    async def find_by_contact_email(self, email: str) -> dict[str, Any] | None:
        stmt = (
            select(Prospect)
            .where(func.lower(Prospect.contact_email) == email.strip().lower())
            .order_by(Prospect.id.asc())
            .limit(1)
        )
        return await self._row_to_dict(stmt)

    async def list_filtered(
        self,
        *,
        status: str | None = None,
        domain: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if status and status != "all":
            filters.append(Prospect.status == status)
        if domain:
            filters.append(Prospect.domain.ilike(f"%{domain.strip()}%"))
        if search:
            term = f"%{search.strip()}%"
            filters.append(
                Prospect.domain.ilike(term)
                | Prospect.contact_email.ilike(term)
                | Prospect.target_url.ilike(term)
            )

        stmt = (
            select(Prospect)
            .where(*filters)
            .order_by(Prospect.contact_confidence.desc(), Prospect.created_at.desc(), Prospect.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(Prospect.id)).where(*filters)

        rows = list((await self.session.execute(stmt)).scalars().all())
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        return [self._model_to_dict(r) for r in rows], total

    async def create(self, prospect: Prospect) -> dict[str, Any]:
        self.session.add(prospect)
        await self.session.flush()
        return self._model_to_dict(prospect)

    async def update_fields(self, prospect_id: int, **values: Any) -> dict[str, Any] | None:
        values["updated_at"] = utcnow()
        stmt = (
            update(Prospect)
            .where(Prospect.id == prospect_id)
            .values(**values)
            .returning(Prospect)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def delete_by_id(self, prospect_id: int) -> bool:
        res = await self.session.execute(delete(Prospect).where(Prospect.id == prospect_id))
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def _row_to_dict(self, stmt: Executable) -> dict[str, Any] | None:
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        if isinstance(row, Prospect):
            return self._model_to_dict(row)
        return None

    @staticmethod
    def _model_to_dict(model: Prospect) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in Prospect.__table__.columns}
