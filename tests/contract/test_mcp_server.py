"""Contract tests for MCPServer (mcp 2.3.0) tools, resources, prompts, HTTP auth, and role/scope gates."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import utcnow
from oas.domain.enums import AccountRole, AccountStatus
from oas.infra.gmail_client import SHEETS_API_BASE
from oas.transport.mcp.server import build_mcp_http_app, build_mcp_server


def _extract_tool_json(call_result: object) -> dict[str, object]:
    content = getattr(call_result, "content", [])
    assert len(content) >= 1
    text = getattr(content[0], "text", "")
    return dict(json.loads(text))


async def test_mcp_tools_resources_prompts_and_workspace_scope_gates(
    container: ServiceContainer,
) -> None:
    mcp = build_mcp_server(container)

    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    expected_tools = {
        "workspace_inbox_sync",
        "outreach_send_approved",
        "discovery_enqueue",
        "metrics_snapshot_run",
        "drafts_prepare_followup_candidates",
        "reporting_generate_weekly",
        "weekly_report_generate",
        "prospects_list",
        "prospect_search",
        "prospects_create",
        "prospects_verify_batch",
        "discovery_scan_url_lychee",
        "drafts_list",
        "drafts_create",
        "replies_list",
        "reply_handle",
        "suppression_check",
        "suppression_add",
        "queries_list",
        "queries_add",
        "jobs_enqueue",
        "jobs_status",
        "system_status",
        "warmup_status",
        "warmup_evaluate",
        "updater_dry_run",
        "deploy_pr_create",
        "workspace_accounts_list",
        "workspace_gmail_read",
        "workspace_drive_search",
        "workspace_calendar_list",
        "workspace_sheets_read",
        "analytics_sync",
        "seo_opportunities",
        "seo_intel_status",
        "seo_audit_run",
        "seo_sitemap_parity_audit",
        "seo_audit_propose_pr",
        "seo_pr_lift_report",
        "goals_list",
        "goals_create",
        "goals_update",
        "goals_evaluate_and_rollover",
        "bugs_list",
        "bugs_create",
        "bugs_update",
        "github_sync",
        "prs_list",
        "workspace_sync_ops",
        "backlinks_discover_funnel",
        "backlinks_actions_list",
        "backlinks_action_prepare",
        "backlinks_action_preview",
        "backlinks_action_execute",
        "backlinks_funnel_stats",
        "browser_use_browse",
        "browser_session_open",
        "browser_session_inspect",
        "browser_session_act",
        "browser_session_fetch_otp",
        "browser_session_close",
        "domains_list",
        "domain_360",
        "domain_classify",
        "domain_omit",
        "credentials_list",
    }
    assert expected_tools.issubset(tool_names)
    # Tier 1 invariant: never expose draft approval tool, dry_run bypass, or owner-only restore to Hermes agent
    assert "drafts_approve" not in tool_names
    assert "domain_restore" not in tool_names
    classify_tool = next(t for t in tools if t.name == "domain_classify")
    classify_props = dict((classify_tool.input_schema or {}).get("properties") or {})
    assert "auto_run_supported" not in classify_props
    reply_tool = next(t for t in tools if t.name == "reply_handle")
    reply_props = dict((reply_tool.input_schema or {}).get("properties") or {})
    assert "dry_run" not in reply_props
    assert {"operations", "branch_name"}.issubset(set(reply_props))

    resources = await mcp.list_resources()
    assert len(resources) == 8
    resource_uris = {str(r.uri) for r in resources}
    assert resource_uris == {
        "oas://prospects/new",
        "oas://drafts/pending",
        "oas://replies/unhandled",
        "oas://metrics/current",
        "oas://warmup/status",
        "oas://jobs/active",
        "oas://config/guardrails",
        "oas://workspaces/accounts",
    }

    prompts = await mcp.list_prompts()
    assert len(prompts) == 4
    prompt_names = {p.name for p in prompts}
    assert prompt_names == {
        "daily_outreach_cycle",
        "reply_processing_workflow",
        "weekly_sprint_workflow",
        "prospect_qualification",
    }

    # Test tool execution: prospects_create + suppression_check + idempotent jobs_enqueue
    p_res = await mcp.call_tool(
        "prospects_create",
        {
            "target_url": "https://mcp-partner.org/tools",
            "contact_email": "hi@mcp-partner.org",
            "contact_name": "Sam",
        },
    )
    p_data = _extract_tool_json(p_res)
    assert int(p_data["id"]) > 0

    sup_res = await mcp.call_tool("suppression_check", {"email_or_domain": "hi@mcp-partner.org"})
    assert _extract_tool_json(sup_res)["suppressed"] is False

    j1 = _extract_tool_json(
        await mcp.call_tool(
            "jobs_enqueue",
            {
                "job_type": "metrics_snapshot",
                "payload": {},
                "idempotency_key": "mcp-idem-1",
            },
        )
    )
    j2 = _extract_tool_json(
        await mcp.call_tool(
            "jobs_enqueue",
            {
                "job_type": "metrics_snapshot",
                "payload": {},
                "idempotency_key": "mcp-idem-1",
            },
        )
    )
    assert j1["created"] is True
    assert j2["created"] is False
    assert j1["job"]["id"] == j2["job"]["id"]

    # Create both outreach-only and workspace_ops accounts to verify Google scope gating
    outreach_acct = await container.workspaces.create_oauth_account(
        label="outreach-slot",
        email_address="outreach@toolbox24.org",
        from_name="Ashanul",
        account_role=AccountRole.OUTREACH,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="mcp-ws-1",
    )
    ops_acct = await container.workspaces.create_oauth_account(
        label="ops-slot",
        email_address="ops@toolbox24.org",
        from_name="Ashanul",
        account_role=AccountRole.WORKSPACE_OPS,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="mcp-ws-2",
    )
    for acct_obj in (outreach_acct, ops_acct):
        enc = container.vault.encrypt_json(
            {
                "client_id": "cid",
                "client_secret": "csec",
                "access_token": "valid-tok",
                "refresh_token": "valid-rtok",
            }
        )
        async with container.uow_factory() as uow:
            await uow.workspaces.update_fields(
                int(acct_obj["id"]),
                encrypted_creds=enc,
                token_expires_at=utcnow() + timedelta(hours=1),
                status=AccountStatus.ACTIVE.value,
            )

    # Outreach slot lacks spreadsheets.readonly scope -> ToolError surfaces domain reason cleanly
    with pytest.raises(ToolError, match="MISSING_GOOGLE_SCOPE"):
        await mcp.call_tool(
            "workspace_sheets_read",
            {
                "account_label": "outreach-slot",
                "spreadsheet_id": "sheet-123",
                "range_a1": "Sheet1!A1:B2",
            },
        )

    # Workspace ops slot holds spreadsheets.readonly scope -> succeeds against Google Sheets API
    with respx.mock(assert_all_called=True) as router:
        router.get(f"{SHEETS_API_BASE}/spreadsheets/sheet-123/values/Sheet1!A1:B2").mock(
            return_value=httpx.Response(
                200,
                json={"range": "Sheet1!A1:B2", "values": [["Domain", "Status"], ["a.org", "ready"]]},
            )
        )
        ok_sheets = await mcp.call_tool(
            "workspace_sheets_read",
            {
                "account_label": "ops-slot",
                "spreadsheet_id": "sheet-123",
                "range_a1": "Sheet1!A1:B2",
            },
        )
    sheets_data = _extract_tool_json(ok_sheets)
    assert sheets_data["values"] == [["Domain", "Status"], ["a.org", "ready"]]

    # Verify Growth OS MCP tools execute cleanly
    intel_res = _extract_tool_json(await mcp.call_tool("seo_intel_status", {}))
    assert intel_res["configured"] is False

    g_res = _extract_tool_json(
        await mcp.call_tool(
            "goals_create",
            {
                "title": "Resolve 2 bugs",
                "cadence": "weekly",
                "goal_type": "automated_metric",
                "metric_key": "engineering.bugs_resolved_7d",
                "target_value": 2,
            },
        )
    )
    assert int(g_res["id"]) > 0

    b_res = _extract_tool_json(
        await mcp.call_tool(
            "bugs_create",
            {
                "title": "MCP Bug",
                "description": "Created by Hermes",
                "severity": "high",
            },
        )
    )
    assert b_res["source"] == "hermes"

    eval_res = _extract_tool_json(
        await mcp.call_tool("goals_evaluate_and_rollover", {"sync_workspace": False})
    )
    assert int(eval_res["evaluated"]) >= 1

    prs_res = _extract_tool_json(await mcp.call_tool("prs_list", {}))
    assert prs_res["prs"] == []

    # Agent cannot force-bypass SyncGuard cooldown on seo_audit_run
    with pytest.raises(ToolError):
        await mcp.call_tool(
            "seo_audit_run",
            {"url": "https://toolbox24.org/torque-converter", "force": True},
        )

    # Read-only / non-secret Domain & Vault MCP tools never expose passwords
    async def _fake_resolve(host: str, port: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        _ = host
        return [(2, 1, 6, "", ("93.184.216.34", port))]

    with patch(
        "oas.services.credential_service.resolve_and_validate_host",
        side_effect=_fake_resolve,
    ):
        await container.credentials.create_credential(
            platform_name="MCP Test Directory",
            portal_url="https://mcp-dir.org/submit",
            login_email="ops@toolbox24.org",
            password="NeverLeakThisPassword999!",
            recovery_notes="NeverLeakRecovery888!",
            actor_id="dashboard:owner",
            actor_scope="dashboard:write",
            correlation_id="mcp-test-cred",
        )
    dom_list_res = _extract_tool_json(await mcp.call_tool("domains_list", {}))
    assert dom_list_res["summary"]["total_domains"] >= 1
    first_dom_id = int(dom_list_res["domains"][0]["id"])
    d360_res = _extract_tool_json(await mcp.call_tool("domain_360", {"domain_id": first_dom_id}))
    assert "next_plays" in d360_res
    assert "NeverLeakThisPassword999!" not in str(d360_res)

    cred_list_res = _extract_tool_json(await mcp.call_tool("credentials_list", {}))
    assert cred_list_res["summary"]["total"] >= 1
    assert "NeverLeakThisPassword999!" not in str(cred_list_res)
    assert "NeverLeakRecovery888!" not in str(cred_list_res)
    assert cred_list_res["credentials"][0]["has_password"] is True


def test_mcp_http_auth_middleware_enforces_agent_key(migrated_settings: Settings) -> None:
    container = build_container(migrated_settings)
    asgi_app, _ = build_mcp_http_app(container, close_container_on_shutdown=True)

    init_payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "hermes-test", "version": "1.0"},
        },
    }

    with TestClient(asgi_app) as client:
        # Missing token -> 401 JSON-RPC unauthorized
        no_auth = client.post("/mcp", json=init_payload)
        assert no_auth.status_code == 401
        assert no_auth.json()["error"]["code"] == -32001

        # Dashboard-only key lacks agent:mcp scope -> 401
        dash_key = migrated_settings.dashboard_key.get_secret_value()
        dash_auth = client.post(
            "/mcp",
            json=init_payload,
            headers={"Authorization": f"Bearer {dash_key}"},
        )
        assert dash_auth.status_code == 401

        # Agent key succeeds in initializing MCP Streamable HTTP session
        agent_key = migrated_settings.agent_key.get_secret_value()
        ok_auth = client.post(
            "/mcp",
            json=init_payload,
            headers={
                "Authorization": f"Bearer {agent_key}",
                "Accept": "application/json, text/event-stream",
            },
        )
        assert ok_auth.status_code == 200
        assert "serverInfo" in ok_auth.text or "protocolVersion" in ok_auth.text


async def test_mcp_hermes_browser_tools_and_tier1_rbac(
    container: ServiceContainer,
) -> None:
    mcp = build_mcp_server(container)

    with patch(
        "oas.services.backlink_funnel_service.resolve_and_validate_host",
        new=AsyncMock(return_value="93.184.216.34"),
    ):
        prepared_res = await mcp.call_tool(
            "backlinks_action_prepare",
            {
                "funnel": "directory_launchpad",
                "action_type": "directory_submit",
                "target_url": "https://example.org/submit-directory",
                "payload_json": json.dumps({"tool_name": "Toolbox24"}),
            },
        )
    prepared = _extract_tool_json(prepared_res)
    action_data = prepared["action"]
    assert isinstance(action_data, dict)
    action_id = int(action_data["id"])
    assert action_data["status"] == "pending_approval"

    # Unapproved action cannot be executed via MCP
    with pytest.raises(ToolError, match="BACKLINK_APPROVAL_REQUIRED"):
        await mcp.call_tool("backlinks_action_execute", {"action_id": action_id})

    with (
        patch.object(
            container.hermes_browser,
            "open_session",
            new=AsyncMock(
                side_effect=[
                    {
                        "session_id": "hsess-1",
                        "mode": "isolated",
                        "action_id": action_id,
                        "target_domain": "example.org",
                        "url": "https://example.org/submit-directory",
                        "title": "Submit Directory",
                        "captcha_detected": False,
                        "fields": [],
                    },
                    {
                        "session_id": "hsess-2",
                        "mode": "isolated",
                        "action_id": action_id,
                        "target_domain": "example.org",
                        "url": "https://example.org/submit-directory",
                        "title": "Submit Directory",
                        "captcha_detected": False,
                        "fields": [],
                    },
                ]
            ),
        ),
        patch.object(
            container.hermes_browser,
            "inspect_session",
            new=AsyncMock(
                return_value={
                    "ok": True,
                    "session_id": "hsess-1",
                    "url": "https://example.org/submit-directory",
                    "captcha_detected": False,
                    "fields": [{"selector": "#name", "type": "text"}],
                }
            ),
        ),
        patch.object(
            container.hermes_browser,
            "act",
            new=AsyncMock(
                return_value={
                    "ok": True,
                    "session_id": "hsess-1",
                    "action": "fill",
                    "captcha_detected": False,
                }
            ),
        ),
        patch.object(
            container.hermes_browser,
            "close_session",
            new=AsyncMock(
                side_effect=[
                    {
                        "session_id": "hsess-1",
                        "mode": "isolated",
                        "action_id": action_id,
                        "target_domain": "example.org",
                        "last_url": "https://example.org/submit-directory",
                        "steps_taken": 1,
                        "screenshot_path": None,
                        "storage_state_json": None,
                        "workspace_account_id": None,
                        "captcha_detected": False,
                    },
                    {
                        "session_id": "hsess-2",
                        "mode": "isolated",
                        "action_id": action_id,
                        "target_domain": "example.org",
                        "last_url": "https://example.org/listing/toolbox24",
                        "steps_taken": 2,
                        "screenshot_path": None,
                        "storage_state_json": None,
                        "workspace_account_id": None,
                        "captcha_detected": False,
                    },
                ]
            ),
        ),
    ):
        opened = _extract_tool_json(
            await mcp.call_tool("browser_session_open", {"action_id": action_id})
        )
        assert opened["session_id"] == "hsess-1"

        inspected = _extract_tool_json(
            await mcp.call_tool("browser_session_inspect", {"session_id": "hsess-1"})
        )
        assert inspected["ok"] is True

        acted = _extract_tool_json(
            await mcp.call_tool(
                "browser_session_act",
                {
                    "session_id": "hsess-1",
                    "action": "fill",
                    "selector": "#name",
                    "value": "Toolbox24",
                },
            )
        )
        assert acted["ok"] is True

        # Hermes cannot close as 'submitted' while action is unapproved
        with pytest.raises(ToolError, match="BACKLINK_APPROVAL_REQUIRED"):
            await mcp.call_tool(
                "browser_session_close",
                {"session_id": "hsess-1", "outcome": "submitted"},
            )

        # Owner approves -> Hermes can now submit cleanly
        await container.backlinks.approve_action(
            action_id,
            enqueue_execution=False,
            actor_id="dashboard:owner",
            actor_scopes={"admin:*"},
            correlation_id="test-mcp-approve",
        )
        opened2 = _extract_tool_json(
            await mcp.call_tool("browser_session_open", {"action_id": action_id})
        )
        assert opened2["session_id"] == "hsess-2"
        done = _extract_tool_json(
            await mcp.call_tool(
                "browser_session_close",
                {
                    "session_id": "hsess-2",
                    "outcome": "submitted",
                    "result_url": "https://example.org/listing/toolbox24",
                },
            )
        )
        assert done["outcome"] == "submitted"
        action_obj = done["action"]
        assert isinstance(action_obj, dict)
        assert action_obj["status"] == "submitted"


async def test_mcp_domain_classify_blocks_self_promotion_and_omit_cascades(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    _ = migrated_settings
    mcp = build_mcp_server(container)

    dom = await container.domains.create_domain(
        domain="queue-test.example.org",
        actor_id="dashboard:owner",
        actor_scope="domains:write",
        correlation_id="test-mcp-dom",
    )
    dom_id = int(dom["id"])
    async with container.uow_factory() as uow:
        act, _ = await uow.backlinks.create_or_get(
            funnel="directory_launchpad",
            action_type="directory_submit",
            target_url="https://queue-test.example.org/submit",
            canonical_url_key="queue-test.example.org/submit",
            target_domain="queue-test.example.org",
            status="pending_approval",
        )
        aid = int(act["id"])
        await uow.commit()

    # Hermes cannot self-promote a domain to logged_in / public_supported / auto_run_supported=True
    with pytest.raises(ToolError, match="OWNER_APPROVAL_REQUIRED"):
        await mcp.call_tool(
            "domain_classify",
            {
                "domain_id": dom_id,
                "auth_state": "logged_in",
                "auto_run_supported": True,
            },
        )
    with pytest.raises(ToolError, match="OWNER_APPROVAL_REQUIRED"):
        await mcp.call_tool(
            "domain_classify",
            {"domain_id": dom_id, "auth_state": "public_supported"},
        )
    from oas.domain.errors import PolicyDeniedError

    with pytest.raises(PolicyDeniedError, match="owner approval required"):
        await container.domains.classify_domain(
            dom_id,
            auth_state="login_required",
            auto_run_supported=True,
            actor_id="agent:mcp",
            actor_scopes={"agent:mcp"},
            correlation_id="test-mcp-direct-promote",
        )

    # Non-privileged downgrade/flag to login_required is permitted for Hermes
    downgraded = _extract_tool_json(
        await mcp.call_tool(
            "domain_classify",
            {
                "domain_id": dom_id,
                "auth_state": "login_required",
                "notes": "Login wall hit during discovery",
            },
        )
    )
    assert downgraded["auth_state"] == "login_required"
    assert downgraded["auto_run_supported"] is False

    # domain_omit works via MCP and cascades to suppression + action rejection
    omitted = _extract_tool_json(
        await mcp.call_tool(
            "domain_omit",
            {
                "domain_or_url": "queue-test.example.org",
                "reason": "ip_blocked",
                "notes": "Cloudflare 403 block",
            },
        )
    )
    dom_obj = omitted["domain"]
    assert isinstance(dom_obj, dict)
    assert dom_obj["auth_state"] == "blocked"
    assert omitted["rejected_actions"] == 1
    assert await container.backlinks.get_action(aid) is not None
    assert (await container.backlinks.get_action(aid))["status"] == "rejected"
    assert (await container.suppression.check("queue-test.example.org"))["suppressed"] is True


async def test_mcp_backlinks_action_prepare_supports_site_type_and_post_content(
    container: ServiceContainer,
) -> None:
    mcp = build_mcp_server(container)
    with patch(
        "oas.services.backlink_funnel_service.resolve_and_validate_host",
        new=AsyncMock(return_value="93.184.216.34"),
    ):
        res = _extract_tool_json(
            await mcp.call_tool(
                "backlinks_action_prepare",
                {
                    "funnel": "syndication_reclaim",
                    "action_type": "browser_form",
                    "target_url": "https://dev.to/new",
                    "site_type": "guest_post",
                    "post_content_json": json.dumps(
                        {
                            "platform": "dev.to",
                            "title": "Privacy-First Converters",
                            "body_markdown": "How Toolbox24 runs locally.",
                            "cta_url": "https://toolbox24.org",
                            "canonical_url": "https://toolbox24.org/blog/converters",
                            "hashtags": ["#webdev"],
                        }
                    ),
                    "payload_json": json.dumps({"tool_slug": "oas-backlink-funnels"}),
                },
            )
        )
    action_data = res["action"]
    assert isinstance(action_data, dict)
    payload = action_data["payload"]
    assert payload["schema_version"] == 2
    assert payload["site_type"] == "guest_post"
    assert payload["target_asset"]["target_url"] == "https://toolbox24.org"
    assert payload["target_asset"]["tool_slug"] is None
    assert payload["content"]["post_content"]["canonical_url"] == "https://toolbox24.org/blog/converters"

    aid = int(action_data["id"])
    # Refresh single payload via MCP
    refreshed = _extract_tool_json(
        await mcp.call_tool(
            "backlinks_action_refresh_payload",
            {"action_id": aid, "regenerate": True},
        )
    )
    assert refreshed["payload"]["schema_version"] == 2

    # Bulk refresh old payloads via MCP
    bulk_ref = _extract_tool_json(
        await mcp.call_tool(
            "backlinks_actions_refresh_old_payloads",
            {"only_legacy_v1": False, "regenerate": False},
        )
    )
    assert bulk_ref["updated_count"] >= 1

    # Start over pipeline via MCP (resets status -> pending_approval cleanly)
    async with container.uow_factory() as uow:
        await uow.backlinks.update_fields(aid, status="failed", needs_human_reason="timeout")
    restarted = _extract_tool_json(
        await mcp.call_tool(
            "backlinks_action_start_over",
            {"action_id": aid, "regenerate_payload": True, "clear_domain_session": False},
        )
    )
    assert restarted["previous_status"] == "failed"
    assert restarted["target_status"] == "pending_approval"
    assert restarted["action"]["status"] == "pending_approval"
    assert restarted["action"]["needs_human_reason"] is None
