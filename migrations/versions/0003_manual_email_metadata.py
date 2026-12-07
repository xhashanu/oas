"""Support manual/reply emails in emails_sent with send_source, client_request_id, and nullable FKs.

Revision ID: 0003_manual_email_metadata
Revises: 0002_nullable_email_workspace_fk
Create Date: 2026-12-08 01:20:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_manual_email_metadata"
down_revision: str | Sequence[str] | None = "0002_nullable_email_workspace_fk"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.drop_constraint("fk_emails_sent_draft_id_drafts", type_="foreignkey")
        batch_op.drop_constraint("fk_emails_sent_prospect_id_prospects", type_="foreignkey")
        batch_op.alter_column("draft_id", existing_type=sa.Integer(), nullable=True)
        batch_op.alter_column("prospect_id", existing_type=sa.Integer(), nullable=True)
        batch_op.alter_column("unsubscribe_token", existing_type=sa.String(length=64), nullable=True)
        batch_op.alter_column(
            "step_number",
            existing_type=sa.Integer(),
            server_default="0",
            nullable=False,
        )
        batch_op.add_column(
            sa.Column(
                "send_source",
                sa.String(length=30),
                server_default="campaign",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("client_request_id", sa.String(length=100), nullable=True)
        )
        batch_op.create_unique_constraint(
            "uq_emails_sent_client_request_id", ["client_request_id"]
        )
        batch_op.create_foreign_key(
            "fk_emails_sent_draft_id_drafts",
            "drafts",
            ["draft_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_emails_sent_prospect_id_prospects",
            "prospects",
            ["prospect_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index("idx_emails_send_source", "emails_sent", ["send_source"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_emails_send_source", table_name="emails_sent")
    with op.batch_alter_table("emails_sent") as batch_op:
        batch_op.drop_constraint("fk_emails_sent_draft_id_drafts", type_="foreignkey")
        batch_op.drop_constraint("fk_emails_sent_prospect_id_prospects", type_="foreignkey")
        batch_op.drop_constraint("uq_emails_sent_client_request_id", type_="unique")
        batch_op.drop_column("client_request_id")
        batch_op.drop_column("send_source")
        batch_op.alter_column(
            "step_number",
            existing_type=sa.Integer(),
            server_default=None,
            nullable=False,
        )
        batch_op.alter_column("unsubscribe_token", existing_type=sa.String(length=64), nullable=False)
        batch_op.alter_column("prospect_id", existing_type=sa.Integer(), nullable=False)
        batch_op.alter_column("draft_id", existing_type=sa.Integer(), nullable=False)
        batch_op.create_foreign_key(
            "fk_emails_sent_draft_id_drafts", "drafts", ["draft_id"], ["id"]
        )
        batch_op.create_foreign_key(
            "fk_emails_sent_prospect_id_prospects", "prospects", ["prospect_id"], ["id"]
        )
