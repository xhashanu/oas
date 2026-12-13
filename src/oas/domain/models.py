"""Pure domain context and result models for OAS v2.0."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from oas.domain.enums import (
    AccountAuthType,
    AccountRole,
    AccountStatus,
    AutonomyTier,
    DraftStatus,
    EmailVerificationStatus,
    WarmupPhase,
)


class RuntimeConfig(BaseModel):
    """DB-backed mutable operational guardrails synchronized across processes."""

    version: int = 1
    outbound_paused: bool = False
    pause_reason: str | None = None
    autonomy_tier: AutonomyTier = AutonomyTier.TIER1
    daily_draft_cap: int = Field(default=10, ge=1, le=500)
    max_pages_per_pr: int = Field(default=250, ge=1, le=5000)
    domain_cooldown_days: int = Field(default=90, ge=1, le=365)
    max_contacts_per_domain: int = Field(default=2, ge=1, le=10)
    bounce_rate_breaker_pct: float = Field(default=3.0, gt=0.0, le=25.0)
    min_send_gap_seconds: int = Field(default=90, ge=10, le=3600)
    max_send_gap_seconds: int = Field(default=180, ge=10, le=3600)
    followup_wait_days: int = Field(default=5, ge=1, le=30)
    require_verified_to_send: bool = True
    allow_risky_catchall: bool = False
    allow_high_confidence_mailto_guess: bool = False
    min_guess_deliverability_score: float = Field(default=0.75, ge=0.0, le=1.0)
    allow_pattern_guess_send: bool = False
    default_template_variant: Literal["default", "value_first", "concise_nudge", "auto"] = "default"
    auto_approve_verified_followups: bool = False
    auto_approve_root_seo_prs: bool = False
    quiet_hours_enabled: bool = False
    quiet_hours_start_hour: int = Field(default=22, ge=0, le=23)
    quiet_hours_end_hour: int = Field(default=7, ge=0, le=23)
    browser_use_enabled: bool = True
    browser_use_driver: Literal["auto", "env_llm", "hermes", "human"] = "auto"
    browser_use_headless: bool = True
    browser_use_otp_enabled: bool = True
    browser_use_otp_account_label: str | None = None
    browser_use_allow_password_signup: bool = True
    browser_use_daily_limit: int = Field(default=0, ge=0, le=100000)
    funnel_auto_discover_enabled: bool = True
    funnel_auto_preview_enabled: bool = True
    funnel_auto_execute_approved: bool = True
    funnel_auto_approve_safe_directories: bool = False
    funnel_auto_run_logged_in_only: bool = True
    funnel_allow_public_no_login_auto: bool = True
    shared_browser_max_bot_tabs: int = Field(default=3, ge=1, le=5)
    shared_browser_max_human_tabs: int = Field(default=3, ge=1, le=10)
    shared_browser_tab_idle_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    shared_browser_reuse_bot_tab: bool = True
    auto_execute_awesome_draft_prs: bool = False
    auto_execute_canonical_syndication_drafts: bool = False
    onpage_daily_edit_cap: int = Field(default=20, ge=1, le=200)
    backlink_daily_directory_cap: int = Field(default=8, ge=1, le=50)

    @model_validator(mode="after")
    def _validate_gaps(self) -> RuntimeConfig:
        if self.max_send_gap_seconds < self.min_send_gap_seconds:
            raise ValueError("max_send_gap_seconds must be >= min_send_gap_seconds")
        return self


class WorkspaceAccountInfo(BaseModel):
    """Non-secret domain representation of a connected Google Workspace account."""

    id: int
    label: str
    auth_type: AccountAuthType
    account_role: AccountRole
    email_address: str
    domain: str
    from_name: str
    scopes: list[str]
    missing_scopes: list[str] = Field(default_factory=list)
    needs_scope_upgrade: bool = False
    warmup_phase: WarmupPhase
    phase_started_at: datetime | None = None
    daily_cap: int
    is_trial_account: bool = False
    status: AccountStatus
    gmail_history_id: str | None = None
    token_expires_at: datetime | None = None
    last_synced_at: datetime | None = None


class PolicyContext(BaseModel):
    """All inputs required for deterministic GuardrailPolicyEngine evaluation."""

    actor_id: str = "system"
    actor_scopes: set[str] = Field(default_factory=set)

    # Suppression & dedup inputs
    target_email: str | None = None
    target_domain: str | None = None
    suppressed_values: set[str] = Field(default_factory=set)
    domain_outbound_count_window: int = 0

    # Daily draft cap
    drafts_created_today: int = 0

    # Draft & send gate inputs
    draft_status: DraftStatus | None = None
    draft_approved_by: str | None = None
    draft_step_number: int = 1
    prior_step_human_approved: bool = False
    quality_blocking_errors: int = 0
    direct_send: bool = False
    override_warmup: bool = False
    email_verification_status: EmailVerificationStatus = EmailVerificationStatus.GUESS
    email_verified_at: datetime | None = None
    contact_source: str | None = None
    contact_confidence: float = 0.0
    email_mx_provider: str | None = None
    email_is_catch_all: bool | None = None
    deliverability_score: float = 0.0
    now_local_hour: int | None = None

    # Workspace account inputs
    account_role: AccountRole | None = None
    account_status: AccountStatus | None = None
    account_daily_cap: int = 10
    account_is_trial: bool = False
    account_sent_last_24h: int = 0
    account_bounce_rate_7d_pct: float = 0.0
    account_scopes: set[str] = Field(default_factory=set)
    required_google_scope: str | None = None
    accepted_google_scopes: set[str] = Field(default_factory=set)

    # PR / Updater inputs
    changed_pages_count: int = 0
    target_branch: str | None = None
    pr_file_paths: list[str] = Field(default_factory=list)
    allowed_root_seo_paths: list[str] = Field(default_factory=list)
    pr_validation_passed: bool = False
    forbidden_action: str | None = None

    # Multi-funnel backlink action inputs
    backlink_funnel: str | None = None
    backlink_action_type: str | None = None
    backlink_action_status: str | None = None
    backlink_requires_reciprocal: bool = False
    backlink_embed_has_nofollow: bool = True
    backlink_gsc_indexed_days: int | None = None
    backlink_is_draft_pr: bool = False
    backlink_browser_used_today: int = 0
    backlink_directory_used_today: int = 0
    backlink_pitch_text: str = ""
    domain_auth_state: str = "unclassified"
    domain_auto_run_supported: bool = False
    has_active_browser_session: bool = False
    backlink_is_preview: bool = False
    backlink_is_auto_cycle: bool = False
    backlink_approved_by: str | None = None
    backlink_target_url: str | None = None
    backlink_funnel_check_status: str | None = None
    domain_backlinks_submitted_90d: int = 0
    backlink_velocity_daily_cap: int | None = None
    email_verifier_api_configured: bool = True

    # On-Page SEO DB Bridge inputs
    onpage_edits_today: int = 0
    onpage_payload_valid: bool = True
    indexable_swap_valid: bool = True


class PolicyDecision(BaseModel):
    """Result of a guardrail evaluation."""

    allowed: bool
    code: str
    reason: str
    trip_circuit_breaker: bool = False
    details: dict[str, Any] = Field(default_factory=dict)
