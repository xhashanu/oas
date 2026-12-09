"""Repository for versioned email drafts."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update

from oas.db.models import Draft, EmailSent, Prospect, utcnow
from oas.db.repositories.base import BaseRepository


class DraftRepository(BaseRepository):
    """Versioned draft CRUD and atomic status transitions."""

    async def get_by_id(self, draft_id: int) -> dict[str, Any] | None:
        stmt = (
            select(
                Draft,
                Prospect.domain.label("prospect_domain"),
                Prospect.contact_email.label("contact_email"),
                Prospect.contact_name.label("contact_name"),
                Prospect.target_url.label("target_url"),
                Prospect.broken_url.label("broken_url"),
                Prospect.suggested_tool_url.label("suggested_tool_url"),
                Prospect.email_verification_status.label("email_verification_status"),
                Prospect.email_verified_at.label("email_verified_at"),
                Prospect.contact_source.label("contact_source"),
                Prospect.contact_confidence.label("contact_confidence"),
                Prospect.email_mx_provider.label("email_mx_provider"),
                Prospect.email_is_catch_all.label("email_is_catch_all"),
                Prospect.deliverability_score.label("deliverability_score"),
                Prospect.discovery_mode.label("discovery_mode"),
            )
            .join(Prospect, Draft.prospect_id == Prospect.id)
            .where(Draft.id == draft_id)
        )
        row = (await self.session.execute(stmt)).first()
        if row is None:
            return None
        draft_obj: Draft = row[0]
        data = self._model_to_dict(draft_obj)
        data["prospect_domain"] = row[1]
        data["contact_email"] = row[2]
        data["contact_name"] = row[3]
        data["target_url"] = row[4]
        data["broken_url"] = row[5]
        data["suggested_tool_url"] = row[6]
        data["email_verification_status"] = row[7]
        data["email_verified_at"] = row[8]
        data["contact_source"] = row[9]
        data["contact_confidence"] = row[10]
        data["email_mx_provider"] = row[11]
        data["email_is_catch_all"] = row[12]
        data["deliverability_score"] = row[13]
        data["discovery_mode"] = row[14]
        return data

    async def list_filtered(
        self,
        *,
        status: str | None = None,
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if active_only:
            filters.append(Draft.is_active.is_(True))
        if status and status != "all":
            filters.append(Draft.status == status)

        stmt = (
            select(
                Draft,
                Prospect.domain.label("prospect_domain"),
                Prospect.contact_email.label("contact_email"),
                Prospect.contact_name.label("contact_name"),
                Prospect.target_url.label("target_url"),
                Prospect.broken_url.label("broken_url"),
                Prospect.suggested_tool_url.label("suggested_tool_url"),
                Prospect.email_verification_status.label("email_verification_status"),
                Prospect.email_verified_at.label("email_verified_at"),
                Prospect.contact_source.label("contact_source"),
                Prospect.contact_confidence.label("contact_confidence"),
                Prospect.email_mx_provider.label("email_mx_provider"),
                Prospect.email_is_catch_all.label("email_is_catch_all"),
                Prospect.deliverability_score.label("deliverability_score"),
                Prospect.discovery_mode.label("discovery_mode"),
            )
            .join(Prospect, Draft.prospect_id == Prospect.id)
            .where(*filters)
            .order_by(Draft.created_at.desc(), Draft.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(Draft.id)).where(*filters)

        rows = (await self.session.execute(stmt)).all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        items: list[dict[str, Any]] = []
        for row in rows:
            d = self._model_to_dict(row[0])
            d["prospect_domain"] = row[1]
            d["contact_email"] = row[2]
            d["contact_name"] = row[3]
            d["target_url"] = row[4]
            d["broken_url"] = row[5]
            d["suggested_tool_url"] = row[6]
            d["email_verification_status"] = row[7]
            d["email_verified_at"] = row[8]
            d["contact_source"] = row[9]
            d["contact_confidence"] = row[10]
            d["email_mx_provider"] = row[11]
            d["email_is_catch_all"] = row[12]
            d["deliverability_score"] = row[13]
            d["discovery_mode"] = row[14]
            items.append(d)
        return items, total

    async def count_created_since(self, since: datetime) -> int:
        stmt = select(func.count(Draft.id)).where(Draft.created_at >= since)
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def count_pending(self) -> int:
        stmt = select(func.count(Draft.id)).where(
            Draft.status == "pending", Draft.is_active.is_(True)
        )
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def create_versioned(
        self,
        *,
        prospect_id: int,
        step_number: int,
        sender_domain: str,
        template_variant: str = "default",
        subject: str,
        body_text: str,
        body_html: str | None,
        body_hash: str,
        created_by: str,
        quality_warnings_json: str = "[]",
        quality_checked_at: datetime | None = None,
    ) -> dict[str, Any]:
        """Supersede any existing active draft for (prospect_id, step_number) and create next version."""
        max_ver_stmt = select(func.coalesce(func.max(Draft.version), 0)).where(
            Draft.prospect_id == prospect_id,
            Draft.step_number == step_number,
        )
        prev_version = int((await self.session.execute(max_ver_stmt)).scalar_one() or 0)

        if prev_version > 0:
            await self.session.execute(
                update(Draft)
                .where(
                    Draft.prospect_id == prospect_id,
                    Draft.step_number == step_number,
                    Draft.is_active.is_(True),
                )
                .values(is_active=False, status="superseded", updated_at=utcnow())
            )

        draft = Draft(
            prospect_id=prospect_id,
            step_number=step_number,
            version=prev_version + 1,
            is_active=True,
            sender_domain=sender_domain,
            template_variant=template_variant,
            subject=subject,
            body_text=body_text,
            body_html=body_html,
            body_hash=body_hash,
            quality_warnings_json=quality_warnings_json,
            quality_checked_at=quality_checked_at,
            status="pending",
            created_by=created_by,
        )
        self.session.add(draft)
        await self.session.flush()
        return self._model_to_dict(draft)

    async def transition_status(
        self,
        draft_id: int,
        *,
        expected_status: str,
        new_status: str,
        **extra: Any,
    ) -> dict[str, Any] | None:
        """Atomically transition draft status only if expected_status matches."""
        extra["status"] = new_status
        extra["updated_at"] = utcnow()
        stmt = (
            update(Draft)
            .where(Draft.id == draft_id, Draft.status == expected_status)
            .values(**extra)
            .returning(Draft)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def update_content(
        self,
        draft_id: int,
        *,
        subject: str | None = None,
        body_text: str | None = None,
        body_html: str | None = None,
        body_hash: str | None = None,
        quality_warnings_json: str | None = None,
        quality_checked_at: datetime | None = None,
    ) -> dict[str, Any] | None:
        values: dict[str, Any] = {"updated_at": utcnow()}
        if subject is not None:
            values["subject"] = subject
        if body_text is not None:
            values["body_text"] = body_text
        if body_html is not None:
            values["body_html"] = body_html
        if body_hash is not None:
            values["body_hash"] = body_hash
        if quality_warnings_json is not None:
            values["quality_warnings_json"] = quality_warnings_json
        if quality_checked_at is not None:
            values["quality_checked_at"] = quality_checked_at
        stmt = (
            update(Draft)
            .where(Draft.id == draft_id, Draft.status.in_(["pending", "approved", "failed"]))
            .values(**values)
            .returning(Draft)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def has_human_approved_prior_step(self, prospect_id: int, *, before_step: int) -> bool:
        """Return True when a prior outreach step on this prospect was human-approved and sent."""
        if before_step <= 1:
            return False
        stmt = (
            select(Draft.id)
            .join(EmailSent, EmailSent.draft_id == Draft.id)
            .where(
                Draft.prospect_id == prospect_id,
                Draft.step_number < before_step,
                Draft.approved_by.is_not(None),
                ~Draft.approved_by.startswith("auto:"),
                ~Draft.approved_by.startswith("system:"),
                EmailSent.status == "sent",
            )
            .limit(1)
        )
        return (await self.session.execute(stmt)).first() is not None

    async def cancel_for_prospect(self, prospect_id: int) -> list[int]:
        """Cancel all pending/approved/queued_send drafts for a prospect; return cancelled IDs."""
        stmt = (
            update(Draft)
            .where(
                Draft.prospect_id == prospect_id,
                Draft.status.in_(["pending", "approved", "queued_send"]),
            )
            .values(status="cancelled", updated_at=utcnow())
            .returning(Draft.id)
        )
        return [int(r[0]) for r in (await self.session.execute(stmt)).all()]

    async def list_approved_for_domain(self, sender_domain: str, limit: int) -> list[dict[str, Any]]:
        stmt = (
            select(Draft)
            .where(
                Draft.status == "approved",
                Draft.is_active.is_(True),
                Draft.sender_domain == sender_domain,
            )
            .order_by(Draft.approved_at.asc(), Draft.id.asc())
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    async def list_approved_for_domains(
        self, sender_domains: list[str], limit: int
    ) -> list[dict[str, Any]]:
        """List approved active drafts across any eligible sender domain."""
        if not sender_domains or limit <= 0:
            return []
        stmt = (
            select(Draft)
            .where(
                Draft.status == "approved",
                Draft.is_active.is_(True),
                Draft.sender_domain.in_(sender_domains),
            )
            .order_by(Draft.approved_at.asc(), Draft.id.asc())
            .limit(limit)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        return [self._model_to_dict(r) for r in rows]

    @staticmethod
    def _model_to_dict(model: Draft) -> dict[str, Any]:
        data = {col.name: getattr(model, col.name) for col in Draft.__table__.columns}
        try:
            parsed = json.loads(str(data.get("quality_warnings_json") or "[]"))
            data["quality_warnings"] = parsed if isinstance(parsed, list) else []
        except ValueError:
            data["quality_warnings"] = []
        return data
