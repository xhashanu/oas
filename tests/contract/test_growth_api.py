"""Contract tests for Growth OS REST API routes, RBAC enforcement, and route precedence."""

from __future__ import annotations

from datetime import timedelta

import httpx
import respx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.db.models import utcnow
from oas.domain.enums import AccountRole, AccountStatus
from oas.infra.ga4_client import GA4_ADMIN_API_BASE
from oas.infra.gmail_client import CALENDAR_API_BASE, DRIVE_API_BASE, SHEETS_API_BASE
from oas.infra.gsc_client import GSC_API_BASE
from oas.transport.api.app import create_app


async def test_growth_os_rest_endpoints_rbac_and_sync_route_precedence(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}
    dash_headers = {"Authorization": f"Bearer {migrated_settings.dashboard_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        # Agent key cannot read or mutate dashboard Growth OS REST routes (uses MCP :8765)
        for method, path in (
            ("GET", "/api/v1/analytics/summary"),
            ("GET", "/api/v1/goals"),
            ("GET", "/api/v1/bugs"),
            ("GET", "/api/v1/prs"),
            ("GET", "/api/v1/workspaces/sync/status"),
        ):
            r_denied = await client.request(method, path, headers=agent_headers)
            assert r_denied.status_code == 403

        # /workspaces/sync/status must match before /workspaces/{account_id:int} (no 422!)
        sync_status = await client.get("/api/v1/workspaces/sync/status", headers=dash_headers)
        assert sync_status.status_code == 200
        assert sync_status.json()["bindings"] == []

        # Analytics summary & intel status
        sum_resp = await client.get("/api/v1/analytics/summary?days=28", headers=dash_headers)
        assert sum_resp.status_code == 200
        assert sum_resp.json()["seo_intel"]["configured"] is False

        intel_resp = await client.get("/api/v1/analytics/intel/status", headers=dash_headers)
        assert intel_resp.status_code == 200
        assert "Optional" in intel_resp.json()["status_label"]

        # Goals CRUD + evaluate
        g_create = await client.post(
            "/api/v1/goals",
            headers=dash_headers,
            json={
                "title": "Send 10 outreach emails",
                "cadence": "daily",
                "goal_type": "automated_metric",
                "metric_key": "outreach.sent_24h",
                "target_value": 10,
                "unit": "emails",
                "is_recurring": True,
            },
        )
        assert g_create.status_code == 200
        gid = int(g_create.json()["id"])

        g_eval = await client.post("/api/v1/goals/evaluate", headers=dash_headers, json={})
        assert g_eval.status_code == 200
        assert g_eval.json()["evaluated"] >= 1

        g_del = await client.delete(f"/api/v1/goals/{gid}", headers=dash_headers)
        assert g_del.status_code == 200
        assert g_del.json()["deleted"] is True

        # Bugs & PRs endpoints
        b_create = await client.post(
            "/api/v1/bugs",
            headers=dash_headers,
            json={
                "title": "Fix slow CSS minifier",
                "description": "Large inputs stall UI thread",
                "severity": "high",
                "affected_url": "https://toolbox24.org/css-minifier",
            },
        )
        assert b_create.status_code == 200
        bid = int(b_create.json()["id"])

        b_link = await client.post(
            f"/api/v1/bugs/{bid}/link-goal",
            headers=dash_headers,
            json={"cadence": "weekly"},
        )
        assert b_link.status_code == 200
        assert b_link.json()["linked_entity_type"] == "bug_report"

        prs_resp = await client.get("/api/v1/prs", headers=dash_headers)
        assert prs_resp.status_code == 200
        assert prs_resp.json()["prs"] == []

        # New Auto-Fix & GitHub Bridge endpoints enforce RBAC and dispatch cleanly
        for autofix_path in (
            "/api/v1/bugs/push-github-batch",
            f"/api/v1/bugs/{bid}/push-github",
            f"/api/v1/bugs/{bid}/trigger-autofix",
        ):
            r_agent = await client.post(autofix_path, headers=agent_headers, json={})
            assert r_agent.status_code == 403

        container.engineering._github._repo = "xhashanu/toolbox24-test"
        container.engineering._github._token = "ghp_contract_token"
        with respx.mock(assert_all_called=True) as gh_router:
            gh_router.post("https://api.github.com/repos/xhashanu/toolbox24-test/issues").mock(
                return_value=httpx.Response(
                    201,
                    json={
                        "number": 91,
                        "html_url": "https://github.com/xhashanu/toolbox24-test/issues/91",
                    },
                )
            )
            gh_router.post(
                "https://api.github.com/repos/xhashanu/toolbox24-test/actions/workflows/antigravity-autofix.yml/dispatches"
            ).mock(return_value=httpx.Response(204))
            push_resp = await client.post(
                f"/api/v1/bugs/{bid}/trigger-autofix",
                headers=dash_headers,
                json={},
            )
            assert push_resp.status_code == 200
            assert push_resp.json()["mode"] == "issue_labeled"
            assert push_resp.json()["issue_number"] == 91

            disp_resp = await client.post(
                f"/api/v1/bugs/{bid}/trigger-autofix",
                headers=dash_headers,
                json={"workflow_id": "antigravity-autofix.yml", "ref": "main"},
            )
            assert disp_resp.status_code == 200
            assert disp_resp.json()["mode"] == "workflow_dispatch"
            assert disp_resp.json()["dispatched"] is True

        # Binding rejects outreach-only account
        out_acct = await container.workspaces.create_oauth_account(
            label="outreach-rest",
            email_address="out@toolbox24.org",
            from_name="Outreach",
            account_role=AccountRole.OUTREACH,
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="rest-1",
        )
        bad_bind = await client.put(
            "/api/v1/workspaces/sync/bindings",
            headers=dash_headers,
            json={
                "binding_type": "calendar_goals",
                "workspace_account_id": out_acct["id"],
                "external_id": "cal-id",
            },
        )
        assert bad_bind.status_code == 403

        # Analytics & Workspace Ops discovery + DB source selection (no .env restart needed)
        ops_acct = await container.workspaces.create_oauth_account(
            label="ops-discover",
            email_address="ops-disc@toolbox24.org",
            from_name="Ops Disc",
            account_role=AccountRole.BOTH,
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="rest-2",
        )
        ops_id = int(ops_acct["id"])
        enc = container.vault.encrypt_json(
            {
                "client_id": "cid",
                "client_secret": "csec",
                "access_token": "tok-disc",
                "refresh_token": "rtok-disc",
            }
        )
        async with container.uow_factory() as uow:
            await uow.workspaces.update_fields(
                ops_id,
                encrypted_creds=enc,
                token_expires_at=utcnow() + timedelta(hours=1),
                status=AccountStatus.ACTIVE.value,
            )

        with respx.mock(assert_all_called=True) as router:
            router.get(f"{GA4_ADMIN_API_BASE}/accountSummaries").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "accountSummaries": [
                            {
                                "displayName": "Toolbox24 Org",
                                "propertySummaries": [
                                    {"property": "properties/44556677", "displayName": "Toolbox24 Web"}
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
                            {"siteUrl": "sc-domain:toolbox24.org", "permissionLevel": "siteOwner"}
                        ]
                    },
                )
            )
            router.get(f"{CALENDAR_API_BASE}/users/me/calendarList").mock(
                return_value=httpx.Response(
                    200,
                    json={"items": [{"id": "primary", "summary": "Primary Calendar", "primary": True}]},
                )
            )
            router.get(f"{DRIVE_API_BASE}/files").mock(
                return_value=httpx.Response(
                    200,
                    json={"files": [{"id": "sheet-xyz", "name": "Toolbox24 KPIs", "modifiedTime": "2026-12-08T00:00:00Z"}]},
                )
            )

            disc_src = await client.get(
                f"/api/v1/analytics/sources?account_id={ops_id}&discover=true",
                headers=dash_headers,
            )
            assert disc_src.status_code == 200
            disc_json = disc_src.json()
            assert disc_json["ga4_properties"] == [
                {
                    "property_id": "44556677",
                    "display_name": "Toolbox24 Web",
                    "account_name": "Toolbox24 Org",
                }
            ]
            assert disc_json["gsc_sites"] == [
                {"site_url": "sc-domain:toolbox24.org", "permission_level": "siteOwner"}
            ]

            disc_ws = await client.get(
                f"/api/v1/workspaces/sync/discover?account_id={ops_id}",
                headers=dash_headers,
            )
            assert disc_ws.status_code == 200
            assert disc_ws.json()["spreadsheets"][0]["id"] == "sheet-xyz"
            assert disc_ws.json()["calendars"][0]["id"] == "primary"

        # Create new Google Calendar & 4-Tab Sheet via REST API endpoints
        with respx.mock(assert_all_called=True) as router:
            router.post(f"{CALENDAR_API_BASE}/calendars").mock(
                return_value=httpx.Response(
                    200,
                    json={"id": "created-cal-id", "summary": "Toolbox24 Growth OS Goals", "timeZone": "UTC"},
                )
            )
            cal_cre = await client.post(
                "/api/v1/workspaces/sync/create-calendar",
                headers=dash_headers,
                json={"summary": "Toolbox24 Growth OS Goals", "account_id": ops_id, "bind": True},
            )
            assert cal_cre.status_code == 200
            assert cal_cre.json()["calendar"]["id"] == "created-cal-id"

            router.post(f"{SHEETS_API_BASE}/spreadsheets").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "spreadsheetId": "created-sheet-id",
                        "spreadsheetUrl": "https://docs.google.com/spreadsheets/d/created-sheet-id",
                        "properties": {"title": "Toolbox24 Growth OS Master"},
                    },
                )
            )
            sheet_cre = await client.post(
                "/api/v1/workspaces/sync/create-sheet",
                headers=dash_headers,
                json={
                    "title": "Toolbox24 Growth OS Master",
                    "account_id": ops_id,
                    "bind": True,
                    "sync_immediately": False,
                },
            )
            assert sheet_cre.status_code == 200
            assert sheet_cre.json()["spreadsheet"]["id"] == "created-sheet-id"

        # Save GA4 property + GSC site via REST and verify summary reflects DB bindings
        saved = await client.put(
            "/api/v1/analytics/sources",
            headers=dash_headers,
            json={
                "workspace_account_id": ops_id,
                "ga4_property_id": "properties/44556677",
                "gsc_site_url": "sc-domain:toolbox24.org",
            },
        )
        assert saved.status_code == 200
        assert saved.json()["ga4_property_id"] == "44556677"
        assert saved.json()["gsc_site_url"] == "sc-domain:toolbox24.org"

        sum_after = await client.get(
            f"/api/v1/analytics/summary?account_id={ops_id}&ga4_property_id=44556677&gsc_site_url=sc-domain:toolbox24.org",
            headers=dash_headers,
        )
        assert sum_after.status_code == 200
        assert sum_after.json()["config_status"]["ga4_configured"] is True
        assert sum_after.json()["config_status"]["gsc_configured"] is True
        assert sum_after.json()["config_status"]["ga4_property_id"] == "44556677"
        assert sum_after.json()["filters"]["account_id"] == ops_id
