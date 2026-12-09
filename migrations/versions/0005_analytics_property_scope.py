"""Scope SEO daily and page metrics by workspace_account_id, source, and property_key.

Revision ID: 0005_analytics_property_scope
Revises: 0004_growth_os_core
Create Date: 2026-12-08 02:20:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_analytics_property_scope"
down_revision: str | Sequence[str] | None = "0004_growth_os_core"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("seo_daily_metrics") as batch_op:
        batch_op.drop_constraint("uq_seo_daily_date_source", type_="unique")
        batch_op.add_column(sa.Column("workspace_account_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "property_key",
                sa.String(length=255),
                server_default="default",
                nullable=False,
            )
        )
        batch_op.create_foreign_key(
            "fk_seo_daily_metrics_workspace_account_id_workspace_accounts",
            "workspace_accounts",
            ["workspace_account_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_unique_constraint(
            "uq_seo_daily_date_source_prop",
            ["metric_date", "source", "property_key"],
        )
    op.create_index(
        "idx_seo_daily_lookup",
        "seo_daily_metrics",
        ["source", "property_key", "metric_date"],
        unique=False,
    )

    with op.batch_alter_table("seo_page_metrics") as batch_op:
        batch_op.drop_constraint("uq_seo_page_date_url", type_="unique")
        batch_op.add_column(sa.Column("workspace_account_id", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "source",
                sa.String(length=20),
                server_default="gsc",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "property_key",
                sa.String(length=255),
                server_default="default",
                nullable=False,
            )
        )
        batch_op.create_foreign_key(
            "fk_seo_page_metrics_workspace_account_id_workspace_accounts",
            "workspace_accounts",
            ["workspace_account_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_unique_constraint(
            "uq_seo_page_date_url_src_prop",
            ["metric_date", "page_url", "source", "property_key"],
        )
    op.create_index(
        "idx_seo_page_scope",
        "seo_page_metrics",
        ["source", "property_key", "metric_date"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_seo_page_scope", table_name="seo_page_metrics")
    with op.batch_alter_table("seo_page_metrics") as batch_op:
        batch_op.drop_constraint("uq_seo_page_date_url_src_prop", type_="unique")
        batch_op.drop_constraint(
            "fk_seo_page_metrics_workspace_account_id_workspace_accounts",
            type_="foreignkey",
        )
        batch_op.drop_column("property_key")
        batch_op.drop_column("source")
        batch_op.drop_column("workspace_account_id")
        batch_op.create_unique_constraint("uq_seo_page_date_url", ["metric_date", "page_url"])

    op.drop_index("idx_seo_daily_lookup", table_name="seo_daily_metrics")
    with op.batch_alter_table("seo_daily_metrics") as batch_op:
        batch_op.drop_constraint("uq_seo_daily_date_source_prop", type_="unique")
        batch_op.drop_constraint(
            "fk_seo_daily_metrics_workspace_account_id_workspace_accounts",
            type_="foreignkey",
        )
        batch_op.drop_column("property_key")
        batch_op.drop_column("workspace_account_id")
        batch_op.create_unique_constraint("uq_seo_daily_date_source", ["metric_date", "source"])
