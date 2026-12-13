"""Closed-loop agent task cycles table for Assigned->Aimed->Gained->Drawback->Re-Evaluation."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_closed_loop_and_db_bridge"
down_revision = "0017_autonomous_agents_and_memory_rag"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_task_cycles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("parent_cycle_id", sa.Integer(), nullable=True),
        sa.Column("agent_slug", sa.String(length=40), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("entity_type", sa.String(length=40), nullable=False),
        sa.Column("entity_id", sa.String(length=128), nullable=False),
        sa.Column("iteration", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_iterations", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("assigned_task_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("aimed_result_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("baseline_snapshot_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("gained_result_json", sa.Text(), nullable=True),
        sa.Column("drawback_json", sa.Text(), nullable=True),
        sa.Column(
            "reevaluation_verdict",
            sa.String(length=40),
            nullable=False,
            server_default="pending",
        ),
        sa.Column(
            "reevaluation_phase",
            sa.String(length=30),
            nullable=False,
            server_default="immediate",
        ),
        sa.Column("reevaluation_due_at", sa.DateTime(), nullable=True),
        sa.Column("evaluated_at", sa.DateTime(), nullable=True),
        sa.Column("cooldown_until", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(["task_id"], ["agent_tasks.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["parent_cycle_id"], ["agent_task_cycles.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_cycles_due",
        "agent_task_cycles",
        ["reevaluation_verdict", "reevaluation_due_at"],
    )
    op.create_index(
        "idx_cycles_agent_created",
        "agent_task_cycles",
        ["agent_slug", "created_at"],
    )
    op.create_index(
        "idx_cycles_entity",
        "agent_task_cycles",
        ["channel", "entity_type", "entity_id"],
    )
    op.create_index("idx_cycles_task", "agent_task_cycles", ["task_id"])


def downgrade() -> None:
    op.drop_index("idx_cycles_task", table_name="agent_task_cycles")
    op.drop_index("idx_cycles_entity", table_name="agent_task_cycles")
    op.drop_index("idx_cycles_agent_created", table_name="agent_task_cycles")
    op.drop_index("idx_cycles_due", table_name="agent_task_cycles")
    op.drop_table("agent_task_cycles")
