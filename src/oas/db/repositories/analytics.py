"""Repository for GA4/GSC daily metrics, page metrics, opportunities, and anomaly detection."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError

from oas.db.models import SeoDailyMetric, SeoPageMetric, utcnow
from oas.db.repositories.base import BaseRepository


class AnalyticsRepository(BaseRepository):
    """Persist and query site-wide and page-level SEO/GA4 metrics scoped by account and property."""

    async def upsert_daily_metric(
        self,
        *,
        metric_date: date,
        source: str,
        workspace_account_id: int | None = None,
        property_key: str = "default",
        clicks: int | None = None,
        impressions: int | None = None,
        ctr: float | None = None,
        avg_position: float | None = None,
        sessions: int | None = None,
        engaged_sessions: int | None = None,
        active_users: int | None = None,
        conversions: int | None = None,
        indexed_pages: int | None = None,
        raw_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_prop = property_key.strip() or "default"
        serialized_raw = json.dumps(raw_payload or {}, default=str)
        existing = (
            await self.session.execute(
                select(SeoDailyMetric).where(
                    SeoDailyMetric.metric_date == metric_date,
                    SeoDailyMetric.source == source,
                    SeoDailyMetric.property_key == clean_prop,
                )
            )
        ).scalar_one_or_none()

        if existing is None:
            try:
                async with self.session.begin_nested():
                    row = SeoDailyMetric(
                        workspace_account_id=workspace_account_id,
                        property_key=clean_prop,
                        metric_date=metric_date,
                        source=source,
                        clicks=clicks,
                        impressions=impressions,
                        ctr=ctr,
                        avg_position=avg_position,
                        sessions=sessions,
                        engaged_sessions=engaged_sessions,
                        active_users=active_users,
                        conversions=conversions,
                        indexed_pages=indexed_pages,
                        raw_json=serialized_raw,
                        fetched_at=utcnow(),
                    )
                    self.session.add(row)
                    await self.session.flush()
                    return self._daily_to_dict(row)
            except IntegrityError:
                existing = (
                    await self.session.execute(
                        select(SeoDailyMetric).where(
                            SeoDailyMetric.metric_date == metric_date,
                            SeoDailyMetric.source == source,
                            SeoDailyMetric.property_key == clean_prop,
                        )
                    )
                ).scalar_one()

        if workspace_account_id is not None:
            existing.workspace_account_id = workspace_account_id
        if clicks is not None:
            existing.clicks = clicks
        if impressions is not None:
            existing.impressions = impressions
        if ctr is not None:
            existing.ctr = ctr
        if avg_position is not None:
            existing.avg_position = avg_position
        if sessions is not None:
            existing.sessions = sessions
        if engaged_sessions is not None:
            existing.engaged_sessions = engaged_sessions
        if active_users is not None:
            existing.active_users = active_users
        if conversions is not None:
            existing.conversions = conversions
        if indexed_pages is not None:
            existing.indexed_pages = indexed_pages
        if raw_payload is not None:
            existing.raw_json = serialized_raw
        existing.fetched_at = utcnow()
        await self.session.flush()
        return self._daily_to_dict(existing)

    async def upsert_page_metrics_batch(
        self,
        rows: list[dict[str, Any]],
        *,
        source: str,
        workspace_account_id: int | None = None,
        property_key: str = "default",
    ) -> int:
        """Upsert page-level metrics scoped by (metric_date, page_url, source, property_key)."""
        clean_prop = property_key.strip() or "default"
        processed = 0
        now = utcnow()
        for item in rows:
            metric_date: date = item["metric_date"]
            page_url = str(item["page_url"])
            existing = (
                await self.session.execute(
                    select(SeoPageMetric).where(
                        SeoPageMetric.metric_date == metric_date,
                        SeoPageMetric.page_url == page_url,
                        SeoPageMetric.source == source,
                        SeoPageMetric.property_key == clean_prop,
                    )
                )
            ).scalar_one_or_none()

            if existing is None:
                try:
                    async with self.session.begin_nested():
                        model = SeoPageMetric(
                            workspace_account_id=workspace_account_id,
                            source=source,
                            property_key=clean_prop,
                            metric_date=metric_date,
                            page_url=page_url,
                            gsc_clicks=int(item.get("gsc_clicks") or 0) if source == "gsc" else 0,
                            gsc_impressions=(
                                int(item.get("gsc_impressions") or 0) if source == "gsc" else 0
                            ),
                            gsc_ctr=float(item.get("gsc_ctr") or 0.0) if source == "gsc" else 0.0,
                            gsc_position=(
                                float(item["gsc_position"])
                                if source == "gsc" and item.get("gsc_position") is not None
                                else None
                            ),
                            ga4_sessions=(
                                int(item.get("ga4_sessions") or 0) if source == "ga4" else 0
                            ),
                            ga4_engagement_rate=(
                                float(item["ga4_engagement_rate"])
                                if source == "ga4" and item.get("ga4_engagement_rate") is not None
                                else None
                            ),
                            top_query=item.get("top_query") if source == "gsc" else None,
                            updated_at=now,
                        )
                        self.session.add(model)
                        await self.session.flush()
                        processed += 1
                        continue
                except IntegrityError:
                    existing = (
                        await self.session.execute(
                            select(SeoPageMetric).where(
                                SeoPageMetric.metric_date == metric_date,
                                SeoPageMetric.page_url == page_url,
                                SeoPageMetric.source == source,
                                SeoPageMetric.property_key == clean_prop,
                            )
                        )
                    ).scalar_one()

            if workspace_account_id is not None:
                existing.workspace_account_id = workspace_account_id
            if source == "gsc":
                existing.gsc_clicks = int(item.get("gsc_clicks") or 0)
                existing.gsc_impressions = int(item.get("gsc_impressions") or 0)
                existing.gsc_ctr = float(item.get("gsc_ctr") or 0.0)
                if item.get("gsc_position") is not None:
                    existing.gsc_position = float(item["gsc_position"])
                if item.get("top_query"):
                    existing.top_query = str(item["top_query"])[:500]
            elif source == "ga4":
                existing.ga4_sessions = int(item.get("ga4_sessions") or 0)
                if item.get("ga4_engagement_rate") is not None:
                    existing.ga4_engagement_rate = float(item["ga4_engagement_rate"])
            existing.updated_at = now
            await self.session.flush()
            processed += 1
        return processed

    async def get_latest_inspection_for_url(
        self, page_url: str, *, property_key: str | None = None
    ) -> dict[str, Any] | None:
        filters: list[Any] = [
            SeoPageMetric.page_url == page_url,
            SeoPageMetric.index_verdict.is_not(None),
        ]
        if property_key:
            filters.append(SeoPageMetric.property_key.in_([property_key, "default"]))
        stmt = (
            select(SeoPageMetric)
            .where(*filters)
            .order_by(SeoPageMetric.metric_date.desc(), SeoPageMetric.id.desc())
            .limit(1)
        )
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        return self._page_to_dict(row) if row is not None else None

    async def save_page_inspection(
        self,
        *,
        page_url: str,
        target_date: date,
        index_verdict: str,
        coverage_state: str | None,
        workspace_account_id: int | None = None,
        property_key: str = "default",
    ) -> dict[str, Any]:
        """Persist URL inspection verdict on latest GSC row for (page_url, property_key)."""
        clean_prop = property_key.strip() or "default"
        row = (
            await self.session.execute(
                select(SeoPageMetric)
                .where(
                    SeoPageMetric.page_url == page_url,
                    SeoPageMetric.source == "gsc",
                    SeoPageMetric.property_key == clean_prop,
                )
                .order_by(SeoPageMetric.metric_date.desc(), SeoPageMetric.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if row is None:
            row = SeoPageMetric(
                workspace_account_id=workspace_account_id,
                source="gsc",
                property_key=clean_prop,
                metric_date=target_date,
                page_url=page_url,
                index_verdict=index_verdict,
                coverage_state=coverage_state,
                updated_at=utcnow(),
            )
            self.session.add(row)
        else:
            row.index_verdict = index_verdict
            row.coverage_state = coverage_state
            row.updated_at = utcnow()
        await self.session.flush()
        return self._page_to_dict(row)

    async def list_synced_scopes(self, *, account_id: int | None = None) -> dict[str, list[str]]:
        """Return distinct property_keys synced in seo_daily_metrics/seo_page_metrics."""
        daily_filters: list[Any] = [SeoDailyMetric.source.in_(("gsc", "ga4"))]
        page_filters: list[Any] = [SeoPageMetric.source.in_(("gsc", "ga4"))]
        if account_id is not None:
            daily_filters.append(SeoDailyMetric.workspace_account_id == account_id)
            page_filters.append(SeoPageMetric.workspace_account_id == account_id)

        ga4_set: set[str] = set()
        gsc_set: set[str] = set()

        for src, pkey in (
            await self.session.execute(
                select(SeoDailyMetric.source, SeoDailyMetric.property_key)
                .where(*daily_filters)
                .distinct()
            )
        ).all():
            if str(pkey) == "default":
                continue
            if src == "ga4":
                ga4_set.add(str(pkey))
            elif src == "gsc":
                gsc_set.add(str(pkey))

        for src, pkey in (
            await self.session.execute(
                select(SeoPageMetric.source, SeoPageMetric.property_key)
                .where(*page_filters)
                .distinct()
            )
        ).all():
            if str(pkey) == "default":
                continue
            if src == "ga4":
                ga4_set.add(str(pkey))
            elif src == "gsc":
                gsc_set.add(str(pkey))

        return {"ga4_properties": sorted(ga4_set), "gsc_sites": sorted(gsc_set)}

    async def get_max_gsc_date(
        self, *, account_id: int | None = None, property_key: str | None = None
    ) -> date | None:
        daily_filters: list[Any] = [SeoDailyMetric.source == "gsc"]
        page_filters: list[Any] = [
            SeoPageMetric.source == "gsc",
            or_(SeoPageMetric.gsc_clicks > 0, SeoPageMetric.gsc_impressions > 0),
        ]
        if account_id is not None:
            daily_filters.append(SeoDailyMetric.workspace_account_id == account_id)
            page_filters.append(SeoPageMetric.workspace_account_id == account_id)
        if property_key:
            daily_filters.append(SeoDailyMetric.property_key == property_key)
            page_filters.append(SeoPageMetric.property_key == property_key)

        daily_max = (
            await self.session.execute(
                select(func.max(SeoDailyMetric.metric_date)).where(*daily_filters)
            )
        ).scalar_one_or_none()
        if daily_max is not None:
            return daily_max
        return (
            await self.session.execute(
                select(func.max(SeoPageMetric.metric_date)).where(*page_filters)
            )
        ).scalar_one_or_none()

    async def get_max_ga4_date(
        self, *, account_id: int | None = None, property_key: str | None = None
    ) -> date | None:
        filters: list[Any] = [SeoDailyMetric.source == "ga4"]
        if account_id is not None:
            filters.append(SeoDailyMetric.workspace_account_id == account_id)
        if property_key:
            filters.append(SeoDailyMetric.property_key == property_key)
        return (
            await self.session.execute(select(func.max(SeoDailyMetric.metric_date)).where(*filters))
        ).scalar_one_or_none()

    async def count_gsc_populated_days(
        self,
        start_date: date,
        end_date: date,
        *,
        property_key: str | None = None,
    ) -> int:
        daily_filters: list[Any] = [
            SeoDailyMetric.source == "gsc",
            SeoDailyMetric.metric_date >= start_date,
            SeoDailyMetric.metric_date <= end_date,
        ]
        page_filters: list[Any] = [
            SeoPageMetric.source == "gsc",
            or_(SeoPageMetric.gsc_clicks > 0, SeoPageMetric.gsc_impressions > 0),
            SeoPageMetric.metric_date >= start_date,
            SeoPageMetric.metric_date <= end_date,
        ]
        if property_key:
            daily_filters.append(SeoDailyMetric.property_key == property_key)
            page_filters.append(SeoPageMetric.property_key == property_key)

        daily_days = int(
            (
                await self.session.execute(
                    select(func.count(func.distinct(SeoDailyMetric.metric_date))).where(
                        *daily_filters
                    )
                )
            ).scalar_one()
            or 0
        )
        page_days = int(
            (
                await self.session.execute(
                    select(func.count(func.distinct(SeoPageMetric.metric_date))).where(
                        *page_filters
                    )
                )
            ).scalar_one()
            or 0
        )
        return max(daily_days, page_days)

    async def detect_click_drop_candidates(
        self,
        *,
        min_prev_clicks: int = 10,
        drop_threshold: float = 0.30,
        min_days_per_window: int = 5,
        property_key: str | None = None,
    ) -> list[dict[str, Any]]:
        """Detect >30% WoW click drops per GSC property anchored to each property's max_gsc_date."""
        if property_key:
            keys_to_check = [property_key]
        else:
            raw_keys = (
                await self.session.execute(
                    select(SeoPageMetric.property_key)
                    .where(SeoPageMetric.source == "gsc")
                    .distinct()
                )
            ).scalars().all()
            keys_to_check = [str(k) for k in raw_keys]

        anomalies: list[dict[str, Any]] = []
        for pkey in keys_to_check:
            max_gsc = await self.get_max_gsc_date(property_key=pkey)
            if max_gsc is None:
                continue

            curr_start = max_gsc - timedelta(days=6)
            curr_end = max_gsc
            prev_start = max_gsc - timedelta(days=13)
            prev_end = max_gsc - timedelta(days=7)

            curr_days = await self.count_gsc_populated_days(
                curr_start, curr_end, property_key=pkey
            )
            prev_days = await self.count_gsc_populated_days(
                prev_start, prev_end, property_key=pkey
            )
            if curr_days < min_days_per_window or prev_days < min_days_per_window:
                continue

            prev_stmt = (
                select(
                    SeoPageMetric.page_url,
                    func.coalesce(func.sum(SeoPageMetric.gsc_clicks), 0).label("clicks"),
                )
                .where(
                    SeoPageMetric.source == "gsc",
                    SeoPageMetric.property_key == pkey,
                    SeoPageMetric.metric_date >= prev_start,
                    SeoPageMetric.metric_date <= prev_end,
                )
                .group_by(SeoPageMetric.page_url)
                .having(func.coalesce(func.sum(SeoPageMetric.gsc_clicks), 0) >= min_prev_clicks)
            )
            prev_rows = await self.fetch_all_mappings(prev_stmt)
            if not prev_rows:
                continue

            curr_stmt = (
                select(
                    SeoPageMetric.page_url,
                    func.coalesce(func.sum(SeoPageMetric.gsc_clicks), 0).label("clicks"),
                )
                .where(
                    SeoPageMetric.source == "gsc",
                    SeoPageMetric.property_key == pkey,
                    SeoPageMetric.metric_date >= curr_start,
                    SeoPageMetric.metric_date <= curr_end,
                )
                .group_by(SeoPageMetric.page_url)
            )
            curr_map = {
                str(r["page_url"]): int(r["clicks"] or 0)
                for r in await self.fetch_all_mappings(curr_stmt)
            }

            for row in prev_rows:
                url = str(row["page_url"])
                prev_clicks = int(row["clicks"] or 0)
                curr_clicks = curr_map.get(url, 0)
                drop_pct = (prev_clicks - curr_clicks) / prev_clicks if prev_clicks > 0 else 0.0
                if drop_pct > drop_threshold:
                    anomalies.append(
                        {
                            "property_key": pkey,
                            "page_url": url,
                            "prev_clicks": prev_clicks,
                            "curr_clicks": curr_clicks,
                            "drop_pct": round(drop_pct, 4),
                            "window_end": max_gsc.isoformat(),
                        }
                    )
        anomalies.sort(key=lambda x: float(x["drop_pct"]), reverse=True)
        return anomalies

    @staticmethod
    def _build_source_scope_filter(
        *,
        account_id: int | None,
        ga4_property_id: str | None,
        gsc_site_url: str | None,
    ) -> Any:
        gsc_conds: list[Any] = [SeoDailyMetric.source == "gsc"]
        ga4_conds: list[Any] = [SeoDailyMetric.source == "ga4"]
        if account_id is not None:
            gsc_conds.append(SeoDailyMetric.workspace_account_id == account_id)
            ga4_conds.append(SeoDailyMetric.workspace_account_id == account_id)
        if gsc_site_url:
            gsc_conds.append(SeoDailyMetric.property_key == gsc_site_url)
        if ga4_property_id:
            ga4_conds.append(SeoDailyMetric.property_key == ga4_property_id)
        return or_(and_(*gsc_conds), and_(*ga4_conds))

    async def list_daily_series(
        self,
        *,
        days: int = 28,
        account_id: int | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
    ) -> list[dict[str, Any]]:
        """Merge GSC and GA4 daily rows chronologically for charting and KPI ledgers."""
        max_gsc = await self.get_max_gsc_date(account_id=account_id, property_key=gsc_site_url)
        max_ga4 = await self.get_max_ga4_date(account_id=account_id, property_key=ga4_property_id)
        candidates = [d for d in (max_gsc, max_ga4) if d is not None]
        if not candidates:
            return []
        end_d = max(candidates)
        start_d = end_d - timedelta(days=max(1, days) - 1)

        scope_filter = self._build_source_scope_filter(
            account_id=account_id,
            ga4_property_id=ga4_property_id,
            gsc_site_url=gsc_site_url,
        )
        stmt = (
            select(SeoDailyMetric)
            .where(
                SeoDailyMetric.metric_date >= start_d,
                SeoDailyMetric.metric_date <= end_d,
                scope_filter,
            )
            .order_by(SeoDailyMetric.metric_date.asc())
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        by_date: dict[date, dict[str, Any]] = {}
        for r in rows:
            entry = by_date.setdefault(
                r.metric_date,
                {
                    "date": r.metric_date.isoformat(),
                    "clicks": 0,
                    "impressions": 0,
                    "ctr": 0.0,
                    "avg_position": None,
                    "sessions": 0,
                    "engaged_sessions": 0,
                    "active_users": 0,
                    "conversions": 0,
                    "indexed_pages": None,
                    "_pos_weighted": 0.0,
                    "_pos_weight": 0,
                },
            )
            if r.source == "gsc":
                c = int(r.clicks or 0)
                imp = int(r.impressions or 0)
                entry["clicks"] += c
                entry["impressions"] += imp
                if r.avg_position is not None:
                    w = imp if imp > 0 else 1
                    entry["_pos_weighted"] += float(r.avg_position) * w
                    entry["_pos_weight"] += w
                entry["ctr"] = (
                    round(entry["clicks"] / entry["impressions"], 4)
                    if entry["impressions"] > 0
                    else 0.0
                )
                entry["avg_position"] = (
                    round(entry["_pos_weighted"] / entry["_pos_weight"], 2)
                    if entry["_pos_weight"] > 0
                    else None
                )
                if r.indexed_pages is not None:
                    entry["indexed_pages"] = r.indexed_pages
            elif r.source == "ga4":
                entry["sessions"] += int(r.sessions or 0)
                entry["engaged_sessions"] += int(r.engaged_sessions or 0)
                entry["active_users"] += int(r.active_users or 0)
                entry["conversions"] += int(r.conversions or 0)

        out: list[dict[str, Any]] = []
        for d in sorted(by_date):
            item = by_date[d]
            item.pop("_pos_weighted", None)
            item.pop("_pos_weight", None)
            out.append(item)
        return out

    async def aggregate_window(
        self,
        *,
        days: int,
        account_id: int | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
    ) -> dict[str, Any]:
        """Compute GSC + GA4 window totals anchored to each source's latest synced date."""
        max_gsc = await self.get_max_gsc_date(account_id=account_id, property_key=gsc_site_url)
        max_ga4 = await self.get_max_ga4_date(account_id=account_id, property_key=ga4_property_id)

        gsc_clicks = 0
        gsc_impressions = 0
        gsc_pos_weighted = 0.0
        indexed_pages: int | None = None
        if max_gsc is not None:
            gsc_start = max_gsc - timedelta(days=max(1, days) - 1)
            gsc_filters: list[Any] = [
                SeoDailyMetric.source == "gsc",
                SeoDailyMetric.metric_date >= gsc_start,
                SeoDailyMetric.metric_date <= max_gsc,
            ]
            if account_id is not None:
                gsc_filters.append(SeoDailyMetric.workspace_account_id == account_id)
            if gsc_site_url:
                gsc_filters.append(SeoDailyMetric.property_key == gsc_site_url)
            gsc_rows = (
                await self.session.execute(
                    select(SeoDailyMetric)
                    .where(*gsc_filters)
                    .order_by(SeoDailyMetric.metric_date.desc())
                )
            ).scalars().all()
            for r in gsc_rows:
                c = int(r.clicks or 0)
                imp = int(r.impressions or 0)
                gsc_clicks += c
                gsc_impressions += imp
                if r.avg_position is not None and imp > 0:
                    gsc_pos_weighted += float(r.avg_position) * imp
                if indexed_pages is None and r.indexed_pages is not None:
                    indexed_pages = int(r.indexed_pages)

        gsc_ctr = round(gsc_clicks / gsc_impressions, 4) if gsc_impressions > 0 else 0.0
        gsc_avg_pos = (
            round(gsc_pos_weighted / gsc_impressions, 2) if gsc_impressions > 0 else None
        )

        ga4_sessions = 0
        ga4_engaged = 0
        ga4_users = 0
        ga4_conversions = 0
        if max_ga4 is not None:
            ga4_start = max_ga4 - timedelta(days=max(1, days) - 1)
            ga4_filters: list[Any] = [
                SeoDailyMetric.source == "ga4",
                SeoDailyMetric.metric_date >= ga4_start,
                SeoDailyMetric.metric_date <= max_ga4,
            ]
            if account_id is not None:
                ga4_filters.append(SeoDailyMetric.workspace_account_id == account_id)
            if ga4_property_id:
                ga4_filters.append(SeoDailyMetric.property_key == ga4_property_id)
            ga4_rows = (
                await self.session.execute(select(SeoDailyMetric).where(*ga4_filters))
            ).scalars().all()
            for r in ga4_rows:
                ga4_sessions += int(r.sessions or 0)
                ga4_engaged += int(r.engaged_sessions or 0)
                ga4_users += int(r.active_users or 0)
                ga4_conversions += int(r.conversions or 0)

        return {
            "days": days,
            "gsc_clicks": gsc_clicks,
            "gsc_impressions": gsc_impressions,
            "gsc_ctr": gsc_ctr,
            "gsc_avg_position": gsc_avg_pos,
            "gsc_max_date": max_gsc.isoformat() if max_gsc else None,
            "ga4_sessions": ga4_sessions,
            "ga4_engaged_sessions": ga4_engaged,
            "ga4_active_users": ga4_users,
            "ga4_conversions": ga4_conversions,
            "ga4_max_date": max_ga4.isoformat() if max_ga4 else None,
            "indexed_pages": indexed_pages,
        }

    async def get_daily_value_for_source(
        self,
        *,
        source: str,
        target_date: date | None = None,
        property_key: str | None = None,
    ) -> float:
        filters: list[Any] = [SeoDailyMetric.source == source]
        if target_date is not None:
            filters.append(SeoDailyMetric.metric_date <= target_date)
        if property_key:
            filters.append(SeoDailyMetric.property_key == property_key)
        stmt = select(SeoDailyMetric).where(*filters).order_by(SeoDailyMetric.metric_date.desc()).limit(1)
        row = (await self.session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return 0.0
        if source == "gsc":
            return float(row.clicks or 0)
        return float(row.sessions or 0)

    async def get_trailing_7d_gsc_sums(
        self, *, anchor_date: date | None = None, property_key: str | None = None
    ) -> dict[str, int]:
        max_d = anchor_date or await self.get_max_gsc_date(property_key=property_key)
        if max_d is None:
            return {"clicks": 0, "impressions": 0, "indexed_pages": 0}
        start_d = max_d - timedelta(days=6)
        filters: list[Any] = [
            SeoDailyMetric.source == "gsc",
            SeoDailyMetric.metric_date >= start_d,
            SeoDailyMetric.metric_date <= max_d,
        ]
        if property_key:
            filters.append(SeoDailyMetric.property_key == property_key)
        rows = (
            await self.session.execute(
                select(SeoDailyMetric)
                .where(*filters)
                .order_by(SeoDailyMetric.metric_date.desc())
            )
        ).scalars().all()
        clicks = sum(int(r.clicks or 0) for r in rows)
        impressions = sum(int(r.impressions or 0) for r in rows)
        indexed = next((int(r.indexed_pages) for r in rows if r.indexed_pages is not None), 0)
        return {"clicks": clicks, "impressions": impressions, "indexed_pages": indexed}

    async def get_trailing_7d_ga4_engaged(
        self, *, anchor_date: date | None = None, property_key: str | None = None
    ) -> int:
        max_d = anchor_date or await self.get_max_ga4_date(property_key=property_key)
        if max_d is None:
            return 0
        start_d = max_d - timedelta(days=6)
        filters: list[Any] = [
            SeoDailyMetric.source == "ga4",
            SeoDailyMetric.metric_date >= start_d,
            SeoDailyMetric.metric_date <= max_d,
        ]
        if property_key:
            filters.append(SeoDailyMetric.property_key == property_key)
        stmt = select(func.coalesce(func.sum(SeoDailyMetric.engaged_sessions), 0)).where(*filters)
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def list_priority_inspection_urls(
        self, *, limit: int = 20, property_key: str | None = None
    ) -> list[str]:
        """Return top pages by recent impressions prioritizing uninspected URLs."""
        filters: list[Any] = [SeoPageMetric.source == "gsc"]
        if property_key:
            filters.append(SeoPageMetric.property_key == property_key)
        stmt = (
            select(
                SeoPageMetric.page_url,
                func.sum(SeoPageMetric.gsc_impressions).label("total_imp"),
                func.max(SeoPageMetric.index_verdict).label("verdict"),
            )
            .where(*filters)
            .group_by(SeoPageMetric.page_url)
            .order_by(
                func.max(SeoPageMetric.index_verdict).is_(None).desc(),
                func.sum(SeoPageMetric.gsc_impressions).desc(),
            )
            .limit(limit)
        )
        rows = await self.fetch_all_mappings(stmt)
        return [str(r["page_url"]) for r in rows]

    async def list_page_opportunities(
        self,
        *,
        min_impressions: int = 300,
        max_ctr: float = 0.025,
        pos_min: float = 4.0,
        pos_max: float = 18.0,
        filter_mode: str = "all",
        lookback_days: int = 7,
        account_id: int | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Aggregate page metrics across recent lookback window scoped by account/GA4/GSC selection."""
        max_gsc = await self.get_max_gsc_date(account_id=account_id, property_key=gsc_site_url)
        max_ga4 = await self.get_max_ga4_date(account_id=account_id, property_key=ga4_property_id)
        candidates = [d for d in (max_gsc, max_ga4) if d is not None]
        max_d = max(candidates) if candidates else None
        if max_d is None:
            max_d = (
                await self.session.execute(select(func.max(SeoPageMetric.metric_date)))
            ).scalar_one_or_none()
        if max_d is None:
            return [], 0

        start_d = max_d - timedelta(days=max(1, lookback_days) - 1)
        gsc_conds: list[Any] = [SeoPageMetric.source == "gsc"]
        ga4_conds: list[Any] = [SeoPageMetric.source == "ga4"]
        if account_id is not None:
            gsc_conds.append(SeoPageMetric.workspace_account_id == account_id)
            ga4_conds.append(SeoPageMetric.workspace_account_id == account_id)
        if gsc_site_url:
            gsc_conds.append(SeoPageMetric.property_key == gsc_site_url)
        if ga4_property_id:
            ga4_conds.append(SeoPageMetric.property_key == ga4_property_id)

        stmt = (
            select(SeoPageMetric)
            .where(
                SeoPageMetric.metric_date >= start_d,
                SeoPageMetric.metric_date <= max_d,
                or_(and_(*gsc_conds), and_(*ga4_conds)),
            )
            .order_by(SeoPageMetric.metric_date.desc(), SeoPageMetric.id.desc())
        )
        rows = (await self.session.execute(stmt)).scalars().all()

        agg: dict[str, dict[str, Any]] = {}
        for r in rows:
            item = agg.setdefault(
                r.page_url,
                {
                    "page_url": r.page_url,
                    "gsc_clicks": 0,
                    "gsc_impressions": 0,
                    "pos_weighted": 0.0,
                    "pos_weight": 0,
                    "ga4_sessions": 0,
                    "eng_weighted": 0.0,
                    "eng_weight": 0,
                    "index_verdict": None,
                    "coverage_state": None,
                    "top_query": None,
                    "last_date": r.metric_date.isoformat(),
                },
            )
            if r.source == "gsc":
                item["gsc_clicks"] += int(r.gsc_clicks or 0)
                imp = int(r.gsc_impressions or 0)
                item["gsc_impressions"] += imp
                if r.gsc_position is not None:
                    w = imp if imp > 0 else 1
                    item["pos_weighted"] += float(r.gsc_position) * w
                    item["pos_weight"] += w
                if item["index_verdict"] is None and r.index_verdict is not None:
                    item["index_verdict"] = r.index_verdict
                    item["coverage_state"] = r.coverage_state
                if item["top_query"] is None and r.top_query is not None:
                    item["top_query"] = r.top_query
            elif r.source == "ga4":
                sess = int(r.ga4_sessions or 0)
                item["ga4_sessions"] += sess
                if r.ga4_engagement_rate is not None and sess > 0:
                    item["eng_weighted"] += float(r.ga4_engagement_rate) * sess
                    item["eng_weight"] += sess

        enriched: list[dict[str, Any]] = []
        for item in agg.values():
            imp = int(item["gsc_impressions"])
            clicks = int(item["gsc_clicks"])
            ctr = round(clicks / imp, 4) if imp > 0 else 0.0
            avg_pos = (
                round(item["pos_weighted"] / item["pos_weight"], 2)
                if item["pos_weight"] > 0
                else None
            )
            eng_rate = (
                round(item["eng_weighted"] / item["eng_weight"], 4)
                if item["eng_weight"] > 0
                else None
            )
            is_striking = (
                avg_pos is not None
                and pos_min <= avg_pos <= pos_max
                and imp >= min_impressions
            )
            is_low_ctr = imp >= min_impressions and ctr <= max_ctr
            has_index_issue = item["index_verdict"] in {"FAIL", "NEUTRAL"}

            if filter_mode == "striking_distance" and not is_striking:
                continue
            if filter_mode == "low_ctr" and not is_low_ctr:
                continue
            if filter_mode == "index_issues" and not has_index_issue:
                continue

            enriched.append(
                {
                    "page_url": item["page_url"],
                    "gsc_clicks": clicks,
                    "gsc_impressions": imp,
                    "gsc_ctr": ctr,
                    "gsc_position": avg_pos,
                    "ga4_sessions": item["ga4_sessions"],
                    "ga4_engagement_rate": eng_rate,
                    "index_verdict": item["index_verdict"],
                    "coverage_state": item["coverage_state"],
                    "top_query": item["top_query"],
                    "last_date": item["last_date"],
                    "is_striking_distance": is_striking,
                    "is_low_ctr": is_low_ctr,
                    "has_index_issue": has_index_issue,
                }
            )

        enriched.sort(
            key=lambda x: (int(x["gsc_impressions"]), int(x["ga4_sessions"])), reverse=True
        )
        total = len(enriched)
        return enriched[offset : offset + limit], total

    async def count_inspected_passed_pages(
        self, *, account_id: int | None = None, gsc_site_url: str | None = None
    ) -> int:
        filters: list[Any] = [
            SeoPageMetric.source == "gsc",
            SeoPageMetric.index_verdict == "PASS",
        ]
        if account_id is not None:
            filters.append(SeoPageMetric.workspace_account_id == account_id)
        if gsc_site_url:
            filters.append(SeoPageMetric.property_key == gsc_site_url)
        stmt = select(func.count(func.distinct(SeoPageMetric.page_url))).where(*filters)
        return int((await self.session.execute(stmt)).scalar_one() or 0)

    async def get_page_window_metrics(
        self,
        *,
        page_url: str,
        start_date: date,
        end_date: date,
        property_key: str | None = None,
    ) -> dict[str, Any]:
        """Aggregate GSC clicks/impressions/CTR/position for normalized URL variants over [start_date, end_date]."""
        clean = page_url.strip()
        if clean.endswith("/") and clean.count("/") > 3:
            variants = [clean, clean.rstrip("/")]
        elif clean.count("/") >= 3:
            variants = [clean, f"{clean}/"]
        else:
            variants = [clean]
        # Also match scheme-normalized lowercase forms
        norm_variants = list(dict.fromkeys([*variants, *[v.lower() for v in variants]]))

        filters: list[Any] = [
            SeoPageMetric.source == "gsc",
            SeoPageMetric.page_url.in_(norm_variants),
            SeoPageMetric.metric_date >= start_date,
            SeoPageMetric.metric_date <= end_date,
        ]
        if property_key:
            filters.append(SeoPageMetric.property_key == property_key)

        rows = (await self.session.execute(select(SeoPageMetric).where(*filters))).scalars().all()
        days_present = len({r.metric_date for r in rows})
        clicks = sum(int(r.gsc_clicks or 0) for r in rows)
        impressions = sum(int(r.gsc_impressions or 0) for r in rows)
        ctr = round(clicks / impressions, 4) if impressions > 0 else 0.0
        pos_weighted = 0.0
        pos_weight = 0
        for r in rows:
            if r.gsc_position is not None:
                w = int(r.gsc_impressions or 0) or 1
                pos_weighted += float(r.gsc_position) * w
                pos_weight += w
        avg_pos = round(pos_weighted / pos_weight, 2) if pos_weight > 0 else None
        return {
            "days_populated": days_present,
            "clicks": clicks,
            "impressions": impressions,
            "ctr": ctr,
            "avg_position": avg_pos,
        }

    async def get_rolling_28d_mau(
        self,
        *,
        account_id: int | None = None,
        ga4_property_id: str | None = None,
    ) -> dict[str, Any]:
        """
        Return true deduplicated 28-day MAU from source='ga4_mau_28d' (and 7d delta),
        falling back to daily 'ga4' sums if deduplicated rows have not synced yet.
        """
        mau_filters: list[Any] = [SeoDailyMetric.source == "ga4_mau_28d"]
        if account_id is not None:
            mau_filters.append(SeoDailyMetric.workspace_account_id == account_id)
        if ga4_property_id:
            mau_filters.append(SeoDailyMetric.property_key == ga4_property_id)

        latest_mau = (
            await self.session.execute(
                select(SeoDailyMetric)
                .where(*mau_filters)
                .order_by(SeoDailyMetric.metric_date.desc(), SeoDailyMetric.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if latest_mau is not None:
            curr_val = int(latest_mau.active_users or 0)
            prev_cutoff = latest_mau.metric_date - timedelta(days=7)
            prev_mau = (
                await self.session.execute(
                    select(SeoDailyMetric)
                    .where(*mau_filters, SeoDailyMetric.metric_date <= prev_cutoff)
                    .order_by(SeoDailyMetric.metric_date.desc(), SeoDailyMetric.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            prev_val = int(prev_mau.active_users or 0) if prev_mau is not None else 0
            delta_pct = (
                round(((curr_val - prev_val) / prev_val) * 100.0, 2)
                if prev_val > 0
                else None
            )
            channel_split: dict[str, Any] = {}
            try:
                raw_meta = json.loads(latest_mau.raw_json or "{}")
                if isinstance(raw_meta, dict) and isinstance(raw_meta.get("channel_split"), dict):
                    channel_split = raw_meta["channel_split"]
            except ValueError:
                channel_split = {}
            return {
                "mau_28d": curr_val,
                "mau_7d_ago": prev_val if prev_mau is not None else None,
                "mau_7d_delta_pct": delta_pct,
                "as_of_date": latest_mau.metric_date.isoformat(),
                "source": "ga4_dedup_28d",
                "channel_split": channel_split,
            }

        # Fallback: compute from daily 'ga4' rows explicitly filtered by source=='ga4'
        max_ga4 = await self.get_max_ga4_date(account_id=account_id, property_key=ga4_property_id)
        if max_ga4 is None:
            return {
                "mau_28d": 0,
                "mau_7d_ago": None,
                "mau_7d_delta_pct": None,
                "as_of_date": None,
                "source": "none",
                "channel_split": {},
            }

        w28_start = max_ga4 - timedelta(days=27)
        base_filters: list[Any] = [SeoDailyMetric.source == "ga4"]
        if account_id is not None:
            base_filters.append(SeoDailyMetric.workspace_account_id == account_id)
        if ga4_property_id:
            base_filters.append(SeoDailyMetric.property_key == ga4_property_id)

        curr_sum = int(
            (
                await self.session.execute(
                    select(func.coalesce(func.sum(SeoDailyMetric.active_users), 0)).where(
                        *base_filters,
                        SeoDailyMetric.metric_date >= w28_start,
                        SeoDailyMetric.metric_date <= max_ga4,
                    )
                )
            ).scalar_one()
            or 0
        )
        prev_end = max_ga4 - timedelta(days=7)
        prev_start = prev_end - timedelta(days=27)
        prev_sum = int(
            (
                await self.session.execute(
                    select(func.coalesce(func.sum(SeoDailyMetric.active_users), 0)).where(
                        *base_filters,
                        SeoDailyMetric.metric_date >= prev_start,
                        SeoDailyMetric.metric_date <= prev_end,
                    )
                )
            ).scalar_one()
            or 0
        )
        delta_pct = round(((curr_sum - prev_sum) / prev_sum) * 100.0, 2) if prev_sum > 0 else None
        return {
            "mau_28d": curr_sum,
            "mau_7d_ago": prev_sum if prev_sum > 0 else None,
            "mau_7d_delta_pct": delta_pct,
            "as_of_date": max_ga4.isoformat(),
            "source": "daily_sum_fallback",
            "channel_split": {},
        }

    async def list_top_gaining_pages(
        self,
        *,
        limit: int = 5,
        min_net_gain: int = 5,
        min_recent_volume: int = 10,
        account_id: int | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        Rank fastest-growing pages by absolute net gain (recent 7d - prior 7d)
        on GSC clicks + GA4 sessions, filtering out low-volume percentage noise.
        """
        max_gsc = await self.get_max_gsc_date(account_id=account_id, property_key=gsc_site_url)
        max_ga4 = await self.get_max_ga4_date(account_id=account_id, property_key=ga4_property_id)
        candidates = [d for d in (max_gsc, max_ga4) if d is not None]
        if not candidates:
            return []
        end_d = max(candidates)
        curr_start = end_d - timedelta(days=6)
        prior_start = end_d - timedelta(days=13)

        gsc_conds: list[Any] = [SeoPageMetric.source == "gsc"]
        ga4_conds: list[Any] = [SeoPageMetric.source == "ga4"]
        if account_id is not None:
            gsc_conds.append(SeoPageMetric.workspace_account_id == account_id)
            ga4_conds.append(SeoPageMetric.workspace_account_id == account_id)
        if gsc_site_url:
            gsc_conds.append(SeoPageMetric.property_key == gsc_site_url)
        if ga4_property_id:
            ga4_conds.append(SeoPageMetric.property_key == ga4_property_id)

        rows = (
            await self.session.execute(
                select(SeoPageMetric).where(
                    SeoPageMetric.metric_date >= prior_start,
                    SeoPageMetric.metric_date <= end_d,
                    or_(and_(*gsc_conds), and_(*ga4_conds)),
                )
            )
        ).scalars().all()

        agg: dict[str, dict[str, int]] = {}
        for r in rows:
            bucket = agg.setdefault(
                r.page_url,
                {"curr_clicks": 0, "prior_clicks": 0, "curr_sessions": 0, "prior_sessions": 0},
            )
            is_curr = r.metric_date >= curr_start
            if r.source == "gsc":
                bucket["curr_clicks" if is_curr else "prior_clicks"] += int(r.gsc_clicks or 0)
            elif r.source == "ga4":
                bucket["curr_sessions" if is_curr else "prior_sessions"] += int(r.ga4_sessions or 0)

        gainers: list[dict[str, Any]] = []
        for url, m in agg.items():
            recent_total = m["curr_clicks"] + m["curr_sessions"]
            prior_total = m["prior_clicks"] + m["prior_sessions"]
            net_gain = recent_total - prior_total
            if net_gain < min_net_gain or recent_total < min_recent_volume:
                continue
            pct_gain = (
                round((net_gain / prior_total) * 100.0, 1) if prior_total > 0 else None
            )
            gainers.append(
                {
                    "page_url": url,
                    "recent_7d_clicks": m["curr_clicks"],
                    "recent_7d_sessions": m["curr_sessions"],
                    "recent_7d_total": recent_total,
                    "prior_7d_total": prior_total,
                    "net_gain": net_gain,
                    "pct_gain": pct_gain,
                }
            )
        gainers.sort(key=lambda x: (int(x["net_gain"]), int(x["recent_7d_total"])), reverse=True)
        return gainers[: max(1, limit)]

    async def get_opportunity_for_url(
        self,
        page_url: str,
        *,
        lookback_days: int = 7,
        pos_min: float = 4.0,
        pos_max: float = 18.0,
        min_impressions: int = 300,
        max_ctr: float = 0.025,
    ) -> dict[str, Any] | None:
        """Return latest GSC opportunity status for a single URL (with trailing-slash normalization)."""
        max_gsc = await self.get_max_gsc_date()
        if max_gsc is None:
            return None
        start_d = max_gsc - timedelta(days=max(1, lookback_days) - 1)
        win = await self.get_page_window_metrics(
            page_url=page_url, start_date=start_d, end_date=max_gsc
        )
        if win["days_populated"] == 0:
            return None
        pos = win["avg_position"]
        imp = int(win["impressions"])
        ctr = float(win["ctr"])
        is_striking = pos is not None and pos_min <= pos <= pos_max
        is_low_ctr = imp >= min_impressions and ctr <= max_ctr
        return {
            "page_url": page_url,
            "gsc_clicks": win["clicks"],
            "gsc_impressions": imp,
            "gsc_ctr": ctr,
            "gsc_position": pos,
            "is_striking_distance": is_striking,
            "is_low_ctr": is_low_ctr,
            "window_end": max_gsc.isoformat(),
        }

    @staticmethod
    def _daily_to_dict(model: SeoDailyMetric) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in SeoDailyMetric.__table__.columns}

    @staticmethod
    def _page_to_dict(model: SeoPageMetric) -> dict[str, Any]:
        return {col.name: getattr(model, col.name) for col in SeoPageMetric.__table__.columns}
