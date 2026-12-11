"""Repository for normalized suppression entries."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select

from oas.db.models import SuppressionEntry
from oas.db.repositories.base import BaseRepository
from oas.domain.guardrails import extract_domain_chain


class SuppressionRepository(BaseRepository):
    """Manage email and domain suppression entries with domain-chain lookup."""

    async def find_matching_values(self, email_or_domain: str) -> set[str]:
        """Return matching suppressed entries across email and parent domain chain."""
        candidates = extract_domain_chain(email_or_domain)
        if not candidates:
            return set()
        stmt = select(SuppressionEntry.value).where(SuppressionEntry.value.in_(candidates))
        return {str(row[0]) for row in (await self.session.execute(stmt)).all()}

    async def upsert_entry(
        self,
        *,
        entry_type: str,
        value: str,
        reason: str,
        source_ref: str | None = None,
        update_existing_reason: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Idempotently add a suppression entry; returns (entry_dict, created)."""
        normalized = value.strip().lower()
        existing = (
            await self.session.execute(
                select(SuppressionEntry).where(SuppressionEntry.value == normalized)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if update_existing_reason and existing.reason != reason:
                existing.reason = reason
                if source_ref:
                    existing.source_ref = source_ref
                await self.session.flush()
            return self._model_to_dict(existing), False

        entry = SuppressionEntry(
            entry_type=entry_type,
            value=normalized,
            reason=reason,
            source_ref=source_ref,
        )
        self.session.add(entry)
        await self.session.flush()
        return self._model_to_dict(entry), True

    async def list_all(self, *, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        stmt = (
            select(SuppressionEntry)
            .order_by(SuppressionEntry.created_at.desc(), SuppressionEntry.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(SuppressionEntry.id))
        rows = (await self.session.execute(stmt)).scalars().all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        return [self._model_to_dict(r) for r in rows], total

    async def count_opt_outs_since(self, since: datetime) -> int:
        stmt = select(func.count(SuppressionEntry.id)).where(
            SuppressionEntry.reason == "opt_out",
            SuppressionEntry.created_at >= since,
        )
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def delete_by_id(self, entry_id: int) -> bool:
        res = await self.session.execute(
            delete(SuppressionEntry).where(SuppressionEntry.id == entry_id)
        )
        return int(getattr(res, "rowcount", 0) or 0) > 0

    async def delete_by_value(self, value: str) -> bool:
        normalized = value.strip().lower()
        if not normalized:
            return False
        res = await self.session.execute(
            delete(SuppressionEntry).where(SuppressionEntry.value == normalized)
        )
        return int(getattr(res, "rowcount", 0) or 0) > 0

    @staticmethod
    def _model_to_dict(model: SuppressionEntry) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in SuppressionEntry.__table__.columns}
