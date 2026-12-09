"""Add Keyword Planner tables (keyword_ideas, keyword_metrics).

Revision ID: 0002_keyword_planner
Revises: 0001_initial_schema
Create Date: 2026-12-08 06:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_keyword_planner"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "keyword_ideas",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("keyword", sa.String(length=255), nullable=False),
        sa.Column("seed_keyword", sa.String(length=255), nullable=True),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column("intent", sa.String(length=40), nullable=True),
        sa.Column("difficulty_score", sa.Integer(), nullable=True),
        sa.Column("suggested_tool_slug", sa.String(length=255), nullable=True),
        sa.Column("suggested_tool_url", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=30), server_default="new", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("search_volume", sa.Integer(), nullable=True),
        sa.Column("cpc_usd", sa.Float(), nullable=True),
        sa.Column("competition", sa.String(length=40), nullable=True),
        sa.Column("competition_index", sa.Integer(), nullable=True),
        sa.Column("metric_source", sa.String(length=40), nullable=True),
        sa.Column("metrics_fetched_at", sa.DateTime(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_keyword_ideas"),
        sa.UniqueConstraint(
            "keyword", "seed_keyword", name="uq_keyword_ideas_keyword_seed"
        ),
    )
    op.create_index(
        "idx_keyword_ideas_seed", "keyword_ideas", ["seed_keyword"]
    )
    op.create_index(
        "idx_keyword_ideas_status", "keyword_ideas", ["status"]
    )
    op.create_index(
        "idx_keyword_ideas_category", "keyword_ideas", ["category"]
    )

    op.create_table(
        "keyword_metrics",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("keyword", sa.String(length=255), nullable=False),
        sa.Column("search_volume", sa.Integer(), nullable=True),
        sa.Column("cpc_usd", sa.Float(), nullable=True),
        sa.Column("competition", sa.String(length=40), nullable=True),
        sa.Column("competition_index", sa.Integer(), nullable=True),
        sa.Column("low_top_of_page_bid_usd", sa.Float(), nullable=True),
        sa.Column("high_top_of_page_bid_usd", sa.Float(), nullable=True),
        sa.Column(
            "source",
            sa.String(length=40),
            server_default="serpapi",
            nullable=False,
        ),
        sa.Column(
            "fetched_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_keyword_metrics"),
    )
    op.create_index(
        "idx_keyword_metrics_keyword", "keyword_metrics", ["keyword"]
    )
    op.create_index(
        "idx_keyword_metrics_fetched", "keyword_metrics", ["fetched_at"]
    )


def downgrade() -> None:
    op.drop_index("idx_keyword_metrics_fetched", table_name="keyword_metrics")
    op.drop_index("idx_keyword_metrics_keyword", table_name="keyword_metrics")
    op.drop_table("keyword_metrics")
    op.drop_index("idx_keyword_ideas_category", table_name="keyword_ideas")
    op.drop_index("idx_keyword_ideas_status", table_name="keyword_ideas")
    op.drop_index("idx_keyword_ideas_seed", table_name="keyword_ideas")
    op.drop_table("keyword_ideas")
