"""Repository for transactional audit logging."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select

from oas.db.models import AuditLog
from oas.db.repositories.base import BaseRepository


class AuditRepository(BaseRepository):
    """Record and query immutable audit_log entries."""

    async def record(
        self,
        *,
        correlation_id: str,
        actor_id: str,
        actor_scope: str,
        action: str,
        entity_type: str,
        entity_id: str | int,
        before: Any = None,
        after: Any = None,
    ) -> None:
        entry = AuditLog(
            correlation_id=correlation_id,
            actor_id=actor_id,
            actor_scope=actor_scope,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id),
            before_json=json.dumps(before, default=str) if before is not None else None,
            after_json=json.dumps(after, default=str) if after is not None else None,
        )
        self.session.add(entry)
        await self.session.flush()

    async def list_recent(
        self,
        *,
        actor_scope: str | None = None,
        entity_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if actor_scope:
            filters.append(AuditLog.actor_scope.contains(actor_scope))
        if entity_type:
            filters.append(AuditLog.entity_type == entity_type)
        stmt = (
            select(AuditLog)
            .where(*filters)
            .order_by(AuditLog.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(AuditLog.id)).where(*filters)
        rows = (await self.session.execute(stmt)).scalars().all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        return [
            {col.name: getattr(r, col.name) for col in AuditLog.__table__.columns} for r in rows
        ], total
