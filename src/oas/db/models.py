"""SQLAlchemy 2.0 database models (single source of truth for Alembic)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    """Return current UTC timestamp as naive datetime matching SQLite CURRENT_TIMESTAMP."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    """Declarative base with deterministic constraint naming convention."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class WorkspaceAccount(Base):
    """Encrypted Google Workspace OAuth 2.0 / DwD credential and warmup state."""

    __tablename__ = "workspace_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    label: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    auth_type: Mapped[str] = mapped_column(String(40), nullable=False)
    account_role: Mapped[str] = mapped_column(
        String(30), nullable=False, default="outreach", server_default="outreach"
    )
    email_address: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    from_name: Mapped[str] = mapped_column(String(120), nullable=False)
    scopes_json: Mapped[str] = mapped_column(Text, nullable=False)
    encrypted_creds: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    gmail_history_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    warmup_phase: Mapped[str] = mapped_column(
        String(30), nullable=False, default="week_1", server_default="week_1"
    )
    phase_started_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    daily_cap: Mapped[int] = mapped_column(
        Integer, nullable=False, default=10, server_default="10"
    )
    is_trial_account: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="active", server_default="active"
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class OAuthState(Base):
    """Short-lived single-use PKCE/CSRF state for Google OAuth browser redirects."""

    __tablename__ = "oauth_states"

    state: Mapped[str] = mapped_column(String(128), primary_key=True)
    workspace_account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="CASCADE"), nullable=False
    )
    code_verifier: Mapped[str] = mapped_column(String(256), nullable=False)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class QueryItem(Base):
    """Search query queue for broken-link & resource page discovery."""

    __tablename__ = "query_queue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    query_text: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    category: Mapped[str] = mapped_column(
        String(60), nullable=False, default="broken_link", server_default="broken_link"
    )
    provider_hint: Mapped[str | None] = mapped_column(String(40), nullable=True)
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=50, server_default="50"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    cadence_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=168, server_default="168"
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_run_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    total_runs: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    prospects_found: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class Prospect(Base):
    """Outreach prospects discovered via search/crawl or added manually."""

    __tablename__ = "prospects"
    __table_args__ = (
        UniqueConstraint("target_url", "broken_url", name="uq_prospects_target_broken"),
        Index(
            "uq_prospects_target_no_broken",
            "target_url",
            unique=True,
            sqlite_where=text("broken_url IS NULL"),
            postgresql_where=text("broken_url IS NULL"),
        ),
        Index("idx_prospects_domain_status", "domain", "status"),
        Index("idx_prospects_email", "contact_email"),
        Index("idx_prospects_verif_status", "email_verification_status", "status"),
        Index("idx_prospects_won_link_check", "status", "link_next_check_at"),
        Index("idx_prospects_canonical_key", "canonical_key"),
        Index("idx_prospects_target_domain_id", "target_domain_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_domain_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("target_domains.id", ondelete="SET NULL"), nullable=True
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    broken_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    broken_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    page_section: Mapped[str | None] = mapped_column(Text, nullable=True)
    anchor_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    suggested_tool_slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    suggested_tool_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_role: Mapped[str | None] = mapped_column(String(120), nullable=True)
    contact_source: Mapped[str] = mapped_column(
        String(40), nullable=False, default="unknown", server_default="unknown"
    )
    contact_confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0.0"
    )
    mx_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    email_verification_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="guess", server_default="guess"
    )
    email_verification_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    email_is_catch_all: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    email_mx_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    email_verification_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    deliverability_score: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0.0"
    )
    discovery_mode: Mapped[str] = mapped_column(
        String(30), nullable=False, default="broken_link", server_default="broken_link"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="discovered", server_default="discovered"
    )
    link_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    link_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    link_found_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_check_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    link_next_check_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    source_query_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("query_queue.id", ondelete="SET NULL"), nullable=True
    )
    canonical_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    secondary_contacts_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class Draft(Base):
    """Versioned outreach email drafts awaiting approval or dispatch."""

    __tablename__ = "drafts"
    __table_args__ = (
        UniqueConstraint("prospect_id", "step_number", "version", name="uq_drafts_step_version"),
        Index(
            "uq_drafts_active_step",
            "prospect_id",
            "step_number",
            unique=True,
            sqlite_where=text("is_active = 1"),
            postgresql_where=text("is_active = true"),
        ),
        Index("idx_drafts_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prospect_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("prospects.id", ondelete="CASCADE"), nullable=False
    )
    step_number: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    workspace_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="SET NULL"), nullable=True
    )
    sender_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    template_variant: Mapped[str] = mapped_column(
        String(60), nullable=False, default="default", server_default="default"
    )
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    body_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    quality_warnings_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    quality_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="pending", server_default="pending"
    )
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str] = mapped_column(
        String(120), nullable=False, default="system", server_default="system"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class EmailSent(Base):
    """Idempotent outbound email log linked to Workspace accounts and RFC 8058 tokens."""

    __tablename__ = "emails_sent"
    __table_args__ = (
        Index("idx_emails_account_date", "workspace_account_id", "sent_at"),
        Index("idx_emails_sender_date", "sender_domain", "sent_at"),
        Index("idx_emails_recipient_domain", "recipient_domain", "sent_at"),
        Index("idx_emails_thread", "thread_id"),
        Index("idx_emails_gmail_thread", "gmail_thread_id"),
        Index("idx_emails_template_variant", "template_variant", "step_number", "sent_at"),
        Index("idx_emails_target_domain_id", "target_domain_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_domain_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("target_domains.id", ondelete="SET NULL"), nullable=True
    )
    draft_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("drafts.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    prospect_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("prospects.id", ondelete="SET NULL"), nullable=True
    )
    workspace_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="SET NULL"), nullable=True
    )
    send_source: Mapped[str] = mapped_column(
        String(30), nullable=False, default="campaign", server_default="campaign"
    )
    client_request_id: Mapped[str | None] = mapped_column(
        String(100), nullable=True, unique=True
    )
    step_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    template_variant: Mapped[str] = mapped_column(
        String(60), nullable=False, default="default", server_default="default"
    )
    sender_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    from_email: Mapped[str] = mapped_column(String(320), nullable=False)
    to_email: Mapped[str] = mapped_column(String(320), nullable=False)
    recipient_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    unsubscribe_token: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    gmail_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    gmail_thread_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    thread_id: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="sending", server_default="sending"
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    bounced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    bounce_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    bounce_diagnostic: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class Reply(Base):
    """Inbound Gmail replies and bounces synced via users.history.list."""

    __tablename__ = "replies"
    __table_args__ = (
        Index("idx_replies_status", "status"),
        Index("idx_replies_classification", "classification"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email_sent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("emails_sent.id", ondelete="SET NULL"), nullable=True
    )
    prospect_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("prospects.id", ondelete="SET NULL"), nullable=True
    )
    workspace_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="SET NULL"), nullable=True
    )
    gmail_message_id: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    gmail_thread_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    message_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(255), nullable=True)
    references_header: Mapped[str | None] = mapped_column(Text, nullable=True)
    from_email: Mapped[str] = mapped_column(String(320), nullable=False)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_text: Mapped[str] = mapped_column(Text, nullable=False)
    classification: Mapped[str] = mapped_column(
        String(40), nullable=False, default="unclassified", server_default="unclassified"
    )
    confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0.0"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="new", server_default="new"
    )
    handled_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    action_taken: Mapped[str | None] = mapped_column(String(60), nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class SuppressionEntry(Base):
    """Normalized lowercase suppression entries for opt-outs, hard bounces, and policy."""

    __tablename__ = "suppression_list"
    __table_args__ = (Index("idx_suppression_type_val", "entry_type", "value"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entry_type: Mapped[str] = mapped_column(String(20), nullable=False)
    value: Mapped[str] = mapped_column(String(320), nullable=False, unique=True)
    reason: Mapped[str] = mapped_column(String(40), nullable=False)
    source_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class JobQueue(Base):
    """Concurrency-safe persistent background job queue."""

    __tablename__ = "job_queue"
    __table_args__ = (
        Index("idx_jobs_claim", "status", "scheduled_at", "priority"),
        Index("idx_jobs_lease", "status", "lease_expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_type: Mapped[str] = mapped_column(String(60), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True, unique=True)
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="queued", server_default="queued"
    )
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=50, server_default="50"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    claimed_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class JobLog(Base):
    """Structured per-job execution logs streamed to the dashboard."""

    __tablename__ = "job_logs"
    __table_args__ = (Index("idx_job_logs_job", "job_id", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("job_queue.id", ondelete="CASCADE"), nullable=False
    )
    level: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    meta_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class OutboxEvent(Base):
    """Transactional outbox events dispatched to WebSockets and Telegram."""

    __tablename__ = "outbox_events"
    __table_args__ = (Index("idx_outbox_pending", "status", "next_attempt_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="pending", server_default="pending"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class SystemConfigEntry(Base):
    """Dynamic runtime configuration values shared across processes."""

    __tablename__ = "system_config"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    updated_by: Mapped[str] = mapped_column(String(120), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class MetricsSnapshot(Base):
    """Daily catalog/crawl budget and outreach funnel snapshots."""

    __tablename__ = "metrics_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False, unique=True)
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class AuditLog(Base):
    """Transactional audit trail for every state mutation."""

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("idx_audit_entity", "entity_type", "entity_id"),
        Index("idx_audit_created", "created_at"),
        Index("idx_audit_scope", "actor_scope", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(120), nullable=False)
    actor_scope: Mapped[str] = mapped_column(String(80), nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(60), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    before_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class WorkerHeartbeat(Base):
    """Active worker heartbeat table for health probes across processes."""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    hostname: Mapped[str] = mapped_column(String(120), nullable=False)
    pid: Mapped[int] = mapped_column(Integer, nullable=False)
    concurrency: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    started_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class SeoDailyMetric(Base):
    """Site-wide daily SEO and analytics time-series (GSC, GA4, future DataForSEO)."""

    __tablename__ = "seo_daily_metrics"
    __table_args__ = (
        UniqueConstraint("metric_date", "source", "property_key", name="uq_seo_daily_date_source_prop"),
        Index("idx_seo_daily_lookup", "source", "property_key", "metric_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="SET NULL"), nullable=True
    )
    property_key: Mapped[str] = mapped_column(
        String(255), nullable=False, default="default", server_default="default"
    )
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ctr: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_position: Mapped[float | None] = mapped_column(Float, nullable=True)
    sessions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    engaged_sessions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    active_users: Mapped[int | None] = mapped_column(Integer, nullable=True)
    conversions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    indexed_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class SeoPageMetric(Base):
    """Page-level daily SEO, GA4 engagement, and Search Console URL Inspection state."""

    __tablename__ = "seo_page_metrics"
    __table_args__ = (
        UniqueConstraint(
            "metric_date",
            "page_url",
            "source",
            "property_key",
            name="uq_seo_page_date_url_src_prop",
        ),
        Index("idx_seo_page_date", "metric_date", "gsc_impressions"),
        Index("idx_seo_page_scope", "source", "property_key", "metric_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, default="gsc", server_default="gsc"
    )
    property_key: Mapped[str] = mapped_column(
        String(255), nullable=False, default="default", server_default="default"
    )
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    page_url: Mapped[str] = mapped_column(Text, nullable=False)
    gsc_clicks: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    gsc_impressions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    gsc_ctr: Mapped[float] = mapped_column(Float, nullable=False, default=0.0, server_default="0.0")
    gsc_position: Mapped[float | None] = mapped_column(Float, nullable=True)
    ga4_sessions: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    ga4_engagement_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    index_verdict: Mapped[str | None] = mapped_column(String(30), nullable=True)
    coverage_state: Mapped[str | None] = mapped_column(String(255), nullable=True)
    top_query: Mapped[str | None] = mapped_column(String(500), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class GrowthGoal(Base):
    """Unified daily, weekly, and milestone goals (automated KPIs + engineering/manual)."""

    __tablename__ = "growth_goals"
    __table_args__ = (Index("idx_goals_period_status", "cadence", "status", "period_end"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    cadence: Mapped[str] = mapped_column(String(20), nullable=False)
    goal_type: Mapped[str] = mapped_column(String(30), nullable=False)
    metric_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    target_value: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1.0"
    )
    current_value: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0.0"
    )
    unit: Mapped[str] = mapped_column(String(30), nullable=False, default="count", server_default="count")
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="active", server_default="active"
    )
    is_recurring: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    linked_entity_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    linked_entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    calendar_event_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    auto_evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str] = mapped_column(
        String(120), nullable=False, default="owner", server_default="owner"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class CodebasePr(Base):
    """Tracked GitHub and OAS Updater pull requests."""

    __tablename__ = "codebase_prs"
    __table_args__ = (
        UniqueConstraint("repo", "pr_number", name="uq_codebase_prs_repo_pr"),
        Index("idx_codebase_prs_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repo: Mapped[str] = mapped_column(String(255), nullable=False)
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    branch_name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="open", server_default="open"
    )
    changed_pages_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    github_url: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(
        String(30), nullable=False, default="github", server_default="github"
    )
    linked_goal_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("growth_goals.id", ondelete="SET NULL"), nullable=True
    )
    merged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class BugReport(Base):
    """Unified bug & SEO anomaly reports synced with GitHub Issues and PRs."""

    __tablename__ = "bug_reports"
    __table_args__ = (
        Index("idx_bugs_status_severity", "status", "severity"),
        Index("idx_bugs_source", "source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(
        String(30), nullable=False, default="manual", server_default="manual"
    )
    severity: Mapped[str] = mapped_column(
        String(20), nullable=False, default="medium", server_default="medium"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="open", server_default="open"
    )
    affected_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_issue_number: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)
    github_issue_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    linked_pr_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("codebase_prs.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[str] = mapped_column(
        String(120), nullable=False, default="owner", server_default="owner"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class WorkspaceSyncBinding(Base):
    """Configured Google Calendar and Master Google Sheet sync bindings."""

    __tablename__ = "workspace_sync_bindings"
    __table_args__ = (
        UniqueConstraint("binding_type", "property_key", name="uq_workspace_sync_bindings_type_prop"),
        Index("idx_workspace_sync_bindings_type", "binding_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    binding_type: Mapped[str] = mapped_column(String(40), nullable=False)
    property_key: Mapped[str] = mapped_column(
        String(255), nullable=False, default="default", server_default="default"
    )
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    workspace_account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="CASCADE"), nullable=False
    )
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class SyncState(Base):
    """Server-side sync cooldown, conditional ETag, and dirty-hash tracking."""

    __tablename__ = "sync_state"

    resource_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    cooldown_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=86400, server_default="86400"
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_eligible_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str] = mapped_column(
        String(40), nullable=False, default="never", server_default="never"
    )
    last_etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    calls_saved_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class ApiResponseCache(Base):
    """TTL-backed JSON response cache for search providers, SEO intel, and Gmail messages."""

    __tablename__ = "api_response_cache"
    __table_args__ = (Index("idx_api_cache_ns_exp", "namespace", "expires_at"),)

    cache_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    namespace: Mapped[str] = mapped_column(String(60), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class DomainEmailIntel(Base):
    """Per-domain MX provider, catch-all status, and learned email pattern intelligence."""

    __tablename__ = "domain_email_intel"

    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    mx_provider: Mapped[str | None] = mapped_column(String(40), nullable=True)
    is_catch_all: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    learned_pattern: Mapped[str | None] = mapped_column(String(80), nullable=True)
    pattern_confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0.0"
    )
    checked_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class SeoAudit(Base):
    """On-page technical, schema, and 5-pillar GEO audit snapshot for a page URL."""

    __tablename__ = "seo_audits"
    __table_args__ = (Index("idx_seo_audits_url_date", "page_url", "audited_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_type: Mapped[str] = mapped_column(
        String(30), nullable=False, default="page", server_default="page"
    )
    page_url: Mapped[str] = mapped_column(Text, nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    canonical_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_noindex: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    overall_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    technical_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    onpage_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    schema_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    geo_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cwv_lcp_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    cwv_inp_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    cwv_cls: Mapped[float | None] = mapped_column(Float, nullable=True)
    cwv_performance_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cwv_source: Mapped[str | None] = mapped_column(String(30), nullable=True)
    cwv_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    spa_hydration_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    geo_breakdown_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    detected_schemas_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    issues_count_critical: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    issues_count_high: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    linked_pr_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("codebase_prs.id", ondelete="SET NULL"), nullable=True
    )
    audited_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class SeoAuditIssue(Base):
    """Rule-level finding produced during an On-Page SEO / GEO audit."""

    __tablename__ = "seo_audit_issues"
    __table_args__ = (Index("idx_seo_issues_audit_sev", "audit_id", "severity", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    audit_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("seo_audits.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(30), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(80), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    recommended_fix: Mapped[str] = mapped_column(Text, nullable=False)
    auto_fixable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="open", server_default="open"
    )
    bug_report_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("bug_reports.id", ondelete="SET NULL"), nullable=True
    )
    remediation_artifact_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class SeoPrLift(Base):
    """Closed-loop GSC merge baseline and +14d / +28d post-merge lift tracking per PR and URL."""

    __tablename__ = "seo_pr_lift"
    __table_args__ = (
        UniqueConstraint("codebase_pr_id", "page_url", name="uq_seo_pr_lift_pr_url"),
        Index("idx_seo_pr_lift_status_merged", "status", "merged_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    codebase_pr_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("codebase_prs.id", ondelete="CASCADE"), nullable=False
    )
    seo_audit_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("seo_audits.id", ondelete="SET NULL"), nullable=True
    )
    goal_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("growth_goals.id", ondelete="SET NULL"), nullable=True
    )
    page_url: Mapped[str] = mapped_column(Text, nullable=False)
    opportunity_type: Mapped[str] = mapped_column(
        String(40), nullable=False, default="seo_audit", server_default="seo_audit"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="pending_merge", server_default="pending_merge"
    )
    merged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    baseline_window_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    baseline_clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    baseline_impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    baseline_ctr: Mapped[float | None] = mapped_column(Float, nullable=True)
    baseline_position: Mapped[float | None] = mapped_column(Float, nullable=True)
    d14_evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    d14_clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    d14_impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    d14_ctr: Mapped[float | None] = mapped_column(Float, nullable=True)
    d14_position: Mapped[float | None] = mapped_column(Float, nullable=True)
    d14_click_delta: Mapped[int | None] = mapped_column(Integer, nullable=True)
    d14_ctr_delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    d28_evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    d28_clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    d28_impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    d28_ctr: Mapped[float | None] = mapped_column(Float, nullable=True)
    d28_position: Mapped[float | None] = mapped_column(Float, nullable=True)
    d28_click_delta: Mapped[int | None] = mapped_column(Integer, nullable=True)
    d28_ctr_delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class BacklinkAction(Base):
    """Autonomous multi-funnel backlink acquisition action, proof state, and verification log."""

    __tablename__ = "backlink_actions"
    __table_args__ = (
        UniqueConstraint("funnel", "canonical_url_key", name="uq_backlink_actions_funnel_canonical"),
        Index("idx_backlink_actions_funnel_status", "funnel", "status"),
        Index("idx_backlink_actions_status_check", "status", "link_next_check_at"),
        Index("idx_backlink_actions_domain", "target_domain"),
        Index("idx_backlink_actions_target_domain_id", "target_domain_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_domain_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("target_domains.id", ondelete="SET NULL"), nullable=True
    )
    prospect_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("prospects.id", ondelete="SET NULL"), nullable=True
    )
    funnel: Mapped[str] = mapped_column(String(40), nullable=False)
    action_type: Mapped[str] = mapped_column(String(40), nullable=False)
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_url_key: Mapped[str] = mapped_column(String(512), nullable=False)
    target_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="discovered", server_default="discovered"
    )
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    execution_log_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    judgement_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    screenshot_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    result_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    rel_attribute: Mapped[str | None] = mapped_column(String(30), nullable=True)
    needs_human_reason: Mapped[str | None] = mapped_column(String(80), nullable=True)
    last_paused_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    otp_attempts_used: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    steps_taken: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    cost_usd: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0.0"
    )
    approved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    link_check_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    link_next_check_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    funnel_check_status: Mapped[str | None] = mapped_column(String(40), nullable=True)
    funnel_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    funnel_check_evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class BacklinkBrowserSession(Base):
    """Domain-scoped encrypted Playwright storage_state & optional portal credentials."""

    __tablename__ = "backlink_browser_sessions"
    __table_args__ = (
        UniqueConstraint(
            "target_domain",
            "workspace_account_id",
            name="uq_backlink_browser_sessions_domain_acct",
        ),
        Index("idx_backlink_browser_sessions_domain", "target_domain"),
        Index("idx_backlink_browser_sessions_expires", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    workspace_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="SET NULL"), nullable=True
    )
    storage_state_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    portal_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    portal_creds_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    platform_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    profile_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    logged_in_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    profile_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class SharedBrowserLease(Base):
    """Single-row persisted lease coordinating human_control vs bot_control on the shared browser."""

    __tablename__ = "shared_browser_lease"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    lease_state: Mapped[str] = mapped_column(
        String(30), nullable=False, default="idle", server_default="idle"
    )
    holder_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    action_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("backlink_actions.id", ondelete="SET NULL"), nullable=True
    )
    current_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    active_tab_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class TargetDomain(Base):
    """Canonical target website aggregating multi-funnel opportunities, contacts, and credentials."""

    __tablename__ = "target_domains"
    __table_args__ = (
        Index("idx_target_domains_status", "status", "priority_score"),
        Index("idx_target_domains_auth_state", "auth_state", "auto_run_supported"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    domain: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    site_type: Mapped[str] = mapped_column(
        String(30), nullable=False, default="website", server_default="website"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="discovered", server_default="discovered"
    )
    auth_state: Mapped[str] = mapped_column(
        String(30), nullable=False, default="unclassified", server_default="unclassified"
    )
    auto_run_supported: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    blocked_reason: Mapped[str | None] = mapped_column(String(60), nullable=True)
    auth_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    priority_score: Mapped[int] = mapped_column(
        Integer, nullable=False, default=50, server_default="50"
    )
    tags_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    reminder_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    links_live_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    dofollow_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class PortalCredential(Base):
    """Saved directory/portal profile and MultiFernet-encrypted credential vault entry."""

    __tablename__ = "portal_credentials"
    __table_args__ = (
        UniqueConstraint("domain", "login_email", name="uq_portal_creds_domain_email"),
        Index("idx_portal_creds_domain_status", "target_domain_id", "verification_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    target_domain_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("target_domains.id", ondelete="CASCADE"), nullable=False
    )
    backlink_action_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("backlink_actions.id", ondelete="SET NULL"), nullable=True
    )
    workspace_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("workspace_accounts.id", ondelete="SET NULL"), nullable=True
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    platform_name: Mapped[str] = mapped_column(String(120), nullable=False)
    portal_url: Mapped[str] = mapped_column(Text, nullable=False)
    login_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    profile_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    auth_method: Mapped[str] = mapped_column(
        String(30), nullable=False, default="email_otp", server_default="email_otp"
    )
    login_email: Mapped[str] = mapped_column(String(320), nullable=False)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    recovery_notes_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    extra_meta_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    verification_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="unverified", server_default="unverified"
    )
    login_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    profile_url_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    backlink_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    verified_rel: Mapped[str | None] = mapped_column(String(30), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class AgentProfile(Base):
    """Autonomous OAS employee profile with individual soul, instructions, and live status."""

    __tablename__ = "agent_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    role_title: Mapped[str] = mapped_column(String(120), nullable=False)
    department: Mapped[str] = mapped_column(String(60), nullable=False, default="growth", server_default="growth")
    is_orchestrator: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    soul_md: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    instructions_md: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    model_override: Mapped[str | None] = mapped_column(String(120), nullable=True)
    daily_token_cap: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100_000, server_default="100000"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="idle", server_default="idle"
    )
    current_task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    current_activity: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


class AgentTask(Base):
    """Delegated unit of work assigned by Atlas or owner to an employee subagent."""

    __tablename__ = "agent_tasks"
    __table_args__ = (
        Index("idx_agent_tasks_agent_status", "assigned_agent_slug", "status"),
        Index("idx_agent_tasks_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    parent_task_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True
    )
    assigned_agent_slug: Mapped[str] = mapped_column(String(40), nullable=False)
    created_by_slug: Mapped[str] = mapped_column(
        String(40), nullable=False, default="atlas", server_default="atlas"
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    output_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=50, server_default="50")
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="queued", server_default="queued"
    )
    correlation_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class SharedContextEntry(Base):
    """Connected shared working-memory entry visible across OAS employees."""

    __tablename__ = "shared_context_entries"
    __table_args__ = (
        Index("idx_shared_context_cat_imp", "category", "importance", "created_at"),
        Index("idx_shared_context_entity", "entity_type", "entity_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    author_agent_slug: Mapped[str] = mapped_column(String(40), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}", server_default="{}")
    importance: Mapped[int] = mapped_column(Integer, nullable=False, default=5, server_default="5")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class AgentMeeting(Base):
    """Multi-employee authority & web-presence strategy meeting."""

    __tablename__ = "agent_meetings"
    __table_args__ = (Index("idx_agent_meetings_status", "status", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    topic: Mapped[str] = mapped_column(String(255), nullable=False)
    called_by_slug: Mapped[str] = mapped_column(
        String(40), nullable=False, default="atlas", server_default="atlas"
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="active", server_default="active"
    )
    participants_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    summary_md: Mapped[str | None] = mapped_column(Text, nullable=True)
    action_items_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AgentMeetingMessage(Base):
    """Single employee turn inside an AgentMeeting."""

    __tablename__ = "agent_meeting_messages"
    __table_args__ = (Index("idx_meeting_msgs_meeting_turn", "meeting_id", "turn_index"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    meeting_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("agent_meetings.id", ondelete="CASCADE"), nullable=False
    )
    speaker_slug: Mapped[str] = mapped_column(String(40), nullable=False)
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    message_md: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class LlmUsageLedger(Base):
    """Per-call LLM token and USD spend ledger enforcing daily circuit breakers."""

    __tablename__ = "llm_usage_ledger"
    __table_args__ = (
        Index("idx_llm_usage_agent_created", "agent_slug", "created_at"),
        Index("idx_llm_usage_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    agent_slug: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    est_cost_usd: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default="0.0"
    )
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class AgentMemoryChunk(Base):
    """SQLite-native hybrid RAG long-term qualitative memory chunk."""

    __tablename__ = "agent_memory_chunks"
    __table_args__ = (
        Index("idx_memory_domain_type", "domain", "memory_type", "importance"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    memory_type: Mapped[str] = mapped_column(String(40), nullable=False)
    author_agent: Mapped[str] = mapped_column(String(40), nullable=False)
    domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    entity_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_text: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    embedding_blob: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    importance: Mapped[int] = mapped_column(Integer, nullable=False, default=5, server_default="5")
    access_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )


class AgentTaskCycle(Base):
    """Grounded closed-loop execution cycle (Assigned -> Aimed -> Gained -> Drawback -> Re-Evaluation)."""

    __tablename__ = "agent_task_cycles"
    __table_args__ = (
        Index("idx_cycles_due", "reevaluation_verdict", "reevaluation_due_at"),
        Index("idx_cycles_agent_created", "agent_slug", "created_at"),
        Index("idx_cycles_entity", "channel", "entity_type", "entity_id"),
        Index("idx_cycles_task", "task_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("agent_tasks.id", ondelete="SET NULL"), nullable=True
    )
    parent_cycle_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("agent_task_cycles.id", ondelete="SET NULL"), nullable=True
    )
    agent_slug: Mapped[str] = mapped_column(String(40), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(40), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    iteration: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    max_iterations: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2, server_default="2"
    )
    assigned_task_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    aimed_result_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    baseline_snapshot_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    gained_result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    drawback_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    reevaluation_verdict: Mapped[str] = mapped_column(
        String(40), nullable=False, default="pending", server_default="pending"
    )
    reevaluation_phase: Mapped[str] = mapped_column(
        String(30), nullable=False, default="immediate", server_default="immediate"
    )
    reevaluation_due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )
