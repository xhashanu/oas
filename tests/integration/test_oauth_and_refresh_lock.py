"""Integration tests for Workspace OAuth2 PKCE, refresh-token preservation, and lock coalescing."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

from oas.container import ServiceContainer
from oas.db.models import utcnow
from oas.domain.enums import AccountRole, AccountStatus
from oas.domain.errors import PolicyDeniedError, WorkspaceAuthError
from oas.infra.gmail_client import GOOGLE_REVOKE_URL, GOOGLE_TOKEN_URL
from oas.services.workspace_service import GOOGLE_USERINFO_URL


async def test_oauth_pkce_preserves_refresh_token_and_rejects_state_replay(
    container: ServiceContainer,
) -> None:
    acct = await container.workspaces.create_oauth_account(
        label="outreach-main",
        email_address="outreach@toolbox24.org",
        from_name="Ashanul",
        account_role=AccountRole.OUTREACH,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="corr-oauth-1",
    )
    assert acct["status"] == AccountStatus.NEEDS_REAUTH.value
    assert acct["account_role"] == AccountRole.OUTREACH.value

    auth_url = await container.workspaces.build_oauth_authorize_url(
        int(acct["id"]), actor_id="owner"
    )
    parsed = urlparse(auth_url)
    qs = parse_qs(parsed.query)
    assert qs["access_type"] == ["offline"]
    assert qs["prompt"] == ["consent"]
    assert qs["code_challenge_method"] == ["S256"]
    assert len(qs["code_challenge"][0]) >= 40
    assert qs["login_hint"] == ["outreach@toolbox24.org"]
    state_1 = qs["state"][0]

    with respx.mock(assert_all_called=True) as router:
        router.post(GOOGLE_TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "access-1",
                    "refresh_token": "refresh-original",
                    "expires_in": 3600,
                    "scope": "https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/gmail.readonly",
                },
            )
        )
        router.get(GOOGLE_USERINFO_URL).mock(
            return_value=httpx.Response(200, json={"email": "outreach@toolbox24.org"})
        )

        completed = await container.workspaces.complete_oauth_callback(
            code="code-1",
            state=state_1,
            correlation_id="corr-oauth-2",
        )
        assert completed["status"] == AccountStatus.ACTIVE.value

    # Replaying single-use state must fail
    with pytest.raises(WorkspaceAuthError, match="Invalid or expired"):
        await container.workspaces.complete_oauth_callback(
            code="code-replay",
            state=state_1,
            correlation_id="corr-oauth-replay",
        )

    # Re-consent without refresh_token in Google's payload must preserve prior refresh_token
    auth_url_2 = await container.workspaces.build_oauth_authorize_url(
        int(acct["id"]), actor_id="owner"
    )
    state_2 = parse_qs(urlparse(auth_url_2).query)["state"][0]

    with respx.mock(assert_all_called=True) as router:
        router.post(GOOGLE_TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "access-2",
                    "expires_in": 3600,
                },
            )
        )
        router.get(GOOGLE_USERINFO_URL).mock(
            return_value=httpx.Response(200, json={"email": "outreach@toolbox24.org"})
        )

        completed_2 = await container.workspaces.complete_oauth_callback(
            code="code-2",
            state=state_2,
            correlation_id="corr-oauth-3",
        )
        assert completed_2["status"] == AccountStatus.ACTIVE.value

    async with container.uow_factory() as uow:
        row = await uow.workspaces.get_by_id(int(acct["id"]))
        assert row is not None
        decrypted = container.vault.decrypt_json(row.encrypted_creds)
    assert decrypted["access_token"] == "access-2"
    assert decrypted["refresh_token"] == "refresh-original"


async def test_oauth_callback_rejects_mismatched_google_email(
    container: ServiceContainer,
) -> None:
    acct = await container.workspaces.create_oauth_account(
        label="outreach-mismatch",
        email_address="expected@toolbox24.org",
        from_name="Ashanul",
        account_role=AccountRole.OUTREACH,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="corr-mismatch-1",
    )
    auth_url = await container.workspaces.build_oauth_authorize_url(
        int(acct["id"]), actor_id="owner"
    )
    state = parse_qs(urlparse(auth_url).query)["state"][0]

    with respx.mock(assert_all_called=True) as router:
        router.post(GOOGLE_TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "access-wrong",
                    "refresh_token": "refresh-wrong",
                    "expires_in": 3600,
                },
            )
        )
        router.get(GOOGLE_USERINFO_URL).mock(
            return_value=httpx.Response(200, json={"email": "attacker@toolbox24.org"})
        )

        with pytest.raises(WorkspaceAuthError, match="does not match expected"):
            await container.workspaces.complete_oauth_callback(
                code="code-wrong",
                state=state,
                correlation_id="corr-mismatch-2",
            )


async def test_concurrent_token_refresh_single_flight_and_role_isolation(
    container: ServiceContainer,
) -> None:
    acct = await container.workspaces.create_oauth_account(
        label="ops-only",
        email_address="ops@toolbox24.org",
        from_name="Ashanul Ops",
        account_role=AccountRole.WORKSPACE_OPS,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="corr-ops-1",
    )
    # Seed expired token directly in vault and activate slot
    expired_creds = container.vault.encrypt_json(
        {
            "client_id": container.settings.google_oauth_client_id,
            "client_secret": container.settings.google_oauth_client_secret.get_secret_value(),
            "access_token": "stale-token",
            "refresh_token": "refresh-ops",
        }
    )
    async with container.uow_factory() as uow:
        await uow.workspaces.update_fields(
            int(acct["id"]),
            encrypted_creds=expired_creds,
            token_expires_at=utcnow() - timedelta(minutes=10),
            status=AccountStatus.ACTIVE.value,
        )

    async def slow_token_response(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(
            200,
            json={"access_token": "fresh-single-flight-token", "expires_in": 3600},
        )

    with respx.mock(assert_all_called=True) as router:
        token_route = router.post(GOOGLE_TOKEN_URL).mock(side_effect=slow_token_response)

        results = await asyncio.gather(
            *(container.gmail._ensure_access_token(int(acct["id"])) for _ in range(8))
        )

    assert token_route.call_count == 1
    assert all(tok == "fresh-single-flight-token" for tok, _ in results)

    # Confirm workspace_ops scopes omit gmail.send and outreach dispatch is denied
    scopes = json.loads(json.dumps(acct["scopes"]))
    assert "https://www.googleapis.com/auth/gmail.send" not in scopes
    with pytest.raises(PolicyDeniedError, match="workspace_ops"):
        await container.outreach.enqueue_approved_sends(
            account_label="ops-only",
            actor_id="hermes",
            actor_scope="agent:execute",
            correlation_id="corr-ops-deny",
        )


async def test_proactive_token_health_sweep_and_revoke_on_delete(
    container: ServiceContainer,
) -> None:
    # Account A: expiring in 10 minutes -> sweep proactively refreshes
    acct_exp = await container.workspaces.create_oauth_account(
        label="expiring-soon",
        email_address="soon@toolbox24.org",
        from_name="Soon",
        account_role=AccountRole.WORKSPACE_OPS,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="sweep-a",
    )
    # Account B: active but missing refresh_token -> sweep flags needs_reauth & emits Telegram alert
    acct_broken = await container.workspaces.create_oauth_account(
        label="broken-grant",
        email_address="broken@toolbox24.org",
        from_name="Broken",
        account_role=AccountRole.WORKSPACE_OPS,
        actor_id="owner",
        actor_scope="dashboard:write",
        correlation_id="sweep-b",
    )
    async with container.uow_factory() as uow:
        await uow.workspaces.update_fields(
            int(acct_exp["id"]),
            encrypted_creds=container.vault.encrypt_json(
                {
                    "client_id": container.settings.google_oauth_client_id,
                    "client_secret": container.settings.google_oauth_client_secret.get_secret_value(),
                    "access_token": "old-tok",
                    "refresh_token": "rtok-soon",
                }
            ),
            token_expires_at=utcnow() + timedelta(minutes=10),
            status=AccountStatus.ACTIVE.value,
        )
        await uow.workspaces.update_fields(
            int(acct_broken["id"]),
            encrypted_creds=container.vault.encrypt_json({"access_token": "only-access"}),
            token_expires_at=utcnow() + timedelta(minutes=45),
            status=AccountStatus.ACTIVE.value,
        )

    with respx.mock(assert_all_called=True) as router:
        router.post(GOOGLE_TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={"access_token": "refreshed-tok", "expires_in": 3600},
            )
        )
        sweep = await container.workspaces.sweep_token_health(refresh_window_minutes=30)

    assert sweep["refreshed_count"] == 1
    assert sweep["needs_reauth_count"] == 1
    assert sweep["needs_reauth"][0]["label"] == "broken-grant"

    broken_after = await container.workspaces.get_account(int(acct_broken["id"]))
    assert broken_after["status"] == AccountStatus.NEEDS_REAUTH.value

    async with container.uow_factory() as uow:
        due = await uow.outbox.list_due(limit=20)
    assert any(
        e["event_type"] == "telegram.alert" and "broken-grant" in e["payload_json"]
        for e in due
    )

    # Deleting acct_exp must best-effort revoke its refresh token via oauth2.googleapis.com/revoke
    with respx.mock(assert_all_called=True) as router:
        revoke_route = router.post(GOOGLE_REVOKE_URL).mock(
            return_value=httpx.Response(200, json={})
        )
        del_res = await container.workspaces.delete_account(
            int(acct_exp["id"]),
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="del-revoke-1",
        )
    assert del_res["deleted"] is True
    assert del_res["google_revoked"] is True
    assert revoke_route.call_count == 1
