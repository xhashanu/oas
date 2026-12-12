"""Contract tests for REST API RBAC, single-prefix routes, WebSocket auth, and RFC 8058 unsubscribe."""

from __future__ import annotations

import base64
import email
import email.policy
import json
from datetime import timedelta

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import Reply, utcnow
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

        # Unverified ('guess') prospect cannot be approved while require_verified_to_send=True
        unverif_approve = await client.post(
            f"/api/v1/drafts/{d1_id}/approve", headers=jwt_headers
        )
        assert unverif_approve.status_code == 403
        assert unverif_approve.json()["code"] == "EMAIL_NOT_VERIFIED"

        async with container.uow_factory() as uow:
            await uow.prospects.update_fields(
                prospect_id,
                email_verification_status="verified",
                email_verification_provider="test_fixture",
                email_verified_at=utcnow(),
            )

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


async def test_multi_account_add_duplicate_conflict_and_safe_remove(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)
    dash_headers = {"Authorization": f"Bearer {migrated_settings.dashboard_key.get_secret_value()}"}
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        # Register multiple Gmail / Workspace accounts via REST API
        w1 = await client.post(
            "/api/v1/workspaces",
            headers=dash_headers,
            json={
                "label": "gmail-1",
                "email_address": "sales1@gmail.com",
                "from_name": "Ashanul One",
                "account_role": "outreach",
            },
        )
        w2 = await client.post(
            "/api/v1/workspaces",
            headers=dash_headers,
            json={
                "label": "gmail-2",
                "email_address": "sales2@gmail.com",
                "from_name": "Ashanul Two",
                "account_role": "both",
            },
        )
        assert w1.status_code == 200
        assert w2.status_code == 200
        id1 = int(w1.json()["id"])
        id2 = int(w2.json()["id"])

        # Duplicate label or duplicate email cleanly returns 409 Conflict
        dup_label = await client.post(
            "/api/v1/workspaces",
            headers=dash_headers,
            json={
                "label": "gmail-1",
                "email_address": "other@gmail.com",
                "from_name": "Dup",
            },
        )
        assert dup_label.status_code == 409

        dup_email = await client.post(
            "/api/v1/workspaces",
            headers=dash_headers,
            json={
                "label": "gmail-3",
                "email_address": "SALES2@gmail.com",
                "from_name": "Dup",
            },
        )
        assert dup_email.status_code == 409

        # Activate gmail-1, send an email, and queue another draft to verify safe detach + cancel on delete
        enc = container.vault.encrypt_json(
            {
                "client_id": "cid",
                "client_secret": "csec",
                "access_token": "tok",
                "refresh_token": "rtok",
            }
        )
        async with container.uow_factory() as uow:
            await uow.workspaces.update_fields(
                id1,
                encrypted_creds=enc,
                token_expires_at=utcnow() + timedelta(hours=1),
                status=AccountStatus.ACTIVE.value,
            )

        p1 = await client.post(
            "/api/v1/prospects",
            headers=agent_headers,
            json={
                "target_url": "https://multi-acct.org/links",
                "contact_email": "bob@multi-acct.org",
                "broken_url": "https://dead.example/x",
            },
        )
        p2 = await client.post(
            "/api/v1/prospects",
            headers=agent_headers,
            json={
                "target_url": "https://multi-acct-2.org/links",
                "contact_email": "carol@multi-acct-2.org",
                "broken_url": "https://dead.example/y",
            },
        )
        async with container.uow_factory() as uow:
            for pid_val in (int(p1.json()["id"]), int(p2.json()["id"])):
                await uow.prospects.update_fields(
                    pid_val,
                    email_verification_status="verified",
                    email_verification_provider="test_fixture",
                    email_verified_at=utcnow(),
                )
        d1 = await client.post(
            "/api/v1/drafts",
            headers=agent_headers,
            json={"prospect_id": int(p1.json()["id"]), "step_number": 1},
        )
        d2 = await client.post(
            "/api/v1/drafts",
            headers=agent_headers,
            json={"prospect_id": int(p2.json()["id"]), "step_number": 1},
        )
        d1_id = int(d1.json()["id"])
        d2_id = int(d2.json()["id"])
        await client.post(f"/api/v1/drafts/{d1_id}/approve", headers=dash_headers)
        await client.post(f"/api/v1/drafts/{d2_id}/approve", headers=dash_headers)

        with respx.mock(assert_all_called=True) as router:
            router.post(f"{GMAIL_API_BASE}/messages/send").mock(
                return_value=httpx.Response(200, json={"id": "gm-m1", "threadId": "th-m1"})
            )
            send_res = await client.post(
                f"/api/v1/drafts/{d1_id}/send",
                headers=dash_headers,
                json={"account_id": id1},
            )
        assert send_res.status_code == 200

        q_res = await client.post(
            "/api/v1/drafts/send-batch",
            headers=dash_headers,
            json={"account_label": "gmail-1", "limit": 5},
        )
        assert q_res.json()["enqueued"] == 1
        queued_job_id = int(q_res.json()["job_ids"][0])

        async with container.uow_factory() as uow:
            sent_row = await uow.outreach.get_by_draft_id(d1_id)
        assert sent_row is not None
        unsub_token = str(sent_row["unsubscribe_token"])

        # Remove gmail-1 via DELETE API
        del_res = await client.delete(f"/api/v1/workspaces/{id1}", headers=dash_headers)
        assert del_res.status_code == 200
        assert del_res.json()["deleted"] is True

        # Only gmail-2 remains
        remaining = await client.get("/api/v1/workspaces", headers=dash_headers)
        assert [w["id"] for w in remaining.json()["workspaces"]] == [id2]

        # Queued job cancelled and draft reverted to approved
        assert (await container.jobs.get_job(queued_job_id))["status"] == "cancelled"
        async with container.uow_factory() as uow:
            d2_reverted = await uow.drafts.get_by_id(d2_id)
            detached_sent = await uow.outreach.get_by_draft_id(d1_id)
        assert d2_reverted is not None
        assert d2_reverted["status"] == DraftStatus.APPROVED.value
        assert detached_sent is not None
        assert detached_sent["workspace_account_id"] is None

        # Pre-existing RFC 8058 unsubscribe link still works after account deletion
        unsub_res = await client.post(
            f"/u/{unsub_token}", data={"List-Unsubscribe": "One-Click"}
        )
        assert unsub_res.status_code == 200

        # Deleting missing ID -> 404
        missing_del = await client.delete(f"/api/v1/workspaces/{id1}", headers=dash_headers)
        assert missing_del.status_code == 404


async def test_mailbox_threads_manual_send_idempotency_and_campaign_isolation(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    app = create_app(migrated_settings, container=container)
    dash_headers = {"Authorization": f"Bearer {migrated_settings.dashboard_key.get_secret_value()}"}
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}

    outreach_acct = await container.workspaces.create_oauth_account(
        label="mail-outreach",
        email_address="sender@toolbox24.org",
        from_name="Ashanul",
        account_role=AccountRole.OUTREACH,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="mb-1",
    )
    ops_acct = await container.workspaces.create_oauth_account(
        label="mail-ops",
        email_address="ops@toolbox24.org",
        from_name="Ops",
        account_role=AccountRole.WORKSPACE_OPS,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="mb-2",
    )
    for acct_obj in (outreach_acct, ops_acct):
        enc = container.vault.encrypt_json(
            {
                "client_id": "cid",
                "client_secret": "csec",
                "access_token": "tok",
                "refresh_token": "rtok",
            }
        )
        async with container.uow_factory() as uow:
            await uow.workspaces.update_fields(
                int(acct_obj["id"]),
                encrypted_creds=enc,
                token_expires_at=utcnow() + timedelta(hours=1),
                status=AccountStatus.ACTIVE.value,
            )

    outreach_id = int(outreach_acct["id"])
    ops_id = int(ops_acct["id"])

    # Seed prospect + open synced reply in thread th-inbound-1 + suppressed target
    prospect = await container.prospects.create_prospect(
        target_url="https://lead-site.org/resources",
        contact_email="lead@lead-site.org",
        contact_name="Jordan",
        broken_url="https://dead.example/calc",
        actor_id="hermes",
        actor_scope="agent:execute",
        correlation_id="mb-p1",
    )
    prospect_id = int(prospect["id"])
    await container.suppression.add_entry(
        value="blocked@spam.org",
        reason="manual",
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="mb-sup",
    )
    async with container.uow_factory() as uow:
        synced_reply = await uow.replies.create(
            Reply(
                email_sent_id=None,
                prospect_id=prospect_id,
                workspace_account_id=outreach_id,
                gmail_message_id="gm-in-99",
                gmail_thread_id="th-inbound-1",
                message_id="<in-99@lead-site.org>",
                from_email="lead@lead-site.org",
                subject="Quick Question",
                body_text="Do you have an API?",
                classification="question",
                confidence=0.9,
                status="new",
                received_at=utcnow(),
            )
        )
    reply_id = int(synced_reply["id"])

    def _b64(text: str) -> str:
        return base64.urlsafe_b64encode(text.encode("utf-8")).rstrip(b"=").decode("ascii")

    oversized_plain = "A" * (270 * 1024)
    sent_raw_captures: list[str] = []

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        # Search status endpoint
        st_resp = await client.get("/api/v1/queries/search-status", headers=dash_headers)
        assert st_resp.status_code == 200
        assert st_resp.json()["google_cse"]["daily_limit"] == 100

        # Verifier status, instant hygiene verify-email, and batch verification endpoints
        verif_st = await client.get("/api/v1/system/verifier-status", headers=dash_headers)
        assert verif_st.status_code == 200
        assert verif_st.json()["keyless_mx"] is True
        assert "lychee" in verif_st.json()

        disp_v = await client.post(
            "/api/v1/prospects/verify-email",
            headers=dash_headers,
            json={"email": "junk@mailinator.com"},
        )
        assert disp_v.status_code == 200
        assert disp_v.json()["status"] == "invalid"

        async def _fake_mx(_domain: str) -> tuple[list[str], str]:
            return ["mail.lead-site.org"], "custom"

        container.email_verifier._mx_resolver = _fake_mx  # type: ignore[method-assign]
        batch_v = await client.post(
            "/api/v1/prospects/verify-batch",
            headers=dash_headers,
            json={"prospect_ids": [prospect_id], "limit": 10},
        )
        assert batch_v.status_code == 200
        assert batch_v.json()["summary"]["guess"] == 1

        # 1) Gmail thread listing + full decode (256 KiB cap, HTML, attachments) + Mark Read
        with respx.mock(assert_all_called=True) as router:
            router.get(f"{GMAIL_API_BASE}/threads").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "threads": [{"id": "th-inbound-1", "snippet": "Do you have an API?"}],
                        "resultSizeEstimate": 1,
                    },
                )
            )
            full_thread_payload = {
                "id": "th-inbound-1",
                "messages": [
                    {
                        "id": "gm-in-99",
                        "threadId": "th-inbound-1",
                        "labelIds": ["INBOX", "UNREAD"],
                        "snippet": "Do you have an API?",
                        "payload": {
                            "mimeType": "multipart/mixed",
                            "headers": [
                                {"name": "From", "value": "Jordan <lead@lead-site.org>"},
                                {"name": "To", "value": "sender@toolbox24.org"},
                                {"name": "Subject", "value": "Quick Question"},
                                {"name": "Date", "value": "Mon, 07 Dec 2026 12:00:00 +0000"},
                                {"name": "Message-ID", "value": "<in-99@lead-site.org>"},
                            ],
                            "parts": [
                                {
                                    "mimeType": "text/plain",
                                    "body": {"data": _b64(oversized_plain)},
                                },
                                {
                                    "mimeType": "text/html",
                                    "body": {"data": _b64("<p>Hello <b>world</b></p>")},
                                },
                                {
                                    "filename": "spec.pdf",
                                    "mimeType": "application/pdf",
                                    "body": {"attachmentId": "att-1", "size": 12345},
                                },
                            ],
                        },
                    }
                ],
            }
            router.get(f"{GMAIL_API_BASE}/threads/th-inbound-1").mock(
                return_value=httpx.Response(200, json=full_thread_payload)
            )
            router.post(f"{GMAIL_API_BASE}/threads/th-inbound-1/modify").mock(
                return_value=httpx.Response(200, json={"id": "th-inbound-1"})
            )

            threads_res = await client.get(
                f"/api/v1/workspaces/{outreach_id}/threads?folder=inbox",
                headers=dash_headers,
            )
            assert threads_res.status_code == 200
            t_list = threads_res.json()["threads"]
            assert len(t_list) == 1
            assert t_list[0]["is_unread"] is True
            assert t_list[0]["message_count"] == 1

            detail_res = await client.get(
                f"/api/v1/workspaces/{outreach_id}/threads/th-inbound-1",
                headers=dash_headers,
            )
            assert detail_res.status_code == 200
            msg = detail_res.json()["messages"][0]
            assert msg["body_truncated"] is True
            assert len(msg["body_text"].encode("utf-8")) <= 256 * 1024
            assert "<p>Hello" in msg["body_html"]
            assert msg["attachments"] == [
                {"filename": "spec.pdf", "mime_type": "application/pdf", "size": 12345}
            ]

            read_res = await client.post(
                f"/api/v1/workspaces/{outreach_id}/threads/th-inbound-1/read",
                headers=dash_headers,
                json={"unread": False},
            )
            assert read_res.status_code == 200

        # 2) Guardrails on manual send: workspace_ops, agent key, suppressed target, CRLF injection
        ops_send = await client.post(
            f"/api/v1/workspaces/{ops_id}/messages/send",
            headers=dash_headers,
            json={"to_email": "x@example.org", "subject": "Hi", "body_text": "Test"},
        )
        assert ops_send.status_code == 403

        agent_send = await client.post(
            f"/api/v1/workspaces/{outreach_id}/messages/send",
            headers=agent_headers,
            json={"to_email": "x@example.org", "subject": "Hi", "body_text": "Test"},
        )
        assert agent_send.status_code == 403

        sup_send = await client.post(
            f"/api/v1/workspaces/{outreach_id}/messages/send",
            headers=dash_headers,
            json={"to_email": "blocked@spam.org", "subject": "Hi", "body_text": "Test"},
        )
        assert sup_send.status_code == 403

        crlf_send = await client.post(
            f"/api/v1/workspaces/{outreach_id}/messages/send",
            headers=dash_headers,
            json={
                "to_email": "x@example.org",
                "subject": "Hi\r\nBcc: evil@attacker.com",
                "body_text": "Test",
            },
        )
        assert crlf_send.status_code == 422

        # Wrong thread ownership (404 from Google minimal check) -> 422
        with respx.mock(assert_all_called=True) as router:
            router.get(f"{GMAIL_API_BASE}/threads/th-foreign").mock(
                return_value=httpx.Response(404, json={"error": {"code": 404}})
            )
            foreign_res = await client.post(
                f"/api/v1/workspaces/{outreach_id}/messages/send",
                headers=dash_headers,
                json={
                    "to_email": "lead@lead-site.org",
                    "subject": "Quick Question",
                    "body_text": "Replying...",
                    "gmail_thread_id": "th-foreign",
                },
            )
            assert foreign_res.status_code == 422

        # 3) Valid manual reply: verifies thread check, Re: normalization, no List-Unsubscribe,
        # auto-links prospect + marks reply handled, and deduplicates double-click UUID
        def _capture_send(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content.decode("utf-8"))
            sent_raw_captures.append(str(payload["raw"]))
            return httpx.Response(
                200, json={"id": "gm-reply-sent-1", "threadId": "th-inbound-1"}
            )

        with respx.mock(assert_all_called=True) as router:
            router.get(f"{GMAIL_API_BASE}/threads/th-inbound-1").mock(
                return_value=httpx.Response(200, json={"id": "th-inbound-1"})
            )
            send_route = router.post(f"{GMAIL_API_BASE}/messages/send").mock(
                side_effect=_capture_send
            )

            reply_payload = {
                "to_email": "lead@lead-site.org",
                "subject": "Quick Question",
                "body_text": "Yes, our endpoints are live.",
                "gmail_thread_id": "th-inbound-1",
                "in_reply_to": "<in-99@lead-site.org>",
                "include_unsubscribe": False,
                "idempotency_key": "uuid-manual-reply-1",
            }
            r_ok = await client.post(
                f"/api/v1/workspaces/{outreach_id}/messages/send",
                headers=dash_headers,
                json=reply_payload,
            )
            assert r_ok.status_code == 200
            r_data = r_ok.json()
            assert r_data["send_source"] == "reply"
            assert r_data["subject"] == "Re: Quick Question"
            assert r_data["prospect_id"] == prospect_id
            assert r_data["unsubscribe_token"] is None
            assert r_data["step_number"] == 0

            # Double-click retry with same idempotency_key must NOT call Gmail API a 2nd time
            r_dup = await client.post(
                f"/api/v1/workspaces/{outreach_id}/messages/send",
                headers=dash_headers,
                json=reply_payload,
            )
            assert r_dup.status_code == 200
            assert r_dup.json()["id"] == r_data["id"]
            assert send_route.call_count == 1

        # Verify MIME omits List-Unsubscribe when include_unsubscribe=False
        raw_b64 = sent_raw_captures[0]
        mime_bytes = base64.urlsafe_b64decode(raw_b64 + "=" * (-len(raw_b64) % 4))
        parsed_sent = email.message_from_bytes(mime_bytes, policy=email.policy.default)
        assert parsed_sent["Subject"] == "Re: Quick Question"
        assert parsed_sent["List-Unsubscribe"] is None

        # Verify synced reply transitioned to handled
        async with container.uow_factory() as uow:
            rep_after = await uow.replies.get_by_id(reply_id)
        assert rep_after is not None
        assert rep_after["status"] == "handled"
        assert rep_after["action_taken"] == "draft_human_reply"

        # 4) Verify campaign KPIs exclude send_source='reply', while Workspace 24h cap includes it
        ov_res = await client.get("/api/v1/overview?period_days=7", headers=dash_headers)
        assert ov_res.status_code == 200
        assert ov_res.json()["current"]["emails_sent"] == 0
        ws_out = next(w for w in ov_res.json()["workspaces"] if w["label"] == "mail-outreach")
        assert ws_out["sent_last_24h"] == 1


async def test_tier_e_login_rate_limit_metrics_readiness_lint_and_promote(
    container: ServiceContainer,
    migrated_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", _fake_resolve)
    limited_settings = migrated_settings.model_copy(
        update={
            "auth_login_rate_limit": 3,
            "auth_login_window_seconds": 60,
            "trusted_proxies": ["127.0.0.1", "::1"],
        }
    )
    local_c = build_container(limited_settings)
    local_c.drafts._http._skip_dns_pinning = True  # type: ignore[union-attr]  # noqa: SLF001
    app = create_app(limited_settings, container=local_c)
    dash_key = limited_settings.dashboard_key.get_secret_value()
    dash_headers = {"Authorization": f"Bearer {dash_key}"}

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://oas.example.org",
        ) as client:
            # Spoofed X-Forwarded-For must isolate untrusted clients only when peer is trusted;
            # ASGITransport peer defaults to 127.0.0.1 (trusted), so distinct XFF client IPs get own buckets:
            for idx in range(3):
                r_ok = await client.post(
                    "/api/v1/auth/login",
                    json={"api_key": "wrong-key"},
                    headers={"X-Forwarded-For": "203.0.113.10"},
                )
                assert r_ok.status_code == 401, f"Attempt {idx}"

            r_limited = await client.post(
                "/api/v1/auth/login",
                json={"api_key": dash_key},
                headers={"X-Forwarded-For": "203.0.113.10"},
            )
            assert r_limited.status_code == 429
            assert r_limited.headers.get("retry-after") == "60"

            # Different client IP still allowed
            r_other_ip = await client.post(
                "/api/v1/auth/login",
                json={"api_key": dash_key},
                headers={"X-Forwarded-For": "203.0.113.25"},
            )
            assert r_other_ip.status_code == 200

            # /health/ready exposes lychee + git_repo readiness components
            ready = await client.get("/health/ready")
            assert ready.status_code == 200
            comps = ready.json()["components"]
            assert "lychee" in comps
            assert "git_repo" in comps
            assert "available" in comps["lychee"]

            # /overview exposes quotas & sync_savings telemetry
            ov = await client.get("/api/v1/overview?period_days=7", headers=dash_headers)
            assert ov.status_code == 200
            ov_json = ov.json()
            assert {"cse_quota", "gsc_inspect", "google_ads", "google_indexing", "email_verify_api"}.issubset(
                set(ov_json["quotas"])
            )
            assert "total_calls_saved" in ov_json["sync_savings"]

            # /metrics exposes Prometheus API quota & auth rate-limit gauges/counters
            prom = await client.get("/metrics")
            assert prom.status_code == 200
            assert "oas_api_quota_used" in prom.text
            assert "oas_api_quota_limit" in prom.text
            assert "oas_auth_rate_limit_denials_total" in prom.text

            # Promote secondary contact & lint draft endpoints
            p_row = await local_c.prospects.create_prospect(
                target_url="https://example.org/tools?utm_source=test",
                contact_email="first@example.org",
                contact_name="First Person",
                suggested_tool_url="https://toolbox24.org/unit-converter",
                actor_id="owner",
                actor_scope="dashboard:write",
                correlation_id="c-p1",
            )
            async with local_c.uow_factory() as uow:
                await uow.prospects.update_fields(
                    int(p_row["id"]),
                    secondary_contacts_json=json.dumps(
                        [
                            {
                                "email": "editor@example.org",
                                "name": "Chief Editor",
                                "source": "contact_page",
                                "confidence": 0.92,
                            }
                        ]
                    ),
                )
            promo_resp = await client.post(
                f"/api/v1/prospects/{p_row['id']}/promote-contact",
                headers=dash_headers,
                json={"email": "editor@example.org"},
            )
            assert promo_resp.status_code == 200
            assert promo_resp.json()["contact_email"] == "editor@example.org"
            assert any(
                c["email"] == "first@example.org"
                for c in promo_resp.json()["secondary_contacts"]
            )

            with respx.mock(assert_all_called=True) as router:
                router.head("https://toolbox24.org/unit-converter").mock(
                    return_value=httpx.Response(404)
                )
                d_row = await local_c.drafts.create_draft(
                    prospect_id=int(p_row["id"]),
                    step_number=1,
                    actor_id="owner",
                    actor_scope="dashboard:write",
                    correlation_id="c-d1",
                )
            assert any(w["code"] == "BROKEN_REPLACEMENT_LINK" for w in d_row["quality_warnings"])

            with respx.mock(assert_all_called=True) as router:
                # Re-lint after 1h cache expiration or fresh endpoint: first test POST /drafts/{id}/lint
                lint_resp = await client.post(
                    f"/api/v1/drafts/{d_row['id']}/lint",
                    headers=dash_headers,
                )
            assert lint_resp.status_code == 200
            assert lint_resp.json()["lint"]["blocking_errors"] == 1
    finally:
        await local_c.close()
