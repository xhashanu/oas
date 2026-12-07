"""Make emails_sent.workspace_account_id nullable with ON DELETE SET NULL for safe account removal.

Revision ID: 0002_nullable_email_workspace_fk
Revises: 0001_initial_schema
Create Date: 2026-12-08 00:45:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_nullable_email_workspace_fk"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.drop_constraint(
            "fk_emails_sent_workspace_account_id_workspace_accounts", type_="foreignkey"
        )
        batch_op.alter_column(
            "workspace_account_id",
            existing_type=sa.Integer(),
            nullable=True,
        )
        batch_op.create_foreign_key(
            "fk_emails_sent_workspace_account_id_workspace_accounts",
            "workspace_accounts",
            ["workspace_account_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.drop_constraint(
            "fk_emails_sent_workspace_account_id_workspace_accounts", type_="foreignkey"
        )
        batch_op.alter_column(
            "workspace_account_id",
            existing_type=sa.Integer(),
            nullable=False,
        )
        batch_op.create_foreign_key(
            "fk_emails_sent_workspace_account_id_workspace_accounts",
            "workspace_accounts",
            ["workspace_account_id"],
            ["id"],
        )
