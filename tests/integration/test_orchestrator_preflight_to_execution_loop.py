"""Integration test for discovered -> Sentinel preflight -> quality-gated approve -> fan-out -> DOM verify."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from oas.container import ServiceContainer
from oas.domain.enums import (
    AutonomyTier,
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    SiteAuthState,
)
from oas.infra.http_safe import SafeHttpResponse
from oas.infra.politeness import RobotsDisallowedError


async def test_sentinel_url_vs_domain_blocking_and_full_autopilot_loop(
    container: ServiceContainer,
) -> None:
    with patch(
        "oas.services.backlink_funnel_service.resolve_and_validate_host",
        new=AsyncMock(return_value=[]),
    ):
        await _run_sentinel_loop_assertions(container)


async def _run_sentinel_loop_assertions(container: ServiceContainer) -> None:
    await container.config.update_config(
        {"autonomy_tier": AutonomyTier.FULL_AUTOPILOT.value},
        actor_id="test",
        actor_scope="admin:*",
        correlation_id="test-autopilot",
    )

    # 1. URL-level 404 rejects action ONLY (never blocks domain)
    a_404 = (
        await container.backlinks.create_manual_action(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://goodplatform.org/old-submit",
            status=BacklinkActionStatus.DISCOVERED.value,
        )
    )["action"]
    with patch.object(
        container.funnel_checker._http,
        "get",
        new=AsyncMock(return_value=SafeHttpResponse(status_code=404, url=a_404["target_url"], headers={}, text="Not found")),
    ):
        pre_404 = await container.funnel_checker.check_funnel_preflight(int(a_404["id"]))
    assert pre_404["funnel_check_status"] == "dead_404"
    assert pre_404["action"]["status"] == BacklinkActionStatus.REJECTED.value
    async with container.uow_factory() as uow:
        td_good = await uow.target_domains.get_by_domain("goodplatform.org")
        assert td_good is not None
        assert td_good["auth_state"] != SiteAuthState.BLOCKED.value

    # 2. Path-specific robots disallow rejects action ONLY (never blocks domain)
    a_rob = (
        await container.backlinks.create_manual_action(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://goodplatform.org/manage/add",
            status=BacklinkActionStatus.DISCOVERED.value,
        )
    )["action"]
    with patch.object(
        container.funnel_checker._politeness,
        "acquire",
        new=AsyncMock(side_effect=RobotsDisallowedError(a_rob["target_url"], "OAS")),
    ):
        pre_rob = await container.funnel_checker.check_funnel_preflight(int(a_rob["id"]))
    assert pre_rob["funnel_check_status"] == "robots_disallowed"
    assert pre_rob["action"]["status"] == BacklinkActionStatus.REJECTED.value

    # 3. CAPTCHA parks action in needs_human_action (never blocks domain)
    a_cap = (
        await container.backlinks.create_manual_action(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://goodplatform.org/captcha-form",
            status=BacklinkActionStatus.DISCOVERED.value,
        )
    )["action"]
    with (
        patch.object(container.funnel_checker._politeness, "acquire", new=AsyncMock(return_value=None)),
        patch.object(
            container.funnel_checker._http,
            "get",
            new=AsyncMock(
                return_value=SafeHttpResponse(
                    status_code=200,
                    url=a_cap["target_url"],
                    headers={},
                    text='<form><div class="cf-turnstile"></div></form>',
                )
            ),
        ),
    ):
        pre_cap = await container.funnel_checker.check_funnel_preflight(int(a_cap["id"]))
    assert pre_cap["funnel_check_status"] == "captcha_required"
    assert pre_cap["action"]["status"] == BacklinkActionStatus.NEEDS_HUMAN_ACTION.value

    # 4. Toxic link farm rejects action AND marks TargetDomain BLOCKED
    a_farm = (
        await container.backlinks.create_manual_action(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://spamfarm.example/submit",
            status=BacklinkActionStatus.DISCOVERED.value,
        )
    )["action"]
    with (
        patch.object(container.funnel_checker._politeness, "acquire", new=AsyncMock(return_value=None)),
        patch.object(
            container.funnel_checker._http,
            "get",
            new=AsyncMock(
                return_value=SafeHttpResponse(
                    status_code=200,
                    url=a_farm["target_url"],
                    headers={},
                    text="<html><body>Buy backlinks cheap PBN links!</body></html>",
                )
            ),
        ),
    ):
        pre_farm = await container.funnel_checker.check_funnel_preflight(int(a_farm["id"]))
    assert pre_farm["funnel_check_status"] == "toxic_link_farm"
    async with container.uow_factory() as uow:
        td_farm = await uow.target_domains.get_by_domain("spamfarm.example")
        assert td_farm is not None
        assert td_farm["auth_state"] == SiteAuthState.BLOCKED.value

    # 5. Clean public form classifies PUBLIC_SUPPORTED, approves under full_autopilot, and DOM verify accepts www.toolbox24.org
    a_clean = (
        await container.backlinks.create_manual_action(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            target_url="https://clean-dir.example/submit",
            status=BacklinkActionStatus.DISCOVERED.value,
        )
    )["action"]
    with (
        patch.object(container.funnel_checker._politeness, "acquire", new=AsyncMock(return_value=None)),
        patch.object(
            container.funnel_checker._http,
            "get",
            new=AsyncMock(
                return_value=SafeHttpResponse(
                    status_code=200,
                    url=a_clean["target_url"],
                    headers={},
                    text="<html><body><form><input name='url'/></form></body></html>",
                )
            ),
        ),
    ):
        pre_clean = await container.funnel_checker.check_funnel_preflight(int(a_clean["id"]))
    assert pre_clean["funnel_check_status"] == "preflight_ok"
    assert pre_clean["action"]["status"] == BacklinkActionStatus.PENDING_APPROVAL.value

    app_res = await container.backlinks.approve_action(
        int(a_clean["id"]),
        enqueue_execution=False,
        actor_id="agent:atlas",
        actor_scopes={"worker"},
        correlation_id="test-clean-approve",
        is_auto_cycle=True,
    )
    assert app_res["action"]["status"] == BacklinkActionStatus.APPROVED.value

    async with container.uow_factory() as uow:
        await uow.backlinks.update_fields(
            int(a_clean["id"]),
            status=BacklinkActionStatus.SUBMITTED.value,
            result_url="https://clean-dir.example/tools/toolbox24",
        )
        await uow.commit()

    with patch.object(
        container.discovery._http,
        "get",
        new=AsyncMock(
            return_value=SafeHttpResponse(
                status_code=200,
                url="https://clean-dir.example/tools/toolbox24",
                headers={},
                text='<a href="https://www.toolbox24.org/avif-to-png">ToolBox24</a>',
            )
        ),
    ):
        ver = await container.discovery.verify_backlink_action_link(int(a_clean["id"]), force=True)
    assert ver["status"] == BacklinkActionStatus.VERIFIED_LIVE.value
    assert ver["rel_attribute"] == "dofollow"
