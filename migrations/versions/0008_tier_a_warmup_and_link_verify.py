"""Add phase_started_at on workspace_accounts and post-win link verification columns on prospects.

Revision ID: 0008_tier_a_warmup_and_link_verify
Revises: 0007_lychee_sellbird_seo_audits
Create Date: 2026-12-09 20:15:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_tier_a_warmup_and_link_verify"
down_revision: str | Sequence[str] | None = "0007_lychee_sellbird_seo_audits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("workspace_accounts") as batch_op:
        batch_op.add_column(
            sa.Column(
                "phase_started_at",
                sa.DateTime(),
                server_default=sa.text("CURRENT_TIMESTAMP"),
                nullable=False,
            )
        )

    with op.batch_alter_table("prospects") as batch_op:
        batch_op.add_column(sa.Column("link_status", sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column("link_verified_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("link_found_url", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("link_check_count", sa.Integer(), server_default="0", nullable=False)
        )
        batch_op.add_column(sa.Column("link_next_check_at", sa.DateTime(), nullable=True))
    op.create_index(
        "idx_prospects_won_link_check",
        "prospects",
        ["status", "link_next_check_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_prospects_won_link_check", table_name="prospects")
    with op.batch_alter_table("prospects") as batch_op:
        batch_op.drop_column("link_next_check_at")
        batch_op.drop_column("link_check_count")
        batch_op.drop_column("link_found_url")
        batch_op.drop_column("link_verified_at")
        batch_op.drop_column("link_status")

    with op.batch_alter_table("workspace_accounts") as batch_op:
        batch_op.drop_column("phase_started_at")
