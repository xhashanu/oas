"""Tier C: CWV & SPA telemetry on seo_audits, remediation artifacts, and seo_pr_lift tracking.

Revision ID: 0010_tier_c_cwv_sitemap_remediation_lift
Revises: 0009_tier_b_deliverability_ab_discovery, 0009_tiers_d_e_sync_politeness_quality
Create Date: 2026-12-09 20:35:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_tier_c_cwv_sitemap_remediation_lift"
down_revision: str | Sequence[str] | None = (
    "0009_tier_b_deliverability_ab_discovery",
    "0009_tiers_d_e_sync_politeness_quality",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("seo_audits") as batch_op:
        batch_op.add_column(
            sa.Column(
                "audit_type",
                sa.String(length=30),
                server_default="page",
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("cwv_lcp_ms", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("cwv_inp_ms", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("cwv_cls", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("cwv_performance_score", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("cwv_source", sa.String(length=30), nullable=True))
        batch_op.add_column(
            sa.Column("cwv_json", sa.Text(), server_default="{}", nullable=False)
        )
        batch_op.add_column(
            sa.Column("spa_hydration_json", sa.Text(), server_default="{}", nullable=False)
        )

    with op.batch_alter_table("seo_audit_issues") as batch_op:
        batch_op.add_column(
            sa.Column("remediation_artifact_path", sa.String(length=500), nullable=True)
        )

    op.create_table(
        "seo_pr_lift",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("codebase_pr_id", sa.Integer(), nullable=False),
        sa.Column("seo_audit_id", sa.Integer(), nullable=True),
        sa.Column("goal_id", sa.Integer(), nullable=True),
        sa.Column("page_url", sa.Text(), nullable=False),
        sa.Column(
            "opportunity_type",
            sa.String(length=40),
            server_default="seo_audit",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default="pending_merge",
            nullable=False,
        ),
        sa.Column("merged_at", sa.DateTime(), nullable=True),
        sa.Column("baseline_window_end", sa.Date(), nullable=True),
        sa.Column("baseline_clicks", sa.Integer(), nullable=True),
        sa.Column("baseline_impressions", sa.Integer(), nullable=True),
        sa.Column("baseline_ctr", sa.Float(), nullable=True),
        sa.Column("baseline_position", sa.Float(), nullable=True),
        sa.Column("d14_evaluated_at", sa.DateTime(), nullable=True),
        sa.Column("d14_clicks", sa.Integer(), nullable=True),
        sa.Column("d14_impressions", sa.Integer(), nullable=True),
        sa.Column("d14_ctr", sa.Float(), nullable=True),
        sa.Column("d14_position", sa.Float(), nullable=True),
        sa.Column("d14_click_delta", sa.Integer(), nullable=True),
        sa.Column("d14_ctr_delta", sa.Float(), nullable=True),
        sa.Column("d28_evaluated_at", sa.DateTime(), nullable=True),
        sa.Column("d28_clicks", sa.Integer(), nullable=True),
        sa.Column("d28_impressions", sa.Integer(), nullable=True),
        sa.Column("d28_ctr", sa.Float(), nullable=True),
        sa.Column("d28_position", sa.Float(), nullable=True),
        sa.Column("d28_click_delta", sa.Integer(), nullable=True),
        sa.Column("d28_ctr_delta", sa.Float(), nullable=True),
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
            ["codebase_pr_id"],
            ["codebase_prs.id"],
            name="fk_seo_pr_lift_pr_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["seo_audit_id"],
            ["seo_audits.id"],
            name="fk_seo_pr_lift_audit_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["goal_id"],
            ["growth_goals.id"],
            name="fk_seo_pr_lift_goal_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_seo_pr_lift"),
        sa.UniqueConstraint("codebase_pr_id", "page_url", name="uq_seo_pr_lift_pr_url"),
    )
    op.create_index(
        "idx_seo_pr_lift_status_merged",
        "seo_pr_lift",
        ["status", "merged_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_seo_pr_lift_status_merged", table_name="seo_pr_lift")
    op.drop_table("seo_pr_lift")

    with op.batch_alter_table("seo_audit_issues") as batch_op:
        batch_op.drop_column("remediation_artifact_path")

    with op.batch_alter_table("seo_audits") as batch_op:
        batch_op.drop_column("spa_hydration_json")
        batch_op.drop_column("cwv_json")
        batch_op.drop_column("cwv_source")
        batch_op.drop_column("cwv_performance_score")
        batch_op.drop_column("cwv_cls")
        batch_op.drop_column("cwv_inp_ms")
        batch_op.drop_column("cwv_lcp_ms")
        batch_op.drop_column("audit_type")
