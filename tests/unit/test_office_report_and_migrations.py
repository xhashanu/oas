"""Tests for auto-migration guard, task deferral cycle reuse, and Office Room brief report logging."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from alembic import command
from alembic.config import Config as AlembicConfig

from oas.config import Settings
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.migrate import ensure_database_migrated
from oas.db.models import Base
from oas.db.uow import make_uow_factory
from oas.domain.errors import BrowserBusyHumanError
from oas.infra.embedding_client import EmbeddingClient
from oas.infra.http_safe import SafeHttpClient
from oas.infra.llm_gateway import LlmGateway
from oas.infra.redis_client import EventBusClient
from oas.services.closed_loop_service import ClosedLoopService
from oas.services.funnel_checker_service import FunnelCheckerService
from oas.services.meeting_service import MeetingService
from oas.services.memory_rag_service import MemoryRagService
from oas.services.orchestrator_service import OrchestratorService
from oas.services.shared_context_service import SharedContextService
from oas.transport.api.app import create_app


def test_ensure_database_migrated_upgrades_behind_head_and_repairs_missing_table(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "behind_head.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    repo_root = Path(__file__).resolve().parents[2]
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    # Simulate a DB stuck at 0017 (before agent_task_cycles existed in 0018)
    command.upgrade(cfg, "0017_autonomous_agents_and_memory_rag")
    with sqlite3.connect(db_file) as conn:
        tables_before = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert "agent_task_cycles" not in tables_before

    # Auto-migration brings DB to head and creates agent_task_cycles
    res = ensure_database_migrated(db_url)
    assert res["status"] == "upgraded"
    with sqlite3.connect(db_file) as conn:
        tables_after = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        revs = {r[0] for r in conn.execute("SELECT version_num FROM alembic_version").fetchall()}
    assert "agent_task_cycles" in tables_after
    assert "0018_closed_loop_and_db_bridge" in revs

    # Idempotent subsequent check reports up_to_date
    res2 = ensure_database_migrated(db_url)
    assert res2["status"] == "up_to_date"

    # Even if agent_task_cycles were manually dropped while stamped at head, it gets repaired
    with sqlite3.connect(db_file) as conn:
        conn.execute("DROP TABLE agent_task_cycles")
        conn.commit()
    res3 = ensure_database_migrated(db_url)
    assert res3["status"] == "repaired_missing_tables"
    assert "agent_task_cycles" in res3["repaired"]


@pytest.mark.asyncio
async def test_deferred_task_requeues_without_duplicate_cycle(tmp_path: Path) -> None:
    db_path = tmp_path / "defer_reuse.db"
    cfg = Settings(
        env="test",
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        memory_embedding_provider="none",
        llm_api_key=None,
    )
    engine = create_db_engine(cfg.database_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    uow_factory = make_uow_factory(create_session_factory(engine))

    bus = EventBusClient(None)
    llm = LlmGateway(settings=cfg, uow_factory=uow_factory)
    shared_ctx = SharedContextService(uow_factory=uow_factory, bus=bus)
    rag = MemoryRagService(uow_factory=uow_factory, embedding_client=EmbeddingClient(cfg))
    funnel_checker = FunnelCheckerService(
        uow_factory=uow_factory, http_client=SafeHttpClient(), shared_context=shared_ctx, memory_rag=rag
    )
    funnel_checker.check_funnel_preflight = AsyncMock(  # type: ignore[method-assign]
        return_value={"funnel_check_status": "preflight_ok"}
    )
    funnel_checker.verify_live_backlink_dom = AsyncMock(  # type: ignore[method-assign]
        return_value={"funnel_check_status": "pending_moderation"}
    )
    meetings = MeetingService(uow_factory=uow_factory, llm=llm, shared_context=shared_ctx, memory_rag=rag)
    closed_loop = ClosedLoopService(uow_factory=uow_factory, memory_rag=rag, shared_context=shared_ctx)

    backlinks_mock = AsyncMock()
    backlinks_mock.execute_action.side_effect = [
        BrowserBusyHumanError(
            "Human controls shared browser",
            next_eligible_at=datetime.now(UTC) + timedelta(minutes=5),
        ),
        {"status": "submitted", "result_url": "https://github.com/jeen0404/awesome-dev-tools/pull/1"},
    ]
    container_stub = type("_C", (), {"backlinks": backlinks_mock})()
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

    task = await orch.delegate_task(
        agent_slug="navigator",
        title="Execute approved funnel #22",
        objective="Submit awesome-dev-tools",
        input_data={"action_id": 22},
        enqueue_job=False,
    )
    task_id = int(task["id"])

    with pytest.raises(BrowserBusyHumanError):
        await orch.execute_task(task_id)

    async with uow_factory() as uow:
        t_after_defer = await uow.agents.get_task(task_id)
        cycles_after_defer = await uow.agents.list_cycles(limit=10)
    assert t_after_defer is not None
    assert t_after_defer["status"] == "queued"
    assert "Deferred:" in str(t_after_defer["error_message"])
    assert len(cycles_after_defer) == 1

    # Retrying after deferral completes the task and reuses the single cycle
    res = await orch.execute_task(task_id)
    assert res["status"] == "completed"
    assert res["error_message"] is None
    async with uow_factory() as uow:
        cycles_after_retry = await uow.agents.list_cycles(limit=10)
    assert len(cycles_after_retry) == 1
    assert cycles_after_retry[0]["id"] == cycles_after_defer[0]["id"]

    await engine.dispose()


@pytest.mark.asyncio
async def test_office_room_always_returns_brief_report_and_manual_log(tmp_path: Path) -> None:
    cfg = Settings(
        env="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'office_report.db').as_posix()}",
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

    from oas.container import build_container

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

            # Visiting Office Room always includes live brief_report even before manual logs
            office_resp = await client.get("/api/v1/agents/office", headers=dash_headers)
            assert office_resp.status_code == 200
            office_body = office_resp.json()
            assert "brief_report" in office_body
            assert "summary_text" in office_body["brief_report"]
            assert "markdown" in office_body["brief_report"]
            assert office_body["brief_report"]["report_logs"] == []

            # Agent key cannot log manual office reports
            forbidden = await client.post("/api/v1/agents/report", headers=agent_headers)
            assert forbidden.status_code == 403

            # Manual Log & Report persists context entry, snapshot, audit log & sends Telegram when asked
            log_resp = await client.post(
                "/api/v1/agents/report",
                headers=dash_headers,
                json={"note": "Checked GitHub PRs and verified cycle tables", "send_telegram": True},
            )
            assert log_resp.status_code == 200
            log_body = log_resp.json()
            assert log_body["telegram_sent"] is True
            assert log_body["snapshot_saved"] is True
            assert log_body["logged_entry"]["category"] == "office_brief_report"
            logs = log_body["brief_report"]["report_logs"]
            assert len(logs) == 1
            assert logs[0]["note"] == "Checked GitHub PRs and verified cycle tables"
            container.telegram.send_alert.assert_awaited_once()

            # Subsequent Office Room load preserves logged history
            office_resp2 = await client.get("/api/v1/agents/office", headers=dash_headers)
            assert office_resp2.status_code == 200
            assert len(office_resp2.json()["brief_report"]["report_logs"]) == 1

            # Direct GET /agents/report works
            rep_resp = await client.get("/api/v1/agents/report", headers=dash_headers)
            assert rep_resp.status_code == 200
            assert len(rep_resp.json()["report_logs"]) == 1
    finally:
        await container.engine.dispose()
