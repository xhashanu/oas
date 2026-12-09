"""Add Tier B deliverability score, discovery mode, draft mailbox pinning, and template variant columns.

Revision ID: 0009_tier_b_deliverability_ab_discovery
Revises: 0008_tier_a_warmup_and_link_verify
Create Date: 2026-12-09 20:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_tier_b_deliverability_ab_discovery"
down_revision: str | Sequence[str] | None = "0008_tier_a_warmup_and_link_verify"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("prospects") as batch_op:
        batch_op.add_column(
            sa.Column("deliverability_score", sa.Float(), server_default="0.0", nullable=False)
        )
        batch_op.add_column(
            sa.Column(
                "discovery_mode",
                sa.String(length=30),
                server_default="broken_link",
                nullable=False,
            )
        )
    op.create_index(
        "uq_prospects_target_no_broken",
        "prospects",
        ["target_url"],
        unique=True,
        sqlite_where=sa.text("broken_url IS NULL"),
        postgresql_where=sa.text("broken_url IS NULL"),
    )

    with op.batch_alter_table("drafts") as batch_op:
        batch_op.add_column(sa.Column("workspace_account_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "template_variant",
                sa.String(length=60),
                server_default="default",
                nullable=False,
            )
        )
        batch_op.create_foreign_key(
            "fk_drafts_workspace_account_id_workspace_accounts",
            "workspace_accounts",
            ["workspace_account_id"],
            ["id"],
            ondelete="SET NULL",
        )

    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.add_column(
            sa.Column(
                "template_variant",
                sa.String(length=60),
                server_default="default",
                nullable=False,
            )
        )
    op.create_index(
        "idx_emails_template_variant",
        "emails_sent",
        ["template_variant", "step_number", "sent_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_emails_template_variant", table_name="emails_sent")
    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.drop_column("template_variant")

    with op.batch_alter_table("drafts") as batch_op:
        batch_op.drop_constraint(
            "fk_drafts_workspace_account_id_workspace_accounts", type_="foreignkey"
        )
        batch_op.drop_column("template_variant")
        batch_op.drop_column("workspace_account_id")

    op.drop_index("uq_prospects_target_no_broken", table_name="prospects")
    with op.batch_alter_table("prospects") as batch_op:
        batch_op.drop_column("discovery_mode")
        batch_op.drop_column("deliverability_score")
