"""Unit tests for WorkspaceOtpBroker, Gmail spam/timestamp filtering, and HTML-stripped OTP/link extraction."""

from __future__ import annotations

import json
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.db.models import WorkspaceAccount
from oas.domain.enums import GMAIL_READONLY_SCOPE, AccountAuthType, AccountRole, AccountStatus
from oas.infra.workspace_otp_broker import (
    WorkspaceOtpBroker,
    _strip_html_for_otp,
    extract_otp_code,
)


def test_extract_otp_code_strips_html_ignores_years_and_hex_colors() -> None:
    html = """
    <html>
      <head>
        <style>.btn { color: #123456; background: #998877; }</style>
        <script>var year = 2026; var hex = 0x998877;</script>
      </head>
      <body>
        <p>Copyright 2025 Futurepedia.</p>
        <p>Your verification code is <strong>482910</strong>. Enter this OTP within 10 minutes.</p>
      </body>
    </html>
    """
    stripped = _strip_html_for_otp(html)
    assert "123456" not in stripped
    assert extract_otp_code(stripped) == "482910"

    only_year_and_color = "Copyright 2026 color #654321 verification soon"
    assert extract_otp_code(only_year_and_color) is None


async def test_workspace_otp_broker_account_resolution_and_spam_safe_polling(
    container: ServiceContainer,
    migrated_settings: Settings,
) -> None:
    now_ms = int(time.time() * 1000)

    async with container.uow_factory() as uow:
        acct1 = WorkspaceAccount(
            label="outreach-main",
            auth_type=AccountAuthType.OAUTH2_INTERNAL.value,
            account_role=AccountRole.OUTREACH.value,
            email_address="team@toolbox24.org",
            domain="toolbox24.org",
            from_name="Team",
            scopes_json=json.dumps([GMAIL_READONLY_SCOPE]),
            status=AccountStatus.ACTIVE.value,
            encrypted_creds=b"enc",
        )
        acct2 = WorkspaceAccount(
            label="brand-support",
            auth_type=AccountAuthType.OAUTH2_INTERNAL.value,
            account_role=AccountRole.BOTH.value,
            email_address="support@toolbox24.org",
            domain="toolbox24.org",
            from_name="Support",
            scopes_json=json.dumps([GMAIL_READONLY_SCOPE]),
            status=AccountStatus.ACTIVE.value,
            encrypted_creds=b"enc",
        )
        uow.session.add_all([acct1, acct2])
        await uow.commit()

    fake_gmail = MagicMock()
    broker = WorkspaceOtpBroker(uow_factory=container.uow_factory, gmail_client=fake_gmail)

    # Explicit label wins -> support_email wins -> outreach fallback
    resolved_explicit = await broker.resolve_otp_account(
        preferred_label="outreach-main", support_email="support@toolbox24.org"
    )
    assert resolved_explicit is not None
    assert resolved_explicit.label == "outreach-main"

    resolved_support = await broker.resolve_otp_account(
        preferred_label=None, support_email="support@toolbox24.org"
    )
    assert resolved_support is not None
    assert resolved_support.label == "brand-support"

    # Mock Gmail listing & thread payloads: 1 stale msg, 1 wrong recipient, 1 fresh Spam OTP msg
    fake_gmail.gmail_list_threads = AsyncMock(
        return_value={"threads": [{"id": "t_stale"}, {"id": "t_fresh"}]}
    )

    async def _fake_thread(_acct_id: int, tid: str) -> dict[str, Any]:
        if tid == "t_stale":
            return {
                "id": "t_stale",
                "messages": [
                    {
                        "id": "m_old",
                        "from": "noreply@futurepedia.io",
                        "to": "support@toolbox24.org",
                        "delivered_to": "support@toolbox24.org",
                        "subject": "Your verification code",
                        "internal_date_ms": now_ms - 600_000,
                        "body_text": "Your OTP code is 111222",
                        "body_html": None,
                    }
                ],
            }
        return {
            "id": "t_fresh",
            "messages": [
                {
                    "id": "m_wrong_rcpt",
                    "from": "noreply@futurepedia.io",
                    "to": "other@example.com",
                    "delivered_to": "other@example.com",
                    "subject": "Your verification code",
                    "internal_date_ms": now_ms,
                    "body_text": "Your OTP code is 999888",
                    "body_html": None,
                },
                {
                    "id": "m_good_otp",
                    "from": "noreply@futurepedia.io",
                    "to": "support@toolbox24.org",
                    "delivered_to": "support@toolbox24.org",
                    "subject": "Futurepedia Login",
                    "internal_date_ms": now_ms,
                    "body_text": "",
                    "body_html": "<style>.x{color:#777888}</style><p>Use verification code <b>739204</b> to sign in.</p>",
                },
            ],
        }

    fake_gmail.gmail_get_thread_formatted = AsyncMock(side_effect=_fake_thread)

    async with broker.run_session(
        action_id=10,
        account=resolved_support,
        target_domain="futurepedia.io",
        initial_delay_seconds=0,
        max_polls=10,
        max_hits=2,
    ) as (broker_url, bearer_token, session):
        async with httpx.AsyncClient(trust_env=False) as client:
            # Unauthorized token rejected
            bad = await client.post(
                broker_url,
                headers={"Authorization": "Bearer wrong-token"},
                json={},
            )
            assert bad.status_code == 401

            ok = await client.post(
                broker_url,
                headers={"Authorization": f"Bearer {bearer_token}"},
                json={"hint": "login"},
            )
            assert ok.status_code == 200
            data = ok.json()
            assert data["found"] is True
            assert data["kind"] == "otp_code"
            assert data["value"] == "739204"

        assert session.polls_used == 1
        assert session.hits_returned == 1

    fake_gmail.gmail_list_threads.assert_awaited_once()
    call_kwargs = fake_gmail.gmail_list_threads.call_args.kwargs
    assert call_kwargs["include_spam_trash"] is True
    assert call_kwargs["bypass_cache"] is True
    assert "in:anywhere" in call_kwargs["query"]


async def test_workspace_otp_broker_never_prefetches_magic_links_and_flags_off_domain(
    container: ServiceContainer,
) -> None:
    now_ms = int(time.time() * 1000)
    fake_gmail = MagicMock()
    fake_gmail.gmail_list_threads = AsyncMock(
        return_value={"threads": [{"id": "t_on"}, {"id": "t_off"}]}
    )

    async def _fake_thread(_acct_id: int, tid: str) -> dict[str, Any]:
        if tid == "t_on":
            return {
                "id": "t_on",
                "messages": [
                    {
                        "id": "m_on",
                        "from": "auth@futurepedia.io",
                        "to": "support@toolbox24.org",
                        "delivered_to": "support@toolbox24.org",
                        "subject": "Confirm your Futurepedia email",
                        "internal_date_ms": now_ms,
                        "body_text": "Click to verify: https://futurepedia.io/auth/verify?token=one-time-abc",
                        "body_html": None,
                    }
                ],
            }
        return {
            "id": "t_off",
            "messages": [
                {
                    "id": "m_off",
                    "from": "noreply@futurepedia.io",
                    "to": "support@toolbox24.org",
                    "delivered_to": "support@toolbox24.org",
                    "subject": "Futurepedia verify",
                    "internal_date_ms": now_ms,
                    "body_text": "Confirm here: https://evil-redirect.example/verify?token=xyz",
                    "body_html": None,
                }
            ],
        }

    fake_gmail.gmail_get_thread_formatted = AsyncMock(side_effect=_fake_thread)
    broker = WorkspaceOtpBroker(uow_factory=container.uow_factory, gmail_client=fake_gmail)

    from oas.infra.workspace_otp_broker import ResolvedOtpAccount

    acct = ResolvedOtpAccount(account_id=1, label="brand", email_address="support@toolbox24.org")
    with (
        patch("oas.infra.workspace_otp_broker.resolve_and_validate_host", return_value="93.184.216.34"),
        patch("httpx.AsyncClient.get", side_effect=AssertionError("Must never pre-fetch magic links")),
    ):
        async with broker.run_session(
            action_id=11,
            account=acct,
            target_domain="futurepedia.io",
            initial_delay_seconds=0,
            max_polls=10,
            max_hits=2,
        ) as (_url, _tok, session):
            first = await broker.poll_once(session, initial_delay_seconds=0)
            assert first["found"] is True
            assert first["kind"] == "verify_url"
            assert first["value"] == "https://futurepedia.io/auth/verify?token=one-time-abc"

            second = await broker.poll_once(session, initial_delay_seconds=0)
            assert second["found"] is True
            assert second["kind"] == "off_domain_verify_url"

            # Hit cap (max_hits=2) stops third return
            third = await broker.poll_once(session, initial_delay_seconds=0)
            assert third["found"] is False
            assert third["cap_reached"] is True
