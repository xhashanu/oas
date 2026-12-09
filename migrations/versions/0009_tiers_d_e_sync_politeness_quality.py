"""Multi-property workspace bindings, draft quality warnings, and prospect canonical keys.

Revision ID: 0009_tiers_d_e_sync_politeness_quality
Revises: 0008_tier_a_warmup_and_link_verify
Create Date: 2026-12-09 20:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from oas.domain.urls import compute_prospect_canonical_key

revision: str = "0009_tiers_d_e_sync_politeness_quality"
down_revision: str | Sequence[str] | None = "0008_tier_a_warmup_and_link_verify"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("workspace_sync_bindings") as batch_op:
        batch_op.drop_constraint("uq_workspace_sync_bindings_binding_type", type_="unique")
        batch_op.add_column(
            sa.Column(
                "property_key",
                sa.String(length=255),
                server_default="default",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "is_primary",
                sa.Boolean(),
                server_default=sa.text("1"),
                nullable=False,
            )
        )
        batch_op.create_unique_constraint(
            "uq_workspace_sync_bindings_type_prop",
            ["binding_type", "property_key"],
        )
    op.create_index(
        "idx_workspace_sync_bindings_type",
        "workspace_sync_bindings",
        ["binding_type"],
        unique=False,
    )

    with op.batch_alter_table("drafts") as batch_op:
        batch_op.add_column(
            sa.Column(
                "quality_warnings_json",
                sa.Text(),
                server_default="[]",
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("quality_checked_at", sa.DateTime(), nullable=True))

    with op.batch_alter_table("prospects") as batch_op:
        batch_op.add_column(sa.Column("canonical_key", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column(
                "secondary_contacts_json",
                sa.Text(),
                server_default="[]",
                nullable=False,
            )
        )
    op.create_index(
        "idx_prospects_canonical_key",
        "prospects",
        ["canonical_key"],
        unique=False,
    )

    # Backfill canonical_key on existing prospect rows so deduplication applies immediately.
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, target_url, broken_url FROM prospects")).fetchall()
    for pid, target_url, broken_url in rows:
        ckey = compute_prospect_canonical_key(str(target_url or ""), str(broken_url) if broken_url else None)
        bind.execute(
            sa.text("UPDATE prospects SET canonical_key = :ckey WHERE id = :pid"),
            {"ckey": ckey, "pid": pid},
        )


def downgrade() -> None:
    op.drop_index("idx_prospects_canonical_key", table_name="prospects")
    with op.batch_alter_table("prospects") as batch_op:
        batch_op.drop_column("secondary_contacts_json")
        batch_op.drop_column("canonical_key")

    with op.batch_alter_table("drafts") as batch_op:
        batch_op.drop_column("quality_checked_at")
        batch_op.drop_column("quality_warnings_json")

    op.drop_index("idx_workspace_sync_bindings_type", table_name="workspace_sync_bindings")
    with op.batch_alter_table("workspace_sync_bindings") as batch_op:
        batch_op.drop_constraint("uq_workspace_sync_bindings_type_prop", type_="unique")
        batch_op.drop_column("is_primary")
        batch_op.drop_column("property_key")
        batch_op.create_unique_constraint(
            "uq_workspace_sync_bindings_binding_type",
            ["binding_type"],
        )
