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
        "seo_daily_metrics",
        "seo_page_metrics",
        "growth_goals",
        "codebase_prs",
        "bug_reports",
        "workspace_sync_bindings",
        "sync_state",
        "api_response_cache",
        "domain_email_intel",
        "seo_audits",
        "seo_audit_issues",
        "backlink_actions",
    }
    assert expected_tables.issubset(tables_after_up)
    with sqlite3.connect(db_path) as conn:
        prospect_cols = {row[1] for row in conn.execute("PRAGMA table_info(prospects)").fetchall()}
        workspace_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(workspace_accounts)").fetchall()
        }
    assert {
        "email_verification_status",
        "email_verification_provider",
        "email_verified_at",
        "email_is_catch_all",
        "email_mx_provider",
        "email_verification_detail",
        "link_status",
        "link_verified_at",
        "link_found_url",
        "link_check_count",
        "link_next_check_at",
        "deliverability_score",
        "discovery_mode",
    }.issubset(prospect_cols)
    assert "phase_started_at" in workspace_cols
    with sqlite3.connect(db_path) as conn:
        draft_cols = {row[1] for row in conn.execute("PRAGMA table_info(drafts)").fetchall()}
        email_cols = {row[1] for row in conn.execute("PRAGMA table_info(emails_sent)").fetchall()}
        prospect_idxs = {row[1] for row in conn.execute("PRAGMA index_list(prospects)").fetchall()}
        binding_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(workspace_sync_bindings)").fetchall()
        }
    assert {
        "workspace_account_id",
        "template_variant",
        "quality_warnings_json",
        "quality_checked_at",
    }.issubset(draft_cols)
    assert {"canonical_key", "secondary_contacts_json"}.issubset(prospect_cols)
    assert {"property_key", "is_primary"}.issubset(binding_cols)
    assert "template_variant" in email_cols
    assert "uq_prospects_target_no_broken" in prospect_idxs
    assert "idx_prospects_canonical_key" in prospect_idxs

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
