"""Add backlink_browser_sessions table and BacklinkAction OTP/retry/handoff columns.

Revision ID: 0012_browser_otp_and_sessions
Revises: 0011_multi_funnel_backlinks
Create Date: 2026-12-10 00:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_browser_otp_and_sessions"
down_revision: str | Sequence[str] | None = "0011_multi_funnel_backlinks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("backlink_actions", sa.Column("last_paused_url", sa.Text(), nullable=True))
    op.add_column(
        "backlink_actions",
        sa.Column("otp_attempts_used", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "backlink_actions",
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
    )

    op.create_table(
        "backlink_browser_sessions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("target_domain", sa.String(length=255), nullable=False),
        sa.Column("workspace_account_id", sa.Integer(), nullable=True),
        sa.Column("storage_state_enc", sa.Text(), nullable=True),
        sa.Column("portal_username", sa.String(length=255), nullable=True),
        sa.Column("portal_creds_enc", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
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
            ["workspace_account_id"], ["workspace_accounts.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "target_domain",
            "workspace_account_id",
            name="uq_backlink_browser_sessions_domain_acct",
        ),
    )
    op.create_index(
        "idx_backlink_browser_sessions_domain",
        "backlink_browser_sessions",
        ["target_domain"],
    )
    op.create_index(
        "idx_backlink_browser_sessions_expires",
        "backlink_browser_sessions",
        ["expires_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_backlink_browser_sessions_expires", table_name="backlink_browser_sessions")
    op.drop_index("idx_backlink_browser_sessions_domain", table_name="backlink_browser_sessions")
    op.drop_table("backlink_browser_sessions")

    op.drop_column("backlink_actions", "retry_count")
    op.drop_column("backlink_actions", "otp_attempts_used")
    op.drop_column("backlink_actions", "last_paused_url")
