"""Unit and runtime tests for cron matcher, Redis leader lease, SchedulerRuntime, and hermes_sync."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from oas.config import Settings
from oas.container import ServiceContainer, build_container
from oas.db.models import utcnow
from oas.domain.enums import AccountRole, AccountStatus
from oas.infra.redis_client import EventBusClient
from oas.runtime.hermes_sync import inspect_hermes_home, sync_hermes_home
from oas.runtime.scheduler import SchedulerRuntime, cron_matches, load_scheduler_specs


def test_cron_matches_standard_5_field_utc() -> None:
    assert cron_matches("*/10 * * * *", datetime(2026, 12, 9, 14, 20))
    assert not cron_matches("*/10 * * * *", datetime(2026, 12, 9, 14, 21))
    assert cron_matches("35 1 * * *", datetime(2026, 12, 9, 1, 35))
    assert not cron_matches("35 1 * * *", datetime(2026, 12, 9, 2, 35))
    # Monday=1 in cron, Sunday=0 or 7
    assert cron_matches("0 4 * * 1", datetime(2026, 12, 7, 4, 0))  # 2026-12-07 is Monday
    assert not cron_matches("0 4 * * 1", datetime(2026, 12, 8, 4, 0))
    assert cron_matches("0 8 * * 0", datetime(2026, 12, 6, 8, 0))  # Sunday
    assert cron_matches("0 8 * * 7", datetime(2026, 12, 6, 8, 0))  # Sunday alias 7


def test_load_scheduler_specs_reads_repo_cron_yaml() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    specs = load_scheduler_specs(repo_root / "hermes" / "cron.yaml")
    job_types = {s.job_type for s in specs}
    assert {
        "inbox_sync",
        "discovery_run",
        "analytics_sync",
        "metrics_snapshot",
        "goals_evaluate",
        "seo_audit_batch",
        "link_verify",
    }.issubset(job_types)


class _FakeRedis:
    def __init__(self, *, fail: bool = False) -> None:
        self.store: dict[str, str] = {}
        self.fail = fail

    async def eval(self, script: str, _numkeys: int, key: str, token: str, *args: Any) -> int:
        if self.fail:
            raise ConnectionError("redis unreachable")
        if "tonumber" in script:
            cur = self.store.get(key)
            if cur is None or cur == token:
                self.store[key] = token
                return 1
            return 0
        if self.store.get(key) == token:
            del self.store[key]
            return 1
        return 0

    async def set(self, key: str, val: str, ex: int | None = None) -> bool:
        _ = ex
        self.store[key] = val
        return True

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def ping(self) -> bool:
        return not self.fail

    async def aclose(self) -> None:
        return None


async def test_redis_leader_election_and_fail_closed() -> None:
    bus = EventBusClient(None)
    fake = _FakeRedis()
    bus._redis = fake  # type: ignore[assignment]

    assert await bus.try_acquire_or_renew_leader("oas:leader:scheduler", "node-a", ttl_seconds=45)
    assert not await bus.try_acquire_or_renew_leader("oas:leader:scheduler", "node-b", ttl_seconds=45)
    # Same owner renews cleanly
    assert await bus.try_acquire_or_renew_leader("oas:leader:scheduler", "node-a", ttl_seconds=45)
    assert await bus.release_leader("oas:leader:scheduler", "node-a")
    assert await bus.try_acquire_or_renew_leader("oas:leader:scheduler", "node-b", ttl_seconds=45)

    # Redis errors fail closed (never allow split-brain leadership)
    fake.fail = True
    assert not await bus.try_acquire_or_renew_leader("oas:leader:scheduler", "node-b", ttl_seconds=45)


async def test_scheduler_tick_hermes_grace_minute_dedup_and_force_due(
    migrated_settings: Settings,
) -> None:
    cfg = migrated_settings.model_copy(update={"scheduler_hermes_grace_minutes": 20})
    c: ServiceContainer = build_container(cfg)
    try:
        # Register active outreach + workspace_ops accounts so inbox_sync and analytics_sync enqueue
        out_acct = await c.workspaces.create_oauth_account(
            label="outreach-primary",
            email_address="outreach@toolbox24.org",
            from_name="Ashanul",
            account_role=AccountRole.OUTREACH,
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="sched-1",
        )
        ops_acct = await c.workspaces.create_oauth_account(
            label="ops-primary",
            email_address="ops@toolbox24.org",
            from_name="Ops",
            account_role=AccountRole.WORKSPACE_OPS,
            actor_id="owner",
            actor_scope="dashboard:write",
            correlation_id="sched-2",
        )
        async with c.uow_factory() as uow:
            for a in (out_acct, ops_acct):
                await uow.workspaces.update_fields(int(a["id"]), status=AccountStatus.ACTIVE.value)

        repo_root = Path(__file__).resolve().parents[2]
        sched = SchedulerRuntime(c, cron_file=repo_root / "hermes" / "cron.yaml")
        now = utcnow().replace(second=0, microsecond=0)

        # 1) Active Hermes heartbeat within 20m causes passive stand-down
        async with c.uow_factory() as uow:
            await uow.config.touch_hermes_last_seen(now=now - timedelta(minutes=5), throttle_seconds=0)
        standby = await sched.tick(now_utc=now)
        assert standby["status"] == "standby_hermes_active"
        assert standby["enqueued"] == []

        # 2) ignore_hermes=True + force_due=True enqueues all fallback jobs cleanly
        res1 = await sched.tick(now_utc=now, force_due=True, ignore_hermes=True)
        assert res1["status"] == "ticked"
        types1 = {j["job_type"] for j in res1["enqueued"]}
        assert {
            "inbox_sync",
            "discovery_run",
            "analytics_sync",
            "metrics_snapshot",
            "goals_evaluate",
            "seo_audit_batch",
            "link_verify",
        }.issubset(types1)
        assert all(j["created"] is True for j in res1["enqueued"])

        # 3) Repeating same UTC minute without force_due deduplicates in memory
        res_dup = await sched.tick(now_utc=now, force_due=False, ignore_hermes=True)
        assert res_dup["status"] == "already_ticked_minute"

        # 4) Repeating force_due on same day reuses deterministic idempotency_key (daily jobs not duplicated)
        res2 = await sched.tick(
            now_utc=now + timedelta(minutes=1), force_due=True, ignore_hermes=True
        )
        daily_recheck = [j for j in res2["enqueued"] if j["job_type"] == "discovery_run"]
        assert len(daily_recheck) == 1
        assert daily_recheck[0]["created"] is False

        # 5) Stale Hermes heartbeat (> 20m) lets scheduler run at matching cron slot (Monday 04:00 UTC)
        async with c.uow_factory() as uow:
            await uow.config.touch_hermes_last_seen(
                now=datetime(2026, 12, 7, 3, 0), throttle_seconds=0
            )
        mon_0400 = datetime(2026, 12, 7, 4, 0)
        res_cron = await sched.tick(now_utc=mon_0400)
        assert res_cron["status"] == "ticked"
        cron_types = {j["job_type"] for j in res_cron["enqueued"]}
        assert "inbox_sync" in cron_types
        assert "seo_audit_batch" in cron_types
        assert "discovery_run" not in cron_types
    finally:
        await c.close()


def test_hermes_sync_preserves_existing_env_and_writes_mcp_and_cron(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    hermes_dir = tmp_path / ".hermes"
    hermes_dir.mkdir()
    existing_env = hermes_dir / ".env"
    existing_env.write_text(
        "# Keep existing secrets\nOPENAI_API_KEY=sk-existing-123\nOAS_AGENT_KEY=old-key\nOTHER_VAR=keep\n",
        encoding="utf-8",
    )
    existing_cfg = hermes_dir / "config.yaml"
    existing_cfg.write_text("default_model: gemini-2.5-pro\n", encoding="utf-8")

    summary = sync_hermes_home(
        repo_root=repo_root,
        hermes_dir=hermes_dir,
        mcp_url="http://127.0.0.1:8765/mcp",
        agent_key="sk-oas-agent-new-secret-999",
    )
    assert summary["has_oas_mcp"] if "has_oas_mcp" in summary else summary["jobs_count"] >= 12
    assert summary["agent_key_configured"] is True

    cfg_data = yaml.safe_load((hermes_dir / "config.yaml").read_text(encoding="utf-8"))
    assert cfg_data["default_model"] == "gemini-2.5-pro"
    assert cfg_data["mcp_servers"]["oas"]["url"] == "http://127.0.0.1:8765/mcp"

    jobs_data = json.loads((hermes_dir / "cron" / "jobs.json").read_text(encoding="utf-8"))
    job_ids = {j["id"] for j in jobs_data["jobs"]}
    assert {"inbox_delta_sync", "discovery_crawl", "metrics_snapshot", "post_win_link_verify"}.issubset(job_ids)

    env_text = existing_env.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY=sk-existing-123" in env_text
    assert "OTHER_VAR=keep" in env_text
    assert "OAS_AGENT_KEY=sk-oas-agent-new-secret-999" in env_text
    assert "old-key" not in env_text

    status = inspect_hermes_home(hermes_dir=hermes_dir)
    assert status["exists"] is True
    assert status["has_oas_mcp"] is True
    assert status["has_agent_key"] is True
    assert status["jobs_count"] >= 12
