"""Repository for outbound email logs, rolling 24h metrics, and follow-up eligibility."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update

from oas.db.models import Draft, EmailSent, Prospect, Reply, utcnow
from oas.db.repositories.base import BaseRepository


class OutreachRepository(BaseRepository):
    """Idempotent outbound tracking and rolling window metrics."""

    async def get_by_draft_id(self, draft_id: int) -> dict[str, Any] | None:
        stmt = select(EmailSent).where(EmailSent.draft_id == draft_id)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def get_by_unsubscribe_token(self, token: str) -> dict[str, Any] | None:
        stmt = select(EmailSent).where(EmailSent.unsubscribe_token == token)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def get_by_client_request_id(self, client_request_id: str) -> dict[str, Any] | None:
        stmt = select(EmailSent).where(EmailSent.client_request_id == client_request_id)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def get_step1_thread(self, prospect_id: int) -> dict[str, Any] | None:
        stmt = (
            select(EmailSent)
            .where(EmailSent.prospect_id == prospect_id, EmailSent.status == "sent")
            .order_by(EmailSent.step_number.asc(), EmailSent.id.asc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def find_for_reply_correlation(
        self,
        *,
        gmail_thread_id: str | None,
        candidate_message_ids: list[str],
        from_email: str | None,
        lookback_days: int = 60,
    ) -> dict[str, Any] | None:
        """Correlate an inbound message via gmail_thread_id, Message-ID headers, or recent recipient."""
        if gmail_thread_id:
            stmt = (
                select(EmailSent)
                .where(EmailSent.gmail_thread_id == gmail_thread_id)
                .order_by(EmailSent.id.desc())
                .limit(1)
            )
            row = (await self.session.execute(stmt)).scalar_one_or_none()
            if row is not None:
                return self._model_to_dict(row)

        if candidate_message_ids:
            stmt = (
                select(EmailSent)
                .where(EmailSent.message_id.in_(candidate_message_ids))
                .order_by(EmailSent.id.desc())
                .limit(1)
            )
            row = (await self.session.execute(stmt)).scalar_one_or_none()
            if row is not None:
                return self._model_to_dict(row)

        if from_email:
            cutoff = utcnow() - timedelta(days=lookback_days)
            stmt = (
                select(EmailSent)
                .where(
                    EmailSent.to_email == from_email.strip().lower(),
                    EmailSent.sent_at >= cutoff,
                )
                .order_by(EmailSent.sent_at.desc())
                .limit(1)
            )
            row = (await self.session.execute(stmt)).scalar_one_or_none()
            if row is not None:
                return self._model_to_dict(row)

        return None

    async def count_sent_since(
        self,
        *,
        workspace_account_id: int | None = None,
        since: datetime,
    ) -> int:
        filters: list[Any] = [
            EmailSent.status.in_(["sending", "sent", "bounced_soft", "bounced_hard"]),
            func.coalesce(EmailSent.sent_at, EmailSent.created_at) >= since,
        ]
        if workspace_account_id is not None:
            filters.append(EmailSent.workspace_account_id == workspace_account_id)
        stmt = select(func.count(EmailSent.id)).where(*filters)
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def count_domain_outbound_since(self, domain: str, since: datetime) -> int:
        stmt = select(func.count(EmailSent.id)).where(
            EmailSent.recipient_domain == domain.strip().lower(),
            EmailSent.status.in_(["sending", "sent", "bounced_soft", "bounced_hard"]),
            func.coalesce(EmailSent.sent_at, EmailSent.created_at) >= since,
        )
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def bounce_stats_since(self, workspace_account_id: int, since: datetime) -> tuple[int, int]:
        """Return (bounced_hard_count, total_sent_count) for rolling bounce rate."""
        total_stmt = select(func.count(EmailSent.id)).where(
            EmailSent.workspace_account_id == workspace_account_id,
            EmailSent.status.in_(["sent", "bounced_soft", "bounced_hard"]),
            EmailSent.sent_at >= since,
        )
        bounced_stmt = select(func.count(EmailSent.id)).where(
            EmailSent.workspace_account_id == workspace_account_id,
            EmailSent.status == "bounced_hard",
            EmailSent.sent_at >= since,
        )
        total = int((await self.session.execute(total_stmt)).scalar_one() or 0)
        bounced = int((await self.session.execute(bounced_stmt)).scalar_one() or 0)
        return bounced, total

    async def count_active_sending_days(self, workspace_account_id: int) -> int:
        stmt = select(func.count(func.distinct(func.date(EmailSent.sent_at)))).where(
            EmailSent.workspace_account_id == workspace_account_id,
            EmailSent.status.in_(["sent", "bounced_soft", "bounced_hard"]),
            EmailSent.sent_at.is_not(None),
        )
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def reserve_send(
        self,
        *,
        draft_id: int,
        prospect_id: int,
        workspace_account_id: int,
        step_number: int,
        sender_domain: str,
        from_email: str,
        to_email: str,
        recipient_domain: str,
        subject: str,
        message_id: str,
        unsubscribe_token: str,
        thread_id: str,
    ) -> dict[str, Any] | None:
        """
        Insert a new emails_sent row or atomically reuse a previous 'failed' row.
        Returns None if draft_id already has status in ('sending', 'sent', 'bounced_hard', 'bounced_soft').
        """
        existing = await self.get_by_draft_id(draft_id)
        if existing is None:
            record = EmailSent(
                draft_id=draft_id,
                prospect_id=prospect_id,
                workspace_account_id=workspace_account_id,
                step_number=step_number,
                sender_domain=sender_domain,
                from_email=from_email,
                to_email=to_email.strip().lower(),
                recipient_domain=recipient_domain.strip().lower(),
                subject=subject,
                message_id=message_id,
                unsubscribe_token=unsubscribe_token,
                thread_id=thread_id,
                status="sending",
            )
            self.session.add(record)
            await self.session.flush()
            return self._model_to_dict(record)

        if existing["status"] != "failed":
            return None

        stmt = (
            update(EmailSent)
            .where(EmailSent.draft_id == draft_id, EmailSent.status == "failed")
            .values(
                workspace_account_id=workspace_account_id,
                sender_domain=sender_domain,
                from_email=from_email,
                to_email=to_email.strip().lower(),
                recipient_domain=recipient_domain.strip().lower(),
                subject=subject,
                message_id=message_id,
                thread_id=thread_id,
                status="sending",
                error_message=None,
            )
            .returning(EmailSent)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def reserve_manual_send(
        self,
        *,
        workspace_account_id: int,
        prospect_id: int | None,
        send_source: str,
        client_request_id: str | None,
        sender_domain: str,
        from_email: str,
        to_email: str,
        recipient_domain: str,
        subject: str,
        message_id: str,
        unsubscribe_token: str | None,
        thread_id: str,
    ) -> dict[str, Any]:
        """Reserve an emails_sent record for a manual email or in-thread reply."""
        record = EmailSent(
            draft_id=None,
            prospect_id=prospect_id,
            workspace_account_id=workspace_account_id,
            send_source=send_source,
            client_request_id=client_request_id,
            step_number=0,
            sender_domain=sender_domain,
            from_email=from_email,
            to_email=to_email.strip().lower(),
            recipient_domain=recipient_domain.strip().lower(),
            subject=subject,
            message_id=message_id,
            unsubscribe_token=unsubscribe_token,
            thread_id=thread_id,
            status="sending",
        )
        self.session.add(record)
        await self.session.flush()
        return self._model_to_dict(record)

    async def mark_sent(
        self,
        email_id: int,
        *,
        gmail_message_id: str,
        gmail_thread_id: str,
    ) -> dict[str, Any] | None:
        stmt = (
            update(EmailSent)
            .where(EmailSent.id == email_id)
            .values(
                status="sent",
                gmail_message_id=gmail_message_id,
                gmail_thread_id=gmail_thread_id,
                sent_at=utcnow(),
                error_message=None,
            )
            .returning(EmailSent)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def mark_failed(self, email_id: int, error_message: str) -> dict[str, Any] | None:
        stmt = (
            update(EmailSent)
            .where(EmailSent.id == email_id)
            .values(status="failed", error_message=error_message[:2000])
            .returning(EmailSent)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def detach_workspace_account(self, account_id: int) -> int:
        """Preserve historical sent/unsubscribe records while detaching a deleted account."""
        stmt = (
            update(EmailSent)
            .where(EmailSent.workspace_account_id == account_id)
            .values(workspace_account_id=None)
        )
        res = await self.session.execute(stmt)
        return int(getattr(res, "rowcount", 0) or 0)

    async def mark_bounced(
        self,
        email_id: int,
        *,
        bounce_type: str,
        diagnostic: str,
    ) -> dict[str, Any] | None:
        status_val = "bounced_hard" if bounce_type == "hard" else "bounced_soft"
        stmt = (
            update(EmailSent)
            .where(EmailSent.id == email_id)
            .values(
                status=status_val,
                bounced_at=utcnow(),
                bounce_type=bounce_type,
                bounce_diagnostic=diagnostic[:2000],
            )
            .returning(EmailSent)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._model_to_dict(row) if row is not None else None

    async def list_followup_candidates(
        self, *, wait_days: int = 5, limit: int = 25
    ) -> list[dict[str, Any]]:
        """Return prospects sent step 1 >= wait_days ago with no replies and no active step 2 draft."""
        cutoff = utcnow() - timedelta(days=wait_days)
        replied_subq = select(Reply.prospect_id).where(Reply.prospect_id.is_not(None))
        step2_subq = select(Draft.prospect_id).where(
            Draft.step_number >= 2,
            Draft.is_active.is_(True),
            Draft.status.in_(["pending", "approved", "queued_send", "sending", "sent"]),
        )
        stmt = (
            select(
                Prospect.id.label("prospect_id"),
                Prospect.domain,
                Prospect.contact_email,
                Prospect.contact_name,
                Prospect.target_url,
                Prospect.broken_url,
                Prospect.suggested_tool_url,
                EmailSent.id.label("last_email_id"),
                EmailSent.sent_at.label("last_sent_at"),
                EmailSent.sender_domain,
                EmailSent.gmail_thread_id,
            )
            .join(EmailSent, EmailSent.prospect_id == Prospect.id)
            .where(
                Prospect.status == "contacted",
                EmailSent.status == "sent",
                EmailSent.step_number == 1,
                EmailSent.sent_at <= cutoff,
                ~Prospect.id.in_(replied_subq),
                ~Prospect.id.in_(step2_subq),
            )
            .order_by(EmailSent.sent_at.asc())
            .limit(limit)
        )
        return await self.fetch_all_mappings(stmt)

    async def funnel_counts_since(self, since: datetime) -> dict[str, Any]:
        sent_stmt = select(func.count(EmailSent.id)).where(
            EmailSent.send_source == "campaign",
            EmailSent.status.in_(["sent", "bounced_soft", "bounced_hard"]),
            EmailSent.sent_at >= since,
        )
        bounced_stmt = select(func.count(EmailSent.id)).where(
            EmailSent.send_source == "campaign",
            EmailSent.status == "bounced_hard",
            EmailSent.bounced_at >= since,
        )
        sent_count = int((await self.session.execute(sent_stmt)).scalar_one() or 0)
        bounced_count = int((await self.session.execute(bounced_stmt)).scalar_one() or 0)
        bounce_rate = (bounced_count / sent_count) if sent_count > 0 else 0.0
        return {
            "emails_sent": sent_count,
            "hard_bounces": bounced_count,
            "bounce_rate": round(bounce_rate, 4),
        }

    @staticmethod
    def _model_to_dict(model: EmailSent) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in EmailSent.__table__.columns}
