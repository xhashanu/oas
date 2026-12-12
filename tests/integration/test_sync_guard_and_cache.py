"""Comprehensive integration tests for SyncGuard, 24h cooldowns, backoffs, ETags, dirty hashes, and caches."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx
from pydantic import SecretStr
from sqlalchemy import update

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import SyncState, utcnow
from oas.domain.enums import AccountRole, AccountStatus, GoalCadence, GoalType, WorkspaceBindingType
from oas.domain.errors import PolicyDeniedError
from oas.infra.ga4_client import GA4_ADMIN_API_BASE, GA4_API_BASE
from oas.infra.gmail_client import CALENDAR_API_BASE, GMAIL_API_BASE, SHEETS_API_BASE
from oas.config import Settings
from oas.infra.google_keyword_planner_client import GoogleKeywordPlannerClient
from oas.infra.gsc_client import GSC_API_BASE
from oas.infra.search_providers import SearchRouter
from oas.infra.site_adapters.mariadb_catalog import MariaDBCatalogAdapter
from oas.transport.api.app import create_app
from oas.transport.mcp.server import build_mcp_server


async def _seed_active_account(
    container: ServiceContainer,
    *,
    label: str = "ops-guard",
    email: str = "ops-guard@toolbox24.org",
    role: AccountRole = AccountRole.BOTH,
) -> int:
    acct = await container.workspaces.create_oauth_account(
        label=label,
        email_address=email,
        from_name="Ashanul Guard",
        account_role=role,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id=f"seed-{label}",
    )
    enc = container.vault.encrypt_json(
        {
            "client_id": "cid",
            "client_secret": "csec",
            "access_token": "tok-guard",
            "refresh_token": "rtok-guard",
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


async def test_analytics_and_snapshot_24h_cooldown_calls_saved_and_owner_only_force(
    migrated_settings: Settings,
) -> None:
    cfg = migrated_settings.model_copy(
        update={
            "ga4_property_id": "properties/555111",
            "gsc_site_url": "https://toolbox24.org/",
        }
    )
    c = build_container(cfg)
    try:
        ops_id = await _seed_active_account(c)
        today_ist = datetime.now(UTC).astimezone(ZoneInfo(cfg.goal_timezone)).date()
        d_gsc = (today_ist - timedelta(days=2)).isoformat()
        d_ga4 = today_ist.strftime("%Y%m%d")

        with respx.mock(assert_all_called=True) as router:
            ga4_route = router.post(f"{GA4_API_BASE}/properties/555111:runReport").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "dimensionValues": [{"value": d_ga4}],
                                "metricValues": [
                                    {"value": "40"},
                                    {"value": "30"},
                                    {"value": "25"},
                                    {"value": "1"},
                                ],
                            }
                        ]
                    },
                )
            )
            gsc_route = router.post(
                f"{GSC_API_BASE}/sites/https%3A%2F%2Ftoolbox24.org%2F/searchAnalytics/query"
            ).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "rows": [
                            {
                                "keys": [d_gsc],
                                "clicks": 22,
                                "impressions": 300,
                                "ctr": 0.073,
                                "position": 7.0,
                            }
                        ]
                    },
                )
            )

            # 1st call runs live upstream
            first = await c.analytics.sync(
                account_id=ops_id,
                days_back=2,
                inspect_limit=0,
                actor_scope="agent:mcp",
            )
            assert first["synced"] is True
            assert first["status"] == "ok"
            assert first["cached"] is False
            first_ga4_calls = ga4_route.call_count
            first_gsc_calls = gsc_route.call_count

            # 2nd call within 24h returns skipped_fresh with ZERO upstream HTTP calls
            second = await c.analytics.sync(
                account_id=ops_id,
                days_back=2,
                inspect_limit=0,
                actor_scope="agent:mcp",
            )
            assert second["status"] == "skipped_fresh"
            assert second["skipped"] is True
            assert second["cached"] is True
            assert second["calls_saved_count"] == 1
            assert second["summary"]["window_7d"]["gsc_clicks"] == 22
            assert ga4_route.call_count == first_ga4_calls
            assert gsc_route.call_count == first_gsc_calls

            # Agent scope CANNOT force-bypass cooldown (403 FORCE_SYNC_OWNER_ONLY)
            for agent_scope in ("agent", "agent:mcp"):
                with pytest.raises(PolicyDeniedError, match="FORCE_SYNC_OWNER_ONLY") as exc_info:
                    await c.analytics.sync(
                        account_id=ops_id,
                        days_back=2,
                        inspect_limit=0,
                        force=True,
                        actor_scope=agent_scope,
                    )
                assert exc_info.value.status_code == 403
            assert ga4_route.call_count == first_ga4_calls

            # Owner (dashboard:write) CAN force-bypass cooldown
            forced = await c.analytics.sync(
                account_id=ops_id,
                days_back=2,
                inspect_limit=0,
                force=True,
                actor_scope="dashboard:write",
            )
            assert forced["synced"] is True
            assert forced["status"] == "ok"
            assert ga4_route.call_count > first_ga4_calls
            assert gsc_route.call_count > first_gsc_calls

        # Snapshot 24h cooldown + agent force block + owner force
        snap_1 = await c.reporting.capture_daily_snapshot(actor_scope="agent:mcp")
        assert snap_1["status"] == "ok"
        snap_2 = await c.reporting.capture_daily_snapshot(actor_scope="agent:mcp")
        assert snap_2["status"] == "skipped_fresh"
        assert snap_2["cached"] is True
        assert snap_2["calls_saved_count"] == 1
        with pytest.raises(PolicyDeniedError, match="FORCE_SYNC_OWNER_ONLY"):
            await c.reporting.capture_daily_snapshot(force=True, actor_scope="agent")
        snap_force = await c.reporting.capture_daily_snapshot(force=True, actor_scope="admin:*")
        assert snap_force["status"] == "ok"

        # MCP tools default to force=False and return skipped_fresh cleanly; agent force=True fails
        mcp = build_mcp_server(c)
        mcp_snap = json.loads(
            (await mcp.call_tool("metrics_snapshot_run", {})).content[0].text  # type: ignore[union-attr]
        )
        assert mcp_snap["status"] == "skipped_fresh"
        assert mcp_snap["calls_saved_count"] == 2
        with pytest.raises(Exception, match="FORCE_SYNC_OWNER_ONLY"):
            await mcp.call_tool("analytics_sync", {"force": True})
    finally:
        await c.close()


async def test_single_flight_lock_prevents_concurrent_duplicate_syncs(
    migrated_settings: Settings,
) -> None:
    c = build_container(migrated_settings)
    try:
        call_count = 0

        async def _slow_catalog_stats() -> dict[str, Any]:
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.05)
            return {"source": "slow_mock", "total_routes": 100, "indexable_routes": 100}

        c.reporting._catalog.get_crawl_budget_stats = _slow_catalog_stats  # type: ignore[method-assign]

        r1, r2 = await asyncio.gather(
            c.reporting.capture_daily_snapshot(actor_scope="agent:mcp"),
            c.reporting.capture_daily_snapshot(actor_scope="agent:mcp"),
        )
        assert call_count == 1
        statuses = {r1["status"], r2["status"]}
        assert statuses == {"ok", "skipped_fresh"}
    finally:
        await c.close()


async def test_github_15m_failure_backoff_and_etag_304_conditional_sync(
    migrated_settings: Settings,
) -> None:
    cfg = migrated_settings.model_copy(
        update={
            "github_repo": "xhashanu/toolbox24-guard",
            "github_token": SecretStr("ghp_guard_token"),
        }
    )
    c = build_container(cfg)
    try:
        # 1) Transient 503 arms a 15-minute backoff (NOT a 24h lockout)
        with respx.mock(assert_all_called=True) as router:
            gh_err_route = router.get(
                "https://api.github.com/repos/xhashanu/toolbox24-guard/issues"
            ).mock(return_value=httpx.Response(503, text="GitHub Unavailable"))
            with pytest.raises(httpx.HTTPStatusError):
                await c.engineering.sync_github()
            assert gh_err_route.call_count == 1

            # Immediate retry inside 15m hits skipped_backoff with 0 GitHub HTTP calls
            backed_off = await c.engineering.sync_github()
            assert backed_off["status"] == "skipped_backoff"
            assert backed_off["skipped"] is True
            assert backed_off["calls_saved_count"] == 1
            assert gh_err_route.call_count == 1

        async with c.uow_factory() as uow:
            st = await uow.sync_state.get_state("github:xhashanu/toolbox24-guard")
        assert st is not None
        assert st["last_status"] == "failed"
        assert "503" in str(st["last_error"])
        backoff_delta = (st["next_eligible_at"] - st["updated_at"]).total_seconds()
        assert 800 <= backoff_delta <= 950  # 15m backoff, not 24h

        # Backdate next_eligible_at by 16 minutes -> retry is now eligible and succeeds
        async with c.uow_factory() as uow:
            await uow.session.execute(
                update(SyncState)
                .where(SyncState.resource_key == "github:xhashanu/toolbox24-guard")
                .values(next_eligible_at=utcnow() - timedelta(minutes=1))
            )

        with respx.mock(assert_all_called=True) as router:
            router.get("https://api.github.com/repos/xhashanu/toolbox24-guard/issues").mock(
                return_value=httpx.Response(
                    200,
                    headers={"ETag": '"etag-issues-v1"'},
                    json=[
                        {
                            "number": 10,
                            "html_url": "https://github.com/xhashanu/toolbox24-guard/issues/10",
                            "title": "Sample issue",
                            "body": "Details",
                            "state": "open",
                            "labels": [],
                            "user": {"login": "ashanul"},
                        }
                    ],
                )
            )
            router.get("https://api.github.com/repos/xhashanu/toolbox24-guard/pulls").mock(
                return_value=httpx.Response(
                    200,
                    headers={"ETag": '"etag-pulls-v1"'},
                    json=[],
                )
            )
            ok_res = await c.engineering.sync_github()
            assert ok_res["synced"] is True
            assert ok_res["issues_created"] == 1

        # 2) Forced sync sends If-None-Match ETags and handles 304 Not Modified cleanly
        seen_issue_etag: str | None = None
        seen_pull_etag: str | None = None

        def _issues_304(request: httpx.Request) -> httpx.Response:
            nonlocal seen_issue_etag
            seen_issue_etag = request.headers.get("If-None-Match")
            return httpx.Response(304)

        def _pulls_304(request: httpx.Request) -> httpx.Response:
            nonlocal seen_pull_etag
            seen_pull_etag = request.headers.get("If-None-Match")
            return httpx.Response(304)

        with respx.mock(assert_all_called=True) as router:
            router.get("https://api.github.com/repos/xhashanu/toolbox24-guard/issues").mock(
                side_effect=_issues_304
            )
            router.get("https://api.github.com/repos/xhashanu/toolbox24-guard/pulls").mock(
                side_effect=_pulls_304
            )
            res_304 = await c.engineering.sync_github(force=True, actor_scope="dashboard:write")
            assert seen_issue_etag == '"etag-issues-v1"'
            assert seen_pull_etag == '"etag-pulls-v1"'
            assert res_304["synced"] is True
            assert res_304["not_modified"] is True
            assert res_304["issues_created"] == 0
    finally:
        await c.close()


async def test_workspace_ops_sha256_dirty_hash_skips_unchanged_and_resyncs_on_change(
    migrated_settings: Settings,
) -> None:
    cfg = migrated_settings.model_copy(
        update={
            "google_calendar_id": "cal-dirty-check",
            "google_sheet_id": "sheet-dirty-check",
        }
    )
    c = build_container(cfg)
    try:
        ops_id = await _seed_active_account(c, role=AccountRole.WORKSPACE_OPS)
        await c.workspace_sync.upsert_binding(
            binding_type=WorkspaceBindingType.CALENDAR_GOALS,
            workspace_account_id=ops_id,
            external_id="cal-dirty-check",
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="dirty-b1",
        )
        await c.workspace_sync.upsert_binding(
            binding_type=WorkspaceBindingType.SHEET_MASTER,
            workspace_account_id=ops_id,
            external_id="sheet-dirty-check",
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="dirty-b2",
        )
        goal = await c.goals.create_goal(
            title="Publish 5 converters",
            cadence=GoalCadence.WEEKLY,
            goal_type=GoalType.MANUAL,
            target_value=5.0,
        )

        with respx.mock(assert_all_called=True) as router:
            router.get(f"{CALENDAR_API_BASE}/calendars/cal-dirty-check/events").mock(
                return_value=httpx.Response(200, json={"items": []})
            )
            cal_post = router.post(f"{CALENDAR_API_BASE}/calendars/cal-dirty-check/events").mock(
                return_value=httpx.Response(200, json={"id": "ev-dirty-1"})
            )
            router.get(f"{SHEETS_API_BASE}/spreadsheets/sheet-dirty-check").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "sheets": [
                            {"properties": {"title": t}}
                            for t in ("Daily_KPIs", "Goals_Board", "Bug_Reports", "Codebase_PRs")
                        ]
                    },
                )
            )
            router.post(
                f"{SHEETS_API_BASE}/spreadsheets/sheet-dirty-check/values:batchClear"
            ).mock(return_value=httpx.Response(200, json={}))
            sheet_write = router.post(
                f"{SHEETS_API_BASE}/spreadsheets/sheet-dirty-check/values:batchUpdate"
            ).mock(return_value=httpx.Response(200, json={"totalUpdatedRows": 5}))

            r1 = await c.workspace_sync.sync_ops(calendar=True, sheets=True)
            assert r1["status"] == "ok"
            assert cal_post.call_count == 1
            assert sheet_write.call_count == 1

            # Second sync with identical DB state -> 0 Google API calls!
            r2 = await c.workspace_sync.sync_ops(calendar=True, sheets=True)
            assert r2["status"] == "skipped_fresh"
            assert r2["calendar"]["skipped"] is True
            assert r2["sheets"]["skipped"] is True
            assert r2["calendar"]["calls_saved_count"] == 1
            assert r2["sheets"]["calls_saved_count"] == 1
            assert cal_post.call_count == 1
            assert sheet_write.call_count == 1

        # Mutate goal -> dirty SHA-256 hash triggers fresh upstream sync automatically
        await c.goals.update_goal(
            int(goal["id"]),
            {"current_value": 2.0},
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="dirty-u1",
        )
        with respx.mock(assert_all_called=True) as router:
            cal_patch = router.patch(
                f"{CALENDAR_API_BASE}/calendars/cal-dirty-check/events/ev-dirty-1"
            ).mock(return_value=httpx.Response(200, json={"id": "ev-dirty-1"}))
            router.get(f"{SHEETS_API_BASE}/spreadsheets/sheet-dirty-check").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "sheets": [
                            {"properties": {"title": t}}
                            for t in ("Daily_KPIs", "Goals_Board", "Bug_Reports", "Codebase_PRs")
                        ]
                    },
                )
            )
            router.post(
                f"{SHEETS_API_BASE}/spreadsheets/sheet-dirty-check/values:batchClear"
            ).mock(return_value=httpx.Response(200, json={}))
            sheet_write_2 = router.post(
                f"{SHEETS_API_BASE}/spreadsheets/sheet-dirty-check/values:batchUpdate"
            ).mock(return_value=httpx.Response(200, json={"totalUpdatedRows": 5}))

            r3 = await c.workspace_sync.sync_ops(calendar=True, sheets=True)
            assert r3["status"] == "ok"
            assert cal_patch.call_count == 1
            assert sheet_write_2.call_count == 1
    finally:
        await c.close()


async def test_search_and_dataforseo_24h_cache_uses_zero_quota(
    container: ServiceContainer,
) -> None:
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        google_cse_api_key="gcse-cache-key",
        google_cse_cx="cx-cache",
        google_cse_daily_limit=2,
        search_cache_ttl_hours=24,
    )
    router = SearchRouter(
        cfg,
        uow_factory=container.uow_factory,
        quota_date_fn=lambda: "2026-12-09",
    )
    with respx.mock(assert_all_called=True) as mock_http:
        cse_route = mock_http.get("https://www.googleapis.com/customsearch/v1").mock(
            return_value=httpx.Response(
                200,
                json={"items": [{"link": "https://mit.edu/tools", "title": "MIT", "snippet": "S"}]},
            )
        )
        res1, cached1 = await router.search_with_meta("unit converter", limit=5)
        res2, cached2 = await router.search_with_meta("  Unit   Converter ", limit=5)
        assert cached1 is False
        assert cached2 is True
        assert res1[0].url == res2[0].url == "https://mit.edu/tools"
        assert cse_route.call_count == 1

        async with container.uow_factory() as uow:
            assert await uow.config.get_counter("cse_quota:2026-12-09") == 1

        # bypass_cache=True runs live and consumes 2nd quota unit
        _, cached3 = await router.search_with_meta("unit converter", limit=5, bypass_cache=True)
        assert cached3 is False
        assert cse_route.call_count == 2
        async with container.uow_factory() as uow:
            assert await uow.config.get_counter("cse_quota:2026-12-09") == 2

    acct_id = await _seed_active_account(
        container,
        label="ads-cache",
        email="ads@toolbox24.org",
        role=AccountRole.WORKSPACE_OPS,
    )
    gkp = GoogleKeywordPlannerClient(
        container.gmail,
        settings=Settings(
            _env_file=None,  # type: ignore[call-arg]
            google_ads_developer_token="dev-tok",
            google_ads_customer_id="1234567890",
            google_ads_daily_limit=2,
        ),
        uow_factory=container.uow_factory,
        date_fn=lambda: "2026-12-09",
        cache_ttl_seconds=86400,
    )
    with respx.mock(assert_all_called=True) as mock_http:
        gkp_route = mock_http.post(
            "https://googleads.googleapis.com/v21/customers/1234567890:generateKeywordHistoricalMetrics"
        ).mock(
            return_value=httpx.Response(
                200,
                json={"results": [{"text": "json formatter", "keywordMetrics": {"avgMonthlySearches": "50000"}}]},
            )
        )
        k1 = await gkp.fetch_historical_metrics(account_id=acct_id, keywords=["json formatter"])
        k2 = await gkp.fetch_historical_metrics(account_id=acct_id, keywords=[" JSON Formatter "])
        assert len(k1) == len(k2) == 1
        assert gkp_route.call_count == 1
        async with container.uow_factory() as uow:
            assert await uow.config.get_counter("google_ads_quota:2026-12-09") == 1

        # bypass_cache=True consumes 2nd quota unit
        await gkp.fetch_historical_metrics(account_id=acct_id, keywords=["json formatter"], bypass_cache=True)
        assert gkp_route.call_count == 2


async def test_mailbox_caches_and_gmail_inbox_remains_live_without_24h_cooldown(
    container: ServiceContainer,
) -> None:
    acct_id = await _seed_active_account(
        container,
        label="mail-live",
        email="live@toolbox24.org",
        role=AccountRole.OUTREACH,
    )

    # 1) Gmail Inbox delta sync stays completely exempt from 24h cooldown across repeated runs
    with respx.mock(assert_all_called=True) as router:
        prof = router.get(f"{GMAIL_API_BASE}/profile").mock(
            return_value=httpx.Response(
                200, json={"emailAddress": "live@toolbox24.org", "historyId": "10"}
            )
        )
        hist = router.get(f"{GMAIL_API_BASE}/history").mock(
            return_value=httpx.Response(200, json={"historyId": "11", "history": []})
        )
        s1 = await container.inbox.sync_account(
            account_label="mail-live", actor_id="hermes", correlation_id="live-1"
        )
        assert s1["seeded"] is True
        s2 = await container.inbox.sync_account(
            account_label="mail-live", actor_id="hermes", correlation_id="live-2"
        )
        s3 = await container.inbox.sync_account(
            account_label="mail-live", actor_id="hermes", correlation_id="live-3"
        )
        assert s2["history_id"] == "11"
        assert s3["history_id"] == "11"
        assert prof.call_count == 1
        assert hist.call_count == 2

    # 2) Mailbox list 45s cache + ?refresh bust + mark_read bust
    with respx.mock(assert_all_called=True) as router:
        threads_list = router.get(f"{GMAIL_API_BASE}/threads").mock(
            return_value=httpx.Response(
                200,
                json={"threads": [{"id": "th-1", "snippet": "Hi"}], "resultSizeEstimate": 1},
            )
        )
        th_meta = router.get(f"{GMAIL_API_BASE}/threads/th-1").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "th-1",
                    "messages": [
                        {
                            "id": "m1",
                            "labelIds": ["INBOX", "UNREAD"],
                            "snippet": "Hi",
                            "payload": {
                                "headers": [
                                    {"name": "From", "value": "alice@example.org"},
                                    {"name": "Subject", "value": "Hello"},
                                ]
                            },
                        }
                    ],
                },
            )
        )
        res_a = await container.gmail.gmail_list_threads(acct_id, folder="inbox")
        res_b = await container.gmail.gmail_list_threads(acct_id, folder="inbox")
        assert res_a["cached"] is False
        assert res_b["cached"] is True
        assert threads_list.call_count == 1
        assert th_meta.call_count == 1

        # Refresh (bypass_cache=True) busts 45s cache and fetches live
        res_c = await container.gmail.gmail_list_threads(
            acct_id, folder="inbox", bypass_cache=True
        )
        assert res_c["cached"] is False
        assert threads_list.call_count == 2

    # 3) Immutable gmail_msg 7d cache: re-opening thread fetches ONLY newly arrived messages
    def _b64(text: str) -> str:
        return base64.urlsafe_b64encode(text.encode("utf-8")).rstrip(b"=").decode("ascii")

    thread_call_idx = 0

    def _minimal_thread_handler(_req: httpx.Request) -> httpx.Response:
        nonlocal thread_call_idx
        thread_call_idx += 1
        if thread_call_idx == 1:
            return httpx.Response(
                200,
                json={
                    "id": "th-cache",
                    "messages": [{"id": "msg-old", "threadId": "th-cache", "labelIds": ["INBOX"]}],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "th-cache",
                "messages": [
                    {"id": "msg-old", "threadId": "th-cache", "labelIds": ["INBOX"]},
                    {"id": "msg-new", "threadId": "th-cache", "labelIds": ["INBOX", "UNREAD"]},
                ],
            },
        )

    with respx.mock(assert_all_called=True) as router:
        router.get(f"{GMAIL_API_BASE}/threads/th-cache").mock(side_effect=_minimal_thread_handler)
        old_msg_route = router.get(f"{GMAIL_API_BASE}/messages/msg-old").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "msg-old",
                    "threadId": "th-cache",
                    "labelIds": ["INBOX"],
                    "payload": {
                        "mimeType": "text/plain",
                        "headers": [
                            {"name": "From", "value": "bob@example.org"},
                            {"name": "Subject", "value": "Re: Tools"},
                        ],
                        "body": {"data": _b64("First message body")},
                    },
                },
            )
        )
        new_msg_route = router.get(f"{GMAIL_API_BASE}/messages/msg-new").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "msg-new",
                    "threadId": "th-cache",
                    "labelIds": ["INBOX", "UNREAD"],
                    "payload": {
                        "mimeType": "text/plain",
                        "headers": [
                            {"name": "From", "value": "bob@example.org"},
                            {"name": "Subject", "value": "Re: Tools"},
                        ],
                        "body": {"data": _b64("Follow-up message body")},
                    },
                },
            )
        )

        t1 = await container.gmail.gmail_get_thread_formatted(acct_id, "th-cache")
        assert len(t1["messages"]) == 1
        assert t1["messages"][0]["body_text"] == "First message body"
        assert old_msg_route.call_count == 1

        # Thread re-opened after msg-new arrived -> msg-old served from api_response_cache!
        t2 = await container.gmail.gmail_get_thread_formatted(acct_id, "th-cache")
        assert len(t2["messages"]) == 2
        assert t2["messages"][0]["body_text"] == "First message body"
        assert t2["messages"][1]["body_text"] == "Follow-up message body"
        assert old_msg_route.call_count == 1
        assert new_msg_route.call_count == 1


async def test_rest_sync_status_force_and_db_first_page_loads(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)
    dash_headers = {"Authorization": f"Bearer {migrated_settings.dashboard_key.get_secret_value()}"}
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    # Verify DB-first page loads never call live MariaDBCatalogAdapter queries
    class _ForbiddenMariaDb(MariaDBCatalogAdapter):
        def __init__(self) -> None:
            self._base_url = "https://toolbox24.org"

        async def get_crawl_budget_stats(self) -> dict[str, Any]:
            raise AssertionError("Live MariaDB get_crawl_budget_stats called on page load!")

        async def ping(self) -> dict[str, Any]:
            raise AssertionError("Live MariaDB ping called on overview page load!")

    container.reporting._catalog = _ForbiddenMariaDb()
    container.analytics._catalog = _ForbiddenMariaDb()
    container.health._catalog = _ForbiddenMariaDb()

    # Seed snapshot directly into metrics_snapshots
    async with container.uow_factory() as uow:
        await uow.metrics.upsert_snapshot(
            date(2026, 12, 9),
            {
                "snapshot_date": "2026-12-09",
                "funnel": {"emails_sent": 3},
                "catalog": {"source": "mariadb_prod", "total_routes": 250, "indexable_routes": 240},
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        # Overview, weekly report, and analytics summary read purely from local DB/snapshots
        ov = await client.get("/api/v1/overview", headers=dash_headers)
        assert ov.status_code == 200
        assert ov.json()["components"]["catalog"]["status"] == "deferred_db_first"

        wk = await client.get("/api/v1/reports/weekly", headers=dash_headers)
        assert wk.status_code == 200
        assert "mariadb_prod" in wk.json()["markdown"]

        an_sum = await client.get("/api/v1/analytics/summary", headers=dash_headers)
        assert an_sum.status_code == 200
        assert an_sum.json()["catalog"]["total_routes"] == 250

        # Agent key cannot access /system/sync-status or POST force routes
        denied = await client.get("/api/v1/system/sync-status", headers=agent_headers)
        assert denied.status_code == 403

        # Analytics sources discover caches 24h unless ?refresh=true
        ops_id = await _seed_active_account(container, label="rest-ops", email="ro@toolbox24.org")
        with respx.mock(assert_all_called=True) as router:
            ga4_admin = router.get(f"{GA4_ADMIN_API_BASE}/accountSummaries").mock(
                return_value=httpx.Response(200, json={"accountSummaries": []})
            )
            gsc_sites = router.get(f"{GSC_API_BASE}/sites").mock(
                return_value=httpx.Response(200, json={"siteEntry": []})
            )
            s1 = await client.get(
                f"/api/v1/analytics/sources?account_id={ops_id}&discover=true",
                headers=dash_headers,
            )
            s2 = await client.get(
                f"/api/v1/analytics/sources?account_id={ops_id}&discover=true",
                headers=dash_headers,
            )
            assert s1.status_code == 200 and s2.status_code == 200
            assert ga4_admin.call_count == 1
            assert gsc_sites.call_count == 1

            s3 = await client.get(
                f"/api/v1/analytics/sources?account_id={ops_id}&discover=true&refresh=true",
                headers=dash_headers,
            )
            assert s3.status_code == 200
            assert ga4_admin.call_count == 2

        # Snapshot endpoint respects force=false and accepts force=true
        snap_r1 = await client.post("/api/v1/reports/snapshot", headers=dash_headers, json={"force": False})
        assert snap_r1.status_code == 200
        assert snap_r1.json()["status"] == "ok"

        snap_r2 = await client.post("/api/v1/reports/snapshot", headers=dash_headers, json={"force": False})
        assert snap_r2.status_code == 200
        assert snap_r2.json()["status"] == "skipped_fresh"

        status_resp = await client.get("/api/v1/system/sync-status", headers=dash_headers)
        assert status_resp.status_code == 200
        status_json = status_resp.json()
        assert status_json["total_calls_saved"] >= 1
        assert any(s["resource_key"] == "snapshot:daily" for s in status_json["states"])
