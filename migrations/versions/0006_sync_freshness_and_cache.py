"""Add sync_state and api_response_cache tables for DB-first sync cooldowns and caching.

Revision ID: 0006_sync_freshness_and_cache
Revises: 0005_analytics_property_scope
Create Date: 2026-12-09 05:05:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_sync_freshness_and_cache"
down_revision: str | Sequence[str] | None = "0005_analytics_property_scope"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sync_state",
        sa.Column("resource_key", sa.String(length=255), nullable=False),
        sa.Column("cooldown_seconds", sa.Integer(), server_default="86400", nullable=False),
        sa.Column("last_synced_at", sa.DateTime(), nullable=True),
        sa.Column("next_eligible_at", sa.DateTime(), nullable=True),
        sa.Column("last_status", sa.String(length=40), server_default="never", nullable=False),
        sa.Column("last_etag", sa.String(length=255), nullable=True),
        sa.Column("last_payload_hash", sa.String(length=64), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("calls_saved_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("resource_key", name="pk_sync_state"),
    )

    op.create_table(
        "api_response_cache",
        sa.Column("cache_key", sa.String(length=255), nullable=False),
        sa.Column("namespace", sa.String(length=60), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("cache_key", name="pk_api_response_cache"),
    )
    op.create_index(
        "idx_api_cache_ns_exp",
        "api_response_cache",
        ["namespace", "expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_api_cache_ns_exp", table_name="api_response_cache")
    op.drop_table("api_response_cache")
    op.drop_table("sync_state")
