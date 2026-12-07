"""Initial OAS v2.0 schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-07 15:50:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspace_accounts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("auth_type", sa.String(length=40), nullable=False),
        sa.Column("account_role", sa.String(length=30), server_default="outreach", nullable=False),
        sa.Column("email_address", sa.String(length=320), nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("from_name", sa.String(length=120), nullable=False),
        sa.Column("scopes_json", sa.Text(), nullable=False),
        sa.Column("encrypted_creds", sa.LargeBinary(), nullable=False),
        sa.Column("token_expires_at", sa.DateTime(), nullable=True),
        sa.Column("gmail_history_id", sa.String(length=128), nullable=True),
        sa.Column("warmup_phase", sa.String(length=30), server_default="week_1", nullable=False),
        sa.Column("daily_cap", sa.Integer(), server_default="10", nullable=False),
        sa.Column("is_trial_account", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="active", nullable=False),
        sa.Column("last_synced_at", sa.DateTime(), nullable=True),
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
        sa.PrimaryKeyConstraint("id", name="pk_workspace_accounts"),
        sa.UniqueConstraint("email_address", name="uq_workspace_accounts_email_address"),
        sa.UniqueConstraint("label", name="uq_workspace_accounts_label"),
    )

    op.create_table(
        "oauth_states",
        sa.Column("state", sa.String(length=128), nullable=False),
        sa.Column("workspace_account_id", sa.Integer(), nullable=False),
        sa.Column("code_verifier", sa.String(length=256), nullable=False),
        sa.Column("created_by", sa.String(length=120), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_account_id"],
            ["workspace_accounts.id"],
            name="fk_oauth_states_workspace_account_id_workspace_accounts",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("state", name="pk_oauth_states"),
    )

    op.create_table(
        "query_queue",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("query_text", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=60), server_default="broken_link", nullable=False),
        sa.Column("provider_hint", sa.String(length=40), nullable=True),
        sa.Column("priority", sa.Integer(), server_default="50", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column("cadence_hours", sa.Integer(), server_default="168", nullable=False),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column(
            "next_run_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("total_runs", sa.Integer(), server_default="0", nullable=False),
        sa.Column("prospects_found", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_query_queue"),
        sa.UniqueConstraint("query_text", name="uq_query_queue_query_text"),
    )

    op.create_table(
        "prospects",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("target_url", sa.Text(), nullable=False),
        sa.Column("broken_url", sa.Text(), nullable=True),
        sa.Column("broken_http_status", sa.Integer(), nullable=True),
        sa.Column("page_title", sa.Text(), nullable=True),
        sa.Column("page_section", sa.Text(), nullable=True),
        sa.Column("anchor_text", sa.Text(), nullable=True),
        sa.Column("suggested_tool_slug", sa.String(length=255), nullable=True),
        sa.Column("suggested_tool_url", sa.Text(), nullable=True),
        sa.Column("contact_email", sa.String(length=320), nullable=True),
        sa.Column("contact_name", sa.String(length=255), nullable=True),
        sa.Column("contact_role", sa.String(length=120), nullable=True),
        sa.Column("contact_source", sa.String(length=40), server_default="unknown", nullable=False),
        sa.Column("contact_confidence", sa.Float(), server_default="0.0", nullable=False),
        sa.Column("mx_valid", sa.Boolean(), nullable=True),
        sa.Column("status", sa.String(length=30), server_default="discovered", nullable=False),
        sa.Column("source_query_id", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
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
            ["source_query_id"],
            ["query_queue.id"],
            name="fk_prospects_source_query_id_query_queue",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_prospects"),
        sa.UniqueConstraint("target_url", "broken_url", name="uq_prospects_target_broken"),
    )
    op.create_index("idx_prospects_domain_status", "prospects", ["domain", "status"], unique=False)
    op.create_index("idx_prospects_email", "prospects", ["contact_email"], unique=False)

    op.create_table(
        "drafts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("prospect_id", sa.Integer(), nullable=False),
        sa.Column("step_number", sa.Integer(), server_default="1", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column("sender_domain", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column("body_html", sa.Text(), nullable=True),
        sa.Column("body_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="pending", nullable=False),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("approved_by", sa.String(length=120), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(length=120), server_default="system", nullable=False),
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
            ["prospect_id"],
            ["prospects.id"],
            name="fk_drafts_prospect_id_prospects",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_drafts"),
        sa.UniqueConstraint("prospect_id", "step_number", "version", name="uq_drafts_step_version"),
    )
    op.create_index("idx_drafts_status", "drafts", ["status"], unique=False)
    op.create_index(
        "uq_drafts_active_step",
        "drafts",
        ["prospect_id", "step_number"],
        unique=True,
        sqlite_where=sa.text("is_active = 1"),
        postgresql_where=sa.text("is_active = true"),
    )

    op.create_table(
        "emails_sent",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("draft_id", sa.Integer(), nullable=False),
        sa.Column("prospect_id", sa.Integer(), nullable=False),
        sa.Column("workspace_account_id", sa.Integer(), nullable=False),
        sa.Column("step_number", sa.Integer(), nullable=False),
        sa.Column("sender_domain", sa.String(length=255), nullable=False),
        sa.Column("from_email", sa.String(length=320), nullable=False),
        sa.Column("to_email", sa.String(length=320), nullable=False),
        sa.Column("recipient_domain", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("message_id", sa.String(length=255), nullable=False),
        sa.Column("unsubscribe_token", sa.String(length=64), nullable=False),
        sa.Column("gmail_message_id", sa.String(length=128), nullable=True),
        sa.Column("gmail_thread_id", sa.String(length=128), nullable=True),
        sa.Column("thread_id", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="sending", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("bounced_at", sa.DateTime(), nullable=True),
        sa.Column("bounce_type", sa.String(length=30), nullable=True),
        sa.Column("bounce_diagnostic", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["draft_id"], ["drafts.id"], name="fk_emails_sent_draft_id_drafts"
        ),
        sa.ForeignKeyConstraint(
            ["prospect_id"], ["prospects.id"], name="fk_emails_sent_prospect_id_prospects"
        ),
        sa.ForeignKeyConstraint(
            ["workspace_account_id"],
            ["workspace_accounts.id"],
            name="fk_emails_sent_workspace_account_id_workspace_accounts",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_emails_sent"),
        sa.UniqueConstraint("draft_id", name="uq_emails_sent_draft_id"),
        sa.UniqueConstraint("gmail_message_id", name="uq_emails_sent_gmail_message_id"),
        sa.UniqueConstraint("message_id", name="uq_emails_sent_message_id"),
        sa.UniqueConstraint("unsubscribe_token", name="uq_emails_sent_unsubscribe_token"),
    )
    op.create_index(
        "idx_emails_account_date", "emails_sent", ["workspace_account_id", "sent_at"], unique=False
    )
    op.create_index("idx_emails_gmail_thread", "emails_sent", ["gmail_thread_id"], unique=False)
    op.create_index(
        "idx_emails_recipient_domain", "emails_sent", ["recipient_domain", "sent_at"], unique=False
    )
    op.create_index("idx_emails_sender_date", "emails_sent", ["sender_domain", "sent_at"], unique=False)
    op.create_index("idx_emails_thread", "emails_sent", ["thread_id"], unique=False)

    op.create_table(
        "replies",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("email_sent_id", sa.Integer(), nullable=True),
        sa.Column("prospect_id", sa.Integer(), nullable=True),
        sa.Column("workspace_account_id", sa.Integer(), nullable=True),
        sa.Column("gmail_message_id", sa.String(length=128), nullable=False),
        sa.Column("gmail_thread_id", sa.String(length=128), nullable=True),
        sa.Column("message_id", sa.String(length=255), nullable=False),
        sa.Column("in_reply_to", sa.String(length=255), nullable=True),
        sa.Column("references_header", sa.Text(), nullable=True),
        sa.Column("from_email", sa.String(length=320), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column(
            "classification", sa.String(length=40), server_default="unclassified", nullable=False
        ),
        sa.Column("confidence", sa.Float(), server_default="0.0", nullable=False),
        sa.Column("status", sa.String(length=30), server_default="new", nullable=False),
        sa.Column("handled_by", sa.String(length=120), nullable=True),
        sa.Column("handled_at", sa.DateTime(), nullable=True),
        sa.Column("action_taken", sa.String(length=60), nullable=True),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["email_sent_id"],
            ["emails_sent.id"],
            name="fk_replies_email_sent_id_emails_sent",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["prospect_id"],
            ["prospects.id"],
            name="fk_replies_prospect_id_prospects",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_account_id"],
            ["workspace_accounts.id"],
            name="fk_replies_workspace_account_id_workspace_accounts",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_replies"),
        sa.UniqueConstraint("gmail_message_id", name="uq_replies_gmail_message_id"),
        sa.UniqueConstraint("message_id", name="uq_replies_message_id"),
    )
    op.create_index("idx_replies_classification", "replies", ["classification"], unique=False)
    op.create_index("idx_replies_status", "replies", ["status"], unique=False)

    op.create_table(
        "suppression_list",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entry_type", sa.String(length=20), nullable=False),
        sa.Column("value", sa.String(length=320), nullable=False),
        sa.Column("reason", sa.String(length=40), nullable=False),
        sa.Column("source_ref", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_suppression_list"),
        sa.UniqueConstraint("value", name="uq_suppression_list_value"),
    )
    op.create_index(
        "idx_suppression_type_val", "suppression_list", ["entry_type", "value"], unique=False
    )

    op.create_table(
        "job_queue",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_type", sa.String(length=60), nullable=False),
        sa.Column("idempotency_key", sa.String(length=160), nullable=True),
        sa.Column("payload_json", sa.Text(), server_default="{}", nullable=False),
        sa.Column("status", sa.String(length=30), server_default="queued", nullable=False),
        sa.Column("priority", sa.Integer(), server_default="50", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False),
        sa.Column(
            "scheduled_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("claimed_by", sa.String(length=120), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_job_queue"),
        sa.UniqueConstraint("idempotency_key", name="uq_job_queue_idempotency_key"),
    )
    op.create_index(
        "idx_jobs_claim", "job_queue", ["status", "scheduled_at", "priority"], unique=False
    )
    op.create_index("idx_jobs_lease", "job_queue", ["status", "lease_expires_at"], unique=False)

    op.create_table(
        "job_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("level", sa.String(length=20), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("meta_json", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["job_queue.id"], name="fk_job_logs_job_id_job_queue", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_job_logs"),
    )
    op.create_index("idx_job_logs_job", "job_logs", ["job_id", "id"], unique=False)

    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_outbox_events"),
    )
    op.create_index(
        "idx_outbox_pending", "outbox_events", ["status", "next_attempt_at"], unique=False
    )

    op.create_table(
        "system_config",
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("value_json", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("updated_by", sa.String(length=120), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("key", name="pk_system_config"),
    )

    op.create_table(
        "metrics_snapshots",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("metrics_json", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_metrics_snapshots"),
        sa.UniqueConstraint("snapshot_date", name="uq_metrics_snapshots_snapshot_date"),
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=False),
        sa.Column("actor_id", sa.String(length=120), nullable=False),
        sa.Column("actor_scope", sa.String(length=80), nullable=False),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("entity_type", sa.String(length=60), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=True),
        sa.Column("after_json", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_log"),
    )
    op.create_index("idx_audit_created", "audit_log", ["created_at"], unique=False)
    op.create_index("idx_audit_entity", "audit_log", ["entity_type", "entity_id"], unique=False)
    op.create_index("idx_audit_scope", "audit_log", ["actor_scope", "created_at"], unique=False)

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=120), nullable=False),
        sa.Column("hostname", sa.String(length=120), nullable=False),
        sa.Column("pid", sa.Integer(), nullable=False),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "last_seen_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("worker_id", name="pk_worker_heartbeats"),
    )


def downgrade() -> None:
    op.drop_table("worker_heartbeats")
    op.drop_index("idx_audit_scope", table_name="audit_log")
    op.drop_index("idx_audit_entity", table_name="audit_log")
    op.drop_index("idx_audit_created", table_name="audit_log")
    op.drop_table("audit_log")
    op.drop_table("metrics_snapshots")
    op.drop_table("system_config")
    op.drop_index("idx_outbox_pending", table_name="outbox_events")
    op.drop_table("outbox_events")
    op.drop_index("idx_job_logs_job", table_name="job_logs")
    op.drop_table("job_logs")
    op.drop_index("idx_jobs_lease", table_name="job_queue")
    op.drop_index("idx_jobs_claim", table_name="job_queue")
    op.drop_table("job_queue")
    op.drop_index("idx_suppression_type_val", table_name="suppression_list")
    op.drop_table("suppression_list")
    op.drop_index("idx_replies_status", table_name="replies")
    op.drop_index("idx_replies_classification", table_name="replies")
    op.drop_table("replies")
    op.drop_index("idx_emails_thread", table_name="emails_sent")
    op.drop_index("idx_emails_sender_date", table_name="emails_sent")
    op.drop_index("idx_emails_recipient_domain", table_name="emails_sent")
    op.drop_index("idx_emails_gmail_thread", table_name="emails_sent")
    op.drop_index("idx_emails_account_date", table_name="emails_sent")
    op.drop_table("emails_sent")
    op.drop_index("uq_drafts_active_step", table_name="drafts")
    op.drop_index("idx_drafts_status", table_name="drafts")
    op.drop_table("drafts")
    op.drop_index("idx_prospects_email", table_name="prospects")
    op.drop_index("idx_prospects_domain_status", table_name="prospects")
    op.drop_table("prospects")
    op.drop_table("query_queue")
    op.drop_table("oauth_states")
    op.drop_table("workspace_accounts")
