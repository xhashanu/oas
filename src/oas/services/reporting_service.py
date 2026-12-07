"""Data-driven funnel reporting, overview metrics, and daily snapshot service."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import ReplyClassification
from oas.infra.site_adapters.base import SiteCatalogAdapter


class ReportingService:
    """Aggregate real outreach metrics, crawl-budget stats, and weekly briefs."""

    def __init__(self, *, uow_factory: UoWFactory, catalog: SiteCatalogAdapter) -> None:
        self._uow_factory = uow_factory
        self._catalog = catalog

    async def get_overview_metrics(self, *, period_days: int = 7) -> dict[str, Any]:
        now = utcnow()
        since_curr = now - timedelta(days=period_days)
        since_prev = now - timedelta(days=period_days * 4)

        async with self._uow_factory() as uow:
            drafts_curr = await uow.drafts.count_created_since(since_curr)
            outreach_curr = await uow.outreach.funnel_counts_since(since_curr)
            replies_curr = await uow.replies.count_since(since_curr)
            won_curr = await uow.replies.count_since(
                since_curr, classification=ReplyClassification.POSITIVE.value
            )
            opt_outs_curr = await uow.suppression.count_opt_outs_since(since_curr)

            drafts_28d = await uow.drafts.count_created_since(since_prev)
            outreach_28d = await uow.outreach.funnel_counts_since(since_prev)
            replies_28d = await uow.replies.count_since(since_prev)
            won_28d = await uow.replies.count_since(
                since_prev, classification=ReplyClassification.POSITIVE.value
            )
            opt_outs_28d = await uow.suppression.count_opt_outs_since(since_prev)

            pending_drafts = await uow.drafts.count_pending()
            unhandled_replies = await uow.replies.count_unhandled()
            job_counts = await uow.jobs.count_by_status()

        return {
            "period_days": period_days,
            "current": {
                "drafts_created": drafts_curr,
                "emails_sent": outreach_curr["emails_sent"],
                "hard_bounces": outreach_curr["hard_bounces"],
                "bounce_rate": outreach_curr["bounce_rate"],
                "replies_received": replies_curr,
                "links_won": won_curr,
                "opt_outs": opt_outs_curr,
            },
            "window_28d": {
                "drafts_created": drafts_28d,
                "emails_sent": outreach_28d["emails_sent"],
                "hard_bounces": outreach_28d["hard_bounces"],
                "bounce_rate": outreach_28d["bounce_rate"],
                "replies_received": replies_28d,
                "links_won": won_28d,
                "opt_outs": opt_outs_28d,
            },
            "pending_actions": {
                "drafts_awaiting_approval": pending_drafts,
                "unhandled_replies": unhandled_replies,
            },
            "job_counts": job_counts,
        }

    async def capture_daily_snapshot(self) -> dict[str, Any]:
        """Snapshot outreach funnel + live site catalog stats into metrics_snapshots."""
        today = utcnow().date()
        overview = await self.get_overview_metrics(period_days=7)
        try:
            catalog_stats = await self._catalog.get_crawl_budget_stats()
        except Exception as exc:
            catalog_stats = {"source": "prod_db_unavailable", "error": str(exc)}

        payload = {
            "snapshot_date": today.isoformat(),
            "funnel": overview["current"],
            "catalog": catalog_stats,
        }
        async with self._uow_factory() as uow:
            row = await uow.metrics.upsert_snapshot(today, payload)
        return {**row, "parsed": payload}

    async def generate_weekly_brief(self) -> dict[str, Any]:
        """Generate structured + Markdown weekly growth report for Hermes / Owner."""
        overview = await self.get_overview_metrics(period_days=7)
        curr = overview["current"]
        pending = overview["pending_actions"]

        try:
            catalog_stats = await self._catalog.get_crawl_budget_stats()
        except Exception as exc:
            catalog_stats = {"source": "prod_db_unavailable", "error": str(exc)}

        async with self._uow_factory() as uow:
            recent_snapshots = await uow.metrics.list_recent(limit=7)

        priorities: list[str] = []
        if curr["bounce_rate"] > 0.03:
            priorities.append(f"Investigate deliverability: 7d bounce rate is {curr['bounce_rate']:.1%}.")
        if pending["drafts_awaiting_approval"] > 0:
            priorities.append(
                f"Review {pending['drafts_awaiting_approval']} pending drafts awaiting owner approval."
            )
        if pending["unhandled_replies"] > 0:
            priorities.append(f"Triage {pending['unhandled_replies']} unhandled inbound replies.")
        if not priorities:
            priorities.append("Queue fresh discovery queries and prepare follow-up drafts.")

        md = (
            f"# OAS Weekly Growth Brief\n\n"
            f"## 7-Day Outreach Funnel\n"
            f"- Drafts Created: **{curr['drafts_created']}**\n"
            f"- Emails Sent: **{curr['emails_sent']}**\n"
            f"- Replies Received: **{curr['replies_received']}**\n"
            f"- Links Won (Positive): **{curr['links_won']}**\n"
            f"- Bounce Rate: **{curr['bounce_rate']:.2%}**\n"
            f"- Opt-Outs: **{curr['opt_outs']}**\n\n"
            f"## Site Catalog / Crawl Stats\n"
            f"- Source: `{catalog_stats.get('source', 'unknown')}`\n"
            f"- Details: `{json.dumps(catalog_stats)}`\n\n"
            f"## Pending Owner Actions\n"
            f"- Drafts awaiting approval: **{pending['drafts_awaiting_approval']}**\n"
            f"- Unhandled replies: **{pending['unhandled_replies']}**\n\n"
            f"## Top Priorities\n"
            + "\n".join(f"{idx}. {p}" for idx, p in enumerate(priorities[:3], start=1))
        )
        return {
            "markdown": md,
            "metrics": overview,
            "catalog": catalog_stats,
            "priorities": priorities[:3],
            "snapshots_count": len(recent_snapshots),
        }
