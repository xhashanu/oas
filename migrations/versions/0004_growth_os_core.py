"""Add Growth OS tables (SEO metrics, growth goals, bug reports, codebase PRs, workspace sync bindings).

Revision ID: 0004_growth_os_core
Revises: 0003_manual_email_metadata
Create Date: 2026-12-08 01:45:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_growth_os_core"
down_revision: str | Sequence[str] | None = "0003_manual_email_metadata"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "seo_daily_metrics",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("metric_date", sa.Date(), nullable=False),
        sa.Column("source", sa.String(length=30), nullable=False),
        sa.Column("clicks", sa.Integer(), nullable=True),
        sa.Column("impressions", sa.Integer(), nullable=True),
        sa.Column("ctr", sa.Float(), nullable=True),
        sa.Column("avg_position", sa.Float(), nullable=True),
        sa.Column("sessions", sa.Integer(), nullable=True),
        sa.Column("engaged_sessions", sa.Integer(), nullable=True),
        sa.Column("active_users", sa.Integer(), nullable=True),
        sa.Column("conversions", sa.Integer(), nullable=True),
        sa.Column("indexed_pages", sa.Integer(), nullable=True),
        sa.Column("raw_json", sa.Text(), server_default="{}", nullable=False),
        sa.Column(
            "fetched_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_seo_daily_metrics"),
        sa.UniqueConstraint("metric_date", "source", name="uq_seo_daily_date_source"),
    )

    op.create_table(
        "seo_page_metrics",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("metric_date", sa.Date(), nullable=False),
        sa.Column("page_url", sa.Text(), nullable=False),
        sa.Column("gsc_clicks", sa.Integer(), server_default="0", nullable=False),
        sa.Column("gsc_impressions", sa.Integer(), server_default="0", nullable=False),
        sa.Column("gsc_ctr", sa.Float(), server_default="0.0", nullable=False),
        sa.Column("gsc_position", sa.Float(), nullable=True),
        sa.Column("ga4_sessions", sa.Integer(), server_default="0", nullable=False),
        sa.Column("ga4_engagement_rate", sa.Float(), nullable=True),
        sa.Column("index_verdict", sa.String(length=30), nullable=True),
        sa.Column("coverage_state", sa.String(length=255), nullable=True),
        sa.Column("top_query", sa.String(length=500), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_seo_page_metrics"),
        sa.UniqueConstraint("metric_date", "page_url", name="uq_seo_page_date_url"),
    )
    op.create_index(
        "idx_seo_page_date",
        "seo_page_metrics",
        ["metric_date", "gsc_impressions"],
        unique=False,
    )

    op.create_table(
        "growth_goals",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("cadence", sa.String(length=20), nullable=False),
        sa.Column("goal_type", sa.String(length=30), nullable=False),
        sa.Column("metric_key", sa.String(length=80), nullable=True),
        sa.Column("target_value", sa.Float(), server_default="1.0", nullable=False),
        sa.Column("current_value", sa.Float(), server_default="0.0", nullable=False),
        sa.Column("unit", sa.String(length=30), server_default="count", nullable=False),
        sa.Column("status", sa.String(length=30), server_default="active", nullable=False),
        sa.Column("is_recurring", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("linked_entity_type", sa.String(length=40), nullable=True),
        sa.Column("linked_entity_id", sa.Integer(), nullable=True),
        sa.Column("calendar_event_id", sa.String(length=255), nullable=True),
        sa.Column("auto_evaluated_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(length=120), server_default="owner", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_growth_goals"),
    )
    op.create_index(
        "idx_goals_period_status",
        "growth_goals",
        ["cadence", "status", "period_end"],
        unique=False,
    )

    op.create_table(
        "codebase_prs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("repo", sa.String(length=255), nullable=False),
        sa.Column("pr_number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("branch_name", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="open", nullable=False),
        sa.Column("changed_pages_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("github_url", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=30), server_default="github", nullable=False),
        sa.Column("linked_goal_id", sa.Integer(), nullable=True),
        sa.Column("merged_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["linked_goal_id"],
            ["growth_goals.id"],
            name="fk_codebase_prs_linked_goal_id_growth_goals",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_codebase_prs"),
        sa.UniqueConstraint("repo", "pr_number", name="uq_codebase_prs_repo_pr"),
    )
    op.create_index("idx_codebase_prs_status", "codebase_prs", ["status"], unique=False)

    op.create_table(
        "bug_reports",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=30), server_default="manual", nullable=False),
        sa.Column("severity", sa.String(length=20), server_default="medium", nullable=False),
        sa.Column("status", sa.String(length=30), server_default="open", nullable=False),
        sa.Column("affected_url", sa.Text(), nullable=True),
        sa.Column("github_issue_number", sa.Integer(), nullable=True),
        sa.Column("github_issue_url", sa.Text(), nullable=True),
        sa.Column("linked_pr_id", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(length=120), server_default="owner", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["linked_pr_id"],
            ["codebase_prs.id"],
            name="fk_bug_reports_linked_pr_id_codebase_prs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_bug_reports"),
        sa.UniqueConstraint("github_issue_number", name="uq_bug_reports_github_issue_number"),
    )
    op.create_index(
        "idx_bugs_status_severity", "bug_reports", ["status", "severity"], unique=False
    )
    op.create_index("idx_bugs_source", "bug_reports", ["source"], unique=False)

    op.create_table(
        "workspace_sync_bindings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("binding_type", sa.String(length=40), nullable=False),
        sa.Column("workspace_account_id", sa.Integer(), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.Column("config_json", sa.Text(), server_default="{}", nullable=False),
        sa.Column("last_synced_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_account_id"],
            ["workspace_accounts.id"],
            name="fk_workspace_sync_bindings_workspace_account_id_workspace_accounts",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_workspace_sync_bindings"),
        sa.UniqueConstraint("binding_type", name="uq_workspace_sync_bindings_binding_type"),
    )


def downgrade() -> None:
    op.drop_table("workspace_sync_bindings")
    op.drop_index("idx_bugs_source", table_name="bug_reports")
    op.drop_index("idx_bugs_status_severity", table_name="bug_reports")
    op.drop_table("bug_reports")
    op.drop_index("idx_codebase_prs_status", table_name="codebase_prs")
    op.drop_table("codebase_prs")
    op.drop_index("idx_goals_period_status", table_name="growth_goals")
    op.drop_table("growth_goals")
    op.drop_index("idx_seo_page_date", table_name="seo_page_metrics")
    op.drop_table("seo_page_metrics")
    op.drop_table("seo_daily_metrics")
