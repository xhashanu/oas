"""Integration tests for EmailVerificationService cache, daily quota, suppression, and worker quiet hours."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
import respx
from pydantic import SecretStr

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import utcnow
from oas.domain.enums import (
    AccountRole,
    AccountStatus,
    DraftStatus,
    EmailVerificationStatus,
    ProspectStatus,
)
from oas.domain.errors import PolicyDeniedError, TransientVerificationError
from oas.infra.email_verifier import EmailVerifier
from oas.infra.gmail_client import GMAIL_API_BASE
from oas.runtime.worker import WorkerRuntime
from oas.services.email_verification_service import EmailVerificationService


async def _fake_mx_custom(domain: str) -> tuple[list[str], str]:
    if domain.endswith(".invalid"):
        return [], "none"
    return ["mail.partner.org"], "custom"


async def test_verification_cache_daily_quota_and_invalid_auto_suppression(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    cfg = migrated_settings.model_copy(
        update={
            "reoon_api_key": SecretStr("reoon-test-key"),
            "verify_api_daily_limit": 1,
        }
    )
    verifier = EmailVerifier(
        reoon_api_key="reoon-test-key",
        mx_resolver=_fake_mx_custom,
    )
    svc = EmailVerificationService(
        settings=cfg,
        uow_factory=container.uow_factory,
        verifier=verifier,
    )

    p_valid = await container.prospects.create_prospect(
        target_url="https://partner.org/links",
        contact_email="jane.doe@partner.org",
        contact_name="Jane Doe",
        broken_url="https://dead.example/1",
        suggested_tool_url="https://toolbox24.org/torque-converter",
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="v1",
    )
    p_other = await container.prospects.create_prospect(
        target_url="https://partner2.org/links",
        contact_email="alex@partner2.org",
        broken_url="https://dead.example/2",
        suggested_tool_url="https://toolbox24.org/torque-converter",
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="v2",
    )
    p_disposable = await container.prospects.create_prospect(
        target_url="https://junk.org/links",
        contact_email="throw@mailinator.com",
        broken_url="https://dead.example/3",
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="v3",
    )

    # 1) First prospect uses 1 daily API credit and caches result for 30 days
    with respx.mock(assert_all_called=True) as router:
        route = router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
            return_value=httpx.Response(
                200, json={"status": "safe", "is_safe_to_send": True, "is_catch_all": False}
            )
        )
        res1 = await svc.verify_prospect(int(p_valid["id"]))
        assert res1["prospect"]["email_verification_status"] == "verified"
        assert res1["prospect"]["email_verification_provider"] == "reoon"
        assert route.call_count == 1

        # Repeating verify_email hits 30-day api_response_cache (0 extra API calls)
        cached_res = await svc.verify_email("jane.doe@partner.org")
        assert cached_res.cached is True
        assert route.call_count == 1

    # Domain pattern learned into domain_email_intel
    async with container.uow_factory() as uow:
        intel = await uow.domain_intel.get_by_domain("partner.org")
    assert intel is not None
    assert intel["learned_pattern"] == "{first}.{last}"

    # 2) Second prospect hits daily quota limit (1/1) -> degrades cleanly to 'guess'
    res2 = await svc.verify_prospect(int(p_other["id"]))
    assert res2["prospect"]["email_verification_status"] == "guess"
    assert "daily_api_quota_reached" in res2["prospect"]["email_verification_detail"]

    # 3) Disposable address caught at Tier 0 -> 'invalid' + auto-suppressed (never hits API)
    res3 = await svc.verify_prospect(int(p_disposable["id"]))
    assert res3["prospect"]["email_verification_status"] == "invalid"
    assert res3["prospect"]["status"] == ProspectStatus.SUPPRESSED.value
    sup = await container.suppression.check("throw@mailinator.com")
    assert sup["suppressed"] is True

    # Status endpoint reports quota & counts
    status = await svc.get_verifier_status()
    assert status["daily_quota"]["used"] == 1
    assert status["daily_quota"]["limit"] == 1
    assert status["prospect_counts"]["verified"] >= 1
    assert status["prospect_counts"]["invalid"] >= 1


async def test_stale_reverification_quiet_hours_reschedule_and_manual_send_gate(
    migrated_settings: Settings,
) -> None:
    cfg = migrated_settings.model_copy(
        update={
            "reoon_api_key": SecretStr("reoon-test-key"),
            "goal_timezone": "UTC",
        }
    )
    c = build_container(cfg)
    try:
        # Inject custom mx resolver into verifier so test needs no real DNS
        c.email_verifier._mx_resolver = _fake_mx_custom  # type: ignore[method-assign]

        acct = await c.workspaces.create_oauth_account(
            label="outreach-qh",
            email_address="sender@toolbox24.org",
            from_name="Ashanul",
            account_role=AccountRole.OUTREACH,
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="qh-ws",
        )
        enc = c.vault.encrypt_json(
            {
                "client_id": "cid",
                "client_secret": "csec",
                "access_token": "tok",
                "refresh_token": "rtok",
            }
        )
        async with c.uow_factory() as uow:
            await uow.workspaces.update_fields(
                int(acct["id"]),
                encrypted_creds=enc,
                token_expires_at=utcnow() + timedelta(hours=1),
                status=AccountStatus.ACTIVE.value,
            )

        # 1) Cold manual send blocked on unverified target; inbound reply is exempt
        with respx.mock(assert_all_called=True) as router:
            router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
                return_value=httpx.Response(200, json={"status": "unknown"})
            )
            with pytest.raises(PolicyDeniedError, match="EMAIL_NOT_VERIFIED"):
                await c.outreach.send_manual_email(
                    account_id=int(acct["id"]),
                    to_email="cold@partner.org",
                    subject="Cold note",
                    body_text="Hello there",
                    actor_id="owner",
                    actor_scopes={"outreach:approve"},
                )

        with respx.mock(assert_all_called=True) as router:
            router.get(f"{GMAIL_API_BASE}/threads/th-reply-1").mock(
                return_value=httpx.Response(200, json={"id": "th-reply-1"})
            )
            router.post(f"{GMAIL_API_BASE}/messages/send").mock(
                return_value=httpx.Response(200, json={"id": "gm-r1", "threadId": "th-reply-1"})
            )
            rep_sent = await c.outreach.send_manual_email(
                account_id=int(acct["id"]),
                to_email="unverified-reply@partner.org",
                subject="Re: Hello",
                body_text="Thanks for reaching out.",
                gmail_thread_id="th-reply-1",
                actor_id="owner",
                actor_scopes={"outreach:approve"},
            )
            assert rep_sent["status"] == "sent"

        # 2) Quiet-hours worker job defers without burning attempts
        now_hour = utcnow().hour
        end_hour = (now_hour + 2) % 24
        await c.config.update_config(
            {
                "quiet_hours_enabled": True,
                "quiet_hours_start_hour": now_hour,
                "quiet_hours_end_hour": end_hour,
            },
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="qh-cfg",
        )
        p = await c.prospects.create_prospect(
            target_url="https://partner.org/qh",
            contact_email="verified-qh@partner.org",
            broken_url="https://dead.example/qh",
            suggested_tool_url="https://toolbox24.org/torque-converter",
            actor_id="test",
            actor_scope="admin:*",
            correlation_id="qh-p",
        )
        async with c.uow_factory() as uow:
            await uow.prospects.update_fields(
                int(p["id"]),
                email_verification_status=EmailVerificationStatus.VERIFIED.value,
                email_verification_provider="reoon",
                email_verified_at=utcnow(),
            )
        d = await c.drafts.create_draft(
            prospect_id=int(p["id"]),
            step_number=1,
            sender_domain="toolbox24.org",
            actor_id="hermes",
            actor_scope="agent:mcp",
            correlation_id="qh-d",
        )
        await c.drafts.approve_draft(
            int(d["id"]),
            actor_id="owner",
            actor_scopes={"outreach:approve"},
            correlation_id="qh-app",
        )
        queued = await c.outreach.enqueue_approved_sends(
            account_label="outreach-qh",
            limit=5,
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="qh-q",
        )
        job_id = int(queued["job_ids"][0])

        worker = WorkerRuntime(c, concurrency=1, worker_prefix="qh")
        did_work = await worker.process_one_job()
        assert did_work is True

        job_after = await c.jobs.get_job(job_id)
        assert job_after is not None
        assert job_after["status"] == "queued"
        assert job_after["attempts"] == 0
        assert job_after["scheduled_at"] > utcnow()

        async with c.uow_factory() as uow:
            draft_after = await uow.drafts.get_by_id(int(d["id"]))
        assert draft_after is not None
        assert draft_after["status"] == DraftStatus.QUEUED_SEND.value

        # 3) Stale >30d verification returning invalid cancels draft cleanly
        await c.config.update_config(
            {"quiet_hours_enabled": False},
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="qh-off",
        )
        async with c.uow_factory() as uow:
            await uow.prospects.update_fields(
                int(p["id"]),
                email_verified_at=utcnow() - timedelta(days=35),
            )
        with respx.mock(assert_all_called=True) as router:
            router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
                return_value=httpx.Response(503, text="Temporarily down")
            )
            with pytest.raises(TransientVerificationError):
                await c.outreach.execute_send_job(draft_id=int(d["id"]), account_id=int(acct["id"]))

        with respx.mock(assert_all_called=True) as router:
            router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
                return_value=httpx.Response(200, json={"status": "invalid"})
            )
            stale_res = await c.outreach.execute_send_job(
                draft_id=int(d["id"]), account_id=int(acct["id"])
            )
            assert stale_res["skipped"] is True
            assert stale_res["reason"] == "invalid_after_reverification"

        async with c.uow_factory() as uow:
            cancelled_d = await uow.drafts.get_by_id(int(d["id"]))
            sup_entry = await c.suppression.check("verified-qh@partner.org")
        assert cancelled_d is not None
        assert cancelled_d["status"] == DraftStatus.CANCELLED.value
        assert sup_entry["suppressed"] is True
    finally:
        await c.close()
