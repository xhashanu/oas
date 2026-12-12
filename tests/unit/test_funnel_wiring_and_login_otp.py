"""Tests for funnel/job wiring in OrchestratorService and OTP login/signup flow."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from oas.config import Settings
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.models import BacklinkAction, Base, TargetDomain, utcnow
from oas.db.uow import make_uow_factory
from oas.infra._browser_use_runner import _build_strict_browser_guide
from oas.infra.embedding_client import EmbeddingClient
from oas.infra.http_safe import SafeHttpClient
from oas.infra.llm_gateway import LlmGateway
from oas.infra.redis_client import EventBusClient
from oas.services.funnel_checker_service import FunnelCheckerService
from oas.services.meeting_service import MeetingService
from oas.services.memory_rag_service import MemoryRagService
from oas.services.orchestrator_service import OrchestratorService
from oas.services.shared_context_service import SharedContextService


def test_password_signup_default_and_browser_guide_distinction() -> None:
    cfg = Settings(env="test", _env_file=None)  # type: ignore[call-arg]
    assert cfg.browser_use_allow_password_signup is True

    guide_new = _build_strict_browser_guide(
        otp_enabled=True,
        otp_email="tania@toolbox24.me",
        has_portal_password=True,
        has_existing_vault_credentials=False,
        dry_run=False,
        google_sso_enabled=True,
    )
    assert "NEW SITE (NO EXISTING VAULT LOGIN)" in guide_new
    assert "NEVER set needs_human_action=true merely because a login or registration wall is shown" in guide_new

    guide_existing = _build_strict_browser_guide(
        otp_enabled=True,
        otp_email="tania@toolbox24.me",
        has_portal_password=True,
        has_existing_vault_credentials=True,
        dry_run=False,
    )
    assert "EXISTING VAULT CREDENTIALS AVAILABLE" in guide_existing


@pytest.mark.asyncio
async def test_orchestrator_tick_dedup_caps_blocked_and_moderation_cooldown(tmp_path) -> None:
    db_path = tmp_path / "test_wiring.db"
    cfg = Settings(
        env="test",
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        memory_embedding_provider="none",
        llm_api_key=None,
    )
    engine = create_db_engine(cfg.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    sf = create_session_factory(engine)
    uow_factory = make_uow_factory(sf)
    bus = EventBusClient(None)
    llm = LlmGateway(settings=cfg, uow_factory=uow_factory)
    rag = MemoryRagService(uow_factory=uow_factory, embedding_client=EmbeddingClient(cfg))
    shared_ctx = SharedContextService(uow_factory=uow_factory, bus=bus)
    funnel_checker = FunnelCheckerService(
        uow_factory=uow_factory,
        http_client=SafeHttpClient(),
        shared_context=shared_ctx,
        memory_rag=rag,
    )
    meetings = MeetingService(
        uow_factory=uow_factory, llm=llm, shared_context=shared_ctx, memory_rag=rag
    )

    mock_container = MagicMock()
    mock_container.backlinks.execute_action = AsyncMock(return_value={"id": 1, "status": "submitted"})
    mock_container.discovery.run_queries = AsyncMock(return_value={"processed": 1})
    mock_container.email_verification.verify_batch = AsyncMock(return_value={"verified": 1})
    mock_container.backlinks.discover_funnel = AsyncMock(return_value={"discovered": 1})
    mock_container.seo_audits.run_batch = AsyncMock(return_value={"audited": 1})
    mock_container.analytics.sync = AsyncMock(return_value={"status": "skipped_fresh"})

    orch = OrchestratorService(
        uow_factory=uow_factory,
        llm=llm,
        shared_context=shared_ctx,
        meeting_service=meetings,
        funnel_checker=funnel_checker,
        memory_rag=rag,
        container_ref=mock_container,
    )

    now = utcnow()
    async with uow_factory() as uow:
        uow.session.add(
            TargetDomain(
                domain="blocked.example.org",
                auth_state="blocked",
                auto_run_supported=False,
            )
        )
        # Blocked domain action -> must be skipped
        uow.session.add(
            BacklinkAction(
                funnel="directory_launchpad",
                action_type="directory_submit",
                target_url="https://blocked.example.org/submit",
                canonical_url_key="https://blocked.example.org/submit",
                target_domain="blocked.example.org",
                status="approved",
            )
        )
        # Recently checked pending_moderation (< 72h) -> must be skipped
        uow.session.add(
            BacklinkAction(
                funnel="directory_launchpad",
                action_type="directory_submit",
                target_url="https://mod.example.org/submit",
                canonical_url_key="https://mod.example.org/submit",
                target_domain="mod.example.org",
                status="submitted",
                funnel_check_status="pending_moderation",
                funnel_checked_at=now - timedelta(hours=6),
            )
        )
        # 4 approved actions -> navigator capped at 3
        for idx in range(4):
            uow.session.add(
                BacklinkAction(
                    funnel="directory_launchpad",
                    action_type="directory_submit",
                    target_url=f"https://ok{idx}.example.org/submit",
                    canonical_url_key=f"https://ok{idx}.example.org/submit",
                    target_domain=f"ok{idx}.example.org",
                    status="approved",
                    funnel_check_status="preflight_ok",
                )
            )
        await uow.commit()

    first = await orch.tick(force=True)
    nav_tasks = [t for t in first["delegated"] if t["assigned_agent_slug"] == "navigator"]
    sent_tasks = [t for t in first["delegated"] if t["assigned_agent_slug"] == "sentinel"]
    assert len(nav_tasks) == 3
    assert len(sent_tasks) == 0
    for nt in nav_tasks:
        inp = json.loads(nt["input_json"])
        assert inp["action_id"] != 1  # blocked.example.org excluded

    # Second forced tick picks up only the 4th remaining approved action (never duplicating the 3 already queued)
    second = await orch.tick(force=True)
    nav_tasks_2 = [t for t in second["delegated"] if t["assigned_agent_slug"] == "navigator"]
    assert len(nav_tasks_2) == 1

    # Third forced tick while all 4 are queued -> 0 duplicate navigator tasks
    third = await orch.tick(force=True)
    nav_tasks_3 = [t for t in third["delegated"] if t["assigned_agent_slug"] == "navigator"]
    assert len(nav_tasks_3) == 0

    # Execute a navigator task -> chains preflight -> execute -> post-verify
    funnel_checker.check_funnel_preflight = AsyncMock(return_value={"funnel_check_status": "preflight_ok"})  # type: ignore[method-assign]
    funnel_checker.verify_live_backlink_dom = AsyncMock(return_value={"funnel_check_status": "pending_moderation"})  # type: ignore[method-assign]
    done = await orch.execute_task(int(nav_tasks[0]["id"]))
    assert done["status"] == "completed"
    mock_container.backlinks.execute_action.assert_awaited_once()
    funnel_checker.verify_live_backlink_dom.assert_awaited_once()

    await engine.dispose()
