"""Regression tests for Office Room brief report errors, GitHub 403 handling, send idempotency, and reconciliation."""

from __future__ import annotations

import base64
import json
import re
import socket
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import (
    Draft,
    JobQueue,
    Prospect,
    Reply,
    WorkspaceAccount,
    utcnow,
)
from oas.domain.enums import (
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    DraftStatus,
    ReplyClassification,
    ReplyStatus,
)
from oas.infra.gmail_client import parse_gmail_raw_message
from oas.services.inbox_service import _is_automated_non_outreach_mail
from oas.transport.api.app import create_app


async def _make_custom_container(
    migrated_settings: Settings,
    *,
    github_token: str | None = None,
    goal_timezone: str | None = None,
) -> ServiceContainer:
    updates: dict[str, Any] = {}
    if github_token is not None:
        updates["github_token"] = SecretStr(github_token)
    if goal_timezone is not None:
        updates["goal_timezone"] = goal_timezone
    cfg = migrated_settings.model_copy(update=updates) if updates else migrated_settings
    return build_container(cfg)


def _make_b64_email(
    *,
    from_addr: str,
    to_addr: str,
    subject: str,
    body: str,
    headers: dict[str, str] | None = None,
) -> str:
    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{abs(hash((from_addr, subject, body)))}@example.org>"
    for key, val in (headers or {}).items():
        msg[key] = val
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii").rstrip("=")


@pytest.mark.asyncio
async def test_github_fork_403_transitions_to_needs_human_action_and_pauses_funnel(
    migrated_settings: Settings,
) -> None:
    """GitHub /forks 403 moves github_awesome action to Human Gate and pauses auto-retries for 24h."""
    custom = await _make_custom_container(migrated_settings, github_token="github_pat_fine_grained")
    try:
        async with custom.uow_factory() as uow:
            action, _ = await uow.backlinks.create_or_get(
                funnel=BacklinkFunnel.GITHUB_AWESOME.value,
                action_type=BacklinkActionType.GITHUB_PR.value,
                target_url="https://github.com/GenshinProfession/awesome-online-tools",
                canonical_url_key="https://github.com/GenshinProfession/awesome-online-tools",
                target_domain="github.com",
                status=BacklinkActionStatus.APPROVED.value,
                payload={
                    "repo_url": "https://github.com/GenshinProfession/awesome-online-tools",
                    "repo_slug": "GenshinProfession/awesome-online-tools",
                    "file_path": "README.md",
                    "default_branch": "main",
                    "tool_name": "JSON Formatter",
                    "tool_url": "https://toolbox24.org/json-formatter",
                    "tool_description": "Format JSON in the browser",
                    "entry_markdown": "- [Toolbox24](https://toolbox24.org/json-formatter) - Browser JSON tools.",
                },
            )
            action_id = int(action["id"])

        with respx.mock(assert_all_mocked=True) as mock_http:
            mock_http.get(
                "https://api.github.com/repos/GenshinProfession/awesome-online-tools"
            ).respond(
                200,
                json={
                    "default_branch": "main",
                    "archived": False,
                    "disabled": False,
                    "allow_forking": True,
                },
            )
            mock_http.get(
                "https://api.github.com/repos/GenshinProfession/awesome-online-tools/git/ref/heads/main"
            ).respond(200, json={"object": {"sha": "deadbeef123"}})
            mock_http.post(
                "https://api.github.com/repos/GenshinProfession/awesome-online-tools/forks"
            ).respond(
                403,
                json={"message": "Resource not accessible by personal access token"},
            )
            mock_http.get(
                re.compile(r"https://api\.github\.com/repos/[^/]+/[^/]+/contents/.*")
            ).respond(
                200,
                json={"content": base64.b64encode(b"# Awesome\n").decode("ascii"), "sha": "abc"},
            )

            result = await custom.backlinks.execute_action(
                action_id,
                actor_id="forge",
                actor_scopes={"*"},
                correlation_id="test-gh-403",
            )

        assert result["status"] == BacklinkActionStatus.NEEDS_HUMAN_ACTION.value
        assert result["needs_human_reason"] == "github_fork_forbidden"
        assert (
            result["last_paused_url"]
            == "https://github.com/GenshinProfession/awesome-online-tools/edit/main/README.md"
        )

        async with custom.uow_factory() as uow:
            cooldowns = await uow.agents.list_context_entries(categories=["funnel_cooldown"], limit=10)
            due_outbox = await uow.outbox.list_due(limit=20)

        assert len(cooldowns) == 1
        assert "github_awesome" in cooldowns[0]["payload_json"]
        assert any(ev["event_type"] == "telegram.alert" for ev in due_outbox)

        # Seed a second approved github_awesome action and verify run_automation_cycle skips execution while cooled down
        async with custom.uow_factory() as uow:
            action2, _ = await uow.backlinks.create_or_get(
                funnel=BacklinkFunnel.GITHUB_AWESOME.value,
                action_type=BacklinkActionType.GITHUB_PR.value,
                target_url="https://github.com/jeen0404/awesome-dev-tools",
                canonical_url_key="https://github.com/jeen0404/awesome-dev-tools",
                target_domain="github.com",
                status=BacklinkActionStatus.APPROVED.value,
                payload={
                    "repo_slug": "jeen0404/awesome-dev-tools",
                    "file_path": "README.md",
                    "entry_markdown": "- [Toolbox24](https://toolbox24.org) - Tools.",
                },
            )
            action2_id = int(action2["id"])

        cycle = await custom.backlinks.run_automation_cycle(
            funnels=[BacklinkFunnel.GITHUB_AWESOME.value],
            execute_approved=True,
            actor_id="worker:backlinks",
            actor_scopes={"*"},
        )
        assert cycle.get("executed_count", 0) == 0
        async with custom.uow_factory() as uow:
            a2_after = await uow.backlinks.get_by_id(action2_id)
        assert a2_after is not None and a2_after["status"] == BacklinkActionStatus.APPROVED.value
    finally:
        await custom.close()


@pytest.mark.asyncio
async def test_funnel_checker_allows_github_awesome_links_and_rejects_archived_repos(
    migrated_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Large awesome lists on github.com are not misclassified as link farms; archived repos reject cleanly."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("140.82.114.4", int(port or 443)))
        ],
    )
    custom = await _make_custom_container(migrated_settings, github_token="github_pat_test")
    try:
        links_html = " ".join(
            f'<a href="https://tool{i}.example.org">Tool {i}</a>' for i in range(280)
        )
        html_body = f"<html><body><h1>Awesome Tools</h1>{links_html}</body></html>"

        async with custom.uow_factory() as uow:
            healthy_action, _ = await uow.backlinks.create_or_get(
                funnel=BacklinkFunnel.GITHUB_AWESOME.value,
                action_type=BacklinkActionType.GITHUB_PR.value,
                target_url="https://github.com/jeen0404/awesome-dev-tools",
                canonical_url_key="https://github.com/jeen0404/awesome-dev-tools",
                target_domain="github.com",
                status=BacklinkActionStatus.PENDING_APPROVAL.value,
                payload={"repo_slug": "jeen0404/awesome-dev-tools", "file_path": "README.md"},
            )
            archived_preflight_action, _ = await uow.backlinks.create_or_get(
                funnel=BacklinkFunnel.GITHUB_AWESOME.value,
                action_type=BacklinkActionType.GITHUB_PR.value,
                target_url="https://github.com/oldowner/archived-preflight",
                canonical_url_key="https://github.com/oldowner/archived-preflight",
                target_domain="github.com",
                status=BacklinkActionStatus.PENDING_APPROVAL.value,
                payload={
                    "repo_url": "https://github.com/oldowner/archived-preflight",
                    "repo_slug": "oldowner/archived-preflight",
                    "file_path": "README.md",
                    "archived": True,
                },
            )
            archived_action, _ = await uow.backlinks.create_or_get(
                funnel=BacklinkFunnel.GITHUB_AWESOME.value,
                action_type=BacklinkActionType.GITHUB_PR.value,
                target_url="https://github.com/oldowner/archived-tools",
                canonical_url_key="https://github.com/oldowner/archived-tools",
                target_domain="github.com",
                status=BacklinkActionStatus.APPROVED.value,
                payload={
                    "repo_url": "https://github.com/oldowner/archived-tools",
                    "repo_slug": "oldowner/archived-tools",
                    "file_path": "README.md",
                    "entry_markdown": "- [Toolbox24](https://toolbox24.org) - Online tools.",
                },
            )
            healthy_id = int(healthy_action["id"])
            archived_preflight_id = int(archived_preflight_action["id"])
            archived_id = int(archived_action["id"])

        with respx.mock(assert_all_mocked=False, assert_all_called=False) as mock_http:
            mock_http.get("https://github.com/robots.txt").respond(
                200,
                text="User-agent: *\nAllow: /\n",
            )
            mock_http.get(
                re.compile(r"https://api\.github\.com/repos/[^/]+/[^/]+/contents/.*")
            ).respond(
                200,
                json={"content": base64.b64encode(b"# Awesome\n").decode("ascii"), "sha": "abc"},
            )
            mock_http.get("https://github.com/jeen0404/awesome-dev-tools").respond(
                200,
                text=html_body,
                headers={"content-type": "text/html; charset=utf-8"},
            )
            mock_http.get("https://api.github.com/repos/jeen0404/awesome-dev-tools").respond(
                200,
                json={
                    "default_branch": "main",
                    "archived": False,
                    "disabled": False,
                    "allow_forking": True,
                },
            )
            healthy_check = await custom.funnel_checker.check_funnel_preflight(healthy_id)

            mock_http.get("https://github.com/oldowner/archived-tools").respond(
                200,
                text="<html><body><h1>Archived Awesome</h1></body></html>",
                headers={"content-type": "text/html; charset=utf-8"},
            )
            mock_http.get("https://api.github.com/repos/oldowner/archived-tools").respond(
                200,
                json={
                    "default_branch": "main",
                    "archived": True,
                    "disabled": False,
                    "allow_forking": False,
                },
            )
            archived_check = await custom.funnel_checker.check_funnel_preflight(archived_preflight_id)
            exec_res = await custom.backlinks.execute_action(
                archived_id,
                actor_id="forge",
                actor_scopes={"*"},
                correlation_id="test-gh-archived",
            )

        assert healthy_check["funnel_check_status"] != "toxic_link_farm"
        assert healthy_check["funnel_check_status"] == "preflight_ok"
        assert archived_check["funnel_check_status"] == "dead_404"
        assert exec_res["status"] == BacklinkActionStatus.REJECTED.value
        assert exec_res["needs_human_reason"] == "github_repo_unavailable"
    finally:
        await custom.close()


@pytest.mark.asyncio
async def test_outreach_idempotent_send_reconciliation_phase2_cleanup_and_quiet_hours_tz(
    migrated_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Send execution reconciles existing emails_sent rows, recovers Phase 2 timeouts, and checks goal_timezone."""
    custom = await _make_custom_container(migrated_settings, goal_timezone="Asia/Dhaka")
    try:
        async with custom.uow_factory() as uow:
            acct = await uow.workspaces.create(
                WorkspaceAccount(
                    label="primary-outreach",
                    auth_type="oauth",
                    account_role="outreach",
                    email_address="outreach@toolbox24.org",
                    domain="toolbox24.org",
                    from_name="Ashanul",
                    scopes_json="[]",
                    encrypted_creds=b"test",
                    warmup_phase="week_4",
                    daily_cap=50,
                    status="active",
                )
            )
            p_sent = await uow.prospects.create(
                Prospect(
                    domain="sent.example.org",
                    target_url="https://sent.example.org/resources",
                    contact_email="editor@sent.example.org",
                    email_verification_status="verified",
                    email_verified_at=utcnow(),
                    status="qualified",
                )
            )
            p_bounce = await uow.prospects.create(
                Prospect(
                    domain="bounce.example.org",
                    target_url="https://bounce.example.org/resources",
                    contact_email="dead@bounce.example.org",
                    email_verification_status="verified",
                    email_verified_at=utcnow(),
                    status="qualified",
                )
            )
            p_timeout = await uow.prospects.create(
                Prospect(
                    domain="timeout.example.org",
                    target_url="https://timeout.example.org/resources",
                    contact_email="slow@timeout.example.org",
                    email_verification_status="verified",
                    email_verified_at=utcnow(),
                    status="qualified",
                )
            )

            async def _mk_draft(
                pid: int, subj: str, status: str, *, step_number: int = 1
            ) -> int:
                row = Draft(
                    prospect_id=pid,
                    step_number=step_number,
                    version=1,
                    is_active=True,
                    workspace_account_id=acct.id,
                    sender_domain="toolbox24.org",
                    subject=subj,
                    body_text="Hello from Toolbox24",
                    body_hash=f"hash-{pid}-{subj}",
                    status=status,
                    approved_by="owner",
                    approved_at=utcnow(),
                )
                uow.session.add(row)
                await uow.session.flush()
                return int(row.id)

            d_sent_id = await _mk_draft(int(p_sent["id"]), "Already sent", DraftStatus.QUEUED_SEND.value)
            d_bounce_id = await _mk_draft(int(p_bounce["id"]), "Bounced", DraftStatus.QUEUED_SEND.value)
            d_timeout_id = await _mk_draft(
                int(p_timeout["id"]), "Timeout recovery", DraftStatus.QUEUED_SEND.value
            )
            d_approved_id = await _mk_draft(
                int(p_sent["id"]), "Wait for dup", DraftStatus.APPROVED.value, step_number=2
            )

            # Seed existing EmailSent rows that would previously crash with ConflictError
            es_sent = await uow.outreach.reserve_send(
                draft_id=d_sent_id,
                prospect_id=int(p_sent["id"]),
                workspace_account_id=acct.id,
                step_number=1,
                sender_domain="toolbox24.org",
                from_email="outreach@toolbox24.org",
                to_email="editor@sent.example.org",
                recipient_domain="sent.example.org",
                subject="Already sent",
                message_id="<sent-1@toolbox24.org>",
                unsubscribe_token="tok-sent",
                thread_id="thr-sent",
            )
            assert es_sent is not None
            await uow.outreach.mark_sent(
                int(es_sent["id"]), gmail_message_id="gm-1", gmail_thread_id="gt-1"
            )

            es_bounce = await uow.outreach.reserve_send(
                draft_id=d_bounce_id,
                prospect_id=int(p_bounce["id"]),
                workspace_account_id=acct.id,
                step_number=1,
                sender_domain="toolbox24.org",
                from_email="outreach@toolbox24.org",
                to_email="dead@bounce.example.org",
                recipient_domain="bounce.example.org",
                subject="Bounced",
                message_id="<bounce-1@toolbox24.org>",
                unsubscribe_token="tok-bounce",
                thread_id="thr-bounce",
            )
            assert es_bounce is not None
            await uow.outreach.mark_bounced(
                int(es_bounce["id"]), bounce_type="hard", diagnostic="550 5.1.1 User unknown"
            )

        # 1. Reconcile already-sent row without raising ConflictError
        res_sent = await custom.outreach.execute_send_job(draft_id=d_sent_id, account_id=acct.id)
        assert res_sent["reconciled"] is True
        assert res_sent["status"] == "sent"
        async with custom.uow_factory() as uow:
            d_sent_after = await uow.drafts.get_by_id(d_sent_id)
            p_sent_after = await uow.prospects.get_by_id(int(p_sent["id"]))
        assert d_sent_after is not None and d_sent_after["status"] == DraftStatus.SENT.value
        assert p_sent_after is not None and p_sent_after["status"] == "contacted"

        # 2. Reconcile hard-bounced row
        res_bounce = await custom.outreach.execute_send_job(draft_id=d_bounce_id, account_id=acct.id)
        assert res_bounce["reconciled"] is True
        assert res_bounce["status"] == "bounced_hard"
        async with custom.uow_factory() as uow:
            d_bounce_after = await uow.drafts.get_by_id(d_bounce_id)
            p_bounce_after = await uow.prospects.get_by_id(int(p_bounce["id"]))
            suppressed = await uow.suppression.find_matching_values("dead@bounce.example.org")
        assert d_bounce_after is not None and d_bounce_after["status"] == DraftStatus.FAILED.value
        assert p_bounce_after is not None and p_bounce_after["status"] == "suppressed"
        assert "dead@bounce.example.org" in suppressed

        # 3. Phase 2 TimeoutError cleans up sending row so next retry won't hit ConflictError
        async def _boom_send(**_kwargs: Any) -> dict[str, str]:
            raise TimeoutError("SMTP read timed out")

        monkeypatch.setattr(custom.gmail, "send_message", _boom_send)
        with pytest.raises(TimeoutError):
            await custom.outreach.execute_send_job(draft_id=d_timeout_id, account_id=acct.id)

        async with custom.uow_factory() as uow:
            es_timeout = await uow.outreach.get_by_draft_id(d_timeout_id)
            d_timeout_after = await uow.drafts.get_by_id(d_timeout_id)
        assert es_timeout is not None and es_timeout["status"] == "failed"
        assert d_timeout_after is not None and d_timeout_after["status"] == DraftStatus.QUEUED_SEND.value

        # 4. Quiet hours uses goal_timezone (Asia/Dhaka = UTC+6), not raw UTC
        await custom.config.update_config(
            {
                "quiet_hours_enabled": True,
                "quiet_hours_start_hour": 22,
                "quiet_hours_end_hour": 7,
            },
            actor_id="test",
            actor_scope="admin",
            correlation_id="qh-test",
        )
        # Ensure at least one approved draft on a fresh step-2 prospect won't trigger send before test check
        async with custom.uow_factory() as uow:
            await uow.drafts.transition_status(
                d_approved_id, expected_status=DraftStatus.APPROVED.value, new_status=DraftStatus.PENDING.value
            )

        # At 17:00 UTC => 23:00 Asia/Dhaka => IN quiet hours!
        fixed_night = datetime(2026, 12, 13, 17, 0, tzinfo=UTC)

        class _NightDt(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return fixed_night.astimezone(tz) if tz is not None else fixed_night

        monkeypatch.setattr("oas.services.outreach_service.datetime", _NightDt)
        night_res = await custom.outreach.dispatch_approved_if_ready()
        assert night_res["skipped"] is True
        assert night_res["reason"] == "quiet_hours_active"

        # At 05:00 UTC => 11:00 Asia/Dhaka => DAYTIME (not quiet hours, falls through to no_approved_drafts)
        fixed_day = datetime(2026, 12, 13, 5, 0, tzinfo=UTC)

        class _DayDt(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return fixed_day.astimezone(tz) if tz is not None else fixed_day

        monkeypatch.setattr("oas.services.outreach_service.datetime", _DayDt)
        day_res = await custom.outreach.dispatch_approved_if_ready()
        assert day_res["reason"] == "no_approved_drafts"
    finally:
        await custom.close()


@pytest.mark.asyncio
async def test_inbox_noise_filter_and_reporting_metrics_alerts_breakdown(
    container: ServiceContainer,
) -> None:
    """Reporting excludes bounce/OOO/uncorrelated-other from replies and breaks out human gate + alerts."""
    automated_raw = _make_b64_email(
        from_addr="notifications@github.com",
        to_addr="outreach@toolbox24.org",
        subject="[owner/repo] Workflow failed",
        body="Automated CI notification",
        headers={
            "Auto-Submitted": "auto-generated",
            "List-Unsubscribe": "<https://github.com/notifications/unsubscribe>",
            "Precedence": "bulk",
        },
    )
    parsed_auto = parse_gmail_raw_message(automated_raw, gmail_id="gm-auto", thread_id="thr-auto")
    assert _is_automated_non_outreach_mail(parsed_auto) is True

    human_raw = _make_b64_email(
        from_addr="alice@example.org",
        to_addr="outreach@toolbox24.org",
        subject="Re: Resource page broken link",
        body="Thanks! I just added your tool.",
        headers={"In-Reply-To": "<orig@toolbox24.org>"},
    )
    parsed_human = parse_gmail_raw_message(human_raw, gmail_id="gm-human", thread_id="thr-human")
    assert _is_automated_non_outreach_mail(parsed_human) is False

    now = utcnow()
    async with container.uow_factory() as uow:
        acct = await uow.workspaces.create(
            WorkspaceAccount(
                label="inbox-acct",
                auth_type="oauth",
                account_role="both",
                email_address="outreach@toolbox24.org",
                domain="toolbox24.org",
                from_name="Ashanul",
                scopes_json="[]",
                encrypted_creds=b"x",
                status="active",
            )
        )
        p = await uow.prospects.create(
            Prospect(
                domain="target.example.org",
                target_url="https://target.example.org/tools",
                contact_email="alice@target.example.org",
                email_verification_status="verified",
                status="contacted",
            )
        )
        d = Draft(
            prospect_id=int(p["id"]),
            step_number=1,
            version=1,
            is_active=True,
            workspace_account_id=acct.id,
            sender_domain="toolbox24.org",
            subject="Hello",
            body_text="Hi",
            body_hash="h1",
            status=DraftStatus.SENT.value,
        )
        uow.session.add(d)
        await uow.session.flush()
        es = await uow.outreach.reserve_send(
            draft_id=int(d.id),
            prospect_id=int(p["id"]),
            workspace_account_id=acct.id,
            step_number=1,
            sender_domain="toolbox24.org",
            from_email="outreach@toolbox24.org",
            to_email="alice@target.example.org",
            recipient_domain="target.example.org",
            subject="Hello",
            message_id="<msg-1@toolbox24.org>",
            unsubscribe_token="u1",
            thread_id="t1",
        )
        assert es is not None
        await uow.outreach.mark_sent(int(es["id"]), gmail_message_id="g1", gmail_thread_id="t1")

        # 4 reply rows: only positive correlated reply counts toward replies_received
        for idx, (cls, email_id, subj) in enumerate(
            [
                (ReplyClassification.POSITIVE.value, int(es["id"]), "Re: Hello"),
                (ReplyClassification.HARD_BOUNCE.value, int(es["id"]), "Delivery Status Notification"),
                (ReplyClassification.OOO.value, int(es["id"]), "Out of office"),
                (ReplyClassification.OTHER.value, None, "GitHub notification"),
            ],
            start=1,
        ):
            await uow.replies.create(
                Reply(
                    email_sent_id=email_id,
                    prospect_id=int(p["id"]) if email_id else None,
                    workspace_account_id=acct.id,
                    gmail_message_id=f"gm-rep-{idx}",
                    message_id=f"<rep-{idx}@example.org>",
                    from_email="sender@example.org",
                    subject=subj,
                    body_text="Body",
                    classification=cls,
                    confidence=0.9,
                    status=ReplyStatus.HANDLED.value,
                    received_at=now,
                )
            )

        await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.BROWSER_FORM.value,
            target_url="https://dir.example.org/submit",
            canonical_url_key="https://dir.example.org/submit",
            target_domain="dir.example.org",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
        )
        await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.GITHUB_AWESOME.value,
            action_type=BacklinkActionType.GITHUB_PR.value,
            target_url="https://github.com/org/awesome-tools",
            canonical_url_key="https://github.com/org/awesome-tools",
            target_domain="github.com",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
        )
        await uow.agents.add_context_entry(
            author_agent_slug="forge",
            category="funnel_cooldown",
            summary_text="Cooldown github_awesome",
            payload_json=json.dumps({"funnel": "github_awesome", "reason": "github_fork_forbidden"}),
            expires_at=now + timedelta(hours=12),
        )

    await container.config.pause_outbound(
        reason="Bounce threshold exceeded",
        actor_id="test",
        actor_scope="admin",
        correlation_id="alert-test",
    )

    overview = await container.reporting.get_overview_metrics(period_days=7)
    assert overview["current"]["replies_received"] == 1
    assert overview["current"]["links_won"] == 1

    brief = await container.reporting.get_office_brief_report(log_limit=5)
    metrics = brief["metrics"]
    assert metrics["pending_human_verifications"] == 2
    assert metrics["pending_human_browser"] == 1
    assert metrics["pending_human_manual"] == 1
    alerts_joined = " | ".join(metrics.get("alerts") or [])
    assert "Outbound sending paused" in alerts_joined
    assert "github_awesome" in alerts_joined
    assert "GA4" in alerts_joined or "GSC" in alerts_joined


@pytest.mark.asyncio
async def test_nova_dry_run_skips_onpage_cycle_and_incomplete_offpage_cycle_never_keeps(
    container: ServiceContainer,
) -> None:
    """Nova dry-run doesn't open spurious onpage cycles, and incomplete/failed offpage cycles never 'keep'."""
    async with container.uow_factory() as uow:
        await uow.agents.upsert_profile(
            slug="nova",
            name="Nova",
            role_title="Technical SEO",
            department="seo",
            is_orchestrator=False,
            soul_md="# Nova",
            instructions_md="Analyze SEO",
        )
        await uow.agents.upsert_profile(
            slug="forge",
            name="Forge",
            role_title="Backlink Ops",
            department="growth",
            is_orchestrator=False,
            soul_md="# Forge",
            instructions_md="Run backlinks",
        )
        nova_task = await uow.agents.create_task(
            assigned_agent_slug="nova",
            created_by_slug="atlas",
            title="Audit meta descriptions",
            objective="Analyze homepage SEO",
        )
        failed_forge_task = await uow.agents.create_task(
            assigned_agent_slug="forge",
            created_by_slug="atlas",
            title="Submit awesome list",
            objective="Open PR",
        )
        await uow.agents.update_task_status(
            int(failed_forge_task["id"]), status="failed", error_message="403 Forbidden"
        )
        human_action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.GITHUB_AWESOME.value,
            action_type=BacklinkActionType.GITHUB_PR.value,
            target_url="https://github.com/org/awesome-dev",
            canonical_url_key="https://github.com/org/awesome-dev",
            target_domain="github.com",
            status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
        )
        due_past = utcnow() - timedelta(minutes=10)
        failed_cycle = await uow.agents.create_cycle(
            task_id=int(failed_forge_task["id"]),
            agent_slug="forge",
            channel="offpage_seo",
            entity_type="backlink_action",
            entity_id="99999",
            reevaluation_phase="immediate",
            reevaluation_due_at=due_past,
        )
        human_cycle = await uow.agents.create_cycle(
            task_id=None,
            agent_slug="forge",
            channel="offpage_seo",
            entity_type="backlink_action",
            entity_id=str(human_action["id"]),
            reevaluation_phase="immediate",
            reevaluation_due_at=due_past,
        )

    nova_res = await container.orchestrator.execute_task(int(nova_task["id"]))
    assert nova_res["status"] == "completed"

    eval_res = await container.closed_loop.evaluate_due_cycles(limit=20)
    assert len(eval_res["evaluated"]) >= 2

    async with container.uow_factory() as uow:
        nova_cycle = await uow.agents.get_cycle_by_task(int(nova_task["id"]))
        failed_cycle_after = await uow.agents.get_cycle(int(failed_cycle["id"]))
        human_cycle_after = await uow.agents.get_cycle(int(human_cycle["id"]))

    assert nova_cycle is None
    assert failed_cycle_after is not None
    assert failed_cycle_after["reevaluation_verdict"] == "discard_target"
    assert failed_cycle_after["reevaluation_phase"] == "closed"
    assert human_cycle_after is not None
    assert human_cycle_after["reevaluation_verdict"] == "escalate_human_browser"
    assert human_cycle_after["reevaluation_phase"] == "paused_human"


@pytest.mark.asyncio
async def test_reconcile_errors_dry_run_and_apply_via_rest_api(
    container: ServiceContainer,
) -> None:
    """POST /api/v1/jobs/reconcile & /agents/tasks/reconcile clear failed backlogs safely."""
    async with container.uow_factory() as uow:
        acct = await uow.workspaces.create(
            WorkspaceAccount(
                label="reconcile-acct",
                auth_type="oauth",
                account_role="outreach",
                email_address="outreach@toolbox24.org",
                domain="toolbox24.org",
                from_name="Ashanul",
                scopes_json="[]",
                encrypted_creds=b"x",
                status="active",
            )
        )
        p = await uow.prospects.create(
            Prospect(
                domain="reconcile.example.org",
                target_url="https://reconcile.example.org/links",
                contact_email="owner@reconcile.example.org",
                email_verification_status="verified",
                status="qualified",
            )
        )
        draft = Draft(
            prospect_id=int(p["id"]),
            step_number=1,
            version=1,
            is_active=True,
            workspace_account_id=acct.id,
            sender_domain="toolbox24.org",
            subject="Draft #3",
            body_text="Body",
            body_hash="draft-3-hash",
            status=DraftStatus.QUEUED_SEND.value,
        )
        uow.session.add(draft)
        await uow.session.flush()
        es = await uow.outreach.reserve_send(
            draft_id=int(draft.id),
            prospect_id=int(p["id"]),
            workspace_account_id=acct.id,
            step_number=1,
            sender_domain="toolbox24.org",
            from_email="outreach@toolbox24.org",
            to_email="owner@reconcile.example.org",
            recipient_domain="reconcile.example.org",
            subject="Draft #3",
            message_id="<d3@toolbox24.org>",
            unsubscribe_token="tok-d3",
            thread_id="thr-d3",
        )
        assert es is not None
        await uow.outreach.mark_sent(int(es["id"]), gmail_message_id="g-d3", gmail_thread_id="gt-d3")

        send_job = JobQueue(
            job_type="send_email",
            payload_json=json.dumps({"draft_id": int(draft.id), "account_id": acct.id}),
            status="failed",
            attempts=3,
            max_attempts=3,
            error_message=f"Draft #{draft.id} already has a non-retryable emails_sent row",
        )
        uow.session.add(send_job)

        action, _ = await uow.backlinks.create_or_get(
            funnel=BacklinkFunnel.GITHUB_AWESOME.value,
            action_type=BacklinkActionType.GITHUB_PR.value,
            target_url="https://github.com/impeccify/awesome-free-developer-tools",
            canonical_url_key="https://github.com/impeccify/awesome-free-developer-tools",
            target_domain="github.com",
            status=BacklinkActionStatus.APPROVED.value,
            payload={"default_branch": "main", "file_path": "README.md"},
        )
        gh_job = JobQueue(
            job_type="backlink_execute_action",
            payload_json=json.dumps({"action_id": int(action["id"])}),
            status="dead_letter",
            attempts=3,
            max_attempts=3,
            error_message=(
                "HTTPStatusError: Client error '403 Forbidden' for url "
                "'https://api.github.com/repos/impeccify/awesome-free-developer-tools/forks'"
            ),
        )
        uow.session.add(gh_job)

        await uow.agents.upsert_profile(
            slug="forge",
            name="Forge",
            role_title="Backlink Ops",
            department="growth",
            is_orchestrator=False,
            soul_md="# Forge",
            instructions_md="Run backlinks",
        )
        bad_task = await uow.agents.create_task(
            assigned_agent_slug="forge",
            created_by_slug="atlas",
            title="Fork repo",
            objective="Open PR",
        )
        await uow.agents.update_task_status(
            int(bad_task["id"]),
            status="failed",
            error_message="Client error '403 Forbidden' for url .../forks",
        )
        orphan_cycle = await uow.agents.create_cycle(
            task_id=int(bad_task["id"]),
            agent_slug="forge",
            channel="offpage_seo",
            entity_type="backlink_action",
            entity_id=str(action["id"]),
        )
        await uow.session.flush()
        send_job_id = int(send_job.id)
        gh_job_id = int(gh_job.id)

    app = create_app(container=container)
    headers = {"X-OAS-API-Key": container.settings.dashboard_key.get_secret_value()}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        dry_resp = await client.post("/api/v1/jobs/reconcile", json={"dry_run": True}, headers=headers)
        assert dry_resp.status_code == 200
        dry_data = dry_resp.json()
        assert dry_data["dry_run"] is True
        assert dry_data["summary"]["jobs_cleared"] == 2
        assert dry_data["summary"]["tasks_acknowledged"] == 1

        # Verify dry-run left DB unchanged
        async with container.uow_factory() as uow:
            j1 = await uow.jobs.get_by_id(send_job_id)
            assert j1 is not None and j1["status"] == "failed"

        apply_resp = await client.post(
            "/api/v1/jobs/reconcile",
            json={"dry_run": False, "include_all_failed_jobs": True, "acknowledge_tasks": True},
            headers=headers,
        )
        assert apply_resp.status_code == 200
        apply_data = apply_resp.json()
        assert apply_data["summary"]["jobs_cleared"] == 2
        assert apply_data["summary"]["drafts_reconciled"] == 1
        assert apply_data["summary"]["backlinks_reconciled"] == 1
        assert apply_data["summary"]["tasks_acknowledged"] == 1
        assert apply_data["summary"]["cycles_closed"] == 1

        async with container.uow_factory() as uow:
            d_after = await uow.drafts.get_by_id(int(draft.id))
            a_after = await uow.backlinks.get_by_id(int(action["id"]))
            j1_after = await uow.jobs.get_by_id(send_job_id)
            j2_after = await uow.jobs.get_by_id(gh_job_id)
            t_after = await uow.agents.get_task(int(bad_task["id"]))
            c_after = await uow.agents.get_cycle(int(orphan_cycle["id"]))

        assert d_after is not None and d_after["status"] == DraftStatus.SENT.value
        assert a_after is not None and a_after["status"] == BacklinkActionStatus.NEEDS_HUMAN_ACTION.value
        assert (
            a_after["last_paused_url"]
            == "https://github.com/impeccify/awesome-free-developer-tools/edit/main/README.md"
        )
        assert j1_after is not None and j1_after["status"] == "cancelled"
        assert j2_after is not None and j2_after["status"] == "cancelled"
        assert t_after is not None and t_after["status"] == "resolved_failed"
        assert c_after is not None and c_after["reevaluation_verdict"] == "discard_target"

        # Brief report should now reflect 0 active task/job errors
        brief_resp = await client.get("/api/v1/agents/report", headers=headers)
        assert brief_resp.status_code == 200
        brief_metrics = brief_resp.json()["metrics"]
        assert brief_metrics["failed_tasks_count"] == 0
        assert brief_metrics["failed_jobs_count"] == 0

        # Also test dedicated /api/v1/agents/tasks/reconcile endpoint
        async with container.uow_factory() as uow:
            t2 = await uow.agents.create_task(
                assigned_agent_slug="forge",
                created_by_slug="atlas",
                title="Another task",
                objective="Test task ack",
            )
            await uow.agents.update_task_status(int(t2["id"]), status="failed", error_message="err")

        ack_resp = await client.post("/api/v1/agents/tasks/reconcile", json={}, headers=headers)
        assert ack_resp.status_code == 200
        assert ack_resp.json()["acknowledged_task_ids"] == [int(t2["id"])]
