"""Shared SQLAlchemy repository helpers returning dicts/ORM models (never raw Row tuples)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Executable


class BaseRepository:
    """Base repository bound to an active AsyncSession."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def fetch_one_mapping(self, stmt: Executable) -> dict[str, Any] | None:
        """Execute a select/returning statement and return a single dict mapping or None."""
        res = await self.session.execute(stmt)
        row = res.mappings().first()
        return dict(row) if row is not None else None

    async def fetch_all_mappings(self, stmt: Executable) -> list[dict[str, Any]]:
        """Execute a select/returning statement and return a list of dict mappings."""
        res = await self.session.execute(stmt)
        return [dict(row) for row in res.mappings().all()]

    async def fetch_scalar(self, stmt: Executable) -> Any:
        """Execute a statement and return a scalar result."""
        res = await self.session.execute(stmt)
        return res.scalar_one_or_none()
