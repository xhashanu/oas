"""Async Google Search Console (Search Analytics + URL Inspection) adapter with PT quota cap."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any
from urllib.parse import quote

from oas.db.uow import UoWFactory
from oas.domain.enums import INDEXING_SCOPE, WEBMASTERS_READONLY_SCOPE
from oas.domain.errors import ExternalRateLimitError
from oas.infra.ga4_client import normalize_page_url
from oas.infra.gmail_client import WorkspaceApiClient
from oas.infra.search_providers import current_pacific_date_str

GSC_API_BASE = "https://www.googleapis.com/webmasters/v3"
GSC_INSPECT_URL = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
INDEXING_PUBLISH_URL = "https://indexing.googleapis.com/v3/urlNotifications:publish"
INDEXING_METADATA_URL = "https://indexing.googleapis.com/v3/urlNotifications/metadata"


class GscClient:
    """Async GSC Search Analytics and quota-guarded URL Inspection client."""

    def __init__(
        self,
        workspace_api: WorkspaceApiClient,
        *,
        uow_factory: UoWFactory,
        inspect_daily_limit: int = 100,
        indexing_daily_limit: int = 200,
        date_fn: Callable[[], str] = current_pacific_date_str,
    ) -> None:
        self._api = workspace_api
        self._uow_factory = uow_factory
        self._inspect_daily_limit = inspect_daily_limit
        self._indexing_daily_limit = indexing_daily_limit
        self._date_fn = date_fn

    async def list_sites(self, *, account_id: int) -> list[dict[str, str]]:
        """List verified Google Search Console sites for the connected account."""
        resp = await self._api.request_google_api(
            account_id,
            "GET",
            f"{GSC_API_BASE}/sites",
            required_scope=WEBMASTERS_READONLY_SCOPE,
        )
        resp.raise_for_status()
        sites: list[dict[str, str]] = []
        for entry in resp.json().get("siteEntry", []):
            site_url = str(entry.get("siteUrl") or "").strip()
            if not site_url:
                continue
            sites.append(
                {
                    "site_url": site_url,
                    "permission_level": str(entry.get("permissionLevel") or "unknown"),
                }
            )
        return sites

    async def fetch_daily_rollup(
        self,
        *,
        account_id: int,
        site_url: str,
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        """Fetch site-wide GSC clicks/impressions/CTR/position grouped by date."""
        encoded_site = quote(site_url.strip(), safe="")
        url = f"{GSC_API_BASE}/sites/{encoded_site}/searchAnalytics/query"
        resp = await self._api.request_google_api(
            account_id,
            "POST",
            url,
            required_scope=WEBMASTERS_READONLY_SCOPE,
            json_body={
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
                "dimensions": ["date"],
                "rowLimit": 1000,
            },
        )
        resp.raise_for_status()
        data = resp.json()

        results: list[dict[str, Any]] = []
        for row in data.get("rows", []):
            keys = row.get("keys", [])
            if not keys:
                continue
            try:
                metric_date = date.fromisoformat(str(keys[0]))
            except ValueError:
                continue
            results.append(
                {
                    "metric_date": metric_date,
                    "clicks": int(row.get("clicks") or 0),
                    "impressions": int(row.get("impressions") or 0),
                    "ctr": round(float(row.get("ctr") or 0.0), 4),
                    "avg_position": (
                        round(float(row["position"]), 2)
                        if row.get("position") is not None
                        else None
                    ),
                    "raw_payload": row,
                }
            )
        return results

    async def fetch_page_metrics_for_date(
        self,
        *,
        account_id: int,
        site_url: str,
        target_date: date,
        site_base_url: str,
        page_limit: int = 1000,
        query_limit: int = 2500,
    ) -> list[dict[str, Any]]:
        """
        Execute two GSC queries for exact page totals + top query enrichment:
        1) dimensions=["page"] (rowLimit=1000) for exact clicks/impressions/ctr/position
        2) dimensions=["page", "query"] (rowLimit=2500) solely to attach top_query per page
        """
        encoded_site = quote(site_url.strip(), safe="")
        url = f"{GSC_API_BASE}/sites/{encoded_site}/searchAnalytics/query"
        d_str = target_date.isoformat()

        page_resp = await self._api.request_google_api(
            account_id,
            "POST",
            url,
            required_scope=WEBMASTERS_READONLY_SCOPE,
            json_body={
                "startDate": d_str,
                "endDate": d_str,
                "dimensions": ["page"],
                "rowLimit": page_limit,
            },
        )
        page_resp.raise_for_status()

        pages: dict[str, dict[str, Any]] = {}
        for row in page_resp.json().get("rows", []):
            keys = row.get("keys", [])
            if not keys:
                continue
            norm_url = normalize_page_url(str(keys[0]), site_base_url) or str(keys[0]).strip()
            clicks = int(row.get("clicks") or 0)
            impressions = int(row.get("impressions") or 0)
            pos = float(row["position"]) if row.get("position") is not None else None
            bucket = pages.setdefault(
                norm_url,
                {
                    "metric_date": target_date,
                    "page_url": norm_url,
                    "gsc_clicks": 0,
                    "gsc_impressions": 0,
                    "pos_weighted": 0.0,
                    "pos_weight": 0,
                    "top_query": None,
                },
            )
            bucket["gsc_clicks"] += clicks
            bucket["gsc_impressions"] += impressions
            if pos is not None:
                weight = impressions if impressions > 0 else 1
                bucket["pos_weighted"] += pos * weight
                bucket["pos_weight"] += weight

        if not pages:
            return []

        pq_resp = await self._api.request_google_api(
            account_id,
            "POST",
            url,
            required_scope=WEBMASTERS_READONLY_SCOPE,
            json_body={
                "startDate": d_str,
                "endDate": d_str,
                "dimensions": ["page", "query"],
                "rowLimit": query_limit,
            },
        )
        pq_resp.raise_for_status()

        best_query: dict[str, tuple[int, int, str]] = {}
        for row in pq_resp.json().get("rows", []):
            keys = row.get("keys", [])
            if len(keys) < 2:
                continue
            norm_url = normalize_page_url(str(keys[0]), site_base_url) or str(keys[0]).strip()
            query_str = str(keys[1]).strip()
            if not query_str:
                continue
            imp = int(row.get("impressions") or 0)
            clk = int(row.get("clicks") or 0)
            prev = best_query.get(norm_url)
            if prev is None or (imp, clk) > (prev[0], prev[1]):
                best_query[norm_url] = (imp, clk, query_str)

        out: list[dict[str, Any]] = []
        for norm_url, bucket in pages.items():
            imp = int(bucket["gsc_impressions"])
            clk = int(bucket["gsc_clicks"])
            ctr = round(clk / imp, 4) if imp > 0 else 0.0
            avg_pos = (
                round(bucket["pos_weighted"] / bucket["pos_weight"], 2)
                if bucket["pos_weight"] > 0
                else None
            )
            top_q = best_query[norm_url][2] if norm_url in best_query else None
            out.append(
                {
                    "metric_date": target_date,
                    "page_url": norm_url,
                    "gsc_clicks": clk,
                    "gsc_impressions": imp,
                    "gsc_ctr": ctr,
                    "gsc_position": avg_pos,
                    "top_query": top_q,
                }
            )
        return out

    async def inspect_url(
        self,
        *,
        account_id: int,
        site_url: str,
        inspection_url: str,
    ) -> dict[str, Any]:
        """Inspect URL index status under daily America/Los_Angeles quota ceiling."""
        day_pt = self._date_fn()
        async with self._uow_factory() as uow:
            allowed, used = await uow.config.consume_daily_quota(
                "gsc_inspect",
                day_pt,
                limit=self._inspect_daily_limit,
                amount=1,
                actor_id="system:gsc_inspect",
            )
        if not allowed:
            raise ExternalRateLimitError(
                f"GSC URL Inspection daily quota reached ({used}/{self._inspect_daily_limit} for {day_pt} PT)",
                retry_after_seconds=3600,
            )

        try:
            resp = await self._api.request_google_api(
                account_id,
                "POST",
                GSC_INSPECT_URL,
                required_scope=WEBMASTERS_READONLY_SCOPE,
                json_body={
                    "inspectionUrl": inspection_url,
                    "siteUrl": site_url.strip(),
                    "languageCode": "en-US",
                },
            )
        except ExternalRateLimitError:
            async with self._uow_factory() as uow:
                await uow.config.force_exhaust_quota(
                    f"gsc_inspect_quota:{day_pt}",
                    limit=self._inspect_daily_limit,
                    actor_id="system:gsc_inspect",
                )
            raise

        resp.raise_for_status()
        payload = resp.json()
        index_res = payload.get("inspectionResult", {}).get("indexStatusResult", {})
        return {
            "page_url": inspection_url,
            "index_verdict": str(index_res.get("verdict") or "VERDICT_UNSPECIFIED"),
            "coverage_state": (
                str(index_res["coverageState"]) if index_res.get("coverageState") else None
            ),
            "raw": payload,
        }

    async def publish_url_notification(
        self,
        *,
        account_id: int,
        url: str,
        notification_type: str = "URL_UPDATED",
    ) -> dict[str, Any]:
        """Submit a URL to Google Indexing API v3 (URL_UPDATED or URL_DELETED) under PT quota."""
        clean_type = notification_type.strip().upper()
        if clean_type not in {"URL_UPDATED", "URL_DELETED"}:
            clean_type = "URL_UPDATED"

        day_pt = self._date_fn()
        async with self._uow_factory() as uow:
            allowed, used = await uow.config.consume_daily_quota(
                "google_indexing",
                day_pt,
                limit=self._indexing_daily_limit,
                amount=1,
                actor_id="system:google_indexing",
            )
        if not allowed:
            raise ExternalRateLimitError(
                f"Google Indexing API daily quota reached ({used}/{self._indexing_daily_limit} for {day_pt} PT)",
                retry_after_seconds=3600,
            )

        try:
            resp = await self._api.request_google_api(
                account_id,
                "POST",
                INDEXING_PUBLISH_URL,
                required_scope=INDEXING_SCOPE,
                json_body={"url": url.strip(), "type": clean_type},
            )
        except ExternalRateLimitError:
            async with self._uow_factory() as uow:
                await uow.config.force_exhaust_quota(
                    f"google_indexing_quota:{day_pt}",
                    limit=self._indexing_daily_limit,
                    actor_id="system:google_indexing",
                )
            raise

        resp.raise_for_status()
        payload = resp.json()
        meta = payload.get("urlNotificationMetadata", {})
        latest = meta.get("latestUpdate", {}) if isinstance(meta, dict) else {}
        return {
            "url": url.strip(),
            "type": clean_type,
            "notify_time": latest.get("notifyTime"),
            "raw": payload,
        }

    async def get_url_notification_metadata(
        self,
        *,
        account_id: int,
        url: str,
    ) -> dict[str, Any]:
        """Fetch latest Google Indexing API notification metadata for a URL."""
        resp = await self._api.request_google_api(
            account_id,
            "GET",
            INDEXING_METADATA_URL,
            required_scope=INDEXING_SCOPE,
            params={"url": url.strip()},
        )
        resp.raise_for_status()
        return dict(resp.json())
