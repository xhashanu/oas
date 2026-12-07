"""Repository for transactional outbox events."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update

from oas.db.models import OutboxEvent, utcnow
from oas.db.repositories.base import BaseRepository


class OutboxRepository(BaseRepository):
    """Store and claim outbox_events for WebSocket and Telegram fan-out."""

    async def emit(self, event_type: str, payload: dict[str, Any]) -> OutboxEvent:
        event = OutboxEvent(
            event_type=event_type,
            payload_json=json.dumps(payload, default=str),
            status="pending",
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def list_due(self, limit: int = 50) -> list[dict[str, Any]]:
        now = utcnow()
        stmt = (
            select(OutboxEvent)
            .where(OutboxEvent.status == "pending", OutboxEvent.next_attempt_at <= now)
            .order_by(OutboxEvent.id.asc())
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [
            {col.name: getattr(r, col.name) for col in OutboxEvent.__table__.columns} for r in rows
        ]

    async def mark_dispatched(self, event_id: int) -> None:
        await self.session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == event_id)
            .values(status="dispatched")
        )

    async def mark_retry_or_failed(self, event_id: int, max_attempts: int = 5) -> None:
        row = await self.session.get(OutboxEvent, event_id)
        if row is None:
            return
        row.attempts += 1
        if row.attempts >= max_attempts:
            row.status = "failed"
        else:
            row.next_attempt_at = utcnow() + timedelta(seconds=min(2**row.attempts * 5, 300))
        await self.session.flush()
