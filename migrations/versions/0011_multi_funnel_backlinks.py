"""Add multi-funnel backlink_actions table.

Revision ID: 0011_multi_funnel_backlinks
Revises: 0010_tier_c_cwv_sitemap_remediation_lift
Create Date: 2026-12-09 21:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_multi_funnel_backlinks"
down_revision: str | Sequence[str] | None = "0010_tier_c_cwv_sitemap_remediation_lift"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "backlink_actions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("prospect_id", sa.Integer(), nullable=True),
        sa.Column("funnel", sa.String(length=40), nullable=False),
        sa.Column("action_type", sa.String(length=40), nullable=False),
        sa.Column("target_url", sa.Text(), nullable=False),
        sa.Column("canonical_url_key", sa.String(length=512), nullable=False),
        sa.Column("target_domain", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default="discovered",
            nullable=False,
        ),
        sa.Column("payload_json", sa.Text(), server_default="{}", nullable=False),
        sa.Column("execution_log_json", sa.Text(), server_default="[]", nullable=False),
        sa.Column("judgement_json", sa.Text(), nullable=True),
        sa.Column("screenshot_path", sa.String(length=500), nullable=True),
        sa.Column("result_url", sa.Text(), nullable=True),
        sa.Column("rel_attribute", sa.String(length=30), nullable=True),
        sa.Column("needs_human_reason", sa.String(length=80), nullable=True),
        sa.Column("steps_taken", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_usd", sa.Float(), server_default="0.0", nullable=False),
        sa.Column("approved_by", sa.String(length=120), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        sa.Column("link_check_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("link_next_check_at", sa.DateTime(), nullable=True),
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
        sa.ForeignKeyConstraint(["prospect_id"], ["prospects.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "funnel",
            "canonical_url_key",
            name="uq_backlink_actions_funnel_canonical",
        ),
    )
    op.create_index(
        "idx_backlink_actions_funnel_status",
        "backlink_actions",
        ["funnel", "status"],
    )
    op.create_index(
        "idx_backlink_actions_status_check",
        "backlink_actions",
        ["status", "link_next_check_at"],
    )
    op.create_index(
        "idx_backlink_actions_domain",
        "backlink_actions",
        ["target_domain"],
    )


def downgrade() -> None:
    op.drop_index("idx_backlink_actions_domain", table_name="backlink_actions")
    op.drop_index("idx_backlink_actions_status_check", table_name="backlink_actions")
    op.drop_index("idx_backlink_actions_funnel_status", table_name="backlink_actions")
    op.drop_table("backlink_actions")
