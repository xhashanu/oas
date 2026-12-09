"""Dynamic configuration and global outbound pause/resume endpoints."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, field_validator

from oas.domain.enums import AutonomyTier
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, get_correlation_id, require_scope

router = APIRouter(tags=["config"])


class UpdateConfigRequest(BaseModel):
    autonomy_tier: AutonomyTier | None = None
    daily_draft_cap: int | None = None
    max_pages_per_pr: int | None = None
    domain_cooldown_days: int | None = None
    max_contacts_per_domain: int | None = None
    bounce_rate_breaker_pct: float | None = None
    min_send_gap_seconds: int | None = None
    max_send_gap_seconds: int | None = None
    followup_wait_days: int | None = None
    require_verified_to_send: bool | None = None
    allow_risky_catchall: bool | None = None
    allow_high_confidence_mailto_guess: bool | None = None
    min_guess_deliverability_score: float | None = None
    allow_pattern_guess_send: bool | None = None
    default_template_variant: Literal["default", "value_first", "concise_nudge", "auto"] | None = None
    auto_approve_verified_followups: bool | None = None
    auto_approve_root_seo_prs: bool | None = None
    quiet_hours_enabled: bool | None = None
    quiet_hours_start_hour: int | None = None
    quiet_hours_end_hour: int | None = None
    browser_use_enabled: bool | None = None
    browser_use_unlimited: bool | None = None
    browser_use_mode: Literal["agent"] | None = None

    @field_validator("browser_use_mode", mode="before")
    @classmethod
    def _normalize_browser_use_mode(cls, v: Any) -> str | None:
        if v is None:
            return None
        return "agent"
    browser_use_llm_provider: Literal["gemini", "openai", "anthropic", "ollama", "browser_use"] | None = None
    browser_use_llm_model: str | None = None
    browser_use_headless: bool | None = None
    browser_use_vision_enabled: bool | None = None
    browser_use_otp_enabled: bool | None = None
    browser_use_otp_account_label: str | None = None
    browser_use_allow_password_signup: bool | None = None
    browser_use_non_captcha_max_retries: int | None = None
    browser_use_session_ttl_hours: int | None = None
    browser_use_daily_limit: int | None = None
    brand_profile_daily_limit: int | None = None
    directory_daily_limit: int | None = None
    contact_form_daily_limit: int | None = None
    github_pr_daily_limit: int | None = None
    listicle_daily_limit: int | None = None
    funnel_auto_discover_enabled: bool | None = None
    funnel_auto_preview_enabled: bool | None = None
    funnel_auto_execute_approved: bool | None = None
    funnel_auto_approve_safe_directories: bool | None = None
    auto_execute_awesome_draft_prs: bool | None = None
    auto_execute_canonical_syndication_drafts: bool | None = None


class PauseRequest(BaseModel):
    reason: str = "Paused by owner via dashboard"


@router.get("/config")
async def get_config(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    cfg = await get_container(request).config.get_runtime_config()
    return cfg.model_dump(mode="json")


@router.patch("/config")
async def patch_config(
    body: UpdateConfigRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    updates = body.model_dump(mode="json", exclude_unset=True)
    cfg = await get_container(request).config.update_config(
        updates,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return cfg.model_dump(mode="json")


@router.post("/control/pause")
async def pause_outbound(
    request: Request,
    body: PauseRequest | None = None,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    reason = body.reason if body else "Paused via dashboard"
    cfg = await get_container(request).config.pause_outbound(
        reason=reason,
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return cfg.model_dump(mode="json")


@router.post("/control/resume")
async def resume_outbound(
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
    corr_id: str = Depends(get_correlation_id),
) -> dict[str, Any]:
    cfg = await get_container(request).config.resume_outbound(
        actor_id=principal.sub,
        actor_scope=",".join(sorted(principal.scopes)),
        correlation_id=corr_id,
    )
    return cfg.model_dump(mode="json")
