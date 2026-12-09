"""Add shared_browser_lease table and backlink_browser_sessions sync/profile columns.

Revision ID: 0013_shared_browser_lease
Revises: 0012_browser_otp_and_sessions
Create Date: 2026-12-10 02:40:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_shared_browser_lease"
down_revision: str | Sequence[str] | None = "0012_browser_otp_and_sessions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "backlink_browser_sessions",
        sa.Column("platform_name", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "backlink_browser_sessions",
        sa.Column("profile_url", sa.Text(), nullable=True),
    )
    op.add_column(
        "backlink_browser_sessions",
        sa.Column(
            "logged_in_confirmed",
            sa.Boolean(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "backlink_browser_sessions",
        sa.Column("profile_synced_at", sa.DateTime(), nullable=True),
    )

    op.create_table(
        "shared_browser_lease",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("lease_state", sa.String(length=30), server_default="idle", nullable=False),
        sa.Column("holder_id", sa.String(length=160), nullable=True),
        sa.Column("action_id", sa.Integer(), nullable=True),
        sa.Column("current_url", sa.Text(), nullable=True),
        sa.Column("active_tab_id", sa.String(length=128), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["action_id"], ["backlink_actions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(
        "INSERT INTO shared_browser_lease (id, lease_state, cancel_requested) "
        "VALUES (1, 'idle', 0)"
    )


def downgrade() -> None:
    op.drop_table("shared_browser_lease")
    op.drop_column("backlink_browser_sessions", "profile_synced_at")
    op.drop_column("backlink_browser_sessions", "logged_in_confirmed")
    op.drop_column("backlink_browser_sessions", "profile_url")
    op.drop_column("backlink_browser_sessions", "platform_name")
