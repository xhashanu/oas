"""Unit tests for ClosedLoopService, ToolBox24 DB Bridge HMAC, OasDbToolAccessor, and full_autopilot."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from oas.agents.oas_db_accessor import OasDbToolAccessor
from oas.config import Settings
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.models import Base
from oas.db.uow import make_uow_factory
from oas.domain.enums import (
    AutonomyTier,
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    DraftStatus,
    EmailVerificationStatus,
)
from oas.domain.errors import ConflictError, PolicyDeniedError, ValidationError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.infra.toolbox24_db_api import Toolbox24DbApiClient, sign_bridge_request
from oas.services.closed_loop_service import ClosedLoopService


def test_canonical_hmac_signing_parity() -> None:
    sig = sign_bridge_request(
        secret="hmac-secret-123",
        timestamp="1765584000",
        method="PATCH",
        url="https://www.toolbox24.org/internal-oas-db/v1/tools/meter-to-foot/seo?language=english&b=2",
        raw_body=b'{"meta_title":"Meters to Feet"}',
    )
    assert len(sig) == 64
    # Order of query params must not affect signature
    sig_reordered = sign_bridge_request(
        secret="hmac-secret-123",
        timestamp="1765584000",
        method="PATCH",
        url="https://www.toolbox24.org/internal-oas-db/v1/tools/meter-to-foot/seo/?b=2&language=english",
        raw_body=b'{"meta_title":"Meters to Feet"}',
    )
    assert sig == sig_reordered


@pytest.mark.asyncio
async def test_toolbox24_db_client_guards_and_contracts() -> None:
    client = Toolbox24DbApiClient(
        base_url="https://www.toolbox24.org",
        token="bearer-tok",
        hmac_secret="hmac-sec",
        daily_edit_cap=2,
    )
    with pytest.raises(ValidationError):
        await client.patch_tool_seo("meter-to-foot", {"content_bottom": "<script>alert(1)</script>"})
    with pytest.raises(ValidationError):
        await client.patch_tool_seo("meter-to-foot", {"schema_json": {"@type": "WebApplication"}})
    with pytest.raises(ValidationError):
        await client.patch_tool_seo(
            "meter-to-foot",
            {"internal_links_json": [{"href": "https://evil.example/phish", "anchor": "Bad"}]},
        )

    with respx.mock(base_url="https://www.toolbox24.org") as mock:
        mock.patch("/internal-oas-db/v1/tools/meter-to-foot/seo").mock(
            return_value=httpx.Response(200, json={"ok": True, "data": {"revision_id": 42}})
        )
        mock.post("/internal-oas-db/v1/tools/meter-to-foot/rollback").mock(
            return_value=httpx.Response(200, json={"ok": True, "data": {"restored_revision_id": 42}})
        )
        mock.patch("/internal-oas-db/v1/tools/meter-to-foot/indexability").mock(
            return_value=httpx.Response(200, json={"ok": True, "data": {"is_indexable": True}})
        )
        r1 = await client.patch_tool_seo("meter-to-foot", {"meta_title": "Meter to Foot Converter"}, cycle_id=1)
        assert r1["data"]["revision_id"] == 42
        r2 = await client.patch_tool_seo("meter-to-foot", {"meta_title": "Meters to Feet"}, cycle_id=1)
        assert r2["data"]["revision_id"] == 42
        with pytest.raises(PolicyDeniedError):
            await client.patch_tool_seo("meter-to-foot", {"meta_title": "Third edit blocked"})
        rb = await client.rollback_tool_seo("meter-to-foot", revision_id=42)
        assert rb["data"]["restored_revision_id"] == 42
        idx = await client.rotate_indexability("meter-to-foot", is_indexable=True, swap_out_slug="old-slug")
        assert idx["data"]["is_indexable"] is True


@pytest.mark.asyncio
async def test_oas_db_accessor_hard_denies_secrets_and_restricted_tables(tmp_path) -> None:
    db_path = tmp_path / "accessor.db"
    engine = create_db_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    uow_factory = make_uow_factory(create_session_factory(engine))
    accessor = OasDbToolAccessor(uow_factory)

    with pytest.raises(PolicyDeniedError):
        await accessor.query(table="portal_credentials")
    with pytest.raises(PolicyDeniedError):
        await accessor.query(table="workspace_accounts")
    with pytest.raises(PolicyDeniedError):
        await accessor.query(table="system_config")
    with pytest.raises(PolicyDeniedError):
        await accessor.mutate(table="drafts", operation="create", payload={}, agent_slug="quill")

    res = await accessor.mutate(
        table="query_queue",
        operation="create",
        payload={"query_text": "best unit converter resources", "priority": 70},
        agent_slug="scout",
    )
    assert res["item"]["query_text"] == "best unit converter resources"
    listed = await accessor.query(table="query_queue", limit=10)
    assert listed["count"] == 1
    await engine.dispose()


def test_full_autopilot_guardrails_and_strict_gates() -> None:
    cfg = RuntimeConfig(autonomy_tier=AutonomyTier.FULL_AUTOPILOT)

    # Step 1 cold draft allowed ONLY when strictly verified + 0 lint errors
    ok_dec = GuardrailPolicyEngine.evaluate(
        "draft.approve",
        PolicyContext(
            actor_id="agent:quill",
            actor_scopes={"worker"},
            draft_status=DraftStatus.PENDING,
            draft_step_number=1,
            email_verification_status=EmailVerificationStatus.VERIFIED,
            quality_blocking_errors=0,
            target_email="editor@example.edu",
            target_domain="example.edu",
        ),
        cfg,
    )
    assert ok_dec.allowed is True

    # Guess email blocked even in full_autopilot
    guess_dec = GuardrailPolicyEngine.evaluate(
        "draft.approve",
        PolicyContext(
            actor_id="agent:quill",
            actor_scopes={"worker"},
            draft_status=DraftStatus.PENDING,
            draft_step_number=1,
            email_verification_status=EmailVerificationStatus.GUESS,
            quality_blocking_errors=0,
            target_email="editor@example.edu",
            target_domain="example.edu",
        ),
        cfg,
    )
    assert guess_dec.allowed is False
    assert guess_dec.code == "EMAIL_NOT_VERIFIED"

    # Human checklist (wiki_citation) stays manual even in full_autopilot
    wiki_dec = GuardrailPolicyEngine.evaluate(
        "backlink_action.approve",
        PolicyContext(
            actor_id="agent:scout",
            actor_scopes={"worker"},
            backlink_funnel=BacklinkFunnel.WIKI_CITATION.value,
            backlink_action_type=BacklinkActionType.HUMAN_CHECKLIST.value,
            backlink_action_status=BacklinkActionStatus.PENDING_APPROVAL.value,
        ),
        cfg,
    )
    assert wiki_dec.allowed is False

    # Directory submit auto-approved and unclassified domain allowed for signup
    dir_dec = GuardrailPolicyEngine.evaluate(
        "backlink_action.approve",
        PolicyContext(
            actor_id="agent:navigator",
            actor_scopes={"worker"},
            backlink_funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            backlink_action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
            backlink_action_status=BacklinkActionStatus.PENDING_APPROVAL.value,
            domain_auth_state="unclassified",
        ),
        cfg,
    )
    assert dir_dec.allowed is True

    # ToolBox24 live SEO write daily cap & 500 invariant
    seo_cap_dec = GuardrailPolicyEngine.evaluate(
        "toolbox24.seo_write",
        PolicyContext(onpage_edits_today=20, onpage_payload_valid=True, indexable_swap_valid=True),
        cfg,
    )
    assert seo_cap_dec.allowed is False
    assert seo_cap_dec.code == "ONPAGE_DAILY_EDIT_CAP_REACHED"


@pytest.mark.asyncio
async def test_closed_loop_lock_cooldown_and_gsc_rollback(tmp_path) -> None:
    db_path = tmp_path / "closed_loop.db"
    cfg = Settings(env="test", database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}")
    engine = create_db_engine(cfg.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    uow_factory = make_uow_factory(create_session_factory(engine))

    tb24_mock = AsyncMock()
    tb24_mock.is_configured = True
    tb24_mock.get_tool.return_value = {"data": {"latest_revision_id": 10, "is_indexable": True, "seo": {"meta_title": "Old"}}}
    tb24_mock.rollback_tool_seo.return_value = {"ok": True, "data": {"restored_revision_id": 10}}

    loop_svc = ClosedLoopService(
        uow_factory=uow_factory,
        toolbox24_db=tb24_mock,
        site_base_url="https://www.toolbox24.org",
    )

    # Seed baseline 14d GSC metrics (40 clicks/day -> 560 clicks total over 14d, site 1000 clicks)
    base_end = datetime(2026, 11, 15, tzinfo=UTC).date()
    async with uow_factory() as uow:
        rows_page = [
            {
                "metric_date": base_end - timedelta(days=i),
                "page_url": "https://www.toolbox24.org/meter-to-foot",
                "gsc_clicks": 40,
                "gsc_impressions": 1000,
                "gsc_ctr": 0.04,
                "gsc_position": 6.0,
            }
            for i in range(14)
        ]
        await uow.analytics.upsert_page_metrics_batch(rows_page, source="gsc", property_key="sc-domain:toolbox24.org")
        for i in range(14):
            await uow.analytics.upsert_daily_metric(
                metric_date=base_end - timedelta(days=i),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                clicks=100,
                impressions=2000,
                ctr=0.05,
            )
        await uow.commit()

    c1 = await loop_svc.start_cycle(
        task_id=None,
        agent_slug="sage",
        channel="onpage_seo",
        entity_type="tool_slug",
        entity_id="meter-to-foot",
        assigned_task={"title": "CTR test"},
        aimed_result={"ctr_lift_pct": 1.5},
    )
    # Exclusive per-slug active lock blocks Nova concurrently
    with pytest.raises(ConflictError):
        await loop_svc.start_cycle(
            task_id=None,
            agent_slug="nova",
            channel="onpage_seo",
            entity_type="tool_slug",
            entity_id="meter-to-foot",
            assigned_task={"title": "GEO fix"},
            aimed_result={"min_geo_score": 80},
        )

    await loop_svc.record_gained_result(
        int(c1["id"]),
        gained_result={"applied_live": True, "revision_id": 11},
        delayed_days=14,
    )

    # Seed post-change 14d GSC regression: page drops -50% while site stays flat
    post_end = base_end + timedelta(days=14)
    async with uow_factory() as uow:
        rows_post = [
            {
                "metric_date": post_end - timedelta(days=i),
                "page_url": "https://www.toolbox24.org/meter-to-foot",
                "gsc_clicks": 15,
                "gsc_impressions": 1000,
                "gsc_ctr": 0.015,
                "gsc_position": 9.5,
            }
            for i in range(14)
        ]
        await uow.analytics.upsert_page_metrics_batch(rows_post, source="gsc", property_key="sc-domain:toolbox24.org")
        for i in range(14):
            await uow.analytics.upsert_daily_metric(
                metric_date=post_end - timedelta(days=i),
                source="gsc",
                property_key="sc-domain:toolbox24.org",
                clicks=100,
                impressions=2000,
                ctr=0.05,
            )
        await uow.commit()

    eval_res = await loop_svc.evaluate_due_cycles(now=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=15))
    assert eval_res["counts"]["rollback"] == 1
    tb24_mock.rollback_tool_seo.assert_awaited_once()

    # 30-day post-rollback cooldown blocks immediate re-edit
    with pytest.raises(ConflictError):
        await loop_svc.start_cycle(
            task_id=None,
            agent_slug="sage",
            channel="onpage_seo",
            entity_type="tool_slug",
            entity_id="meter-to-foot",
            assigned_task={"title": "Retry immediately"},
            aimed_result={"ctr_lift_pct": 1.0},
        )
    # Verify cycle JSON stays valid
    async with uow_factory() as uow:
        row = await uow.agents.get_cycle(int(c1["id"]))
        assert row is not None and json.loads(row["drawback_json"] or "{}")["regression_detected"] is True

    await engine.dispose()
