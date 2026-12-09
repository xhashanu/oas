"""Repository for per-domain MX provider, catch-all status, and email pattern intelligence."""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError

from oas.db.models import DomainEmailIntel, utcnow
from oas.db.repositories.base import BaseRepository


class DomainEmailIntelRepository(BaseRepository):
    """Persist learned email formats and MX/catch-all characteristics per domain."""

    async def get_by_domain(self, domain: str) -> dict[str, Any] | None:
        clean = domain.strip().lower()
        if not clean:
            return None
        row = await self.session.get(DomainEmailIntel, clean)
        return self._model_to_dict(row) if row is not None else None

    async def upsert_intel(
        self,
        domain: str,
        *,
        mx_provider: str | None = None,
        is_catch_all: bool | None = None,
        learned_pattern: str | None = None,
        pattern_confidence: float | None = None,
    ) -> dict[str, Any]:
        clean = domain.strip().lower()
        now = utcnow()
        existing = await self.session.get(DomainEmailIntel, clean)
        if existing is None:
            try:
                async with self.session.begin_nested():
                    row = DomainEmailIntel(
                        domain=clean[:255],
                        mx_provider=mx_provider,
                        is_catch_all=is_catch_all,
                        learned_pattern=learned_pattern,
                        pattern_confidence=float(pattern_confidence or 0.0),
                        checked_at=now,
                    )
                    self.session.add(row)
                    await self.session.flush()
                    return self._model_to_dict(row)
            except IntegrityError:
                existing = await self.session.get(DomainEmailIntel, clean)

        assert existing is not None
        if mx_provider is not None:
            existing.mx_provider = mx_provider
        if is_catch_all is not None:
            existing.is_catch_all = is_catch_all
        if learned_pattern is not None:
            new_conf = float(pattern_confidence or 0.0)
            if existing.learned_pattern is None or new_conf >= float(existing.pattern_confidence or 0.0):
                existing.learned_pattern = learned_pattern
                existing.pattern_confidence = new_conf
        existing.checked_at = now
        await self.session.flush()
        return self._model_to_dict(existing)

    @staticmethod
    def _model_to_dict(model: DomainEmailIntel) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in DomainEmailIntel.__table__.columns}
