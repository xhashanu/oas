"""Data-driven funnel reporting, overview metrics, and daily snapshot service."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from oas.config import Settings
from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import ReplyClassification
from oas.infra.search_providers import current_pacific_date_str
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.infra.site_adapters.mariadb_catalog import MariaDBCatalogAdapter
from oas.observability import (
    API_QUOTA_LIMIT_GAUGE,
    API_QUOTA_USED_GAUGE,
    SYNC_CALLS_SAVED_GAUGE,
)
from oas.services.sync_guard import SyncGuard, SyncOutcome

if TYPE_CHECKING:
    from oas.infra.telegram_client import TelegramHttpClient
    from oas.services.orchestrator_service import OrchestratorService
    from oas.services.outreach_service import OutreachService
    from oas.services.shared_context_service import SharedContextService
    from oas.services.workspace_service import WorkspaceService


class ReportingService:
    """Aggregate real outreach metrics, crawl-budget stats, and weekly/daily CEO briefs."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        catalog: SiteCatalogAdapter,
        settings: Settings | None = None,
        sync_guard: SyncGuard | None = None,
        outreach_service: OutreachService | None = None,
        workspace_service: WorkspaceService | None = None,
        telegram_client: TelegramHttpClient | None = None,
        orchestrator_service: OrchestratorService | None = None,
        shared_context_service: SharedContextService | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._catalog = catalog
        self._settings = settings
        self._sync_guard = sync_guard
        self._outreach = outreach_service
        self._workspaces = workspace_service
        self._telegram = telegram_client
        self._orchestrator = orchestrator_service
        self._shared_context = shared_context_service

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
            variant_curr = await uow.outreach.variant_attribution_since(since_curr)
            variant_28d = await uow.outreach.variant_attribution_since(since_prev)
            backlink_stats = await uow.backlinks.get_stats()
            domain_summary = await uow.target_domains.get_summary_counts()
            vault_summary = await uow.portal_credentials.get_summary_counts()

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
            "template_attribution": {
                "current": variant_curr,
                "window_28d": variant_28d,
            },
            "pending_actions": {
                "drafts_awaiting_approval": pending_drafts,
                "unhandled_replies": unhandled_replies,
                "backlink_pending_approval": backlink_stats["totals"]["pending_approval"],
                "backlink_needs_human": backlink_stats["totals"]["needs_human_action"],
                "unverified_profiles": vault_summary["unverified"] + vault_summary["needs_attention"],
            },
            "backlink_funnels": backlink_stats,
            "domain_summary": domain_summary,
            "vault_summary": vault_summary,
            "job_counts": job_counts,
        }

    async def collect_quota_and_sync_telemetry(self) -> dict[str, Any]:
        """Read daily external API quota burn + SyncGuard savings and sync Prometheus gauges."""
        day_pt = current_pacific_date_str()
        cfg = self._settings
        specs = (
            ("cse_quota", f"cse_quota:{day_pt}", cfg.google_cse_daily_limit if cfg else 100),
            (
                "gsc_inspect",
                f"gsc_inspect_quota:{day_pt}",
                cfg.gsc_inspect_daily_limit if cfg else 100,
            ),
            (
                "google_ads",
                f"google_ads_quota:{day_pt}",
                cfg.google_ads_daily_limit if cfg else 200,
            ),
            (
                "google_indexing",
                f"google_indexing_quota:{day_pt}",
                cfg.google_indexing_daily_limit if cfg else 200,
            ),
            (
                "email_verify_api",
                f"email_verify_api_quota:{day_pt}",
                cfg.verify_api_daily_limit if cfg else 100,
            ),
            (
                "browser_use",
                f"browser_use_quota:{day_pt}",
                cfg.browser_use_daily_limit if cfg else 15,
            ),
        )
        quotas: dict[str, dict[str, Any]] = {}
        sync_states: list[dict[str, Any]] = []
        async with self._uow_factory() as uow:
            for provider, counter_key, daily_limit in specs:
                used = int(await uow.config.get_counter(counter_key))
                limit_val = max(0, int(daily_limit))
                API_QUOTA_USED_GAUGE.labels(provider=provider).set(used)
                API_QUOTA_LIMIT_GAUGE.labels(provider=provider).set(limit_val)
                quotas[provider] = {
                    "used": used,
                    "daily_limit": limit_val,
                    "remaining": max(0, limit_val - used),
                    "date_pt": day_pt,
                }
            sync_states = await uow.sync_state.list_states()

        total_saved = 0
        resources: list[dict[str, Any]] = []
        for st in sync_states:
            rkey = str(st.get("resource_key") or "unknown")
            saved = int(st.get("calls_saved_count") or 0)
            total_saved += saved
            SYNC_CALLS_SAVED_GAUGE.labels(resource_key=rkey).set(saved)
            resources.append(
                {
                    "resource_key": rkey,
                    "calls_saved_count": saved,
                    "last_status": st.get("last_status"),
                    "last_synced_at": st.get("last_synced_at"),
                }
            )

        return {
            "quotas": quotas,
            "sync_savings": {
                "total_calls_saved": total_saved,
                "resources": resources,
            },
        }

    async def capture_daily_snapshot(
        self,
        *,
        force: bool = False,
        actor_id: str = "system",
        actor_scope: str = "agent:mcp",
    ) -> dict[str, Any]:
        """Snapshot outreach funnel + site catalog stats into metrics_snapshots (24h cooldown)."""
        _ = actor_id
        cooldown = (
            self._settings.sync_cooldown_snapshot_hours * 3600
            if self._settings is not None
            else 86400
        )

        async def _execute_snapshot(_state: dict[str, Any] | None) -> SyncOutcome:
            today = utcnow().date()
            overview = await self.get_overview_metrics(period_days=7)
            try:
                catalog_stats = await self._catalog.get_crawl_budget_stats()
            except Exception as exc:
                catalog_stats = {"source": "prod_db_unavailable", "error": str(exc)}

            warmup_eval: dict[str, Any] | None = None
            if self._outreach is not None:
                try:
                    warmup_eval = await self._outreach.evaluate_warmup_all()
                except Exception as exc:
                    warmup_eval = {"error": str(exc)}

            payload: dict[str, Any] = {
                "snapshot_date": today.isoformat(),
                "funnel": overview["current"],
                "template_attribution": overview.get("template_attribution", {}),
                "catalog": catalog_stats,
            }
            if warmup_eval is not None:
                payload["warmup_graduation"] = warmup_eval
            async with self._uow_factory() as uow:
                row = await uow.metrics.upsert_snapshot(today, payload)
                purged = await uow.api_cache.purge_expired()
            return SyncOutcome(payload={**row, "parsed": payload, "cache_purged": purged})

        if self._sync_guard is None:
            SyncGuard.assert_force_allowed(force, actor_scope)
            return (await _execute_snapshot(None)).payload

        res = await self._sync_guard.execute(
            "snapshot:daily",
            cooldown_seconds=cooldown,
            force=force,
            actor_scope=actor_scope,
            runner=_execute_snapshot,
        )
        if res.get("skipped"):
            async with self._uow_factory() as uow:
                recent = await uow.metrics.list_recent(limit=1)
                latest_parsed = await uow.metrics.get_latest_parsed()
            base = dict(recent[0]) if recent else {}
            return {**base, "parsed": latest_parsed, **res}
        return res

    async def generate_weekly_brief(self) -> dict[str, Any]:
        """Generate structured + Markdown weekly growth report from DB & metrics_snapshots."""
        overview = await self.get_overview_metrics(period_days=7)
        curr = overview["current"]
        pending = overview["pending_actions"]

        async with self._uow_factory() as uow:
            recent_snapshots = await uow.metrics.list_recent(limit=7)
            latest_parsed = await uow.metrics.get_latest_parsed()

        if latest_parsed and isinstance(latest_parsed.get("catalog"), dict):
            catalog_stats: dict[str, Any] = dict(latest_parsed["catalog"])
        elif isinstance(self._catalog, MariaDBCatalogAdapter):
            catalog_stats = {
                "source": "snapshot_pending",
                "note": "Run metrics snapshot to populate catalog stats",
            }
        else:
            try:
                catalog_stats = await self._catalog.get_crawl_budget_stats()
            except Exception as exc:
                catalog_stats = {"source": "prod_db_unavailable", "error": str(exc)}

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

        variant_rows = (
            overview.get("template_attribution", {})
            .get("current", {})
            .get("by_variant", [])
        )
        variant_md = ""
        if variant_rows:
            lines = [
                "## Template Variant A/B Attribution (7d)",
                "| Variant | Sent | Replies | Reply % | Wins | Win % | Bounce % |",
                "|---|---:|---:|---:|---:|---:|---:|",
            ]
            for vr in variant_rows:
                lines.append(
                    f"| `{vr['template_variant']}` | {vr['sent']} | {vr['replies']} | "
                    f"{vr['reply_rate']:.1%} | {vr['wins']} | {vr['win_rate']:.1%} | "
                    f"{vr['bounce_rate']:.1%} |"
                )
            variant_md = "\n".join(lines) + "\n\n"

        md = (
            f"# OAS Weekly Growth Brief\n\n"
            f"## 7-Day Outreach Funnel\n"
            f"- Drafts Created: **{curr['drafts_created']}**\n"
            f"- Emails Sent: **{curr['emails_sent']}**\n"
            f"- Replies Received: **{curr['replies_received']}**\n"
            f"- Links Won (Positive): **{curr['links_won']}**\n"
            f"- Bounce Rate: **{curr['bounce_rate']:.2%}**\n"
            f"- Opt-Outs: **{curr['opt_outs']}**\n\n"
            f"{variant_md}"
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

    async def generate_and_send_daily_ceo_brief(
        self,
        *,
        send_telegram: bool = True,
    ) -> dict[str, Any]:
        """Generate the 09:00 IST Daily Growth CEO Brief and optionally dispatch via Telegram."""
        digest = (
            await self._orchestrator.get_authority_digest()
            if self._orchestrator is not None
            else {}
        )
        pace = digest.get("growth_ceo_pace") or {}
        overview = await self.get_overview_metrics(period_days=7)
        pending = overview.get("pending_actions") or {}
        pending_human = int(pending.get("backlink_needs_human") or 0)

        async with self._uow_factory() as uow:
            w7 = await uow.analytics.aggregate_window(days=7)
            cycle_scorecard = await uow.agents.get_cycle_scorecard_summary()
            usage_today = await uow.agents.get_daily_usage_summary()

        mau_28d = int(pace.get("current_mau") or 0)
        target_mau = int(pace.get("target_mau") or 100_000)
        delta_pct = pace.get("mau_7d_delta_pct")
        delta_str = f"{delta_pct:+.1f}%" if delta_pct is not None else "n/a"
        daily_gap = float(pace.get("daily_pace_gap_to_100k") or 0.0)
        days_rem = int(pace.get("days_remaining") or 0)
        gsc_clicks_7d = int(w7.get("gsc_clicks") or 0)
        ga4_sessions_7d = int(w7.get("ga4_sessions") or 0)

        onpage_stats = cycle_scorecard.get("by_channel", {}).get("onpage_seo", {})
        onpage_keeps = int(onpage_stats.get("keep") or 0)
        onpage_rollbacks = int(onpage_stats.get("rollback") or 0)
        live_backlinks = int(digest.get("verified_live_backlinks") or 0)
        usd_spent = float(usage_today.get("est_cost_usd") or 0.0)
        usd_cap = float(self._settings.llm_daily_usd_cap) if self._settings else 2.0
        priority_shift = str(
            pace.get("recommended_priority_shift")
            or "Scale high-velocity direct funnels + striking-distance SEO"
        )

        lines = [
            f"MAU (28d): {mau_28d:,} / {target_mau:,} ({delta_str} vs 7d ago)",
            f"Sprint Pace: {days_rem}d left | Need +{daily_gap:,.1f} users/day",
            f"7d Traffic: {gsc_clicks_7d:,} GSC clicks | {ga4_sessions_7d:,} GA4 sessions",
            f"Authority: {live_backlinks} verified live links | On-Page: {onpage_keeps} keep / {onpage_rollbacks} rollback",
            f"Budget: ${usd_spent:.3f} / ${usd_cap:.2f} today",
            f"Human Gate Queue: {pending_human} Live Browser verification(s)",
            f"Priority #1: {priority_shift}",
        ]
        summary_text = "\n".join(lines)

        telegram_sent = False
        if send_telegram and self._telegram is not None and self._telegram.enabled:
            severity = "warning" if pending_human > 0 or onpage_rollbacks > 0 else "info"
            telegram_sent = await self._telegram.send_alert(
                title="OAS Growth CEO Brief (09:00 IST)",
                details=summary_text,
                severity=severity,
            )

        if self._shared_context is not None:
            await self._shared_context.publish(
                author_agent_slug="atlas",
                category="authority_metric",
                summary_text=f"Daily CEO Brief: MAU {mau_28d:,}/{target_mau:,}, {live_backlinks} live links — {priority_shift}",
                payload={
                    "mau_28d": mau_28d,
                    "target_mau": target_mau,
                    "live_backlinks": live_backlinks,
                    "pending_human": pending_human,
                    "telegram_sent": telegram_sent,
                },
                importance=8,
                ttl_hours=24,
            )

        return {
            "telegram_sent": telegram_sent,
            "mau_28d": mau_28d,
            "target_mau": target_mau,
            "mau_7d_delta_pct": delta_pct,
            "days_remaining": days_rem,
            "daily_pace_gap_to_100k": daily_gap,
            "gsc_clicks_7d": gsc_clicks_7d,
            "ga4_sessions_7d": ga4_sessions_7d,
            "verified_live_backlinks": live_backlinks,
            "onpage_keeps": onpage_keeps,
            "onpage_rollbacks": onpage_rollbacks,
            "usd_spent_today": usd_spent,
            "usd_daily_cap": usd_cap,
            "pending_human_verifications": pending_human,
            "priority_shift": priority_shift,
            "summary_text": summary_text,
        }
