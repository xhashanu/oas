"""Add Sellbird email verification metadata, domain_email_intel, and SEO/GEO audit tables.

Revision ID: 0007_lychee_sellbird_seo_audits
Revises: 0006_sync_freshness_and_cache
Create Date: 2026-12-09 05:20:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_lychee_sellbird_seo_audits"
down_revision: str | Sequence[str] | None = "0006_sync_freshness_and_cache"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("prospects") as batch_op:
        batch_op.add_column(
            sa.Column(
                "email_verification_status",
                sa.String(length=20),
                server_default="guess",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column("email_verification_provider", sa.String(length=40), nullable=True)
        )
        batch_op.add_column(sa.Column("email_verified_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("email_is_catch_all", sa.Boolean(), nullable=True))
        batch_op.add_column(
            sa.Column("email_mx_provider", sa.String(length=40), nullable=True)
        )
        batch_op.add_column(sa.Column("email_verification_detail", sa.Text(), nullable=True))
    op.create_index(
        "idx_prospects_verif_status",
        "prospects",
        ["email_verification_status", "status"],
        unique=False,
    )

    op.create_table(
        "domain_email_intel",
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("mx_provider", sa.String(length=40), nullable=True),
        sa.Column("is_catch_all", sa.Boolean(), nullable=True),
        sa.Column("learned_pattern", sa.String(length=80), nullable=True),
        sa.Column("pattern_confidence", sa.Float(), server_default="0.0", nullable=False),
        sa.Column(
            "checked_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("domain", name="pk_domain_email_intel"),
    )

    op.create_table(
        "seo_audits",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("page_url", sa.Text(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("canonical_url", sa.Text(), nullable=True),
        sa.Column("is_noindex", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("overall_score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("technical_score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("onpage_score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("schema_score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("geo_score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("geo_breakdown_json", sa.Text(), server_default="{}", nullable=False),
        sa.Column("detected_schemas_json", sa.Text(), server_default="[]", nullable=False),
        sa.Column("issues_count_critical", sa.Integer(), server_default="0", nullable=False),
        sa.Column("issues_count_high", sa.Integer(), server_default="0", nullable=False),
        sa.Column("linked_pr_id", sa.Integer(), nullable=True),
        sa.Column(
            "audited_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["linked_pr_id"],
            ["codebase_prs.id"],
            name="fk_seo_audits_linked_pr_id_codebase_prs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_seo_audits"),
    )
    op.create_index(
        "idx_seo_audits_url_date",
        "seo_audits",
        ["page_url", "audited_at"],
        unique=False,
    )

    op.create_table(
        "seo_audit_issues",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("audit_id", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(length=30), nullable=False),
        sa.Column("rule_id", sa.String(length=80), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("recommended_fix", sa.Text(), nullable=False),
        sa.Column("auto_fixable", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("status", sa.String(length=30), server_default="open", nullable=False),
        sa.Column("bug_report_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["audit_id"],
            ["seo_audits.id"],
            name="fk_seo_audit_issues_audit_id_seo_audits",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["bug_report_id"],
            ["bug_reports.id"],
            name="fk_seo_audit_issues_bug_report_id_bug_reports",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_seo_audit_issues"),
    )
    op.create_index(
        "idx_seo_issues_audit_sev",
        "seo_audit_issues",
        ["audit_id", "severity", "status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_seo_issues_audit_sev", table_name="seo_audit_issues")
    op.drop_table("seo_audit_issues")
    op.drop_index("idx_seo_audits_url_date", table_name="seo_audits")
    op.drop_table("seo_audits")
    op.drop_table("domain_email_intel")

    op.drop_index("idx_prospects_verif_status", table_name="prospects")
    with op.batch_alter_table("prospects") as batch_op:
        batch_op.drop_column("email_verification_detail")
        batch_op.drop_column("email_mx_provider")
        batch_op.drop_column("email_is_catch_all")
        batch_op.drop_column("email_verified_at")
        batch_op.drop_column("email_verification_provider")
        batch_op.drop_column("email_verification_status")
