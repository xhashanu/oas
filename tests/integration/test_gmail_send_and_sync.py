"""Integration tests for staggered send queue, transient retry reuse, RFC 8058 headers, and delta inbox sync."""

from __future__ import annotations

import base64
import email
import email.policy
import json
from datetime import timedelta
from email.message import Message

import httpx
import pytest
import respx

from oas.container import ServiceContainer
from oas.db.models import utcnow
from oas.domain.enums import AccountRole, AccountStatus, DraftStatus, ProspectStatus
from oas.infra.gmail_client import GMAIL_API_BASE


async def _seed_active_outreach_account(container: ServiceContainer) -> dict[str, object]:
    acct = await container.workspaces.create_oauth_account(
        label="outreach-primary",
        email_address="sender@toolbox24.org",
        from_name="Ashanul",
        account_role=AccountRole.OUTREACH,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="seed-acct",
    )
    enc = container.vault.encrypt_json(
        {
            "client_id": container.settings.google_oauth_client_id,
            "client_secret": container.settings.google_oauth_client_secret.get_secret_value(),
            "access_token": "valid-access-token",
            "refresh_token": "valid-refresh-token",
        }
    )
    async with container.uow_factory() as uow:
        await uow.workspaces.update_fields(
            int(acct["id"]),
            encrypted_creds=enc,
            token_expires_at=utcnow() + timedelta(hours=1),
            status=AccountStatus.ACTIVE.value,
        )
    return acct


async def _create_approved_prospect_and_draft(
    container: ServiceContainer,
    *,
    domain: str,
    email_addr: str,
    step_number: int = 1,
) -> tuple[int, int]:
    prospect = await container.prospects.create_prospect(
        target_url=f"https://{domain}/resources",
        contact_email=email_addr,
        contact_name="Alex",
        broken_url="https://dead.example/tool",
        suggested_tool_url="https://toolbox24.org/json-formatter",
        actor_id="hermes",
        actor_scope="agent:execute",
        correlation_id=f"p-{domain}",
    )
    async with container.uow_factory() as uow:
        await uow.prospects.update_fields(
            int(prospect["id"]),
            email_verification_status="verified",
            email_verification_provider="test_fixture",
            email_verified_at=utcnow(),
        )
    draft = await container.drafts.create_draft(
        prospect_id=int(prospect["id"]),
        step_number=step_number,
        sender_domain="toolbox24.org",
        actor_id="hermes",
        actor_scope="agent:execute",
        correlation_id=f"d-{domain}-{step_number}",
    )
    await container.drafts.approve_draft(
        int(draft["id"]),
        actor_id="owner",
        actor_scopes={"dashboard:write", "outreach:approve"},
        correlation_id=f"approve-{draft['id']}",
    )
    return int(prospect["id"]), int(draft["id"])


async def _get_draft(container: ServiceContainer, draft_id: int) -> dict[str, object]:
    async with container.uow_factory() as uow:
        d = await uow.drafts.get_by_id(draft_id)
        assert d is not None
        return d


async def test_staggered_enqueue_cancel_transient_retry_and_rfc8058_headers(
    container: ServiceContainer,
) -> None:
    acct = await _seed_active_outreach_account(container)
    _, draft_1_id = await _create_approved_prospect_and_draft(
        container, domain="alpha.org", email_addr="editor@alpha.org"
    )
    _, draft_2_id = await _create_approved_prospect_and_draft(
        container, domain="beta.org", email_addr="editor@beta.org"
    )

    queued = await container.outreach.enqueue_approved_sends(
        account_label="outreach-primary",
        limit=5,
        actor_id="hermes",
        actor_scope="agent:execute",
        correlation_id="corr-enqueue-1",
    )
    assert queued["enqueued"] == 2
    job_1_id, job_2_id = queued["job_ids"]

    job_1 = await container.jobs.get_job(job_1_id)
    job_2 = await container.jobs.get_job(job_2_id)
    gap = (job_2["scheduled_at"] - job_1["scheduled_at"]).total_seconds()
    assert 90 <= gap <= 180

    d1 = await _get_draft(container, draft_1_id)
    d2 = await _get_draft(container, draft_2_id)
    assert d1["status"] == DraftStatus.QUEUED_SEND.value
    assert d2["status"] == DraftStatus.QUEUED_SEND.value

    # Cancelling job_2 must revert draft_2 back to approved
    await container.jobs.cancel_job(
        job_2_id,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="corr-cancel-j2",
    )
    d2_after = await _get_draft(container, draft_2_id)
    assert d2_after["status"] == DraftStatus.APPROVED.value

    captured_raw_payloads: list[str] = []
    call_num = 0

    def gmail_send_side_effect(request: httpx.Request) -> httpx.Response:
        nonlocal call_num
        call_num += 1
        payload = json.loads(request.content.decode("utf-8"))
        captured_raw_payloads.append(str(payload["raw"]))
        if call_num == 1:
            return httpx.Response(503, text="Backend Error")
        return httpx.Response(200, json={"id": "gm-msg-1", "threadId": "gm-thread-1"})

    with respx.mock(assert_all_called=True) as router:
        router.post(f"{GMAIL_API_BASE}/messages/send").mock(side_effect=gmail_send_side_effect)

        # First attempt fails transiently with 503
        with pytest.raises(httpx.HTTPStatusError):
            await container.outreach.execute_send_job(
                draft_id=draft_1_id,
                account_id=int(acct["id"]),
                direct_send=False,
            )

        async with container.uow_factory() as uow:
            sent_row_failed = await uow.outreach.get_by_draft_id(draft_1_id)
        assert sent_row_failed is not None
        assert sent_row_failed["status"] == "failed"
        failed_email_id = int(sent_row_failed["id"])

        d1_retry_state = await _get_draft(container, draft_1_id)
        assert d1_retry_state["status"] == DraftStatus.QUEUED_SEND.value

        # Retry reuses the failed emails_sent row without IntegrityError
        res = await container.outreach.execute_send_job(
            draft_id=draft_1_id,
            account_id=int(acct["id"]),
            direct_send=False,
        )
        assert res["gmail_message_id"] == "gm-msg-1"
        assert res["gmail_thread_id"] == "gm-thread-1"

    async with container.uow_factory() as uow:
        sent_row_final = await uow.outreach.get_by_draft_id(draft_1_id)
    assert sent_row_final is not None
    assert int(sent_row_final["id"]) == failed_email_id
    assert sent_row_final["status"] == "sent"
    assert (await _get_draft(container, draft_1_id))["status"] == DraftStatus.SENT.value

    # Decode RFC 5322 + RFC 8058 payload
    raw_b64 = captured_raw_payloads[-1]
    padded = raw_b64 + "=" * (-len(raw_b64) % 4)
    mime_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
    parsed_msg: Message = email.message_from_bytes(mime_bytes, policy=email.policy.default)
    expected_unsub_url = f"https://oas.example.org/u/{sent_row_final['unsubscribe_token']}"
    list_unsub = " ".join(str(parsed_msg["List-Unsubscribe"]).split())
    assert list_unsub.startswith(f"<{expected_unsub_url}>, <mailto:")
    assert parsed_msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    payload_text = str(parsed_msg.get_payload(decode=True).decode("utf-8"))
    assert expected_unsub_url in payload_text


def _raw_b64_email(msg_text: str) -> str:
    return base64.urlsafe_b64encode(msg_text.encode("utf-8")).rstrip(b"=").decode("ascii")


async def test_inbox_delta_sync_opt_out_and_404_dsn_hard_bounce(
    container: ServiceContainer,
) -> None:
    acct = await _seed_active_outreach_account(container)
    prospect_id, draft_1_id = await _create_approved_prospect_and_draft(
        container, domain="gamma.org", email_addr="webmaster@gamma.org", step_number=1
    )
    step2_draft = await container.drafts.create_draft(
        prospect_id=prospect_id,
        step_number=2,
        sender_domain="toolbox24.org",
        actor_id="hermes",
        actor_scope="agent:execute",
        correlation_id="d-gamma-2",
    )
    await container.drafts.approve_draft(
        int(step2_draft["id"]),
        actor_id="owner",
        actor_scopes={"dashboard:write", "outreach:approve"},
        correlation_id="approve-gamma-2",
    )

    with respx.mock(assert_all_called=True) as router:
        router.post(f"{GMAIL_API_BASE}/messages/send").mock(
            return_value=httpx.Response(200, json={"id": "gm-step1", "threadId": "th-gamma-1"})
        )
        sent_res = await container.outreach.execute_send_job(
            draft_id=draft_1_id,
            account_id=int(acct["id"]),
            direct_send=True,
        )

    # Queue step 2 send job so opt-out auto-cancellation verifies both draft & job cancellation
    await container.outreach.enqueue_approved_sends(
        account_label="outreach-primary",
        limit=5,
        actor_id="hermes",
        actor_scope="agent:execute",
        correlation_id="enqueue-gamma-2",
    )

    # 1) Initial sync seeds gmail_history_id via /profile
    with respx.mock(assert_all_called=True) as router:
        router.get(f"{GMAIL_API_BASE}/profile").mock(
            return_value=httpx.Response(
                200, json={"emailAddress": "sender@toolbox24.org", "historyId": "100"}
            )
        )
        seeded = await container.inbox.sync_account(
            account_label="outreach-primary",
            actor_id="hermes",
            correlation_id="sync-seed",
        )
        assert seeded["seeded"] is True
        assert seeded["history_id"] == "100"

    # 2) Incremental history sync delivers an explicit opt-out reply
    opt_out_rfc = (
        "From: Webmaster <webmaster@gamma.org>\r\n"
        "To: sender@toolbox24.org\r\n"
        f"In-Reply-To: {sent_res['message_id']}\r\n"
        "Message-ID: <reply-1@gamma.org>\r\n"
        "Subject: Re: broken link\r\n"
        "\r\n"
        "Please unsubscribe and remove me from your mailing list.\r\n"
    )
    with respx.mock(assert_all_called=True) as router:
        router.get(f"{GMAIL_API_BASE}/history").mock(
            return_value=httpx.Response(
                200,
                json={
                    "historyId": "105",
                    "history": [
                        {
                            "messagesAdded": [
                                {"message": {"id": "in-msg-1", "labelIds": ["INBOX"]}}
                            ]
                        }
                    ],
                },
            )
        )
        router.get(f"{GMAIL_API_BASE}/messages/in-msg-1").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "in-msg-1",
                    "threadId": "th-gamma-1",
                    "labelIds": ["INBOX"],
                    "raw": _raw_b64_email(opt_out_rfc),
                },
            )
        )

        sync_out = await container.inbox.sync_account(
            account_label="outreach-primary",
            actor_id="hermes",
            correlation_id="sync-optout",
        )

    assert sync_out["auto_suppressed"] == 1
    assert sync_out["history_id"] == "105"

    detail = await container.prospects.get_prospect_detail(prospect_id)
    assert detail["prospect"]["status"] == ProspectStatus.SUPPRESSED.value
    s2 = await _get_draft(container, int(step2_draft["id"]))
    assert s2["status"] == DraftStatus.CANCELLED.value
    assert (await container.suppression.check("webmaster@gamma.org"))["suppressed"] is True

    # 3) Expired historyId -> 404 fallback + RFC 3464 hard bounce DSN correlation
    _, delta_draft_id = await _create_approved_prospect_and_draft(
        container, domain="delta.org", email_addr="deadbox@delta.org", step_number=1
    )
    with respx.mock(assert_all_called=True) as router:
        router.post(f"{GMAIL_API_BASE}/messages/send").mock(
            return_value=httpx.Response(200, json={"id": "gm-delta", "threadId": "th-delta"})
        )
        delta_sent = await container.outreach.execute_send_job(
            draft_id=delta_draft_id,
            account_id=int(acct["id"]),
            direct_send=True,
        )

    dsn_raw = (
        "From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>\r\n"
        "To: sender@toolbox24.org\r\n"
        "Message-ID: <dsn-1@googlemail.com>\r\n"
        "Subject: Delivery Status Notification (Failure)\r\n"
        "Content-Type: multipart/report; report-type=delivery-status; boundary=\"BOUND\"\r\n"
        "\r\n"
        "--BOUND\r\n"
        "Content-Type: text/plain\r\n\r\n"
        "Address not found\r\n"
        "--BOUND\r\n"
        "Content-Type: message/delivery-status\r\n\r\n"
        "Action: failed\r\n"
        "Status: 5.1.1\r\n"
        "Final-Recipient: rfc822; deadbox@delta.org\r\n"
        f"Original-Message-ID: {delta_sent['message_id']}\r\n"
        "Diagnostic-Code: smtp; 550-5.1.1 The email account does not exist\r\n"
        "--BOUND--\r\n"
    )
    with respx.mock(assert_all_called=True) as router:
        router.get(f"{GMAIL_API_BASE}/history").mock(
            return_value=httpx.Response(404, json={"error": {"code": 404}})
        )
        router.get(f"{GMAIL_API_BASE}/messages").mock(
            return_value=httpx.Response(200, json={"messages": [{"id": "dsn-msg-1"}]})
        )
        router.get(f"{GMAIL_API_BASE}/profile").mock(
            return_value=httpx.Response(
                200, json={"emailAddress": "sender@toolbox24.org", "historyId": "200"}
            )
        )
        router.get(f"{GMAIL_API_BASE}/messages/dsn-msg-1").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": "dsn-msg-1",
                    "threadId": "th-delta",
                    "labelIds": ["INBOX"],
                    "raw": _raw_b64_email(dsn_raw),
                },
            )
        )

        dsn_sync = await container.inbox.sync_account(
            account_label="outreach-primary",
            actor_id="hermes",
            correlation_id="sync-dsn-fallback",
        )

    assert dsn_sync["bounces"] == 1
    assert dsn_sync["history_id"] == "200"
    assert (await container.suppression.check("deadbox@delta.org"))["suppressed"] is True
    async with container.uow_factory() as uow:
        bounced_email = await uow.outreach.get_by_draft_id(delta_draft_id)
    assert bounced_email is not None
    assert bounced_email["status"] == "bounced_hard"
