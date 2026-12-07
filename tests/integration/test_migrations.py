"""Integration test verifying reversible Alembic migrations (upgrade -> downgrade -> upgrade)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig

from oas.config import Settings


def test_alembic_upgrade_downgrade_upgrade_cycle(test_settings: Settings, tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", test_settings.database_url)

    command.upgrade(cfg, "head")

    db_path = tmp_path / "oas_test.db"
    with sqlite3.connect(db_path) as conn:
        tables_after_up = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    expected_tables = {
        "workspace_accounts",
        "oauth_states",
        "query_queue",
        "prospects",
        "drafts",
        "emails_sent",
        "replies",
        "suppression_list",
        "job_queue",
        "job_logs",
        "outbox_events",
        "system_config",
        "metrics_snapshots",
        "audit_log",
        "worker_heartbeats",
    }
    assert expected_tables.issubset(tables_after_up)

    command.downgrade(cfg, "base")
    with sqlite3.connect(db_path) as conn:
        tables_after_down = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert expected_tables.isdisjoint(tables_after_down)

    command.upgrade(cfg, "head")
    with sqlite3.connect(db_path) as conn:
        tables_reapplied = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert expected_tables.issubset(tables_reapplied)
