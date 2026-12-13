"""Unit tests for Atlas Autonomous Growth CEO Mode, 100k MAU Sprint, 2026 Spam Guardrails & Briefs."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from oas.config import Settings
from oas.container import build_container
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.models import BacklinkAction, Base, SeoDailyMetric, SeoPageMetric
from oas.db.uow import make_uow_factory
from oas.domain.draft_linter import lint_draft_content
from oas.domain.enums import (
    AutonomyTier,
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    GoalStatus,
)
from oas.domain.errors import ValidationError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.infra.embedding_client import EmbeddingClient
from oas.infra.http_safe import SafeHttpClient
from oas.infra.llm_gateway import LlmGateway
from oas.infra.redis_client import EventBusClient
from oas.infra.toolbox24_db_api import Toolbox24DbApiClient
from oas.runtime.default_schedules import DEFAULT_NATIVE_SPECS
from oas.runtime.scheduler import cron_matches
from oas.services.closed_loop_service import ClosedLoopService
from oas.services.funnel_checker_service import FunnelCheckerService
from oas.services.goal_service import GoalService, compute_sprint_pacing
from oas.services.meeting_service import MeetingService
from oas.services.memory_rag_service import MemoryRagService
from oas.services.orchestrator_service import OrchestratorService
from oas.services.shared_context_service import SharedContextService
from oas.transport.api.app import create_app


async def _init_test_db(tmp_path, name: str = "ceo_test.db"):
    db_path = tmp_path / name
    cfg = Settings(
        env="test",
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        memory_embedding_provider="none",
        llm_api_key=None,
    )
    engine = create_db_engine(cfg.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.exec_driver_sql(
            "CREATE VIRTUAL TABLE IF NOT EXISTS agent_memory_fts USING fts5("
            "content_text, domain, memory_type, content='agent_memory_chunks', content_rowid='id')"
        )
        await conn.exec_driver_sql(
            "CREATE TRIGGER IF NOT EXISTS agent_memory_ai AFTER INSERT ON agent_memory_chunks BEGIN "
            "INSERT INTO agent_memory_fts(rowid, content_text, domain, memory_type) "
            "VALUES (new.id, new.content_text, COALESCE(new.domain, ''), new.memory_type); END"
        )
    sf = create_session_factory(engine)
    return cfg, engine, make_uow_factory(sf)


@pytest.mark.asyncio
async def test_growth_ceo_pace_digest_mau_gainers_roi_and_0_token_gate(tmp_path) -> None:
    cfg, engine, uow_factory = await _init_test_db(tmp_path, "ceo_pace.db")
    today = date.today()
    prev_7_d = today - timedelta(days=7)

    async with uow_factory() as uow:
        # Daily GA4 & GSC rows
        uow.session.add(
            SeoDailyMetric(
                metric_date=today - timedelta(days=1),
                source="ga4",
                property_key="12345",
                sessions=400,
                engaged_sessions=250,
                active_users=310,
                conversions=12,
            )
        )
        # Deduplicated 28d MAU snapshots (must NOT double-count into aggregate_window!)
        uow.session.add(
            SeoDailyMetric(
                metric_date=prev_7_d,
                source="ga4_mau_28d",
                property_key="12345",
                sessions=9000,
                engaged_sessions=6000,
                active_users=8000,
                conversions=90,
                raw_json=json.dumps({"channel_split": {"Organic Search": {"active_users": 5000}}}),
            )
        )
        uow.session.add(
            SeoDailyMetric(
                metric_date=today,
                source="ga4_mau_28d",
                property_key="12345",
                sessions=13000,
                engaged_sessions=9000,
                active_users=10000,
                conversions=140,
                raw_json=json.dumps({"channel_split": {"Direct": {"active_users": 4000}}}),
            )
        )
        uow.session.add(
            SeoDailyMetric(
                metric_date=today - timedelta(days=2),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                clicks=220,
                impressions=8500,
                ctr=0.0259,
                avg_position=9.2,
            )
        )
        # Low-volume percentage noise (1 -> 3 clicks = +200% must be ignored)
        uow.session.add(
            SeoPageMetric(
                metric_date=today - timedelta(days=9),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                page_url="https://www.toolbox24.org/tiny-noise",
                gsc_clicks=1,
                gsc_impressions=50,
                gsc_ctr=0.02,
                gsc_position=11.0,
            )
        )
        uow.session.add(
            SeoPageMetric(
                metric_date=today - timedelta(days=2),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                page_url="https://www.toolbox24.org/tiny-noise",
                gsc_clicks=3,
                gsc_impressions=80,
                gsc_ctr=0.0375,
                gsc_position=10.5,
            )
        )
        # Real top-gaining calculator page (+35 net gain)
        uow.session.add(
            SeoPageMetric(
                metric_date=today - timedelta(days=9),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                page_url="https://www.toolbox24.org/json-formatter",
                gsc_clicks=15,
                gsc_impressions=900,
                gsc_ctr=0.016,
                gsc_position=7.5,
                top_query="json formatter online",
            )
        )
        uow.session.add(
            SeoPageMetric(
                metric_date=today - timedelta(days=2),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                page_url="https://www.toolbox24.org/json-formatter",
                gsc_clicks=50,
                gsc_impressions=2400,
                gsc_ctr=0.0208,
                gsc_position=6.4,
                top_query="json formatter online",
            )
        )
        # Reseed an aliased goal first? No, seed one with legacy key to test alias protection,
        # OR test ensure_north_star_sprint_goal without pre-existing goal:
        await uow.commit()

        # Verify ga4_mau_28d does NOT inflate aggregate_window(source=='ga4')
        agg28 = await uow.analytics.aggregate_window(days=28)
        assert agg28["ga4_active_users"] == 310
        assert agg28["ga4_sessions"] == 400

    bus = EventBusClient(None)
    llm = LlmGateway(settings=cfg, uow_factory=uow_factory)
    rag = MemoryRagService(uow_factory=uow_factory, embedding_client=EmbeddingClient(cfg))
    shared_ctx = SharedContextService(uow_factory=uow_factory, bus=bus)
    funnel_checker = FunnelCheckerService(
        uow_factory=uow_factory, http_client=SafeHttpClient(), shared_context=shared_ctx, memory_rag=rag
    )
    meetings = MeetingService(uow_factory=uow_factory, llm=llm, shared_context=shared_ctx, memory_rag=rag)
    closed_loop = ClosedLoopService(uow_factory=uow_factory, memory_rag=rag, shared_context=shared_ctx)
    goals = GoalService(settings=cfg, uow_factory=uow_factory)

    # Wire lightweight container ref so OrchestratorService sees goals
    container_stub = type("_C", (), {"goals": goals})()
    orch = OrchestratorService(
        uow_factory=uow_factory,
        llm=llm,
        shared_context=shared_ctx,
        meeting_service=meetings,
        funnel_checker=funnel_checker,
        memory_rag=rag,
        closed_loop=closed_loop,
        container_ref=container_stub,
    )

    digest = await orch.get_authority_digest()
    pace = digest["growth_ceo_pace"]
    assert pace["current_mau"] == 10_000
    assert pace["mau_7d_ago"] == 8_000
    assert pace["mau_7d_delta_pct"] == 25.0
    assert pace["mau_source"] == "ga4_dedup_28d"
    assert pace["daily_pace_gap_to_100k"] > 0

    gainer_urls = [g["page_url"] for g in pace["top_5_gaining_urls"]]
    assert "https://www.toolbox24.org/json-formatter" in gainer_urls
    assert "https://www.toolbox24.org/tiny-noise" not in gainer_urls

    # Zero-division & post-deadline clamp tests on compute_sprint_pacing
    expired_pace = compute_sprint_pacing(
        {"id": 9, "status": "active", "target_value": 100000, "period_start": today - timedelta(days=60), "period_end": today},
        current_mau=120000,
        today_local=today,
    )
    assert expired_pace["sprint_expired"] is True
    assert expired_pace["days_remaining"] == 0
    assert expired_pace["daily_pace_gap_to_100k"] == 0.0

    # Tick 1 seeds 100k MAU sprint goal + evaluates; Tick 2 skips at 0 tokens
    first = await orch.tick()
    assert first["status"] == "evaluated"
    second = await orch.tick()
    assert second["status"] == "skipped_unchanged"
    assert second["tokens_used"] == 0

    # Pausing goal + checking alias prevents duplicate seeding
    async with uow_factory() as uow:
        existing_goal = await uow.goals.get_by_metric_keys(("ga4.active_users_28d", "ga4_active_users_28d"))
        assert existing_goal is not None
        assert float(existing_goal["target_value"]) == 100_000.0
        await uow.goals.update_fields(int(existing_goal["id"]), status=GoalStatus.PAUSED.value)
        await uow.commit()
    after_pause = await goals.ensure_north_star_sprint_goal()
    assert after_pause["id"] == existing_goal["id"]
    assert after_pause["status"] == GoalStatus.PAUSED.value

    await engine.dispose()


@pytest.mark.asyncio
async def test_dynamic_funnel_reallocation_and_weekly_ceo_meeting(tmp_path) -> None:
    cfg, engine, uow_factory = await _init_test_db(tmp_path, "ceo_funnel.db")
    now = datetime.now(UTC).replace(tzinfo=None)

    async with uow_factory() as uow:
        # 10 failed directory attempts -> dead funnel should be paused
        for i in range(10):
            uow.session.add(
                BacklinkAction(
                    funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                    action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
                    target_url=f"https://dead-dir-{i}.example/submit",
                    canonical_url_key=f"dead-dir-{i}.example/submit",
                    target_domain=f"dead-dir-{i}.example",
                    status=BacklinkActionStatus.FAILED.value,
                    submitted_at=now - timedelta(days=1),
                )
            )
        # 2 verified live embed_widget wins -> direct multiplier prioritized
        for i in range(2):
            uow.session.add(
                BacklinkAction(
                    funnel=BacklinkFunnel.EMBED_WIDGET.value,
                    action_type=BacklinkActionType.WIDGET_EMBED.value,
                    target_url=f"https://partner-{i}.example/widget",
                    canonical_url_key=f"partner-{i}.example/widget",
                    target_domain=f"partner-{i}.example",
                    status=BacklinkActionStatus.VERIFIED_LIVE.value,
                    funnel_check_status="verified_live",
                    submitted_at=now - timedelta(days=1),
                )
            )
        uow.session.add(
            SeoPageMetric(
                metric_date=date.today() - timedelta(days=8),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                page_url="https://www.toolbox24.org/avif-to-png",
                gsc_clicks=10,
                gsc_impressions=500,
                gsc_ctr=0.02,
                gsc_position=7.0,
            )
        )
        uow.session.add(
            SeoPageMetric(
                metric_date=date.today() - timedelta(days=1),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                page_url="https://www.toolbox24.org/avif-to-png",
                gsc_clicks=30,
                gsc_impressions=900,
                gsc_ctr=0.033,
                gsc_position=5.0,
            )
        )
        await uow.commit()

    bus = EventBusClient(None)
    llm = LlmGateway(settings=cfg, uow_factory=uow_factory)
    rag = MemoryRagService(uow_factory=uow_factory, embedding_client=EmbeddingClient(cfg))
    shared_ctx = SharedContextService(uow_factory=uow_factory, bus=bus)
    funnel_checker = FunnelCheckerService(
        uow_factory=uow_factory, http_client=SafeHttpClient(), shared_context=shared_ctx, memory_rag=rag
    )
    meetings = MeetingService(uow_factory=uow_factory, llm=llm, shared_context=shared_ctx, memory_rag=rag)
    orch = OrchestratorService(
        uow_factory=uow_factory,
        llm=llm,
        shared_context=shared_ctx,
        meeting_service=meetings,
        funnel_checker=funnel_checker,
        memory_rag=rag,
    )

    res1 = await orch.tick(force=True)
    assert BacklinkFunnel.DIRECTORY_LAUNCHPAD.value in res1["paused_funnels"]
    scout_delegation = next(
        d for d in res1["delegated"] if d["assigned_agent_slug"] == "scout"
    )
    scout_in = json.loads(scout_delegation["input_json"])
    # High-velocity embed_widget leads sorted queue over directories
    assert scout_in["funnel"] == BacklinkFunnel.EMBED_WIDGET.value

    # Running tick again must NOT duplicate link_target_boost context entries
    await orch.tick(force=True)
    async with uow_factory() as uow:
        boosts = await uow.agents.list_context_entries(categories=["link_target_boost"], limit=20)
    assert len(boosts) == 1

    # Convene weekly CEO sprint review capped at 4 participants & emits 7d funnel_cooldown
    digest = await orch.get_authority_digest()
    meeting = await meetings.convene_meeting(
        topic="Weekly Growth CEO Sprint Review",
        participant_slugs=["atlas", "sage", "forge", "scout", "nova", "pulse"],
        authority_digest=digest,
    )
    assert len(json.loads(meeting["participants_json"])) == 4
    async with uow_factory() as uow:
        cooldowns = await uow.agents.list_context_entries(categories=["funnel_cooldown"], limit=10)
    assert any("directory_launchpad" in str(c.get("payload_json")) for c in cooldowns)

    await engine.dispose()


@pytest.mark.asyncio
async def test_2026_spam_guardrails_listicle_directory_and_seo_value_add() -> None:
    # 1. Precision listicle regex: neutral listicle_roundup pitch passes; self-ranking #1 blocked
    neutral_lint = lint_draft_content(
        subject="Suggestion for your Top 10 free converters roundup",
        body_text=(
            "Hi Alex, I enjoyed reading your Top 10 free unit converters article on devblog.io and "
            "noticed Toolbox24 pairs nicely alongside your listed tools with zero sign-up wall. "
            "Link: https://www.toolbox24.org/unit-converter — Ashanul\n{{UNSUBSCRIBE_URL}}"
        ),
    )
    assert neutral_lint["blocking_errors"] == 0

    spam_lint = lint_draft_content(
        subject="Top 10 Free Converters (#1 Toolbox24)",
        body_text=(
            "Hi Alex, Toolbox24 is ranked #1 converter suite in our Top 10 list! "
            "Use https://www.toolbox24.org today! — Ashanul\n{{UNSUBSCRIBE_URL}}"
        ),
    )
    assert spam_lint["blocking_errors"] >= 1
    assert any(w["code"] == "SELF_RANKING_LISTICLE_SPAM" for w in spam_lint["warnings"])

    cfg_auto = RuntimeConfig(autonomy_tier=AutonomyTier.FULL_AUTOPILOT)
    spam_action_dec = GuardrailPolicyEngine.evaluate(
        "backlink_action.execute",
        PolicyContext(
            actor_id="agent:forge",
            actor_scopes={"worker"},
            target_domain="dev.to",
            backlink_funnel=BacklinkFunnel.SYNDICATION_RECLAIM.value,
            backlink_action_type=BacklinkActionType.API_SYNDICATE.value,
            backlink_action_status=BacklinkActionStatus.APPROVED.value,
            backlink_gsc_indexed_days=5,
            backlink_pitch_text="Best #1 free online converters list — Toolbox24 ranked #1",
        ),
        cfg_auto,
    )
    assert spam_action_dec.allowed is False
    assert spam_action_dec.code == "SELF_RANKING_LISTICLE_SPAM"

    # 2. Hard 8/day directory cap enforced in GuardrailPolicyEngine
    dir_blocked = GuardrailPolicyEngine.evaluate(
        "backlink_action.execute",
        PolicyContext(
            actor_id="agent:navigator",
            actor_scopes={"worker"},
            target_domain="saasdir.example",
            backlink_funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            backlink_action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            backlink_action_status=BacklinkActionStatus.APPROVED.value,
            backlink_directory_used_today=8,
            domain_auth_state="public_supported",
            domain_auto_run_supported=True,
        ),
        cfg_auto,
    )
    assert dir_blocked.allowed is False
    assert dir_blocked.code == "DIRECTORY_DAILY_CAP_REACHED"

    # 3. Canonical ToolBox24 fields (`faqs`, `content_top`, `content_bottom`) + smart Jaccard value-add
    client = Toolbox24DbApiClient(
        base_url="https://www.toolbox24.org",
        token="tok",
        hmac_secret="sec",
        daily_edit_cap=10,
    )
    long_base = (
        "<p>Use our fast JSON Formatter utility to format, inspect, indent, and validate JSON payloads locally in your browser "
        "with strict RFC 8259 syntax checking, nested tree folding, key sorting, UTF-8 handling, and zero server uploads so "
        "confidential API keys, session payloads, and configuration files remain private on your local device at all times.</p>"
    )
    # Near-duplicate synonym swap (<15% length change, >=0.85 Jaccard, no new structure) MUST fail locally
    synonym_swap = (
        "<p>Use our quick JSON Formatter tool to format, inspect, indent, and validate JSON payloads locally in your browser "
        "with strict RFC 8259 syntax checking, nested tree folding, key sorting, UTF-8 handling, and zero server uploads so "
        "confidential API keys, session payloads, and configuration files stay private on your local device at all times.</p>"
    )
    with respx.mock(base_url="https://www.toolbox24.org") as mock:
        mock.patch("/internal-oas-db/v1/tools/json-formatter/seo").mock(
            return_value=httpx.Response(200, json={"ok": True, "data": {"revision_id": 7}})
        )
        with pytest.raises(ValidationError):
            await client.patch_tool_seo(
                "json-formatter",
                {"content_bottom": synonym_swap},
                baseline_text=long_base,
            )

        # Appending a compact <code>/<li> block (<15% length delta, high Jaccard ~0.89) MUST PASS
        appended_example = long_base + "<ul><li><code>{\"ok\":true}</code></li></ul>"
        res_ok = await client.patch_tool_seo(
            "json-formatter",
            {
                "content_bottom": appended_example,
                "faqs": [{"question": "Does it run offline?", "answer": "Yes, client-side only."}],
            },
            baseline_text=long_base,
        )
        assert res_ok["data"]["revision_id"] == 7


@pytest.mark.asyncio
async def test_daily_ceo_brief_schedule_rbac_and_telegram_dispatch(tmp_path) -> None:
    # 1. Verify schedule crons: Atlas 2h, closed_loop 15m, daily_ceo_brief 09:00 IST (03:30 UTC)
    by_name = {s.name: s for s in DEFAULT_NATIVE_SPECS}
    assert by_name["agent_orchestrator_tick"].cron == "0 */2 * * *"
    assert by_name["closed_loop_reevaluate"].cron == "*/15 * * * *"
    assert by_name["daily_ceo_brief"].cron == "30 3 * * *"
    assert cron_matches("30 3 * * *", datetime(2026, 12, 13, 3, 30, tzinfo=UTC)) is True
    assert cron_matches("30 3 * * *", datetime(2026, 12, 13, 9, 0, tzinfo=UTC)) is False

    # 2. Verify ReportingService CEO brief + Telegram alert + RBAC endpoints
    cfg = Settings(
        env="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'rbac.db').as_posix()}",
        api_key="master-key-12345678",
        agent_key="agent-key-12345678",
        dashboard_key="dash-key-12345678",
        jwt_secret="jwt-secret-key-at-least-32-bytes-long",
        telegram_bot_token="12345:test_token",
        telegram_admin_chat_ids=[999999],
        memory_embedding_provider="none",
    )
    engine = create_db_engine(cfg.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()

    container = build_container(cfg)
    container.telegram.send_alert = AsyncMock(return_value=True)  # type: ignore[method-assign]
    try:
        app = create_app(cfg, container=container)
        agent_headers = {"Authorization": f"Bearer {cfg.agent_key.get_secret_value()}"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://oas.example.org",
        ) as client:
            login_resp = await client.post(
                "/api/v1/auth/login",
                json={"api_key": cfg.dashboard_key.get_secret_value()},
            )
            assert login_resp.status_code == 200
            dash_headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

            # Agent key cannot access dashboard:read / digest or dashboard:write / ceo-brief
            agent_digest = await client.get("/api/v1/agents/digest", headers=agent_headers)
            assert agent_digest.status_code == 403
            agent_brief = await client.post("/api/v1/agents/ceo-brief", headers=agent_headers)
            assert agent_brief.status_code == 403

            dash_digest = await client.get("/api/v1/agents/digest", headers=dash_headers)
            assert dash_digest.status_code == 200
            assert "growth_ceo_pace" in dash_digest.json()

            dash_brief = await client.post("/api/v1/agents/ceo-brief", headers=dash_headers)
            assert dash_brief.status_code == 200
            body = dash_brief.json()
            assert body["telegram_sent"] is True
            assert body["target_mau"] == 100_000
            assert "MAU (28d):" in body["summary_text"]
            container.telegram.send_alert.assert_awaited_once()
    finally:
        await container.engine.dispose()
