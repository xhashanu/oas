"""Contract tests for MCPServer (mcp 2.3.0) tools, resources, prompts, HTTP auth, and role/scope gates."""

from __future__ import annotations

import json
from datetime import timedelta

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
        "updater_dry_run",
        "deploy_pr_create",
        "workspace_accounts_list",
        "workspace_gmail_read",
        "workspace_drive_search",
        "workspace_calendar_list",
        "workspace_sheets_read",
    }
    assert expected_tools.issubset(tool_names)
    # Tier 1 invariant: never expose draft approval tool to Hermes agent
    assert "drafts_approve" not in tool_names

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
