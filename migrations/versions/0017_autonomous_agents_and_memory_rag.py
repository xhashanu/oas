"""Autonomous multi-agent tables, LLM usage ledger, BacklinkAction funnel check cols, and SQLite FTS5 RAG."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_autonomous_agents_and_memory_rag"
down_revision = "0016_site_auth_state_and_tab_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_profiles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("slug", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("role_title", sa.String(length=120), nullable=False),
        sa.Column("department", sa.String(length=60), nullable=False, server_default="growth"),
        sa.Column("is_orchestrator", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("soul_md", sa.Text(), nullable=False, server_default=""),
        sa.Column("instructions_md", sa.Text(), nullable=False, server_default=""),
        sa.Column("model_override", sa.String(length=120), nullable=True),
        sa.Column("daily_token_cap", sa.Integer(), nullable=False, server_default="100000"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="idle"),
        sa.Column("current_task_id", sa.Integer(), nullable=True),
        sa.Column("current_activity", sa.Text(), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )

    op.create_table(
        "agent_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("parent_task_id", sa.Integer(), nullable=True),
        sa.Column("assigned_agent_slug", sa.String(length=40), nullable=False),
        sa.Column("created_by_slug", sa.String(length=40), nullable=False, server_default="atlas"),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("objective", sa.Text(), nullable=False),
        sa.Column("input_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("output_json", sa.Text(), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="queued"),
        sa.Column("correlation_id", sa.String(length=80), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(["parent_task_id"], ["agent_tasks.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_agent_tasks_agent_status", "agent_tasks", ["assigned_agent_slug", "status"])
    op.create_index("idx_agent_tasks_created_at", "agent_tasks", ["created_at"])

    op.create_table(
        "shared_context_entries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("author_agent_slug", sa.String(length=40), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=False),
        sa.Column("entity_type", sa.String(length=40), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("summary_text", sa.Text(), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("importance", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_shared_context_cat_imp",
        "shared_context_entries",
        ["category", "importance", "created_at"],
    )
    op.create_index("idx_shared_context_entity", "shared_context_entries", ["entity_type", "entity_id"])

    op.create_table(
        "agent_meetings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("topic", sa.String(length=255), nullable=False),
        sa.Column("called_by_slug", sa.String(length=40), nullable=False, server_default="atlas"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="active"),
        sa.Column("participants_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("summary_md", sa.Text(), nullable=True),
        sa.Column("action_items_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column(
            "started_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_agent_meetings_status", "agent_meetings", ["status", "started_at"])

    op.create_table(
        "agent_meeting_messages",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("meeting_id", sa.Integer(), nullable=False),
        sa.Column("speaker_slug", sa.String(length=40), nullable=False),
        sa.Column("turn_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message_md", sa.Text(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.ForeignKeyConstraint(["meeting_id"], ["agent_meetings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_meeting_msgs_meeting_turn",
        "agent_meeting_messages",
        ["meeting_id", "turn_index"],
    )

    op.create_table(
        "llm_usage_ledger",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("agent_slug", sa.String(length=40), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cached_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("est_cost_usd", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_llm_usage_agent_created", "llm_usage_ledger", ["agent_slug", "created_at"])
    op.create_index("idx_llm_usage_created", "llm_usage_ledger", ["created_at"])

    op.create_table(
        "agent_memory_chunks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("memory_type", sa.String(length=40), nullable=False),
        sa.Column("author_agent", sa.String(length=40), nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=True),
        sa.Column("entity_type", sa.String(length=40), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("content_text", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding_blob", sa.LargeBinary(), nullable=True),
        sa.Column("embedding_model", sa.String(length=120), nullable=True),
        sa.Column("importance", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("access_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_accessed_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("content_hash"),
    )
    op.create_index(
        "idx_memory_domain_type",
        "agent_memory_chunks",
        ["domain", "memory_type", "importance"],
    )

    with op.batch_alter_table("backlink_actions") as batch_op:
        batch_op.add_column(sa.Column("funnel_check_status", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("funnel_checked_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("funnel_check_evidence_json", sa.Text(), nullable=True))

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.execute(
            sa.text(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS agent_memory_fts USING fts5(
                    content_text,
                    domain,
                    memory_type,
                    content='agent_memory_chunks',
                    content_rowid='id'
                )
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER IF NOT EXISTS agent_memory_ai AFTER INSERT ON agent_memory_chunks BEGIN
                    INSERT INTO agent_memory_fts(rowid, content_text, domain, memory_type)
                    VALUES (new.id, new.content_text, COALESCE(new.domain, ''), new.memory_type);
                END
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER IF NOT EXISTS agent_memory_ad AFTER DELETE ON agent_memory_chunks BEGIN
                    INSERT INTO agent_memory_fts(agent_memory_fts, rowid, content_text, domain, memory_type)
                    VALUES ('delete', old.id, old.content_text, COALESCE(old.domain, ''), old.memory_type);
                END
                """
            )
        )
        op.execute(
            sa.text(
                """
                CREATE TRIGGER IF NOT EXISTS agent_memory_au AFTER UPDATE ON agent_memory_chunks BEGIN
                    INSERT INTO agent_memory_fts(agent_memory_fts, rowid, content_text, domain, memory_type)
                    VALUES ('delete', old.id, old.content_text, COALESCE(old.domain, ''), old.memory_type);
                    INSERT INTO agent_memory_fts(rowid, content_text, domain, memory_type)
                    VALUES (new.id, new.content_text, COALESCE(new.domain, ''), new.memory_type);
                END
                """
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        op.execute(sa.text("DROP TRIGGER IF EXISTS agent_memory_au"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS agent_memory_ad"))
        op.execute(sa.text("DROP TRIGGER IF EXISTS agent_memory_ai"))
        op.execute(sa.text("DROP TABLE IF EXISTS agent_memory_fts"))

    with op.batch_alter_table("backlink_actions") as batch_op:
        batch_op.drop_column("funnel_check_evidence_json")
        batch_op.drop_column("funnel_checked_at")
        batch_op.drop_column("funnel_check_status")

    op.drop_index("idx_memory_domain_type", table_name="agent_memory_chunks")
    op.drop_table("agent_memory_chunks")

    op.drop_index("idx_llm_usage_created", table_name="llm_usage_ledger")
    op.drop_index("idx_llm_usage_agent_created", table_name="llm_usage_ledger")
    op.drop_table("llm_usage_ledger")

    op.drop_index("idx_meeting_msgs_meeting_turn", table_name="agent_meeting_messages")
    op.drop_table("agent_meeting_messages")

    op.drop_index("idx_agent_meetings_status", table_name="agent_meetings")
    op.drop_table("agent_meetings")

    op.drop_index("idx_shared_context_entity", table_name="shared_context_entries")
    op.drop_index("idx_shared_context_cat_imp", table_name="shared_context_entries")
    op.drop_table("shared_context_entries")

    op.drop_index("idx_agent_tasks_created_at", table_name="agent_tasks")
    op.drop_index("idx_agent_tasks_agent_status", table_name="agent_tasks")
    op.drop_table("agent_tasks")

    op.drop_table("agent_profiles")
