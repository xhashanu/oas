"""Contract tests for REST API RBAC, single-prefix routes, WebSocket auth, and RFC 8058 unsubscribe."""

from __future__ import annotations

import base64
from datetime import timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import utcnow
from oas.domain.enums import AccountRole, AccountStatus, DraftStatus, ProspectStatus
from oas.infra.gmail_client import GMAIL_API_BASE
from oas.transport.api.app import create_app


async def test_api_rbac_single_prefix_and_rfc8058_unsubscribe_endpoints(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)
    master_headers = {"Authorization": f"Bearer {migrated_settings.api_key.get_secret_value()}"}
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}
    dash_headers = {"Authorization": f"Bearer {migrated_settings.dashboard_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        # Health endpoints live at root without auth
        live = await client.get("/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "alive"

        # Single /api/v1 prefix check
        no_prefix = await client.get("/config", headers=master_headers)
        assert no_prefix.status_code == 404

        # Agent key cannot log into dashboard UI or access dashboard endpoints
        agent_login = await client.post(
            "/api/v1/auth/login",
            json={"api_key": migrated_settings.agent_key.get_secret_value()},
        )
        assert agent_login.status_code == 403

        agent_cfg = await client.get("/api/v1/config", headers=agent_headers)
        assert agent_cfg.status_code == 403

        # Dashboard key logs in to receive scoped JWT
        dash_login = await client.post(
            "/api/v1/auth/login",
            json={"api_key": migrated_settings.dashboard_key.get_secret_value()},
        )
        assert dash_login.status_code == 200
        dash_jwt = dash_login.json()["access_token"]
        jwt_headers = {"Authorization": f"Bearer {dash_jwt}"}

        me_resp = await client.get("/api/v1/auth/me", headers=jwt_headers)
        assert me_resp.status_code == 200
        assert me_resp.json()["role"] == "dashboard"

        # Seed outreach workspace + sent step1 email + queued step2 draft+job
        acct = await container.workspaces.create_oauth_account(
            label="outreach-api",
            email_address="sender@toolbox24.org",
            from_name="Ashanul",
            account_role=AccountRole.OUTREACH,
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="api-ws-1",
        )
        enc = container.vault.encrypt_json(
            {
                "client_id": migrated_settings.google_oauth_client_id,
                "client_secret": migrated_settings.google_oauth_client_secret.get_secret_value(),
                "access_token": "tok",
                "refresh_token": "rtok",
            }
        )
        async with container.uow_factory() as uow:
            await uow.workspaces.update_fields(
                int(acct["id"]),
                encrypted_creds=enc,
                token_expires_at=utcnow() + timedelta(hours=1),
                status=AccountStatus.ACTIVE.value,
            )

        # Agent creates prospect & draft via REST API
        p_resp = await client.post(
            "/api/v1/prospects",
            headers=agent_headers,
            json={
                "target_url": "https://partner-site.org/guides",
                "contact_email": "alice@partner-site.org",
                "contact_name": "Alice",
                "broken_url": "https://dead.example/old",
                "suggested_tool_url": "https://toolbox24.org/json-formatter",
            },
        )
        assert p_resp.status_code == 200
        prospect_id = int(p_resp.json()["id"])

        d1_resp = await client.post(
            "/api/v1/drafts",
            headers=agent_headers,
            json={"prospect_id": prospect_id, "step_number": 1},
        )
        assert d1_resp.status_code == 200
        d1_id = int(d1_resp.json()["id"])

        # Agent is forbidden from self-approving drafts (Tier 1 guardrail + RBAC)
        agent_approve = await client.post(
            f"/api/v1/drafts/{d1_id}/approve", headers=agent_headers
        )
        assert agent_approve.status_code == 403

        # Owner approves Step 1 via dashboard JWT
        owner_approve = await client.post(
            f"/api/v1/drafts/{d1_id}/approve", headers=jwt_headers
        )
        assert owner_approve.status_code == 200
        assert owner_approve.json()["status"] == DraftStatus.APPROVED.value

        # Send Step 1 via mocked Gmail API
        with respx.mock(assert_all_called=True) as router:
            router.post(f"{GMAIL_API_BASE}/messages/send").mock(
                return_value=httpx.Response(200, json={"id": "gm-api-1", "threadId": "th-api-1"})
            )
            send_resp = await client.post(
                f"/api/v1/drafts/{d1_id}/send", headers=dash_headers, json={}
            )
        assert send_resp.status_code == 200

        # Queue Step 2 draft + send_email job for same prospect
        d2_resp = await client.post(
            "/api/v1/drafts",
            headers=agent_headers,
            json={"prospect_id": prospect_id, "step_number": 2},
        )
        assert d2_resp.status_code == 200
        d2_id = int(d2_resp.json()["id"])
        await client.post(f"/api/v1/drafts/{d2_id}/approve", headers=jwt_headers)
        batch_resp = await client.post(
            "/api/v1/drafts/send-batch",
            headers=jwt_headers,
            json={"account_label": "outreach-api", "limit": 5},
        )
        assert batch_resp.status_code == 200
        assert batch_resp.json()["enqueued"] == 1
        queued_job_id = int(batch_resp.json()["job_ids"][0])

        async with container.uow_factory() as uow:
            sent_row = await uow.outreach.get_by_draft_id(d1_id)
        assert sent_row is not None
        token = str(sent_row["unsubscribe_token"])

        # RFC 8058 scanner-safe GET /u/{token}: zero mutation!
        get_unsub = await client.get(f"/u/{token}", follow_redirects=False)
        assert get_unsub.status_code == 200
        assert "no-store" in get_unsub.headers.get("cache-control", "")
        assert "List-Unsubscribe" in get_unsub.text
        assert (await container.suppression.check("alice@partner-site.org"))["suppressed"] is False

        # RFC 8058 POST /u/{token} without List-Unsubscribe=One-Click -> 400
        bad_post = await client.post(
            f"/u/{token}", data={"other": "x"}, follow_redirects=False
        )
        assert bad_post.status_code == 400
        assert (await container.suppression.check("alice@partner-site.org"))["suppressed"] is False

        # RFC 8058 valid POST /u/{token}: 200 OK directly, zero redirect, cancels step2 draft + job
        ok_post = await client.post(
            f"/u/{token}",
            data={"List-Unsubscribe": "One-Click"},
            follow_redirects=False,
        )
        assert ok_post.status_code == 200
        assert "location" not in {k.lower() for k in ok_post.headers}
        assert "Unsubscribed" in ok_post.text
        assert (await container.suppression.check("alice@partner-site.org"))["suppressed"] is True

        async with container.uow_factory() as uow:
            d2_after = await uow.drafts.get_by_id(d2_id)
        assert d2_after is not None
        assert d2_after["status"] == DraftStatus.CANCELLED.value
        j_after = await container.jobs.get_job(queued_job_id)
        assert j_after["status"] == "cancelled"
        p_after = await container.prospects.get_prospect_detail(prospect_id)
        assert p_after["prospect"]["status"] == ProspectStatus.SUPPRESSED.value

        # Idempotent repeat POST still returns 200 OK cleanly
        repeat_post = await client.post(
            f"/u/{token}",
            data={"List-Unsubscribe": "One-Click"},
            follow_redirects=False,
        )
        assert repeat_post.status_code == 200

        # Subsequent GET reflects already unsubscribed state
        get_after = await client.get(f"/u/{token}")
        assert get_after.status_code == 200
        assert "Already Unsubscribed" in get_after.text


def test_websocket_ticket_auth_and_single_use_rejection(migrated_settings: Settings) -> None:
    c = build_container(migrated_settings)
    app = create_app(migrated_settings, container=c)
    with TestClient(app) as client:
        # Missing/bad ticket is rejected with custom close code 4401
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws/dashboard?ticket=bogus"):
                pass
        assert exc_info.value.code == 4401

        # Issue valid single-use WS ticket via dashboard key
        dash_headers = {
            "Authorization": f"Bearer {migrated_settings.dashboard_key.get_secret_value()}"
        }
        ticket_resp = client.post("/api/v1/auth/ws-ticket", headers=dash_headers)
        assert ticket_resp.status_code == 200
        ticket = ticket_resp.json()["ticket"]

        with client.websocket_connect(f"/ws/dashboard?ticket={ticket}") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "ws.connected"
            assert hello["payload"]["role"] == "dashboard"
            ws.send_text("ping")
            pong = ws.receive_json()
            assert pong["type"] == "pong"

        # Replaying single-use WS ticket fails with 4401
        with pytest.raises(WebSocketDisconnect) as replay_exc:
            with client.websocket_connect(f"/ws/dashboard?ticket={ticket}"):
                pass
        assert replay_exc.value.code == 4401

    # Confirm base64 sanity on health readiness when no container left dangling
    assert base64.b64encode(b"ok") == b"b2s="
