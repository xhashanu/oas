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

    async def list_by_target_domain(
        self,
        domain_id: int,
        domain: str,
        prospect_ids: list[int] | None = None,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clean = domain.strip().lower()
        cond = (EmailSent.target_domain_id == domain_id) | (
            func.lower(EmailSent.recipient_domain) == clean
        )
        if prospect_ids:
            cond = cond | EmailSent.prospect_id.in_(prospect_ids)
        stmt = (
            select(EmailSent)
            .where(cond)
            .order_by(func.coalesce(EmailSent.sent_at, EmailSent.created_at).desc(), EmailSent.id.desc())
            .limit(limit)
        )
        rows = list((await self.session.execute(stmt)).scalars().all())
        return [self._model_to_dict(r) for r in rows]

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

    async def count_domain_outbound_since(
        self,
        domain: str,
        since: datetime,
        *,
        exclude_email: str | None = None,
    ) -> int:
        filters: list[Any] = [
            EmailSent.recipient_domain == domain.strip().lower(),
            EmailSent.status.in_(["sending", "sent", "bounced_soft", "bounced_hard"]),
            func.coalesce(EmailSent.sent_at, EmailSent.created_at) >= since,
        ]
        if exclude_email:
            filters.append(EmailSent.to_email != exclude_email.strip().lower())
        stmt = select(func.count(func.distinct(EmailSent.to_email))).where(*filters)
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

    async def count_active_sending_days(
        self, workspace_account_id: int, *, since: datetime | None = None
    ) -> int:
        filters: list[Any] = [
            EmailSent.workspace_account_id == workspace_account_id,
            EmailSent.status.in_(["sent", "bounced_soft", "bounced_hard"]),
            EmailSent.sent_at.is_not(None),
        ]
        if since is not None:
            filters.append(EmailSent.sent_at >= since)
        stmt = select(func.count(func.distinct(func.date(EmailSent.sent_at)))).where(*filters)
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def count_delivered_since(self, workspace_account_id: int, since: datetime) -> int:
        """Count outbound messages sent (or bounce-finalized) since the start of a warmup phase."""
        stmt = select(func.count(EmailSent.id)).where(
            EmailSent.workspace_account_id == workspace_account_id,
            EmailSent.status.in_(["sent", "bounced_soft", "bounced_hard"]),
            EmailSent.sent_at.is_not(None),
            EmailSent.sent_at >= since,
        )
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def reserve_send(
        self,
        *,
        draft_id: int,
        prospect_id: int,
        workspace_account_id: int,
        step_number: int,
        template_variant: str = "default",
        sender_domain: str,
        from_email: str,
        to_email: str,
        recipient_domain: str,
        subject: str,
        message_id: str,
        unsubscribe_token: str,
        thread_id: str,
        target_domain_id: int | None = None,
    ) -> dict[str, Any] | None:
        """
        Insert a new emails_sent row or atomically reuse a previous 'failed' row.
        Returns None if draft_id already has status in ('sending', 'sent', 'bounced_hard', 'bounced_soft').
        """
        existing = await self.get_by_draft_id(draft_id)
        if existing is None:
            record = EmailSent(
                target_domain_id=target_domain_id,
                draft_id=draft_id,
                prospect_id=prospect_id,
                workspace_account_id=workspace_account_id,
                step_number=step_number,
                template_variant=template_variant,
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
                template_variant=template_variant,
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
        target_domain_id: int | None = None,
    ) -> dict[str, Any]:
        """Reserve an emails_sent record for a manual email or in-thread reply."""
        record = EmailSent(
            target_domain_id=target_domain_id,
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
        """Return contacted prospects eligible for Step 2 or Step 3 follow-up (no reply, wait window elapsed)."""
        cutoff = utcnow() - timedelta(days=wait_days)
        replied_subq = select(Reply.prospect_id).where(Reply.prospect_id.is_not(None))

        # Fetch sent campaign emails (steps 1..2) for contacted prospects with zero replies
        stmt = (
            select(
                Prospect.id.label("prospect_id"),
                Prospect.domain,
                Prospect.contact_email,
                Prospect.contact_name,
                Prospect.target_url,
                Prospect.broken_url,
                Prospect.suggested_tool_url,
                Prospect.discovery_mode,
                EmailSent.id.label("last_email_id"),
                EmailSent.step_number.label("last_step_sent"),
                EmailSent.sent_at.label("last_sent_at"),
                EmailSent.sender_domain,
                EmailSent.workspace_account_id,
                EmailSent.gmail_thread_id,
                EmailSent.template_variant.label("last_template_variant"),
            )
            .join(EmailSent, EmailSent.prospect_id == Prospect.id)
            .where(
                Prospect.status == "contacted",
                EmailSent.send_source == "campaign",
                EmailSent.status == "sent",
                EmailSent.step_number.in_([1, 2]),
                ~Prospect.id.in_(replied_subq),
            )
            .order_by(EmailSent.prospect_id.asc(), EmailSent.step_number.desc(), EmailSent.sent_at.desc())
        )
        raw_rows = await self.fetch_all_mappings(stmt)
        if not raw_rows:
            return []

        # Keep highest sent step per prospect
        latest_by_prospect: dict[int, dict[str, Any]] = {}
        for row in raw_rows:
            pid = int(row["prospect_id"])
            if pid not in latest_by_prospect:
                latest_by_prospect[pid] = row

        # Filter out prospects whose latest sent email hasn't passed wait_days or already has next_step draft
        prospect_ids = list(latest_by_prospect.keys())
        existing_drafts_stmt = select(Draft.prospect_id, Draft.step_number).where(
            Draft.prospect_id.in_(prospect_ids),
            Draft.step_number.in_([2, 3]),
            Draft.is_active.is_(True),
            Draft.status.in_(["pending", "approved", "queued_send", "sending", "sent", "rejected"]),
        )
        blocked_steps: set[tuple[int, int]] = {
            (int(pid), int(step))
            for pid, step in (await self.session.execute(existing_drafts_stmt)).all()
        }

        eligible: list[dict[str, Any]] = []
        for pid, row in latest_by_prospect.items():
            last_sent = row.get("last_sent_at")
            if last_sent is None or last_sent > cutoff:
                continue
            next_step = int(row["last_step_sent"]) + 1
            if next_step not in {2, 3}:
                continue
            if (pid, next_step) in blocked_steps:
                continue
            eligible.append({**row, "next_step": next_step})

        eligible.sort(key=lambda r: r["last_sent_at"])
        return eligible[:limit]

    async def variant_attribution_since(self, since: datetime) -> dict[str, Any]:
        """Compute exact last-touch reply and win attribution per template_variant (excluding OOO/bounces)."""
        sent_stmt = (
            select(
                EmailSent.id,
                EmailSent.prospect_id,
                EmailSent.step_number,
                EmailSent.template_variant,
                EmailSent.status,
                EmailSent.sent_at,
            )
            .where(
                EmailSent.send_source == "campaign",
                EmailSent.status.in_(["sent", "bounced_soft", "bounced_hard"]),
                EmailSent.sent_at.is_not(None),
                EmailSent.sent_at >= since,
            )
            .order_by(EmailSent.sent_at.asc(), EmailSent.id.asc())
        )
        sent_rows = (await self.session.execute(sent_stmt)).all()

        by_key: dict[tuple[str, int], dict[str, Any]] = {}
        email_index: dict[int, tuple[str, int]] = {}
        emails_by_prospect: dict[int, list[tuple[int, datetime, str, int]]] = {}
        for eid, pid, step_num, variant, status_val, sent_at in sent_rows:
            var = str(variant or "default")
            step = int(step_num or 1)
            key = (var, step)
            bucket = by_key.setdefault(
                key,
                {
                    "template_variant": var,
                    "step_number": step,
                    "sent": 0,
                    "hard_bounces": 0,
                    "replies": 0,
                    "positive_replies": 0,
                    "wins": 0,
                },
            )
            bucket["sent"] += 1
            if status_val == "bounced_hard":
                bucket["hard_bounces"] += 1
            email_index[int(eid)] = key
            if pid is not None and sent_at is not None:
                emails_by_prospect.setdefault(int(pid), []).append(
                    (int(eid), sent_at, var, step)
                )

        # Correlate replies (exclude OOO and bounce notifications from reply counts)
        reply_stmt = select(
            Reply.email_sent_id,
            Reply.prospect_id,
            Reply.classification,
            Reply.received_at,
        ).where(
            Reply.received_at >= since,
            Reply.classification.notin_(["ooo", "hard_bounce", "soft_bounce"]),
        )
        seen_reply_keys: set[tuple[int, str, int]] = set()
        for email_sent_id, pid, classification, received_at in (
            await self.session.execute(reply_stmt)
        ).all():
            target_key: tuple[str, int] | None = None
            target_eid: int | None = None
            if email_sent_id is not None and int(email_sent_id) in email_index:
                target_eid = int(email_sent_id)
                target_key = email_index[target_eid]
            elif pid is not None and int(pid) in emails_by_prospect:
                # Fallback to latest prior campaign email for this prospect
                prior = [
                    item
                    for item in emails_by_prospect[int(pid)]
                    if received_at is None or item[1] <= received_at
                ]
                if prior:
                    chosen = max(prior, key=lambda item: (item[1], item[0]))
                    target_eid = chosen[0]
                    target_key = (chosen[2], chosen[3])
            if target_key is None or target_eid is None:
                continue
            dedup_id = (target_eid, target_key[0], target_key[1])
            if dedup_id in seen_reply_keys:
                continue
            seen_reply_keys.add(dedup_id)
            by_key[target_key]["replies"] += 1
            if classification == "positive":
                by_key[target_key]["positive_replies"] += 1

        # Attribute won prospects strictly to last-touch sent campaign email
        if emails_by_prospect:
            won_stmt = select(Prospect.id).where(
                Prospect.id.in_(list(emails_by_prospect.keys())),
                Prospect.status == "won",
            )
            for (won_pid,) in (await self.session.execute(won_stmt)).all():
                touches = emails_by_prospect.get(int(won_pid))
                if not touches:
                    continue
                last_touch = max(touches, key=lambda item: (item[1], item[0]))
                by_key[(last_touch[2], last_touch[3])]["wins"] += 1

        def _finalize(row: dict[str, Any]) -> dict[str, Any]:
            sent_n = int(row["sent"])
            return {
                **row,
                "reply_rate": round(row["replies"] / sent_n, 4) if sent_n > 0 else 0.0,
                "win_rate": round(row["wins"] / sent_n, 4) if sent_n > 0 else 0.0,
                "bounce_rate": round(row["hard_bounces"] / sent_n, 4) if sent_n > 0 else 0.0,
            }

        by_variant_step = [
            _finalize(by_key[k]) for k in sorted(by_key.keys(), key=lambda item: (item[0], item[1]))
        ]

        rolled: dict[str, dict[str, Any]] = {}
        for row in by_key.values():
            var = str(row["template_variant"])
            agg = rolled.setdefault(
                var,
                {
                    "template_variant": var,
                    "sent": 0,
                    "hard_bounces": 0,
                    "replies": 0,
                    "positive_replies": 0,
                    "wins": 0,
                },
            )
            agg["sent"] += row["sent"]
            agg["hard_bounces"] += row["hard_bounces"]
            agg["replies"] += row["replies"]
            agg["positive_replies"] += row["positive_replies"]
            agg["wins"] += row["wins"]

        by_variant = [_finalize(rolled[k]) for k in sorted(rolled.keys())]
        return {"by_variant": by_variant, "by_variant_step": by_variant_step}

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
