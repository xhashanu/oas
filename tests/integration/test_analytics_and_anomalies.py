"""Integration tests for GA4 + GSC ingestion, URL inspection quotas, and lag-safe WoW anomalies."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import utcnow
from oas.domain.enums import AccountRole, AccountStatus, BugSource
from oas.domain.errors import PolicyDeniedError
from oas.infra.ga4_client import GA4_ADMIN_API_BASE, GA4_API_BASE
from oas.infra.gsc_client import GSC_API_BASE, GSC_INSPECT_URL


async def _seed_ops_account(
    container: ServiceContainer, *, role: AccountRole = AccountRole.WORKSPACE_OPS
) -> int:
    acct = await container.workspaces.create_oauth_account(
        label=f"ops-{role.value}",
        email_address=f"{role.value}@toolbox24.org",
        from_name="Ashanul Ops",
        account_role=role,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="test-seed-ops",
    )
    enc = container.vault.encrypt_json(
        {
            "client_id": "cid",
            "client_secret": "csec",
            "access_token": "tok-ops",
            "refresh_token": "rtok-ops",
        }
    )
    async with container.uow_factory() as uow:
        await uow.workspaces.update_fields(
            int(acct["id"]),
            encrypted_creds=enc,
            token_expires_at=utcnow() + timedelta(hours=1),
            status=AccountStatus.ACTIVE.value,
        )
    return int(acct["id"])


async def test_ga4_query_strip_aggregation_two_query_gsc_and_url_inspection_quota(
    migrated_settings: Settings,
) -> None:
    cfg = migrated_settings.model_copy(
        update={
            "ga4_property_id": "properties/987654",
            "gsc_site_url": "https://toolbox24.org/",
            "gsc_inspect_daily_limit": 1,
        }
    )
    c = build_container(cfg)
    try:
        outreach_id = await _seed_ops_account(c, role=AccountRole.OUTREACH)
        ops_id = await _seed_ops_account(c, role=AccountRole.WORKSPACE_OPS)

        # Outreach-only slot must be rejected from analytics sync
        with pytest.raises(PolicyDeniedError, match="ACCOUNT_ROLE_FORBIDDEN"):
            await c.analytics.sync(account_id=outreach_id)

        today_ist = datetime.now(UTC).astimezone(ZoneInfo(cfg.goal_timezone)).date()
        d_end = today_ist - timedelta(days=2)  # days_back=2 => single exact date window for concise mock
        d_iso = d_end.isoformat()
        d_ga4 = d_end.strftime("%Y%m%d")

        def _ga4_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            dims = [d["name"] for d in body.get("dimensions", [])]
            if dims == ["date"]:
                return httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "dimensionValues": [{"value": d_ga4}],
                                "metricValues": [
                                    {"value": "50"},
                                    {"value": "40"},
                                    {"value": "35"},
                                    {"value": "2"},
                                ],
                            }
                        ]
                    },
                )
            # Landing page report MUST request both date and landingPagePlusQueryString
            assert dims == ["date", "landingPagePlusQueryString"]
            return httpx.Response(
                200,
                json={
                    "rows": [
                        {
                            "dimensionValues": [
                                {"value": d_ga4},
                                {"value": "/json-formatter?utm_source=twitter"},
                            ],
                            "metricValues": [
                                {"value": "10"},
                                {"value": "0.80"},
                                {"value": "60.0"},
                            ],
                        },
                        {
                            "dimensionValues": [
                                {"value": d_ga4},
                                {"value": "/json-formatter/?ref=hn#top"},
                            ],
                            "metricValues": [
                                {"value": "30"},
                                {"value": "0.40"},
                                {"value": "45.0"},
                            ],
                        },
                    ]
                },
            )

        def _gsc_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            dims = body.get("dimensions", [])
            if dims == ["date"]:
                return httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "keys": [d_iso],
                                "clicks": 120,
                                "impressions": 1000,
                                "ctr": 0.12,
                                "position": 6.5,
                            }
                        ]
                    },
                )
            if dims == ["page"]:
                # Exact untruncated page totals (120 clicks, 1000 impressions)
                return httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "keys": ["https://toolbox24.org/json-formatter"],
                                "clicks": 120,
                                "impressions": 1000,
                                "ctr": 0.12,
                                "position": 6.5,
                            },
                            {
                                "keys": ["https://toolbox24.org/base64-decode"],
                                "clicks": 5,
                                "impressions": 400,
                                "ctr": 0.0125,
                                "position": 11.2,
                            },
                        ]
                    },
                )
            # page+query has anonymized long-tail stripped by Google (only 40 clicks shown),
            # and must ONLY populate top_query without overwriting exact page clicks=120!
            assert dims == ["page", "query"]
            return httpx.Response(
                200,
                json={
                    "rows": [
                        {
                            "keys": ["https://toolbox24.org/json-formatter", "json formatter"],
                            "clicks": 35,
                            "impressions": 500,
                            "ctr": 0.07,
                            "position": 6.0,
                        },
                        {
                            "keys": ["https://toolbox24.org/json-formatter", "format json online"],
                            "clicks": 5,
                            "impressions": 100,
                            "ctr": 0.05,
                            "position": 8.0,
                        },
                    ]
                },
            )

        with respx.mock(assert_all_called=True) as router:
            router.post(f"{GA4_API_BASE}/properties/987654:runReport").mock(
                side_effect=_ga4_handler
            )
            router.post(
                f"{GSC_API_BASE}/sites/https%3A%2F%2Ftoolbox24.org%2F/searchAnalytics/query"
            ).mock(side_effect=_gsc_handler)
            # Daily inspect quota limit=1: only 1st URL gets inspected, 2nd stops cleanly!
            inspect_route = router.post(GSC_INSPECT_URL).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "inspectionResult": {
                            "indexStatusResult": {
                                "verdict": "PASS",
                                "coverageState": "Submitted and indexed",
                            }
                        }
                    },
                )
            )

            res = await c.analytics.sync(
                account_id=ops_id,
                days_back=2,
                inspect_limit=2,
                inspect_urls=[
                    "https://toolbox24.org/json-formatter",
                    "https://toolbox24.org/base64-decode",
                ],
            )
            assert inspect_route.call_count == 1
            assert res["synced"] is True
            assert res["gsc"]["inspected_urls"] == 1
            assert "daily quota reached" in (res["gsc"]["inspect_stopped_reason"] or "")

        # Verify joined page metrics: exact GSC totals (120 clicks, top_query='json formatter')
        # AND GA4 query-strip aggregation (40 sessions, weighted engagement = 0.50)
        opps, total = await c.analytics.list_opportunities(filter_mode="all", min_impressions=0)
        assert total == 2
        jf = next(p for p in opps if p["page_url"] == "https://toolbox24.org/json-formatter")
        assert jf["gsc_clicks"] == 120
        assert jf["gsc_impressions"] == 1000
        assert jf["top_query"] == "json formatter"
        assert jf["ga4_sessions"] == 40
        assert jf["ga4_engagement_rate"] == 0.5
        assert jf["index_verdict"] == "PASS"

        # Striking-distance + Low-CTR filter catches base64-decode (pos 11.2, ctr 0.0125, imp 400)
        low_ctr, _ = await c.analytics.list_opportunities(
            filter_mode="low_ctr", min_impressions=300, max_ctr=0.025
        )
        assert [p["page_url"] for p in low_ctr] == ["https://toolbox24.org/base64-decode"]
    finally:
        await c.close()


async def test_max_gsc_date_anchored_click_drop_and_index_regression_anomalies(
    container: ServiceContainer,
) -> None:
    # Seed data anchored at a lagged max_gsc_date (e.g. 3 days before today)
    max_gsc = date(2026, 12, 4)

    # 1) With only 3 populated days in curr window (<5 days), click drop MUST NOT trigger false alerts
    async with container.uow_factory() as uow:
        for offset in range(7, 14):
            d = max_gsc - timedelta(days=offset)
            await uow.analytics.upsert_daily_metric(
                metric_date=d, source="gsc", clicks=50, impressions=500, ctr=0.1, avg_position=5.0
            )
            await uow.analytics.upsert_page_metrics_batch(
                [
                    {
                        "metric_date": d,
                        "page_url": "https://toolbox24.org/uuid-generator",
                        "gsc_clicks": 10,
                        "gsc_impressions": 100,
                        "gsc_ctr": 0.1,
                        "gsc_position": 5.0,
                    }
                ],
                source="gsc",
            )
        for offset in range(0, 3):
            d = max_gsc - timedelta(days=offset)
            await uow.analytics.upsert_daily_metric(
                metric_date=d, source="gsc", clicks=5, impressions=100, ctr=0.05, avg_position=9.0
            )
        candidates_partial = await uow.analytics.detect_click_drop_candidates(
            min_prev_clicks=10, drop_threshold=0.30, min_days_per_window=5
        )
        assert candidates_partial == []

        # 2) Populate remaining days in current window (total 7 days in both windows):
        # prev 7d clicks = 70, curr 7d clicks = 14 (-80% drop!)
        for offset in range(0, 7):
            d = max_gsc - timedelta(days=offset)
            await uow.analytics.upsert_daily_metric(
                metric_date=d, source="gsc", clicks=10, impressions=200, ctr=0.05, avg_position=8.0
            )
            await uow.analytics.upsert_page_metrics_batch(
                [
                    {
                        "metric_date": d,
                        "page_url": "https://toolbox24.org/uuid-generator",
                        "gsc_clicks": 2,
                        "gsc_impressions": 40,
                        "gsc_ctr": 0.05,
                        "gsc_position": 8.0,
                    }
                ],
                source="gsc",
            )

        # Also seed prior PASS inspection so a PASS -> FAIL flip triggers an anomaly
        await uow.analytics.save_page_inspection(
            page_url="https://toolbox24.org/broken-tool",
            target_date=max_gsc - timedelta(days=1),
            index_verdict="PASS",
            coverage_state="Submitted and indexed",
        )

    # Run sync with empty GSC/GA4 API return (just triggers inspection flip + anomaly detection)
    cfg = container.settings.model_copy(
        update={"gsc_site_url": "https://toolbox24.org/", "gsc_inspect_daily_limit": 50}
    )
    c2 = build_container(cfg)
    try:
        ops_id = await _seed_ops_account(c2, role=AccountRole.WORKSPACE_OPS)
        with respx.mock(assert_all_called=True) as router:
            router.post(
                f"{GSC_API_BASE}/sites/https%3A%2F%2Ftoolbox24.org%2F/searchAnalytics/query"
            ).mock(return_value=httpx.Response(200, json={"rows": []}))
            router.post(GSC_INSPECT_URL).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "inspectionResult": {
                            "indexStatusResult": {
                                "verdict": "FAIL",
                                "coverageState": "Crawled - currently not indexed",
                            }
                        }
                    },
                )
            )
            sync_res = await c2.analytics.sync(
                account_id=ops_id,
                days_back=2,
                inspect_limit=1,
                inspect_urls=["https://toolbox24.org/broken-tool"],
            )
            assert len(sync_res["anomalies_created"]) == 2

            # Re-running must deduplicate open gsc_anomaly bugs for the same URLs
            # (with empty URL inspect list so only click drop re-checks)
            router.post(
                f"{GSC_API_BASE}/sites/https%3A%2F%2Ftoolbox24.org%2F/searchAnalytics/query"
            ).mock(return_value=httpx.Response(200, json={"rows": []}))
            sync_res_2 = await c2.analytics.sync(
                account_id=ops_id,
                days_back=2,
                inspect_limit=0,
                force=True,
                actor_scope="dashboard:write",
            )
            assert len(sync_res_2["anomalies_created"]) == 0

        bugs, _ = await c2.engineering.list_bugs(source=BugSource.GSC_ANOMALY.value)
        assert len(bugs) == 2
        urls = {b["affected_url"] for b in bugs}
        assert urls == {
            "https://toolbox24.org/uuid-generator",
            "https://toolbox24.org/broken-tool",
        }
    finally:
        await c2.close()


async def test_sync_all_in_account_and_scoped_display_filters(
    migrated_settings: Settings,
) -> None:
    c = build_container(migrated_settings)
    try:
        ops_id = await _seed_ops_account(c, role=AccountRole.BOTH)
        today_ist = datetime.now(UTC).astimezone(ZoneInfo(migrated_settings.goal_timezone)).date()
        d_gsc = (today_ist - timedelta(days=2)).isoformat()
        d_ga4 = today_ist.strftime("%Y%m%d")

        def _make_ga4_handler(sess_count: int, path_prefix: str):
            def _handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                dims = [d["name"] for d in body.get("dimensions", [])]
                if dims == ["date"]:
                    return httpx.Response(
                        200,
                        json={
                            "rows": [
                                {
                                    "dimensionValues": [{"value": d_ga4}],
                                    "metricValues": [
                                        {"value": str(sess_count)},
                                        {"value": str(sess_count - 2)},
                                        {"value": str(sess_count - 5)},
                                        {"value": "1"},
                                    ],
                                }
                            ]
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "dimensionValues": [
                                    {"value": d_ga4},
                                    {"value": f"{path_prefix}/tool"},
                                ],
                                "metricValues": [
                                    {"value": str(sess_count)},
                                    {"value": "0.75"},
                                    {"value": "45.0"},
                                ],
                            }
                        ]
                    },
                )

            return _handler

        def _make_gsc_handler(clicks: int, site_base: str):
            def _handler(request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                dims = body.get("dimensions", [])
                if dims == ["date"]:
                    return httpx.Response(
                        200,
                        json={
                            "rows": [
                                {
                                    "keys": [d_gsc],
                                    "clicks": clicks,
                                    "impressions": clicks * 10,
                                    "ctr": 0.1,
                                    "position": 5.0,
                                }
                            ]
                        },
                    )
                if dims == ["page"]:
                    return httpx.Response(
                        200,
                        json={
                            "rows": [
                                {
                                    "keys": [f"{site_base}/tool"],
                                    "clicks": clicks,
                                    "impressions": clicks * 10,
                                    "ctr": 0.1,
                                    "position": 5.0,
                                }
                            ]
                        },
                    )
                return httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "keys": [f"{site_base}/tool", f"{site_base} query"],
                                "clicks": clicks,
                                "impressions": clicks * 10,
                                "ctr": 0.1,
                                "position": 5.0,
                            }
                        ]
                    },
                )

            return _handler

        with respx.mock(assert_all_called=True) as router:
            router.get(f"{GA4_ADMIN_API_BASE}/accountSummaries").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "accountSummaries": [
                            {
                                "displayName": "Org",
                                "propertySummaries": [
                                    {"property": "properties/111", "displayName": "Site A GA4"},
                                    {"property": "properties/222", "displayName": "Site B GA4"},
                                ],
                            }
                        ]
                    },
                )
            )
            router.get(f"{GSC_API_BASE}/sites").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "siteEntry": [
                            {"siteUrl": "https://site-a.org/", "permissionLevel": "siteOwner"},
                            {"siteUrl": "https://site-b.org/", "permissionLevel": "siteOwner"},
                        ]
                    },
                )
            )
            router.post(f"{GA4_API_BASE}/properties/111:runReport").mock(
                side_effect=_make_ga4_handler(20, "/a")
            )
            router.post(f"{GA4_API_BASE}/properties/222:runReport").mock(
                side_effect=_make_ga4_handler(80, "/b")
            )
            router.post(
                f"{GSC_API_BASE}/sites/https%3A%2F%2Fsite-a.org%2F/searchAnalytics/query"
            ).mock(side_effect=_make_gsc_handler(15, "https://site-a.org"))
            router.post(
                f"{GSC_API_BASE}/sites/https%3A%2F%2Fsite-b.org%2F/searchAnalytics/query"
            ).mock(side_effect=_make_gsc_handler(65, "https://site-b.org"))

            sync_res = await c.analytics.sync(
                account_id=ops_id,
                sync_all_in_account=True,
                days_back=2,
                inspect_limit=0,
            )
            assert sync_res["synced"] is True
            assert sync_res["gsc"]["sites_count"] == 2
            assert sync_res["ga4"]["properties_count"] == 2

        # Combined summary sees all (15 + 65 = 80 clicks, 18 + 78 = 96 engaged) and lists synced_scopes
        all_sum = await c.analytics.get_summary(days=28)
        assert all_sum["synced_scopes"]["ga4_properties"] == ["111", "222"]
        assert all_sum["synced_scopes"]["gsc_sites"] == [
            "https://site-a.org/",
            "https://site-b.org/",
        ]
        assert all_sum["window_7d"]["gsc_clicks"] == 80
        assert all_sum["window_7d"]["ga4_sessions"] == 100

        # Filtering specifically for Site A vs Site B isolates both metrics and page opportunities
        site_a_sum = await c.analytics.get_summary(
            account_id=ops_id,
            ga4_property_id="111",
            gsc_site_url="https://site-a.org/",
        )
        assert site_a_sum["window_7d"]["gsc_clicks"] == 15
        assert site_a_sum["window_7d"]["ga4_sessions"] == 20

        site_b_sum = await c.analytics.get_summary(
            account_id=ops_id,
            ga4_property_id="222",
            gsc_site_url="https://site-b.org/",
        )
        assert site_b_sum["window_7d"]["gsc_clicks"] == 65
        assert site_b_sum["window_7d"]["ga4_sessions"] == 80

        pages_a, total_a = await c.analytics.list_opportunities(
            min_impressions=0,
            ga4_property_id="111",
            gsc_site_url="https://site-a.org/",
        )
        assert total_a == 2  # /a/tool + https://site-a.org/tool
        assert all("site-b" not in p["page_url"] for p in pages_a)
    finally:
        await c.close()


async def test_ga4_403_does_not_crash_gsc_sync_and_surfaces_error(
    migrated_settings: Settings,
) -> None:
    """When GA4 runReport returns 403 Forbidden, GSC sync still succeeds and GA4 error is reported."""
    c = build_container(migrated_settings)
    try:
        ops_id = await _seed_ops_account(c, role=AccountRole.BOTH)
        with respx.mock(assert_all_called=False) as router:
            router.post(
                f"{GSC_API_BASE}/sites/sc-domain%3Atoolbox24.org/searchAnalytics/query"
            ).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "keys": ["2026-12-08"],
                                "clicks": 42,
                                "impressions": 500,
                                "ctr": 0.084,
                                "position": 6.2,
                            }
                        ]
                    },
                )
            )
            router.post("https://analyticsdata.googleapis.com/v1beta/properties/559416271:runReport").mock(
                return_value=httpx.Response(
                    403,
                    json={
                        "error": {
                            "code": 403,
                            "message": "Google Analytics Data API has not been used in project 12345 or it is disabled.",
                            "status": "PERMISSION_DENIED",
                        }
                    },
                )
            )

            sync_res = await c.analytics.sync(
                account_id=ops_id,
                ga4_property_id="559416271",
                gsc_site_url="sc-domain:toolbox24.org",
                days_back=2,
                inspect_limit=0,
                force=True,
                actor_scope="dashboard:write",
            )
            assert sync_res["synced"] is True
            assert sync_res["gsc"]["skipped"] is False
            assert sync_res["gsc"]["daily_rows"] == 1
            assert sync_res["ga4"]["skipped"] is True
            assert sync_res["ga4"]["status_code"] == 403
            assert "Google Analytics Data API has not been used" in sync_res["ga4"]["error"]
    finally:
        await c.close()
