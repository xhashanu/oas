"""Dynamic configuration and global outbound pause/resume endpoints."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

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
    browser_use_driver: Literal["auto", "env_llm", "human"] | None = None
    browser_use_headless: bool | None = None
    browser_use_otp_enabled: bool | None = None
    browser_use_otp_account_label: str | None = None
    browser_use_allow_password_signup: bool | None = None
    browser_use_daily_limit: int | None = None
    funnel_auto_discover_enabled: bool | None = None
    funnel_auto_preview_enabled: bool | None = None
    funnel_auto_execute_approved: bool | None = None
    funnel_auto_approve_safe_directories: bool | None = None
    funnel_auto_run_logged_in_only: bool | None = None
    funnel_allow_public_no_login_auto: bool | None = None
    shared_browser_max_bot_tabs: int | None = None
    shared_browser_max_human_tabs: int | None = None
    shared_browser_tab_idle_ttl_seconds: int | None = None
    shared_browser_reuse_bot_tab: bool | None = None
    auto_execute_awesome_draft_prs: bool | None = None
    auto_execute_canonical_syndication_drafts: bool | None = None
    onpage_daily_edit_cap: int | None = None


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
