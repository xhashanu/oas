"""Repository for outreach prospects."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Executable, and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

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
        broken_cond = (
            Prospect.broken_url.is_(None)
            if broken_url is None
            else Prospect.broken_url == broken_url
        )
        stmt = select(Prospect).where(
            Prospect.target_url == target_url,
            broken_cond,
        )
        return await self._row_to_dict(stmt)

    async def find_by_canonical_key(self, canonical_key: str) -> dict[str, Any] | None:
        stmt = (
            select(Prospect)
            .where(Prospect.canonical_key == canonical_key)
            .order_by(Prospect.id.asc())
            .limit(1)
        )
        return await self._row_to_dict(stmt)

    async def list_by_domain(self, domain: str, *, limit: int = 100) -> list[dict[str, Any]]:
        clean = domain.strip().lower()
        stmt = (
            select(Prospect)
            .where(func.lower(Prospect.domain) == clean)
            .order_by(Prospect.id.asc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

    async def list_by_target_domain(
        self, domain_id: int, domain: str, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        clean = domain.strip().lower()
        stmt = (
            select(Prospect)
            .where((Prospect.target_domain_id == domain_id) | (func.lower(Prospect.domain) == clean))
            .order_by(Prospect.updated_at.desc(), Prospect.id.desc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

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
        verification_status: str | None = None,
        discovery_mode: str | None = None,
        domain: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if status and status != "all":
            filters.append(Prospect.status == status)
        if verification_status and verification_status != "all":
            filters.append(Prospect.email_verification_status == verification_status)
        if discovery_mode and discovery_mode != "all":
            filters.append(Prospect.discovery_mode == discovery_mode)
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

    async def create_or_get(self, prospect: Prospect) -> tuple[dict[str, Any], bool]:
        """Insert prospect safely under unique (target_url, broken_url) and partial NULL index."""
        existing = await self.find_by_target_and_broken(prospect.target_url, prospect.broken_url)
        if existing is not None:
            return existing, False
        try:
            async with self.session.begin_nested():
                self.session.add(prospect)
                await self.session.flush()
            return self._model_to_dict(prospect), True
        except IntegrityError:
            found = await self.find_by_target_and_broken(prospect.target_url, prospect.broken_url)
            if found is not None:
                return found, False
            raise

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

    async def get_by_ids(self, prospect_ids: list[int]) -> list[dict[str, Any]]:
        if not prospect_ids:
            return []
        stmt = (
            select(Prospect)
            .where(Prospect.id.in_(prospect_ids))
            .order_by(Prospect.id.asc())
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

    async def list_unverified_candidates(self, *, limit: int = 50) -> list[dict[str, Any]]:
        stmt = (
            select(Prospect)
            .where(
                Prospect.contact_email.is_not(None),
                Prospect.status != "suppressed",
                Prospect.email_verification_status == "guess",
            )
            .order_by(Prospect.contact_confidence.desc(), Prospect.id.asc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

    async def list_due_won_link_checks(
        self,
        now: datetime | None = None,
        *,
        overdue_grace_hours: int = 6,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List overdue won prospects needing backlink verification (avoids colliding with scheduled jobs)."""
        ref_now = (now or utcnow()).replace(tzinfo=None)
        overdue_cutoff = ref_now - timedelta(hours=max(0, overdue_grace_hours))
        legacy_cutoff = ref_now - timedelta(days=3)
        stmt = (
            select(Prospect)
            .where(
                Prospect.status == "won",
                or_(
                    and_(
                        Prospect.link_next_check_at.is_not(None),
                        Prospect.link_next_check_at <= overdue_cutoff,
                    ),
                    and_(
                        Prospect.link_next_check_at.is_(None),
                        Prospect.link_verified_at.is_(None),
                        Prospect.updated_at <= legacy_cutoff,
                    ),
                ),
            )
            .order_by(Prospect.link_next_check_at.asc(), Prospect.id.asc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

    async def get_verification_counts(self) -> dict[str, int]:
        stmt = select(Prospect.email_verification_status, func.count(Prospect.id)).group_by(
            Prospect.email_verification_status
        )
        rows = (await self.session.execute(stmt)).all()
        counts = {"verified": 0, "risky": 0, "guess": 0, "invalid": 0}
        for verif_status, cnt in rows:
            counts[str(verif_status)] = int(cnt or 0)
        return counts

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
        data = {col.name: getattr(model, col.name) for col in Prospect.__table__.columns}
        try:
            parsed = json.loads(str(data.get("secondary_contacts_json") or "[]"))
            data["secondary_contacts"] = parsed if isinstance(parsed, list) else []
        except ValueError:
            data["secondary_contacts"] = []
        return data
