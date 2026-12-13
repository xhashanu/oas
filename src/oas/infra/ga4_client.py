"""Async GA4 Data API v1beta adapter with daily landing-page URL normalization & aggregation."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from urllib.parse import urlparse

from oas.domain.enums import ANALYTICS_READONLY_SCOPE
from oas.infra.gmail_client import WorkspaceApiClient

GA4_API_BASE = "https://analyticsdata.googleapis.com/v1beta"
GA4_ADMIN_API_BASE = "https://analyticsadmin.googleapis.com/v1beta"


def normalize_page_url(raw_path_or_url: str, site_base_url: str) -> str | None:
    """Normalize GA4 landingPagePlusQueryString or GSC URL to canonical path URL without query/fragment."""
    raw = raw_path_or_url.strip()
    if not raw or raw.lower() in {"(not set)", "not set"}:
        return None
    if raw.lower().startswith(("javascript:", "data:", "mailto:")):
        return None

    base = site_base_url.rstrip("/")
    parsed_base = urlparse(base)
    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        path = parsed.path or "/"
        scheme = parsed.scheme or parsed_base.scheme
        netloc = parsed.netloc or parsed_base.netloc
        clean_base = f"{scheme}://{netloc}"
    else:
        path_only = raw.split("?", 1)[0].split("#", 1)[0].strip()
        if not path_only:
            path_only = "/"
        if not path_only.startswith("/"):
            path_only = f"/{path_only}"
        path = path_only
        clean_base = base

    if path != "/":
        path = path.rstrip("/") or "/"
    return f"{clean_base}{path}"


def _parse_int(val: Any) -> int:
    try:
        return int(float(str(val or "0")))
    except (ValueError, TypeError):
        return 0


def _parse_float(val: Any) -> float:
    try:
        return float(str(val or "0"))
    except (ValueError, TypeError):
        return 0.0


class Ga4Client:
    """Fetches daily site rollups, landing-page metrics, and property list from GA4 APIs."""

    def __init__(self, workspace_api: WorkspaceApiClient) -> None:
        self._api = workspace_api

    async def list_properties(self, *, account_id: int) -> list[dict[str, str]]:
        """List accessible GA4 properties via Google Analytics Admin API accountSummaries."""
        resp = await self._api.request_google_api(
            account_id,
            "GET",
            f"{GA4_ADMIN_API_BASE}/accountSummaries",
            required_scope=ANALYTICS_READONLY_SCOPE,
            params={"pageSize": 200},
        )
        resp.raise_for_status()
        props: list[dict[str, str]] = []
        for acct_summary in resp.json().get("accountSummaries", []):
            acct_name = str(acct_summary.get("displayName") or acct_summary.get("account") or "")
            for ps in acct_summary.get("propertySummaries", []):
                raw_prop = str(ps.get("property") or "").strip()
                prop_id = raw_prop.removeprefix("properties/")
                if not prop_id:
                    continue
                props.append(
                    {
                        "property_id": prop_id,
                        "display_name": str(ps.get("displayName") or prop_id),
                        "account_name": acct_name,
                    }
                )
        return props

    async def fetch_site_daily_report(
        self,
        *,
        account_id: int,
        property_id: str,
        start_date: date,
        end_date: date,
    ) -> list[dict[str, Any]]:
        """Run GA4 site-wide daily report (sessions, engagedSessions, activeUsers, conversions)."""
        prop = property_id.strip().removeprefix("properties/")
        url = f"{GA4_API_BASE}/properties/{prop}:runReport"
        body = {
            "dateRanges": [
                {"startDate": start_date.isoformat(), "endDate": end_date.isoformat()}
            ],
            "dimensions": [{"name": "date"}],
            "metrics": [
                {"name": "sessions"},
                {"name": "engagedSessions"},
                {"name": "activeUsers"},
                {"name": "conversions"},
            ],
            "orderBys": [{"dimension": {"dimensionName": "date"}}],
        }
        resp = await self._api.request_google_api(
            account_id,
            "POST",
            url,
            required_scope=ANALYTICS_READONLY_SCOPE,
            json_body=body,
        )
        resp.raise_for_status()
        data = resp.json()

        rows: list[dict[str, Any]] = []
        for raw_row in data.get("rows", []):
            dim_vals = raw_row.get("dimensionValues", [])
            met_vals = raw_row.get("metricValues", [])
            if not dim_vals:
                continue
            date_str = str(dim_vals[0].get("value") or "")
            try:
                metric_date = datetime.strptime(date_str, "%Y%m%d").date()
            except ValueError:
                continue
            rows.append(
                {
                    "metric_date": metric_date,
                    "sessions": _parse_int(met_vals[0].get("value") if len(met_vals) > 0 else 0),
                    "engaged_sessions": _parse_int(
                        met_vals[1].get("value") if len(met_vals) > 1 else 0
                    ),
                    "active_users": _parse_int(
                        met_vals[2].get("value") if len(met_vals) > 2 else 0
                    ),
                    "conversions": _parse_int(
                        met_vals[3].get("value") if len(met_vals) > 3 else 0
                    ),
                    "raw_payload": raw_row,
                }
            )
        return rows

    async def fetch_landing_page_report(
        self,
        *,
        account_id: int,
        property_id: str,
        start_date: date,
        end_date: date,
        site_base_url: str,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """
        Fetch daily landing page metrics and aggregate query-stripped duplicates per (metric_date, page_url).

        Includes `date` alongside `landingPagePlusQueryString` so multi-day windows never collapse onto a single date,
        sums `sessions`, and computes session-weighted `engagementRate`.
        """
        prop = property_id.strip().removeprefix("properties/")
        url = f"{GA4_API_BASE}/properties/{prop}:runReport"
        body = {
            "dateRanges": [
                {"startDate": start_date.isoformat(), "endDate": end_date.isoformat()}
            ],
            "dimensions": [{"name": "date"}, {"name": "landingPagePlusQueryString"}],
            "metrics": [
                {"name": "sessions"},
                {"name": "engagementRate"},
                {"name": "averageSessionDuration"},
            ],
            "orderBys": [{"metric": {"metricName": "sessions"}, "desc": True}],
            "limit": str(limit),
        }
        resp = await self._api.request_google_api(
            account_id,
            "POST",
            url,
            required_scope=ANALYTICS_READONLY_SCOPE,
            json_body=body,
        )
        resp.raise_for_status()
        data = resp.json()

        aggregated: dict[tuple[date, str], dict[str, Any]] = {}
        for raw_row in data.get("rows", []):
            dim_vals = raw_row.get("dimensionValues", [])
            met_vals = raw_row.get("metricValues", [])
            if len(dim_vals) < 2:
                continue
            date_str = str(dim_vals[0].get("value") or "")
            try:
                metric_date = datetime.strptime(date_str, "%Y%m%d").date()
            except ValueError:
                continue

            raw_landing = str(dim_vals[1].get("value") or "")
            norm_url = normalize_page_url(raw_landing, site_base_url)
            if not norm_url:
                continue

            sessions = _parse_int(met_vals[0].get("value") if len(met_vals) > 0 else 0)
            eng_rate = _parse_float(met_vals[1].get("value") if len(met_vals) > 1 else 0.0)
            key = (metric_date, norm_url)
            bucket = aggregated.setdefault(
                key,
                {
                    "metric_date": metric_date,
                    "page_url": norm_url,
                    "ga4_sessions": 0,
                    "eng_weighted_sum": 0.0,
                },
            )
            bucket["ga4_sessions"] += sessions
            if sessions > 0:
                bucket["eng_weighted_sum"] += eng_rate * sessions

        results: list[dict[str, Any]] = []
        for bucket in aggregated.values():
            total_sess = int(bucket["ga4_sessions"])
            weighted_eng = (
                round(float(bucket["eng_weighted_sum"]) / total_sess, 4)
                if total_sess > 0
                else None
            )
            results.append(
                {
                    "metric_date": bucket["metric_date"],
                    "page_url": bucket["page_url"],
                    "ga4_sessions": total_sess,
                    "ga4_engagement_rate": weighted_eng,
                }
            )
        return results

    async def fetch_rolling_active_users(
        self,
        *,
        account_id: int,
        property_id: str,
        start_date: date,
        end_date: date,
    ) -> dict[str, Any]:
        """
        Fetch true deduplicated GA4 activeUsers over [start_date, end_date] (no date dimension)
        plus channel-group referral/organic/direct totals.
        """
        prop = property_id.strip().removeprefix("properties/")
        url = f"{GA4_API_BASE}/properties/{prop}:runReport"
        date_range = {"startDate": start_date.isoformat(), "endDate": end_date.isoformat()}
        body = {
            "dateRanges": [date_range],
            "metrics": [
                {"name": "activeUsers"},
                {"name": "sessions"},
                {"name": "engagedSessions"},
                {"name": "conversions"},
            ],
        }
        resp = await self._api.request_google_api(
            account_id,
            "POST",
            url,
            required_scope=ANALYTICS_READONLY_SCOPE,
            json_body=body,
        )
        resp.raise_for_status()
        data = resp.json()
        rows = data.get("rows") or []
        met = rows[0].get("metricValues", []) if rows else []

        active_users = _parse_int(met[0].get("value") if len(met) > 0 else 0)
        sessions = _parse_int(met[1].get("value") if len(met) > 1 else 0)
        engaged_sessions = _parse_int(met[2].get("value") if len(met) > 2 else 0)
        conversions = _parse_int(met[3].get("value") if len(met) > 3 else 0)

        channel_split: dict[str, dict[str, int]] = {}
        try:
            ch_body = {
                "dateRanges": [date_range],
                "dimensions": [{"name": "sessionDefaultChannelGroup"}],
                "metrics": [{"name": "activeUsers"}, {"name": "sessions"}],
                "limit": "25",
            }
            ch_resp = await self._api.request_google_api(
                account_id,
                "POST",
                url,
                required_scope=ANALYTICS_READONLY_SCOPE,
                json_body=ch_body,
            )
            ch_resp.raise_for_status()
            for r in ch_resp.json().get("rows") or []:
                dims = r.get("dimensionValues") or []
                mvals = r.get("metricValues") or []
                if not dims:
                    continue
                grp = str(dims[0].get("value") or "Unassigned")
                channel_split[grp] = {
                    "active_users": _parse_int(mvals[0].get("value") if len(mvals) > 0 else 0),
                    "sessions": _parse_int(mvals[1].get("value") if len(mvals) > 1 else 0),
                }
        except Exception:
            channel_split = {}

        return {
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "active_users": active_users,
            "sessions": sessions,
            "engaged_sessions": engaged_sessions,
            "conversions": conversions,
            "channel_split": channel_split,
        }
