"""Pure domain context and result models for OAS v2.0."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, model_validator

from oas.domain.enums import (
    AccountAuthType,
    AccountRole,
    AccountStatus,
    AutonomyTier,
    DraftStatus,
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
    warmup_phase: WarmupPhase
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
    direct_send: bool = False
    override_warmup: bool = False

    # Workspace account inputs
    account_role: AccountRole | None = None
    account_status: AccountStatus | None = None
    account_daily_cap: int = 10
    account_is_trial: bool = False
    account_sent_last_24h: int = 0
    account_bounce_rate_7d_pct: float = 0.0
    account_scopes: set[str] = Field(default_factory=set)
    required_google_scope: str | None = None

    # PR / Updater inputs
    changed_pages_count: int = 0
    target_branch: str | None = None
    forbidden_action: str | None = None


class PolicyDecision(BaseModel):
    """Result of a guardrail evaluation."""

    allowed: bool
    code: str
    reason: str
    trip_circuit_breaker: bool = False
    details: dict[str, Any] = Field(default_factory=dict)
