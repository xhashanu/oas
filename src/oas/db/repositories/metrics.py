"""Repository for daily metrics snapshots."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from oas.db.models import MetricsSnapshot, utcnow
from oas.db.repositories.base import BaseRepository


class MetricsRepository(BaseRepository):
    """Persist and retrieve daily funnel + catalog metrics snapshots."""

    async def upsert_snapshot(self, snapshot_date: date, metrics: dict[str, Any]) -> dict[str, Any]:
        serialized = json.dumps(metrics, default=str)
        existing = (
            await self.session.execute(
                select(MetricsSnapshot).where(MetricsSnapshot.snapshot_date == snapshot_date)
            )
        ).scalar_one_or_none()
        if existing is None:
            try:
                async with self.session.begin_nested():
                    row = MetricsSnapshot(snapshot_date=snapshot_date, metrics_json=serialized)
                    self.session.add(row)
                    await self.session.flush()
                    return {col.name: getattr(row, col.name) for col in MetricsSnapshot.__table__.columns}
            except IntegrityError:
                existing = (
                    await self.session.execute(
                        select(MetricsSnapshot).where(MetricsSnapshot.snapshot_date == snapshot_date)
                    )
                ).scalar_one()

        existing.metrics_json = serialized
        existing.created_at = utcnow()
        await self.session.flush()
        return {col.name: getattr(existing, col.name) for col in MetricsSnapshot.__table__.columns}

    async def list_recent(self, limit: int = 30) -> list[dict[str, Any]]:
        stmt = (
            select(MetricsSnapshot)
            .order_by(MetricsSnapshot.snapshot_date.desc())
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [
            {col.name: getattr(r, col.name) for col in MetricsSnapshot.__table__.columns}
            for r in rows
        ]
