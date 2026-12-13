"""Repository for inbound replies and bounce notifications."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select, update

from oas.db.models import EmailSent, Prospect, Reply, utcnow
from oas.db.repositories.base import BaseRepository


class ReplyRepository(BaseRepository):
    """Typed reply persistence with Gmail message deduplication."""

    async def get_by_id(self, reply_id: int) -> dict[str, Any] | None:
        stmt = (
            select(
                Reply,
                Prospect.domain.label("prospect_domain"),
                Prospect.target_url.label("target_url"),
                Prospect.suggested_tool_url.label("suggested_tool_url"),
                EmailSent.subject.label("original_subject"),
                EmailSent.sent_at.label("original_sent_at"),
            )
            .outerjoin(Prospect, Reply.prospect_id == Prospect.id)
            .outerjoin(EmailSent, Reply.email_sent_id == EmailSent.id)
            .where(Reply.id == reply_id)
        )
        row = (await self.session.execute(stmt)).first()
        if row is None:
            return None
        data = self._model_to_dict(row[0])
        data["prospect_domain"] = row[1]
        data["target_url"] = row[2]
        data["suggested_tool_url"] = row[3]
        data["original_subject"] = row[4]
        data["original_sent_at"] = row[5]
        return data

    async def exists_by_gmail_or_message_id(
        self, gmail_message_id: str, message_id: str
    ) -> bool:
        stmt = select(Reply.id).where(
            (Reply.gmail_message_id == gmail_message_id) | (Reply.message_id == message_id)
        )
        return (await self.session.execute(stmt)).first() is not None

    async def create(self, reply: Reply) -> dict[str, Any]:
        self.session.add(reply)
        await self.session.flush()
        return self._model_to_dict(reply)

    async def list_filtered(
        self,
        *,
        classification: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        filters: list[Any] = []
        if classification and classification != "all":
            filters.append(Reply.classification == classification)
        if status and status != "all":
            filters.append(Reply.status == status)

        stmt = (
            select(
                Reply,
                Prospect.domain.label("prospect_domain"),
                Prospect.target_url.label("target_url"),
                EmailSent.subject.label("original_subject"),
            )
            .outerjoin(Prospect, Reply.prospect_id == Prospect.id)
            .outerjoin(EmailSent, Reply.email_sent_id == EmailSent.id)
            .where(*filters)
            .order_by(Reply.received_at.desc(), Reply.id.desc())
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(Reply.id)).where(*filters)

        rows = (await self.session.execute(stmt)).all()
        total = int((await self.session.execute(count_stmt)).scalar_one() or 0)
        items: list[dict[str, Any]] = []
        for row in rows:
            d = self._model_to_dict(row[0])
            d["prospect_domain"] = row[1]
            d["target_url"] = row[2]
            d["original_subject"] = row[3]
            items.append(d)
        return items, total

    async def count_unhandled(self) -> int:
        stmt = select(func.count(Reply.id)).where(Reply.status.in_(["new", "triaged"]))
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def count_since(
        self,
        since: datetime,
        classification: str | None = None,
        *,
        exclude_classifications: Sequence[str] | None = None,
        exclude_uncorrelated_other: bool = False,
    ) -> int:
        filters: list[Any] = [Reply.received_at >= since]
        if classification:
            filters.append(Reply.classification == classification)
        if exclude_classifications:
            filters.append(Reply.classification.notin_(list(exclude_classifications)))
        if exclude_uncorrelated_other:
            filters.append(
                or_(
                    Reply.classification != "other",
                    Reply.email_sent_id.is_not(None),
                    Reply.prospect_id.is_not(None),
                )
            )
        stmt = select(func.count(Reply.id)).where(*filters)
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def mark_handled(
        self, reply_id: int, *, actor_id: str, action_taken: str
    ) -> dict[str, Any] | None:
        stmt = (
            update(Reply)
            .where(Reply.id == reply_id)
            .values(
                status="handled",
                handled_by=actor_id,
                handled_at=utcnow(),
                action_taken=action_taken,
            )
            .returning(Reply)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def detach_workspace_account(self, account_id: int) -> int:
        stmt = (
            update(Reply)
            .where(Reply.workspace_account_id == account_id)
            .values(workspace_account_id=None)
        )
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    async def mark_thread_handled_by_reply(
        self,
        *,
        workspace_account_id: int,
        gmail_thread_id: str,
        actor_id: str,
        action_taken: str = "draft_human_reply",
    ) -> int:
        stmt = (
            update(Reply)
            .where(
                Reply.workspace_account_id == workspace_account_id,
                Reply.gmail_thread_id == gmail_thread_id,
                Reply.status.in_(["new", "triaged"]),
            )
            .values(
                status="handled",
                handled_by=actor_id,
                handled_at=utcnow(),
                action_taken=action_taken,
            )
        )
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    @staticmethod
    def _model_to_dict(model: Reply) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in Reply.__table__.columns}
