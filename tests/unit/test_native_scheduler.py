"""Tests for native OAS SchedulerRuntime (Hermes-free)."""

from __future__ import annotations

from datetime import datetime

from oas.runtime.default_schedules import DEFAULT_NATIVE_SPECS
from oas.runtime.scheduler import cron_matches, load_scheduler_specs


def test_cron_matches_standard_5_field_utc() -> None:
    dt = datetime(2026, 4, 6, 2, 0)  # Monday 02:00 UTC
    assert cron_matches("0 2 * * *", dt) is True
    assert cron_matches("0 */2 * * *", dt) is True
    assert cron_matches("15 2 * * *", dt) is False


def test_native_schedules_include_atlas_and_funnel_checker() -> None:
    specs = load_scheduler_specs()
    names = {s.name for s in specs}
    assert "agent_orchestrator_tick" in names
    assert "agent_weekly_strategy_meeting" in names
    assert "funnel_check_sweep" in names
    assert "memory_rag_prune" in names
    assert len(specs) == len(DEFAULT_NATIVE_SPECS)
