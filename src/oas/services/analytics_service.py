"""SEO & Analytics ingestion service (GA4 + GSC + URL Inspection + WoW Anomaly Detection)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from oas.config import Settings
from oas.db.models import BugReport
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    ANALYTICS_READONLY_SCOPE,
    WEBMASTERS_READONLY_SCOPE,
    AccountRole,
    BugSeverity,
    BugSource,
    BugStatus,
    WorkspaceBindingType,
)
from oas.domain.errors import (
    ExternalRateLimitError,
    NotFoundError,
    PolicyDeniedError,
    ValidationError,
)
from oas.infra.ga4_client import Ga4Client, normalize_page_url
from oas.infra.gsc_client import GscClient
from oas.infra.search_providers import current_pacific_date_str
from oas.infra.seo_auditor import normalize_audit_url
from oas.infra.seo_intel_provider import SeoIntelProvider
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.infra.site_adapters.mariadb_catalog import MariaDBCatalogAdapter
from oas.observability import get_logger
from oas.services.sync_guard import SyncGuard, SyncOutcome
from oas.services.workspace_service import WorkspaceService

logger = get_logger(__name__)


def _extract_google_api_error(exc: Exception) -> tuple[int | None, str]:
    """Extract a concise, actionable message from Google HTTPStatusError or other exceptions."""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        detail = ""
        try:
            payload = exc.response.json()
            err_obj = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(err_obj, dict):
                detail = str(err_obj.get("message") or "").strip()
        except Exception:
            detail = ""
        if not detail:
            detail = str(exc)
        if status == 403 and "analyticsdata.googleapis.com" in str(exc.request.url):
            return status, (
                f"GA4 Data API 403 Forbidden: {detail}. "
                "Verify Google Analytics Data API is enabled in Google Cloud Console and the connected account has Viewer+ access to this property."
            )
        return status, f"HTTP {status}: {detail}"
    return None, str(exc)


class AnalyticsService:
    """Coordinates GA4 + GSC sync, opportunity discovery, and anomaly-to-bug creation."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        workspace_service: WorkspaceService,
        ga4_client: Ga4Client,
        gsc_client: GscClient,
        seo_intel: SeoIntelProvider,
        catalog: SiteCatalogAdapter,
        sync_guard: SyncGuard | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._workspaces = workspace_service
        self._ga4 = ga4_client
        self._gsc = gsc_client
        self._intel = seo_intel
        self._catalog = catalog
        self._sync_guard = sync_guard

    async def _get_cached_catalog_stats(self) -> dict[str, Any]:
        """Return catalog stats from metrics_snapshots (never querying live MariaDB on page load)."""
        async with self._uow_factory() as uow:
            latest = await uow.metrics.get_latest_parsed()
        if latest and isinstance(latest.get("catalog"), dict):
            return dict(latest["catalog"])
        if isinstance(self._catalog, MariaDBCatalogAdapter):
            return {"source": "snapshot_pending"}
        try:
            return await self._catalog.get_crawl_budget_stats()
        except Exception as exc:
            return {"source": "unavailable", "error": str(exc)}

    async def _resolve_sources(self) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            ga4_bindings = await uow.sync_bindings.list_by_type(
                WorkspaceBindingType.GA4_PROPERTY.value
            )
            gsc_bindings = await uow.sync_bindings.list_by_type(
                WorkspaceBindingType.GSC_SITE.value
            )
        ga4_binding = ga4_bindings[0] if ga4_bindings else None
        gsc_binding = gsc_bindings[0] if gsc_bindings else None
        ga4_prop = (
            str(ga4_binding["external_id"]).strip().removeprefix("properties/")
            if ga4_binding and ga4_binding.get("external_id")
            else self._settings.ga4_property_id
        )
        gsc_site = (
            str(gsc_binding["external_id"]).strip()
            if gsc_binding and gsc_binding.get("external_id")
            else self._settings.gsc_site_url
        )
        bound_acct = (
            int(gsc_binding["workspace_account_id"])
            if gsc_binding
            else (int(ga4_binding["workspace_account_id"]) if ga4_binding else None)
        )
        return {
            "ga4_property_id": ga4_prop or None,
            "gsc_site_url": gsc_site or None,
            "ga4_binding": ga4_binding,
            "gsc_binding": gsc_binding,
            "ga4_bindings": ga4_bindings,
            "gsc_bindings": gsc_bindings,
            "bound_account_id": bound_acct,
        }

    async def get_sources_status(
        self, *, account_id: int | None = None, discover: bool = False, refresh: bool = False
    ) -> dict[str, Any]:
        resolved = await self._resolve_sources()
        async with self._uow_factory() as uow:
            accounts = await uow.workspaces.list_all()
            synced_scopes = await uow.analytics.list_synced_scopes(account_id=account_id)

        ops_accounts: list[dict[str, Any]] = []
        for acct in accounts:
            if acct.account_role in {AccountRole.WORKSPACE_OPS.value, AccountRole.BOTH.value}:
                scopes = set(json.loads(acct.scopes_json))
                ops_accounts.append(
                    {
                        "id": acct.id,
                        "label": acct.label,
                        "email_address": acct.email_address,
                        "account_role": acct.account_role,
                        "status": acct.status,
                        "has_analytics_scope": ANALYTICS_READONLY_SCOPE in scopes,
                        "has_webmasters_scope": WEBMASTERS_READONLY_SCOPE in scopes,
                    }
                )

        ga4_properties: list[dict[str, str]] = []
        gsc_sites: list[dict[str, str]] = []
        discovery_errors: dict[str, str] = {}

        if discover:
            target_acct_id = account_id or resolved["bound_account_id"]
            if target_acct_id is None and ops_accounts:
                active = next((a for a in ops_accounts if a["status"] == "active"), None)
                if active:
                    target_acct_id = int(active["id"])
            if target_acct_id is None:
                discovery_errors["account"] = (
                    "No active 'workspace_ops' or 'both' account available for discovery"
                )
            else:
                cache_key = f"analytics_sources:{target_acct_id}"
                cached_sources: dict[str, Any] | None = None
                if not refresh:
                    async with self._uow_factory() as uow:
                        raw_cached = await uow.api_cache.get(cache_key)
                    if isinstance(raw_cached, dict):
                        cached_sources = raw_cached

                if cached_sources is not None:
                    ga4_properties = list(cached_sources.get("ga4_properties") or [])
                    gsc_sites = list(cached_sources.get("gsc_sites") or [])
                else:
                    try:
                        ga4_properties = await self._ga4.list_properties(account_id=target_acct_id)
                    except Exception as exc:
                        discovery_errors["ga4"] = str(exc)
                    try:
                        gsc_sites = await self._gsc.list_sites(account_id=target_acct_id)
                    except Exception as exc:
                        discovery_errors["gsc"] = str(exc)
                    if not discovery_errors:
                        ttl_sec = max(3600, self._settings.sync_cooldown_analytics_hours * 3600)
                        async with self._uow_factory() as uow:
                            await uow.api_cache.set(
                                cache_key,
                                namespace="analytics_sources",
                                payload={
                                    "ga4_properties": ga4_properties,
                                    "gsc_sites": gsc_sites,
                                },
                                ttl_seconds=ttl_sec,
                            )

        return {
            "ga4_property_id": resolved["ga4_property_id"],
            "gsc_site_url": resolved["gsc_site_url"],
            "ga4_binding": resolved["ga4_binding"],
            "gsc_binding": resolved["gsc_binding"],
            "ga4_bindings": resolved["ga4_bindings"],
            "gsc_bindings": resolved["gsc_bindings"],
            "bound_account_id": resolved["bound_account_id"],
            "ops_accounts": ops_accounts,
            "ga4_properties": ga4_properties,
            "gsc_sites": gsc_sites,
            "synced_scopes": synced_scopes,
            "discovery_errors": discovery_errors,
        }

    async def save_sources(
        self,
        *,
        workspace_account_id: int,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
        property_key: str | None = None,
        is_primary: bool = True,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        clean_ga4 = (
            ga4_property_id.strip().removeprefix("properties/")
            if ga4_property_id and ga4_property_id.strip()
            else None
        )
        clean_gsc = gsc_site_url.strip() if gsc_site_url and gsc_site_url.strip() else None
        if not clean_ga4 and not clean_gsc:
            raise ValidationError("Provide at least one of ga4_property_id or gsc_site_url")

        async with self._uow_factory() as uow:
            acct = await uow.workspaces.get_by_id(workspace_account_id)
            if acct is None:
                raise NotFoundError(f"Workspace account #{workspace_account_id} not found")
            if acct.account_role not in {AccountRole.WORKSPACE_OPS.value, AccountRole.BOTH.value}:
                raise PolicyDeniedError(
                    "ACCOUNT_ROLE_FORBIDDEN",
                    f"Workspace account '{acct.label}' has role '{acct.account_role}' and cannot bind Analytics/GSC",
                )
            saved: dict[str, Any] = {}
            if clean_ga4:
                ga4_pkey = property_key.strip() if property_key and property_key.strip() else (clean_ga4 if not is_primary else "default")
                saved["ga4_property"] = await uow.sync_bindings.upsert_binding(
                    binding_type=WorkspaceBindingType.GA4_PROPERTY.value,
                    workspace_account_id=workspace_account_id,
                    external_id=clean_ga4,
                    property_key=ga4_pkey,
                    is_primary=is_primary,
                )
            if clean_gsc:
                gsc_pkey = property_key.strip() if property_key and property_key.strip() else (clean_gsc if not is_primary else "default")
                saved["gsc_site"] = await uow.sync_bindings.upsert_binding(
                    binding_type=WorkspaceBindingType.GSC_SITE.value,
                    workspace_account_id=workspace_account_id,
                    external_id=clean_gsc,
                    property_key=gsc_pkey,
                    is_primary=is_primary,
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="analytics.sources_updated",
                entity_type="workspace_sync_binding",
                entity_id=workspace_account_id,
                after={
                    "ga4_property_id": clean_ga4,
                    "gsc_site_url": clean_gsc,
                    "property_key": property_key,
                    "is_primary": is_primary,
                },
            )
        return await self.get_sources_status()

    def _site_base_for(self, gsc_site_url: str | None) -> str:
        if gsc_site_url:
            clean = gsc_site_url.strip()
            if clean.startswith(("http://", "https://")):
                return clean.rstrip("/")
            if clean.startswith("sc-domain:"):
                domain = clean.removeprefix("sc-domain:").strip().lstrip("/")
                if domain:
                    return f"https://{domain}"
        return self._settings.site_base_url

    async def _sync_single_gsc_site(
        self,
        *,
        ops_account_id: int,
        gsc_site_url: str,
        gsc_start: date,
        gsc_end: date,
        catalog_stats: dict[str, Any],
        inspect_limit: int,
        inspect_urls: list[str] | None,
        bound_gsc_site: str | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        clean_site = gsc_site_url.strip()
        site_base = self._site_base_for(clean_site)
        daily_rows = await self._gsc.fetch_daily_rollup(
            account_id=ops_account_id,
            site_url=clean_site,
            start_date=gsc_start,
            end_date=gsc_end,
        )

        all_page_rows: list[dict[str, Any]] = []
        cursor = gsc_start
        while cursor <= gsc_end:
            day_pages = await self._gsc.fetch_page_metrics_for_date(
                account_id=ops_account_id,
                site_url=clean_site,
                target_date=cursor,
                site_base_url=site_base,
            )
            all_page_rows.extend(day_pages)
            cursor += timedelta(days=1)

        unique_gsc_pages = {r["page_url"] for r in all_page_rows}
        cat_indexable = catalog_stats.get("indexable_routes")
        indexed_val = (
            int(cat_indexable)
            if isinstance(cat_indexable, int) and cat_indexable > 0 and site_base == self._settings.site_base_url
            else len(unique_gsc_pages)
        )

        async with self._uow_factory() as uow:
            for idx, drow in enumerate(daily_rows):
                await uow.analytics.upsert_daily_metric(
                    metric_date=drow["metric_date"],
                    source="gsc",
                    workspace_account_id=ops_account_id,
                    property_key=clean_site,
                    clicks=drow["clicks"],
                    impressions=drow["impressions"],
                    ctr=drow["ctr"],
                    avg_position=drow["avg_position"],
                    indexed_pages=indexed_val if idx == len(daily_rows) - 1 else None,
                    raw_payload=drow.get("raw_payload"),
                )
            upserted_pages = await uow.analytics.upsert_page_metrics_batch(
                all_page_rows,
                source="gsc",
                workspace_account_id=ops_account_id,
                property_key=clean_site,
            )

        anomalies: list[dict[str, Any]] = []
        inspected_count = 0
        inspect_stopped_reason: str | None = None
        if inspect_limit > 0:
            targets: list[str] = []
            for raw_u in inspect_urls or []:
                norm_u = normalize_page_url(raw_u, site_base) or raw_u.strip()
                if norm_u and norm_u not in targets:
                    targets.append(norm_u)
            if len(targets) < inspect_limit:
                async with self._uow_factory() as uow:
                    prio_urls = await uow.analytics.list_priority_inspection_urls(
                        limit=inspect_limit,
                        property_key=clean_site,
                    )
                for u in prio_urls:
                    if u not in targets:
                        targets.append(u)
                    if len(targets) >= inspect_limit:
                        break

            for target_url in targets[:inspect_limit]:
                async with self._uow_factory() as uow:
                    prev_insp = await uow.analytics.get_latest_inspection_for_url(
                        target_url, property_key=clean_site
                    )
                prev_verdict = prev_insp.get("index_verdict") if prev_insp else None

                try:
                    insp = await self._gsc.inspect_url(
                        account_id=ops_account_id,
                        site_url=clean_site,
                        inspection_url=target_url,
                    )
                except ExternalRateLimitError as exc:
                    inspect_stopped_reason = str(exc)
                    break

                inspected_count += 1
                verdict = str(insp["index_verdict"])
                cov = insp["coverage_state"]
                async with self._uow_factory() as uow:
                    await uow.analytics.save_page_inspection(
                        page_url=target_url,
                        target_date=gsc_end,
                        index_verdict=verdict,
                        coverage_state=cov,
                        workspace_account_id=ops_account_id,
                        property_key=clean_site,
                    )
                    if prev_verdict == "PASS" and verdict in {"FAIL", "NEUTRAL"}:
                        if not await uow.bugs.has_open_anomaly_for_url(
                            target_url, source=BugSource.GSC_ANOMALY.value
                        ):
                            bug = await uow.bugs.create(
                                BugReport(
                                    title=f"Index regression ({verdict}): {target_url[:140]}",
                                    description=(
                                        f"[{clean_site}] URL Inspection verdict changed from PASS to {verdict} "
                                        f"(coverage: {cov or 'unknown'}) for {target_url}."
                                    ),
                                    source=BugSource.GSC_ANOMALY.value,
                                    severity=BugSeverity.HIGH.value,
                                    status=BugStatus.OPEN.value,
                                    affected_url=target_url,
                                    created_by="system:anomaly_detector",
                                )
                            )
                            anomalies.append(bug)
                            await uow.outbox.emit(
                                "telegram.alert",
                                {
                                    "severity": "critical",
                                    "title": f"SEO Index Regression: {verdict}",
                                    "details": f"{target_url}\nCoverage: {cov or 'unknown'}",
                                },
                            )

        async with self._uow_factory() as uow:
            gsc_bindings = await uow.sync_bindings.list_by_type(
                WorkspaceBindingType.GSC_SITE.value
            )
            matched_gsc = next(
                (b for b in gsc_bindings if str(b.get("external_id") or "").strip() == clean_site),
                None,
            )
            if matched_gsc is not None:
                await uow.sync_bindings.mark_sync_result(
                    WorkspaceBindingType.GSC_SITE.value,
                    property_key=str(matched_gsc.get("property_key") or "default"),
                    error=None,
                )
            elif bound_gsc_site and clean_site == bound_gsc_site:
                await uow.sync_bindings.mark_sync_result(
                    WorkspaceBindingType.GSC_SITE.value, error=None
                )

        summary = {
            "skipped": False,
            "site_url": clean_site,
            "start_date": gsc_start.isoformat(),
            "end_date": gsc_end.isoformat(),
            "daily_rows": len(daily_rows),
            "page_rows": upserted_pages,
            "inspected_urls": inspected_count,
            "inspect_stopped_reason": inspect_stopped_reason,
        }
        return summary, anomalies

    async def _sync_single_ga4_property(
        self,
        *,
        ops_account_id: int,
        ga4_property_id: str,
        ga4_start: date,
        ga4_end: date,
        site_base_url: str,
        bound_ga4_prop: str | None,
    ) -> dict[str, Any]:
        clean_prop = ga4_property_id.strip().removeprefix("properties/")
        ga4_daily = await self._ga4.fetch_site_daily_report(
            account_id=ops_account_id,
            property_id=clean_prop,
            start_date=ga4_start,
            end_date=ga4_end,
        )
        ga4_pages = await self._ga4.fetch_landing_page_report(
            account_id=ops_account_id,
            property_id=clean_prop,
            start_date=ga4_start,
            end_date=ga4_end,
            site_base_url=site_base_url,
        )
        mau_28d_row: dict[str, Any] | None = None
        if hasattr(self._ga4, "fetch_rolling_active_users"):
            try:
                mau_28d_row = await self._ga4.fetch_rolling_active_users(
                    account_id=ops_account_id,
                    property_id=clean_prop,
                    start_date=ga4_end - timedelta(days=27),
                    end_date=ga4_end,
                )
            except Exception as exc:
                logger.debug("ga4_rolling_28d_fetch_skipped", error=str(exc))

        async with self._uow_factory() as uow:
            for drow in ga4_daily:
                await uow.analytics.upsert_daily_metric(
                    metric_date=drow["metric_date"],
                    source="ga4",
                    workspace_account_id=ops_account_id,
                    property_key=clean_prop,
                    sessions=drow["sessions"],
                    engaged_sessions=drow["engaged_sessions"],
                    active_users=drow["active_users"],
                    conversions=drow["conversions"],
                    raw_payload=drow.get("raw_payload"),
                )
            if isinstance(mau_28d_row, dict) and mau_28d_row.get("active_users") is not None:
                await uow.analytics.upsert_daily_metric(
                    metric_date=ga4_end,
                    source="ga4_mau_28d",
                    workspace_account_id=ops_account_id,
                    property_key=clean_prop,
                    sessions=mau_28d_row.get("sessions"),
                    engaged_sessions=mau_28d_row.get("engaged_sessions"),
                    active_users=int(mau_28d_row["active_users"]),
                    conversions=mau_28d_row.get("conversions"),
                    raw_payload={"channel_split": mau_28d_row.get("channel_split") or {}},
                )
            upserted_ga4_pages = await uow.analytics.upsert_page_metrics_batch(
                ga4_pages,
                source="ga4",
                workspace_account_id=ops_account_id,
                property_key=clean_prop,
            )
            ga4_bindings = await uow.sync_bindings.list_by_type(
                WorkspaceBindingType.GA4_PROPERTY.value
            )
            matched_ga4 = next(
                (
                    b
                    for b in ga4_bindings
                    if str(b.get("external_id") or "").strip().removeprefix("properties/")
                    == clean_prop
                ),
                None,
            )
            if matched_ga4 is not None:
                await uow.sync_bindings.mark_sync_result(
                    WorkspaceBindingType.GA4_PROPERTY.value,
                    property_key=str(matched_ga4.get("property_key") or "default"),
                    error=None,
                )
            elif bound_ga4_prop and clean_prop == bound_ga4_prop:
                await uow.sync_bindings.mark_sync_result(
                    WorkspaceBindingType.GA4_PROPERTY.value, error=None
                )
        return {
            "skipped": False,
            "property_id": clean_prop,
            "start_date": ga4_start.isoformat(),
            "end_date": ga4_end.isoformat(),
            "daily_rows": len(ga4_daily),
            "page_rows": upserted_ga4_pages,
        }

    async def sync(
        self,
        *,
        account_id: int | None = None,
        account_label: str | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
        sync_all_in_account: bool = False,
        days_back: int = 5,
        inspect_limit: int = 20,
        inspect_urls: list[str] | None = None,
        min_prev_clicks: int = 10,
        force: bool = False,
        actor_id: str = "system",
        actor_scope: str = "agent:mcp",
        correlation_id: str = "analytics-sync",
    ) -> dict[str, Any]:
        """Pull GA4 + GSC daily/page data guarded by a 24h server-side cooldown."""
        SyncGuard.assert_force_allowed(force, actor_scope)
        resolved = await self._resolve_sources()
        tz = ZoneInfo(self._settings.goal_timezone)
        today_local = datetime.now(UTC).astimezone(tz).date()
        gsc_end = today_local - timedelta(days=2)
        gsc_start = min(gsc_end, today_local - timedelta(days=max(2, days_back)))
        ga4_end = today_local
        ga4_start = today_local - timedelta(days=max(1, days_back))

        sel_gsc_raw = (
            gsc_site_url.strip()
            if gsc_site_url is not None and gsc_site_url.strip()
            else resolved["gsc_site_url"]
        )
        sel_ga4_raw = (
            ga4_property_id.strip().removeprefix("properties/")
            if ga4_property_id is not None and ga4_property_id.strip()
            else resolved["ga4_property_id"]
        )
        if not sync_all_in_account and not sel_gsc_raw and not sel_ga4_raw:
            return {
                "synced": False,
                "gsc": {"skipped": True, "reason": "No GSC Site URL selected or configured"},
                "ga4": {"skipped": True, "reason": "No GA4 Property ID selected or configured"},
                "anomalies_created": [],
            }

        preferred_id = (
            account_id
            if account_id is not None
            else (None if account_label else resolved["bound_account_id"])
        )
        required_scopes: set[str] = set()
        if not sync_all_in_account:
            if sel_gsc_raw:
                required_scopes.add(WEBMASTERS_READONLY_SCOPE)
            if sel_ga4_raw:
                required_scopes.add(ANALYTICS_READONLY_SCOPE)

        ops_account_id = await self._workspaces.resolve_ops_account_id(
            preferred_account_id=preferred_id,
            preferred_account_label=account_label,
            required_scopes=required_scopes if required_scopes else None,
        )

        if sync_all_in_account:
            resource_key = f"analytics:{ops_account_id}:all"
        elif (
            (gsc_site_url is None or sel_gsc_raw == resolved["gsc_site_url"])
            and (ga4_property_id is None or sel_ga4_raw == resolved["ga4_property_id"])
        ):
            resource_key = f"analytics:{ops_account_id}"
        else:
            scope_sig = hashlib.sha256(
                f"{sel_gsc_raw or ''}|{sel_ga4_raw or ''}".encode()
            ).hexdigest()[:10]
            resource_key = f"analytics:{ops_account_id}:{scope_sig}"

        async def _execute_sync(_state: dict[str, Any] | None) -> SyncOutcome:
            try:
                catalog_stats = await self._catalog.get_crawl_budget_stats()
            except Exception as exc:
                catalog_stats = {"source": "unavailable", "error": str(exc)}

            gsc_targets: list[str] = []
            ga4_targets: list[str] = []
            discovery_warnings: dict[str, str] = {}

            if sync_all_in_account:
                async with self._uow_factory() as uow:
                    acct = await uow.workspaces.get_by_id(ops_account_id)
                    acct_scopes = set(json.loads(acct.scopes_json)) if acct else set()
                if (
                    WEBMASTERS_READONLY_SCOPE not in acct_scopes
                    and ANALYTICS_READONLY_SCOPE not in acct_scopes
                ):
                    raise PolicyDeniedError(
                        "MISSING_GOOGLE_SCOPE",
                        f"Account #{ops_account_id} lacks both Search Console and Analytics read scopes. Click 'Upgrade Scopes' in Workspaces.",
                    )
                if WEBMASTERS_READONLY_SCOPE in acct_scopes:
                    try:
                        discovered_sites = await self._gsc.list_sites(account_id=ops_account_id)
                        gsc_targets = [
                            str(s["site_url"]).strip()
                            for s in discovered_sites
                            if s.get("site_url")
                        ]
                    except Exception as exc:
                        discovery_warnings["gsc"] = str(exc)
                else:
                    discovery_warnings["gsc"] = "Missing Search Console read scope (webmasters.readonly)"

                if ANALYTICS_READONLY_SCOPE in acct_scopes:
                    try:
                        discovered_props = await self._ga4.list_properties(account_id=ops_account_id)
                        ga4_targets = [
                            str(p["property_id"]).strip().removeprefix("properties/")
                            for p in discovered_props
                            if p.get("property_id")
                        ]
                    except Exception as exc:
                        discovery_warnings["ga4"] = str(exc)
                else:
                    discovery_warnings["ga4"] = "Missing Analytics read scope (analytics.readonly)"
            else:
                if gsc_site_url and gsc_site_url.strip():
                    gsc_targets.append(gsc_site_url.strip())
                else:
                    bound_gsc = [
                        str(b["external_id"]).strip()
                        for b in resolved.get("gsc_bindings", [])
                        if b.get("external_id")
                    ]
                    if bound_gsc:
                        gsc_targets.extend(dict.fromkeys(bound_gsc))
                    elif sel_gsc_raw:
                        gsc_targets.append(sel_gsc_raw)

                if ga4_property_id and ga4_property_id.strip():
                    ga4_targets.append(ga4_property_id.strip().removeprefix("properties/"))
                else:
                    bound_ga4 = [
                        str(b["external_id"]).strip().removeprefix("properties/")
                        for b in resolved.get("ga4_bindings", [])
                        if b.get("external_id")
                    ]
                    if bound_ga4:
                        ga4_targets.extend(dict.fromkeys(bound_ga4))
                    elif sel_ga4_raw:
                        ga4_targets.append(sel_ga4_raw)

            gsc_summary: dict[str, Any] = {
                "skipped": True,
                "reason": discovery_warnings.get("gsc")
                or ("No Search Console sites found in account" if sync_all_in_account else "GSC Site URL not configured"),
            }
            ga4_summary: dict[str, Any] = {
                "skipped": True,
                "reason": discovery_warnings.get("ga4")
                or ("No GA4 properties found in account" if sync_all_in_account else "GA4 Property ID not configured"),
            }
            anomalies_created: list[dict[str, Any]] = []

            if gsc_targets:
                site_summaries: list[dict[str, Any]] = []
                remaining_inspect = inspect_limit
                for site in gsc_targets:
                    try:
                        s_sum, s_anom = await self._sync_single_gsc_site(
                            ops_account_id=ops_account_id,
                            gsc_site_url=site,
                            gsc_start=gsc_start,
                            gsc_end=gsc_end,
                            catalog_stats=catalog_stats,
                            inspect_limit=max(0, remaining_inspect),
                            inspect_urls=inspect_urls if len(gsc_targets) == 1 else None,
                            bound_gsc_site=resolved["gsc_site_url"],
                        )
                        site_summaries.append(s_sum)
                        anomalies_created.extend(s_anom)
                        remaining_inspect = max(0, remaining_inspect - int(s_sum["inspected_urls"]))
                    except Exception as exc:
                        status_code, err_msg = _extract_google_api_error(exc)
                        logger.warning(
                            "gsc_site_sync_failed",
                            site_url=site,
                            status_code=status_code,
                            error=err_msg,
                        )
                        async with self._uow_factory() as uow:
                            await uow.sync_bindings.mark_sync_result(
                                WorkspaceBindingType.GSC_SITE.value,
                                error=err_msg[:500],
                            )
                        site_summaries.append(
                            {
                                "skipped": True,
                                "site_url": site,
                                "daily_rows": 0,
                                "page_rows": 0,
                                "inspected_urls": 0,
                                "status_code": status_code,
                                "error": err_msg,
                                "reason": err_msg,
                            }
                        )

                if len(site_summaries) == 1 and not sync_all_in_account:
                    gsc_summary = site_summaries[0]
                else:
                    gsc_summary = {
                        "skipped": all(bool(s.get("skipped")) for s in site_summaries),
                        "start_date": gsc_start.isoformat(),
                        "end_date": gsc_end.isoformat(),
                        "sites_count": len(site_summaries),
                        "sites": site_summaries,
                        "daily_rows": sum(int(s.get("daily_rows") or 0) for s in site_summaries),
                        "page_rows": sum(int(s.get("page_rows") or 0) for s in site_summaries),
                        "inspected_urls": sum(int(s.get("inspected_urls") or 0) for s in site_summaries),
                        "inspect_stopped_reason": next(
                            (s["inspect_stopped_reason"] for s in site_summaries if s.get("inspect_stopped_reason")),
                            None,
                        ),
                        "errors": [s["error"] for s in site_summaries if s.get("error")],
                    }

            if ga4_targets:
                prop_summaries: list[dict[str, Any]] = []
                single_base = (
                    self._site_base_for(gsc_targets[0])
                    if len(gsc_targets) == 1
                    else self._settings.site_base_url
                )
                for prop_id in ga4_targets:
                    try:
                        p_sum = await self._sync_single_ga4_property(
                            ops_account_id=ops_account_id,
                            ga4_property_id=prop_id,
                            ga4_start=ga4_start,
                            ga4_end=ga4_end,
                            site_base_url=single_base,
                            bound_ga4_prop=resolved["ga4_property_id"],
                        )
                        prop_summaries.append(p_sum)
                    except Exception as exc:
                        status_code, err_msg = _extract_google_api_error(exc)
                        logger.warning(
                            "ga4_property_sync_failed",
                            property_id=prop_id,
                            status_code=status_code,
                            error=err_msg,
                        )
                        async with self._uow_factory() as uow:
                            await uow.sync_bindings.mark_sync_result(
                                WorkspaceBindingType.GA4_PROPERTY.value,
                                error=err_msg[:500],
                            )
                        prop_summaries.append(
                            {
                                "skipped": True,
                                "property_id": prop_id,
                                "daily_rows": 0,
                                "page_rows": 0,
                                "status_code": status_code,
                                "error": err_msg,
                                "reason": err_msg,
                            }
                        )

                if len(prop_summaries) == 1 and not sync_all_in_account:
                    ga4_summary = prop_summaries[0]
                else:
                    ga4_summary = {
                        "skipped": all(bool(p.get("skipped")) for p in prop_summaries),
                        "start_date": ga4_start.isoformat(),
                        "end_date": ga4_end.isoformat(),
                        "properties_count": len(prop_summaries),
                        "properties": prop_summaries,
                        "daily_rows": sum(int(p.get("daily_rows") or 0) for p in prop_summaries),
                        "page_rows": sum(int(p.get("page_rows") or 0) for p in prop_summaries),
                        "errors": [p["error"] for p in prop_summaries if p.get("error")],
                    }

            # Evaluate lag-safe WoW click drops per synced GSC site (plus legacy 'default' scope)
            async with self._uow_factory() as uow:
                for gsc_key in list(dict.fromkeys([*gsc_targets, "default"])):
                    drop_candidates = await uow.analytics.detect_click_drop_candidates(
                        min_prev_clicks=min_prev_clicks,
                        drop_threshold=0.30,
                        min_days_per_window=5,
                        property_key=gsc_key,
                    )
                    for cand in drop_candidates:
                        page_url = str(cand["page_url"])
                        if await uow.bugs.has_open_anomaly_for_url(
                            page_url, source=BugSource.GSC_ANOMALY.value
                        ):
                            continue
                        drop_pct_display = round(float(cand["drop_pct"]) * 100.0, 1)
                        bug = await uow.bugs.create(
                            BugReport(
                                title=f"GSC clicks dropped {drop_pct_display}% WoW: {page_url[:140]}",
                                description=(
                                    f"[{cand['property_key']}] 7-day GSC clicks (anchored {cand['window_end']}) "
                                    f"dropped from {cand['prev_clicks']} to {cand['curr_clicks']} (-{drop_pct_display}%)."
                                ),
                                source=BugSource.GSC_ANOMALY.value,
                                severity=BugSeverity.HIGH.value,
                                status=BugStatus.OPEN.value,
                                affected_url=page_url,
                                created_by="system:anomaly_detector",
                            )
                        )
                        anomalies_created.append(bug)
                        await uow.outbox.emit(
                            "telegram.alert",
                            {
                                "severity": "critical",
                                "title": f"SEO Click Drop (-{drop_pct_display}% WoW)",
                                "details": f"{page_url}\n{cand['prev_clicks']} -> {cand['curr_clicks']} clicks",
                            },
                        )

                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="analytics.synced",
                    entity_type="seo_metrics",
                    entity_id=self._settings.site_domain,
                    after={
                        "sync_all_in_account": sync_all_in_account,
                        "gsc": gsc_summary,
                        "ga4": ga4_summary,
                        "anomalies_created": len(anomalies_created),
                    },
                )
                await uow.outbox.emit(
                    "ws.broadcast",
                    {
                        "type": "analytics.synced",
                        "payload": {
                            "gsc": gsc_summary,
                            "ga4": ga4_summary,
                            "anomalies_created": len(anomalies_created),
                        },
                    },
                )

            synced_any = bool(gsc_targets or ga4_targets)
            pr_lift_eval: dict[str, Any] | None = None
            if gsc_targets:
                pr_lift_eval = await self.evaluate_post_merge_lift(
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    correlation_id=correlation_id,
                )
            return SyncOutcome(
                payload={
                    "synced": synced_any,
                    "sync_all_in_account": sync_all_in_account,
                    "workspace_account_id": ops_account_id,
                    "gsc": gsc_summary,
                    "ga4": ga4_summary,
                    "anomalies_created": anomalies_created,
                    "pr_lift": pr_lift_eval,
                },
                record_state=synced_any,
            )

        if self._sync_guard is None:
            return (await _execute_sync(None)).payload

        result = await self._sync_guard.execute(
            resource_key,
            cooldown_seconds=self._settings.sync_cooldown_analytics_hours * 3600,
            force=force,
            actor_scope=actor_scope,
            runner=_execute_sync,
        )
        if result.get("skipped"):
            result["summary"] = await self.get_summary(
                account_id=ops_account_id,
                ga4_property_id=None if sync_all_in_account else sel_ga4_raw,
                gsc_site_url=None if sync_all_in_account else sel_gsc_raw,
            )
            result["workspace_account_id"] = ops_account_id
            result["anomalies_created"] = []
        return result

    async def get_summary(
        self,
        *,
        days: int = 28,
        account_id: int | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
    ) -> dict[str, Any]:
        resolved = await self._resolve_sources()
        clean_ga4 = (
            ga4_property_id.strip().removeprefix("properties/")
            if ga4_property_id and ga4_property_id.strip()
            else None
        )
        clean_gsc = gsc_site_url.strip() if gsc_site_url and gsc_site_url.strip() else None

        catalog_stats = await self._get_cached_catalog_stats()

        async with self._uow_factory() as uow:
            w7 = await uow.analytics.aggregate_window(
                days=7,
                account_id=account_id,
                ga4_property_id=clean_ga4,
                gsc_site_url=clean_gsc,
            )
            w28 = await uow.analytics.aggregate_window(
                days=28,
                account_id=account_id,
                ga4_property_id=clean_ga4,
                gsc_site_url=clean_gsc,
            )
            series = await uow.analytics.list_daily_series(
                days=days,
                account_id=account_id,
                ga4_property_id=clean_ga4,
                gsc_site_url=clean_gsc,
            )
            inspected_passed = await uow.analytics.count_inspected_passed_pages(
                account_id=account_id,
                gsc_site_url=clean_gsc,
            )
            synced_scopes = await uow.analytics.list_synced_scopes(account_id=account_id)
            intel_used = await uow.config.get_counter(
                f"google_ads_quota:{current_pacific_date_str()}"
            )
            inspect_used = await uow.config.get_counter(
                f"gsc_inspect_quota:{current_pacific_date_str()}"
            )

        return {
            "window_7d": w7,
            "window_28d": w28,
            "series": series,
            "catalog": catalog_stats,
            "inspected_passed_pages": inspected_passed,
            "synced_scopes": synced_scopes,
            "filters": {
                "account_id": account_id,
                "ga4_property_id": clean_ga4,
                "gsc_site_url": clean_gsc,
            },
            "gsc_inspect_quota": {
                "used": inspect_used,
                "daily_limit": self._settings.gsc_inspect_daily_limit,
                "remaining": max(0, self._settings.gsc_inspect_daily_limit - inspect_used),
            },
            "seo_intel": {
                "provider": self._intel.provider_name,
                "configured": self._intel.is_configured(),
                "daily_limit": self._settings.google_ads_daily_limit,
                "used_today": intel_used,
            },
            "config_status": {
                "ga4_configured": bool(clean_ga4 or resolved["ga4_property_id"] or synced_scopes["ga4_properties"]),
                "ga4_property_id": clean_ga4 or resolved["ga4_property_id"],
                "bound_ga4_property_id": resolved["ga4_property_id"],
                "gsc_configured": bool(clean_gsc or resolved["gsc_site_url"] or synced_scopes["gsc_sites"]),
                "gsc_site_url": clean_gsc or resolved["gsc_site_url"],
                "bound_gsc_site_url": resolved["gsc_site_url"],
            },
        }

    async def list_opportunities(
        self,
        *,
        min_impressions: int = 300,
        max_ctr: float = 0.025,
        pos_min: float = 4.0,
        pos_max: float = 18.0,
        filter_mode: str = "all",
        account_id: int | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clean_ga4 = (
            ga4_property_id.strip().removeprefix("properties/")
            if ga4_property_id and ga4_property_id.strip()
            else None
        )
        clean_gsc = gsc_site_url.strip() if gsc_site_url and gsc_site_url.strip() else None
        async with self._uow_factory() as uow:
            return await uow.analytics.list_page_opportunities(
                min_impressions=min_impressions,
                max_ctr=max_ctr,
                pos_min=pos_min,
                pos_max=pos_max,
                filter_mode=filter_mode,
                account_id=account_id,
                ga4_property_id=clean_ga4,
                gsc_site_url=clean_gsc,
                limit=limit,
                offset=offset,
            )

    async def intel_status(self) -> dict[str, Any]:
        day_pt = current_pacific_date_str()
        async with self._uow_factory() as uow:
            used = await uow.config.get_counter(f"google_ads_quota:{day_pt}")
        configured = self._intel.is_configured()
        limit = self._settings.google_ads_daily_limit
        return {
            "provider": self._intel.provider_name,
            "configured": configured,
            "status_label": (
                f"Active ({used}/{limit} reqs today)"
                if configured
                else "Optional — Configure Google Ads in .env"
            ),
            "date_pt": day_pt,
            "used_today": used,
            "daily_limit": limit,
            "remaining": max(0, limit - used),
        }

    async def capture_pr_merge_baseline(
        self,
        *,
        pr_id: int,
        merged_at: datetime,
        page_urls: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Capture strict 7d pre-merge GSC baseline [merged_date - 7d .. merged_date - 1d] once lag clears."""
        merged_naive = merged_at.replace(tzinfo=None) if merged_at.tzinfo else merged_at
        merged_date = merged_naive.date()
        base_end = merged_date - timedelta(days=1)
        base_start = merged_date - timedelta(days=7)

        results: list[dict[str, Any]] = []
        async with self._uow_factory() as uow:
            await uow.pr_lift.mark_merged_if_pending(pr_id, merged_naive)
            for raw_u in page_urls or []:
                norm_u = normalize_audit_url(raw_u)
                if norm_u:
                    await uow.pr_lift.create_or_get(codebase_pr_id=pr_id, page_url=norm_u)

            max_gsc = await uow.analytics.get_max_gsc_date()
            rows = await uow.pr_lift.list_for_pr(pr_id)
            for row in rows:
                await uow.pr_lift.update_fields(int(row["id"]), merged_at=merged_naive)
                if row["status"] != "pending_merge":
                    results.append(row)
                    continue
                if max_gsc is None or max_gsc < base_end:
                    results.append(row)
                    continue
                win = await uow.analytics.get_page_window_metrics(
                    page_url=str(row["page_url"]),
                    start_date=base_start,
                    end_date=base_end,
                )
                if int(win["days_populated"]) < 5:
                    results.append(row)
                    continue
                updated = await uow.pr_lift.update_fields(
                    int(row["id"]),
                    status="baseline_captured",
                    baseline_window_end=base_end,
                    baseline_clicks=int(win["clicks"]),
                    baseline_impressions=int(win["impressions"]),
                    baseline_ctr=float(win["ctr"]),
                    baseline_position=win["avg_position"],
                )
                if updated is not None:
                    results.append(updated)
            await uow.commit()
        return results

    async def evaluate_post_merge_lift(
        self,
        *,
        actor_id: str = "system:lift",
        actor_scope: str = "agent:mcp",
        correlation_id: str = "pr-lift-eval",
    ) -> dict[str, Any]:
        """Backfill pending baselines and evaluate +14d / +28d CTR and click deltas vs. baseline."""
        baselines_captured = 0
        d14_evaluated = 0
        d28_evaluated = 0

        async with self._uow_factory() as uow:
            max_gsc = await uow.analytics.get_max_gsc_date()
            if max_gsc is None:
                return {
                    "max_gsc_date": None,
                    "baselines_captured": 0,
                    "d14_evaluated": 0,
                    "d28_evaluated": 0,
                }

            # 1. Retry pending_merge rows whose baseline window [merged_date-7d .. merged_date-1d] is now populated
            for row in await uow.pr_lift.list_pending_baseline():
                m_at = row.get("merged_at")
                if not isinstance(m_at, datetime):
                    continue
                m_date = m_at.date()
                base_end = m_date - timedelta(days=1)
                base_start = m_date - timedelta(days=7)
                if max_gsc < base_end:
                    continue
                win = await uow.analytics.get_page_window_metrics(
                    page_url=str(row["page_url"]),
                    start_date=base_start,
                    end_date=base_end,
                )
                if int(win["days_populated"]) < 5:
                    continue
                await uow.pr_lift.update_fields(
                    int(row["id"]),
                    status="baseline_captured",
                    baseline_window_end=base_end,
                    baseline_clicks=int(win["clicks"]),
                    baseline_impressions=int(win["impressions"]),
                    baseline_ctr=float(win["ctr"]),
                    baseline_position=win["avg_position"],
                )
                baselines_captured += 1

            # 2. Evaluate +14d [merged+8d .. merged+14d] and +28d [merged+22d .. merged+28d] windows
            now_ts = datetime.now(UTC).replace(tzinfo=None)
            for row in await uow.pr_lift.list_due_for_evaluation():
                m_at = row.get("merged_at")
                if not isinstance(m_at, datetime):
                    continue
                m_date = m_at.date()
                base_clicks = int(row.get("baseline_clicks") or 0)
                base_ctr = float(row.get("baseline_ctr") or 0.0)
                lift_id = int(row["id"])
                updates: dict[str, Any] = {}

                if row.get("d14_evaluated_at") is None:
                    d14_end = m_date + timedelta(days=14)
                    d14_start = m_date + timedelta(days=8)
                    if max_gsc >= d14_end:
                        w14 = await uow.analytics.get_page_window_metrics(
                            page_url=str(row["page_url"]),
                            start_date=d14_start,
                            end_date=d14_end,
                        )
                        if int(w14["days_populated"]) >= 5:
                            c14 = int(w14["clicks"])
                            ctr14 = float(w14["ctr"])
                            updates.update(
                                {
                                    "d14_evaluated_at": now_ts,
                                    "d14_clicks": c14,
                                    "d14_impressions": int(w14["impressions"]),
                                    "d14_ctr": ctr14,
                                    "d14_position": w14["avg_position"],
                                    "d14_click_delta": c14 - base_clicks,
                                    "d14_ctr_delta": round(ctr14 - base_ctr, 4),
                                    "status": "d14_evaluated",
                                }
                            )
                            d14_evaluated += 1

                if row.get("d28_evaluated_at") is None:
                    d28_end = m_date + timedelta(days=28)
                    d28_start = m_date + timedelta(days=22)
                    if max_gsc >= d28_end:
                        w28 = await uow.analytics.get_page_window_metrics(
                            page_url=str(row["page_url"]),
                            start_date=d28_start,
                            end_date=d28_end,
                        )
                        if int(w28["days_populated"]) >= 5:
                            c28 = int(w28["clicks"])
                            ctr28 = float(w28["ctr"])
                            updates.update(
                                {
                                    "d28_evaluated_at": now_ts,
                                    "d28_clicks": c28,
                                    "d28_impressions": int(w28["impressions"]),
                                    "d28_ctr": ctr28,
                                    "d28_position": w28["avg_position"],
                                    "d28_click_delta": c28 - base_clicks,
                                    "d28_ctr_delta": round(ctr28 - base_ctr, 4),
                                    "status": "completed",
                                }
                            )
                            d28_evaluated += 1

                if updates:
                    await uow.pr_lift.update_fields(lift_id, **updates)

            if baselines_captured or d14_evaluated or d28_evaluated:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="analytics.pr_lift_evaluated",
                    entity_type="seo_pr_lift",
                    entity_id="batch",
                    after={
                        "max_gsc_date": max_gsc.isoformat(),
                        "baselines_captured": baselines_captured,
                        "d14_evaluated": d14_evaluated,
                        "d28_evaluated": d28_evaluated,
                    },
                )
                await uow.outbox.emit(
                    "ws.broadcast",
                    {
                        "type": "pr_lift.evaluated",
                        "payload": {
                            "baselines_captured": baselines_captured,
                            "d14_evaluated": d14_evaluated,
                            "d28_evaluated": d28_evaluated,
                        },
                    },
                )
            await uow.commit()

        return {
            "max_gsc_date": max_gsc.isoformat(),
            "baselines_captured": baselines_captured,
            "d14_evaluated": d14_evaluated,
            "d28_evaluated": d28_evaluated,
        }

    async def list_pr_lift(
        self, *, status: str = "all", limit: int = 100, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.pr_lift.list_filtered(status=status, limit=limit, offset=offset)

    async def get_growth_ceo_metrics(
        self,
        *,
        account_id: int | None = None,
        ga4_property_id: str | None = None,
        gsc_site_url: str | None = None,
    ) -> dict[str, Any]:
        """Return 28d deduplicated MAU, top 5 gaining pages, and top 5 striking-distance URLs."""
        resolved = await self._resolve_sources()
        eff_ga4 = ga4_property_id or resolved.get("ga4_property_id")
        eff_gsc = gsc_site_url or resolved.get("gsc_site_url")
        async with self._uow_factory() as uow:
            mau = await uow.analytics.get_rolling_28d_mau(
                account_id=account_id,
                ga4_property_id=eff_ga4,
            )
            gainers = await uow.analytics.list_top_gaining_pages(
                limit=5,
                account_id=account_id,
                ga4_property_id=eff_ga4,
                gsc_site_url=eff_gsc,
            )
            striking, _ = await uow.analytics.list_page_opportunities(
                filter_mode="striking_distance",
                account_id=account_id,
                ga4_property_id=eff_ga4,
                gsc_site_url=eff_gsc,
                limit=5,
            )
            if not striking:
                striking, _ = await uow.analytics.list_page_opportunities(
                    filter_mode="all",
                    min_impressions=50,
                    account_id=account_id,
                    ga4_property_id=eff_ga4,
                    gsc_site_url=eff_gsc,
                    limit=5,
                )
        return {
            "mau": mau,
            "top_5_gaining_urls": gainers,
            "top_5_striking_distance_urls": striking,
        }
