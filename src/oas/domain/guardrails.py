"""Pure declarative GuardrailPolicyEngine (zero I/O)."""

from __future__ import annotations

from oas.domain.draft_linter import has_self_ranking_listicle_spam
from oas.domain.enums import (
    BROWSER_DRIVEN_BACKLINK_ACTION_TYPES,
    TIER_MAX_PR_PAGES,
    AccountRole,
    AccountStatus,
    AutonomyTier,
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    DraftStatus,
    EmailVerificationStatus,
    SiteAuthState,
)
from oas.domain.models import PolicyContext, PolicyDecision, RuntimeConfig

FORBIDDEN_ACTIONS = frozenset(
    {
        "buy_links",
        "pbn",
        "scrape_spam",
        "expose_secrets",
        "ignore_optouts",
        "force_push_main",
        "direct_push_main",
    }
)


def extract_domain_chain(email_or_domain: str) -> list[str]:
    """Return normalized lowercase email (if email) plus domain and parent domains up to eTLD+1."""
    raw = email_or_domain.strip().lower()
    if not raw:
        return []

    chain: list[str] = []
    if "@" in raw:
        chain.append(raw)
        domain = raw.split("@", 1)[1].strip(".")
    else:
        domain = raw.strip(".")

    parts = [p for p in domain.split(".") if p]
    if len(parts) <= 1:
        if domain:
            chain.append(domain)
        return chain

    # Include full domain and every parent suffix down to 2 labels (e.g. a.b.mit.edu -> a.b.mit.edu, b.mit.edu, mit.edu)
    for idx in range(len(parts) - 1):
        suffix = ".".join(parts[idx:])
        if suffix not in chain:
            chain.append(suffix)
    return chain


def is_in_quiet_hours(hour: int, start_hour: int, end_hour: int) -> bool:
    """Return True if local hour (0..23) lies in [start_hour, end_hour), handling midnight wrap."""
    if start_hour == end_hour:
        return False
    if start_hour < end_hour:
        return start_hour <= hour < end_hour
    return hour >= start_hour or hour < end_hour


class GuardrailPolicyEngine:
    """Pure policy evaluator enforced across all OAS service mutation boundaries."""

    @classmethod
    def evaluate(
        cls,
        action: str,
        ctx: PolicyContext,
        cfg: RuntimeConfig,
    ) -> PolicyDecision:
        """Evaluate an action against runtime guardrails and return a PolicyDecision."""
        if ctx.forbidden_action and ctx.forbidden_action in FORBIDDEN_ACTIONS:
            return PolicyDecision(
                allowed=False,
                code="FORBIDDEN_ACTION",
                reason=f"Action '{ctx.forbidden_action}' is strictly forbidden in all tiers",
            )

        if action == "prospect.create":
            return cls._eval_suppression(ctx)
        if action == "draft.create":
            return cls._eval_draft_create(ctx, cfg)
        if action == "draft.approve":
            return cls._eval_draft_approve(ctx, cfg)
        if action == "outreach.send":
            return cls._eval_outreach_send(ctx, cfg)
        if action == "deploy.pr_create":
            return cls._eval_deploy_pr(ctx, cfg)
        if action == "workspace.tool_call":
            return cls._eval_workspace_tool(ctx)
        if action == "backlink_action.preview":
            return cls._eval_backlink_preview(ctx, cfg)
        if action == "backlink_action.approve":
            return cls._eval_backlink_approve(ctx, cfg)
        if action == "backlink_action.execute":
            return cls._eval_backlink_execute(ctx, cfg)
        if action == "toolbox24.seo_write":
            return cls._eval_toolbox24_seo_write(ctx, cfg)

        return PolicyDecision(
            allowed=False,
            code="UNKNOWN_POLICY_ACTION",
            reason=f"Unrecognized guardrail action '{action}'",
        )

    @staticmethod
    def _is_suppressed(ctx: PolicyContext) -> tuple[bool, str | None]:
        candidates: list[str] = []
        if ctx.target_email:
            candidates.extend(extract_domain_chain(ctx.target_email))
        if ctx.target_domain:
            candidates.extend(extract_domain_chain(ctx.target_domain))
        for item in candidates:
            if item in ctx.suppressed_values:
                return True, item
        return False, None

    @classmethod
    def _eval_suppression(cls, ctx: PolicyContext) -> PolicyDecision:
        suppressed, match = cls._is_suppressed(ctx)
        if suppressed:
            return PolicyDecision(
                allowed=False,
                code="SUPPRESSED_TARGET",
                reason=f"Target matched suppression entry '{match}'",
            )
        if ctx.domain_auth_state == SiteAuthState.BLOCKED.value:
            return PolicyDecision(
                allowed=False,
                code="DOMAIN_BLOCKED",
                reason=f"Domain '{ctx.target_domain}' is blocked/discarded by operator policy",
            )
        return PolicyDecision(allowed=True, code="OK", reason="Target clear of suppression list")

    @classmethod
    def _eval_draft_create(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        sup_decision = cls._eval_suppression(ctx)
        if not sup_decision.allowed:
            return sup_decision

        if ctx.drafts_created_today >= cfg.daily_draft_cap:
            return PolicyDecision(
                allowed=False,
                code="DAILY_DRAFT_CAP_REACHED",
                reason=f"Daily draft limit ({cfg.daily_draft_cap}) reached",
            )

        if ctx.domain_outbound_count_window >= cfg.max_contacts_per_domain:
            return PolicyDecision(
                allowed=False,
                code="DOMAIN_COOLDOWN_LIMIT",
                reason=(
                    f"Domain outbound count ({ctx.domain_outbound_count_window}) "
                    f"reached {cfg.max_contacts_per_domain} within {cfg.domain_cooldown_days}d"
                ),
            )

        return PolicyDecision(allowed=True, code="OK", reason="Draft creation allowed")

    @classmethod
    def _eval_draft_approve(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        if ctx.draft_status != DraftStatus.PENDING:
            return PolicyDecision(
                allowed=False,
                code="INVALID_DRAFT_STATE",
                reason=f"Draft must be 'pending' to approve (got '{ctx.draft_status}')",
            )

        has_owner_scope = "admin:*" in ctx.actor_scopes or "outreach:approve" in ctx.actor_scopes
        if not has_owner_scope:
            if cfg.autonomy_tier == AutonomyTier.FULL_AUTOPILOT:
                if ctx.email_verification_status != EmailVerificationStatus.VERIFIED:
                    return PolicyDecision(
                        allowed=False,
                        code="EMAIL_NOT_VERIFIED",
                        reason="full_autopilot auto-approval requires recipient email verification status 'verified'",
                    )
                if ctx.quality_blocking_errors > 0:
                    return PolicyDecision(
                        allowed=False,
                        code="DRAFT_QUALITY_BLOCKED",
                        reason=f"Draft has {ctx.quality_blocking_errors} pre-flight quality error(s)",
                    )
                base_decision = cls._eval_draft_create_without_daily_cap(ctx, cfg)
                if not base_decision.allowed:
                    return base_decision
                return PolicyDecision(
                    allowed=True,
                    code="AUTO_APPROVED_FULL_AUTOPILOT",
                    reason=f"full_autopilot auto-approval for verified step-{ctx.draft_step_number} outreach",
                    details={"auto_approved": True, "policy": "full_autopilot_verified"},
                )
            if cfg.autonomy_tier == AutonomyTier.TIER1:
                return PolicyDecision(
                    allowed=False,
                    code="OWNER_APPROVAL_REQUIRED",
                    reason="Actor lacks outreach:approve or admin:* scope (Tier 1 requires manual owner approval)",
                )
            if not cfg.auto_approve_verified_followups:
                return PolicyDecision(
                    allowed=False,
                    code="AUTO_APPROVAL_DISABLED",
                    reason="auto_approve_verified_followups is disabled in RuntimeConfig",
                )
            if ctx.draft_step_number not in {2, 3}:
                return PolicyDecision(
                    allowed=False,
                    code="OWNER_APPROVAL_REQUIRED",
                    reason="Step 1 cold outreach always requires human owner approval",
                )
            if not ctx.prior_step_human_approved:
                return PolicyDecision(
                    allowed=False,
                    code="PRIOR_STEP_NOT_HUMAN_APPROVED",
                    reason="Follow-up auto-approval requires a previously human-approved sent step on this thread",
                )
            if ctx.email_verification_status != EmailVerificationStatus.VERIFIED:
                return PolicyDecision(
                    allowed=False,
                    code="EMAIL_NOT_VERIFIED",
                    reason="Auto-approval requires recipient email verification status 'verified'",
                )
            if ctx.quality_blocking_errors > 0:
                return PolicyDecision(
                    allowed=False,
                    code="DRAFT_QUALITY_BLOCKED",
                    reason=f"Draft has {ctx.quality_blocking_errors} pre-flight quality error(s)",
                )
            base_decision = cls._eval_draft_create_without_daily_cap(ctx, cfg)
            if not base_decision.allowed:
                return base_decision
            return PolicyDecision(
                allowed=True,
                code=f"AUTO_APPROVED_{cfg.autonomy_tier.value.upper()}_FOLLOWUP",
                reason=f"Policy-gated {cfg.autonomy_tier.value} auto-approval for verified step-{ctx.draft_step_number} follow-up",
                details={"auto_approved": True, "policy": "verified_followup"},
            )

        verif_decision = cls._eval_email_verification(ctx, cfg)
        if not verif_decision.allowed:
            return verif_decision

        return cls._eval_draft_create_without_daily_cap(ctx, cfg)

    @staticmethod
    def _eval_email_verification(ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        if not cfg.require_verified_to_send:
            return PolicyDecision(
                allowed=True, code="OK", reason="Email verification gate disabled"
            )
        if ctx.email_verification_status == EmailVerificationStatus.VERIFIED:
            return PolicyDecision(allowed=True, code="OK", reason="Recipient email verified")
        if (
            ctx.email_verification_status == EmailVerificationStatus.RISKY
            and cfg.allow_risky_catchall
        ):
            return PolicyDecision(
                allowed=True,
                code="OK",
                reason="Catch-all recipient allowed by allow_risky_catchall toggle",
            )
        if ctx.email_verification_status == EmailVerificationStatus.GUESS:
            if ctx.contact_source == "pattern_guess" and not cfg.allow_pattern_guess_send:
                return PolicyDecision(
                    allowed=False,
                    code="EMAIL_NOT_VERIFIED",
                    reason=(
                        "Pattern-guessed recipient email ('pattern_guess') requires "
                        "Tier 2 verification before approval or send"
                    ),
                )
            if (
                cfg.allow_high_confidence_mailto_guess
                and ctx.contact_source == "mailto"
                and ctx.email_mx_provider in {"google_workspace", "microsoft_365"}
                and ctx.email_is_catch_all is not True
                and ctx.deliverability_score >= cfg.min_guess_deliverability_score
            ):
                if not ctx.email_verifier_api_configured:
                    min_no_key_score = max(cfg.min_guess_deliverability_score, 0.80)
                    dom_low = (ctx.target_domain or "").strip().lower()
                    if (
                        ctx.email_is_catch_all is not False
                        or ctx.deliverability_score < min_no_key_score
                        or (dom_low and not dom_low.endswith((".edu", ".org")))
                    ):
                        return PolicyDecision(
                            allowed=False,
                            code="EMAIL_NOT_VERIFIED",
                            reason=(
                                "Without Tier 2 verifier keys, mailto guess requires non-catch-all MX, "
                                f"score >= {min_no_key_score:.2f}, and .edu/.org domain"
                            ),
                        )
                return PolicyDecision(
                    allowed=True,
                    code="OK",
                    reason=(
                        f"High-confidence mailto contact on {ctx.email_mx_provider} "
                        f"(score={ctx.deliverability_score:.2f}) allowed by policy"
                    ),
                )
        return PolicyDecision(
            allowed=False,
            code="EMAIL_NOT_VERIFIED",
            reason=(
                f"Recipient email verification status is '{ctx.email_verification_status.value}'; "
                "must be 'verified' before approval or send"
            ),
        )

    @classmethod
    def _eval_draft_create_without_daily_cap(
        cls, ctx: PolicyContext, cfg: RuntimeConfig
    ) -> PolicyDecision:
        sup_decision = cls._eval_suppression(ctx)
        if not sup_decision.allowed:
            return sup_decision

        if ctx.domain_outbound_count_window >= cfg.max_contacts_per_domain:
            return PolicyDecision(
                allowed=False,
                code="DOMAIN_COOLDOWN_LIMIT",
                reason=(
                    f"Domain outbound count ({ctx.domain_outbound_count_window}) "
                    f"reached {cfg.max_contacts_per_domain} within {cfg.domain_cooldown_days}d"
                ),
            )
        return PolicyDecision(allowed=True, code="OK", reason="Draft approval allowed")

    @classmethod
    def _eval_outreach_send(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        if cfg.outbound_paused:
            return PolicyDecision(
                allowed=False,
                code="OUTBOUND_PAUSED",
                reason=cfg.pause_reason or "Global outbound sending is paused",
            )

        if ctx.account_role == AccountRole.WORKSPACE_OPS:
            return PolicyDecision(
                allowed=False,
                code="ACCOUNT_ROLE_FORBIDDEN",
                reason="Cannot send cold outreach from a 'workspace_ops' account",
            )

        if ctx.account_status != AccountStatus.ACTIVE:
            return PolicyDecision(
                allowed=False,
                code="WORKSPACE_ACCOUNT_INACTIVE",
                reason=f"Workspace account status is '{ctx.account_status}', expected 'active'",
            )

        expected_state = DraftStatus.APPROVED if ctx.direct_send else DraftStatus.QUEUED_SEND
        if ctx.draft_status != expected_state:
            return PolicyDecision(
                allowed=False,
                code="INVALID_DRAFT_STATE",
                reason=f"Expected draft status '{expected_state}', got '{ctx.draft_status}'",
            )

        if not ctx.draft_approved_by:
            return PolicyDecision(
                allowed=False,
                code="OWNER_APPROVAL_REQUIRED",
                reason="Draft has no owner approval record",
            )

        sup_decision = cls._eval_suppression(ctx)
        if not sup_decision.allowed:
            return sup_decision

        verif_decision = cls._eval_email_verification(ctx, cfg)
        if not verif_decision.allowed:
            return verif_decision

        if (
            cfg.quiet_hours_enabled
            and ctx.now_local_hour is not None
            and is_in_quiet_hours(
                ctx.now_local_hour, cfg.quiet_hours_start_hour, cfg.quiet_hours_end_hour
            )
        ):
            return PolicyDecision(
                allowed=False,
                code="QUIET_HOURS_ACTIVE",
                reason=(
                    f"Current local hour ({ctx.now_local_hour:02d}:00) falls within "
                    f"quiet hours ({cfg.quiet_hours_start_hour:02d}:00-"
                    f"{cfg.quiet_hours_end_hour:02d}:00)"
                ),
            )

        if ctx.account_bounce_rate_7d_pct >= cfg.bounce_rate_breaker_pct:
            return PolicyDecision(
                allowed=False,
                code="BOUNCE_CIRCUIT_BREAKER",
                reason=(
                    f"Rolling 7d bounce rate ({ctx.account_bounce_rate_7d_pct:.2f}%) "
                    f"met or exceeded breaker threshold ({cfg.bounce_rate_breaker_pct:.2f}%)"
                ),
                trip_circuit_breaker=True,
            )

        if not (ctx.override_warmup and "admin:*" in ctx.actor_scopes):
            workspace_hard_ceiling = 500 if ctx.account_is_trial else 2000
            effective_cap = min(ctx.account_daily_cap, workspace_hard_ceiling)
            if ctx.account_sent_last_24h >= effective_cap:
                return PolicyDecision(
                    allowed=False,
                    code="ROLLING_24H_CAP_REACHED",
                    reason=(
                        f"Rolling 24h sends ({ctx.account_sent_last_24h}) reached "
                        f"effective cap ({effective_cap})"
                    ),
                )

        return PolicyDecision(allowed=True, code="OK", reason="Outreach send allowed")

    @staticmethod
    def _normalize_repo_rel_path(path: str) -> str:
        return path.strip().replace("\\", "/").lstrip("./")

    @classmethod
    def _eval_deploy_pr(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        if ctx.target_branch in {"main", "master"}:
            return PolicyDecision(
                allowed=False,
                code="FORBIDDEN_BRANCH",
                reason="Direct commits/pushes to main/master are forbidden",
            )

        tier_limit = min(cfg.max_pages_per_pr, TIER_MAX_PR_PAGES[cfg.autonomy_tier])
        if ctx.changed_pages_count > tier_limit:
            return PolicyDecision(
                allowed=False,
                code="PR_PAGE_LIMIT_EXCEEDED",
                reason=(
                    f"PR modifies {ctx.changed_pages_count} pages, exceeding "
                    f"{cfg.autonomy_tier.value} limit ({tier_limit})"
                ),
            )

        draft_pr = True
        pr_policy = "tier1_draft_only"
        if cfg.autonomy_tier in {AutonomyTier.TIER3, AutonomyTier.FULL_AUTOPILOT} and ctx.pr_validation_passed:
            draft_pr = False
            pr_policy = f"{cfg.autonomy_tier.value}_validated_open_pr"
        elif cfg.autonomy_tier == AutonomyTier.TIER2:
            allowed_exact = {
                cls._normalize_repo_rel_path(p)
                for p in ctx.allowed_root_seo_paths
                if p.strip()
            } or {"robots.txt", "llms.txt", "ai-catalog.json"}
            normalized_files = [
                cls._normalize_repo_rel_path(p) for p in ctx.pr_file_paths if p.strip()
            ]
            is_root_seo_only = bool(normalized_files) and all(
                p in allowed_exact for p in normalized_files
            )
            if cfg.auto_approve_root_seo_prs and ctx.pr_validation_passed and is_root_seo_only:
                draft_pr = False
                pr_policy = "tier2_root_seo_open_pr"
            else:
                draft_pr = True
                pr_policy = "tier2_draft_pr"

        return PolicyDecision(
            allowed=True,
            code="OK",
            reason="PR deployment allowed",
            details={"draft_pr": draft_pr, "policy": pr_policy},
        )

    @staticmethod
    def _eval_workspace_tool(ctx: PolicyContext) -> PolicyDecision:
        if ctx.account_status != AccountStatus.ACTIVE:
            return PolicyDecision(
                allowed=False,
                code="WORKSPACE_ACCOUNT_INACTIVE",
                reason=f"Workspace account status is '{ctx.account_status}'",
            )
        if ctx.accepted_google_scopes:
            if not (ctx.accepted_google_scopes & ctx.account_scopes):
                expected = " or ".join(sorted(ctx.accepted_google_scopes))
                return PolicyDecision(
                    allowed=False,
                    code="MISSING_GOOGLE_SCOPE",
                    reason=f"Workspace account lacks any accepted scope ({expected})",
                )
        elif ctx.required_google_scope and ctx.required_google_scope not in ctx.account_scopes:
            return PolicyDecision(
                allowed=False,
                code="MISSING_GOOGLE_SCOPE",
                reason=f"Workspace account lacks required scope '{ctx.required_google_scope}'",
            )
        return PolicyDecision(allowed=True, code="OK", reason="Workspace tool allowed")

    @classmethod
    def _eval_backlink_content_safety(cls, ctx: PolicyContext) -> PolicyDecision:
        sup_decision = cls._eval_suppression(ctx)
        if not sup_decision.allowed:
            return sup_decision

        if ctx.backlink_requires_reciprocal:
            return PolicyDecision(
                allowed=False,
                code="RECIPROCAL_LINK_FARM_REJECTED",
                reason="Directories requiring forced reciprocal footer links are disallowed by policy",
            )

        if (
            ctx.backlink_funnel == BacklinkFunnel.EMBED_WIDGET.value
            and not ctx.backlink_embed_has_nofollow
        ):
            return PolicyDecision(
                allowed=False,
                code="EMBED_REQUIRES_NOFOLLOW",
                reason="Embeddable widgets/badges must include rel='nofollow' under Google Link Spam Policy",
            )

        if (
            ctx.backlink_funnel == BacklinkFunnel.SYNDICATION_RECLAIM.value
            and ctx.backlink_action_type == BacklinkActionType.API_SYNDICATE.value
            and (ctx.backlink_gsc_indexed_days is None or ctx.backlink_gsc_indexed_days < 2)
        ):
            return PolicyDecision(
                allowed=False,
                code="SYNDICATION_REQUIRES_GSC_INDEX",
                reason="Canonical syndication requires the original URL to be GSC-indexed for >= 2 days",
            )

        if ctx.backlink_pitch_text and has_self_ranking_listicle_spam(ctx.backlink_pitch_text):
            return PolicyDecision(
                allowed=False,
                code="SELF_RANKING_LISTICLE_SPAM",
                reason="Self-ranking '#1' / fake Top-10 listicle claims violate September 2026 Spam Policy",
            )

        return PolicyDecision(allowed=True, code="OK", reason="Backlink action content compliant")

    @staticmethod
    def _is_browser_driven_operation(ctx: PolicyContext) -> bool:
        return bool(ctx.backlink_is_preview) or (
            str(ctx.backlink_action_type or "") in BROWSER_DRIVEN_BACKLINK_ACTION_TYPES
        )

    @staticmethod
    def _is_owner_actor(ctx: PolicyContext) -> bool:
        return bool(
            {"admin:*", "outreach:approve", "dashboard:write"} & set(ctx.actor_scopes)
        )

    @staticmethod
    def _is_owner_approved(ctx: PolicyContext) -> bool:
        approver = (ctx.backlink_approved_by or "").strip().lower()
        if not approver:
            return False
        return not approver.startswith(("worker:", "agent:", "tier", "system:auto"))

    @classmethod
    def _eval_site_auth_for_browser_auto(
        cls, ctx: PolicyContext, cfg: RuntimeConfig
    ) -> PolicyDecision:
        if not cfg.funnel_auto_run_logged_in_only or not cls._is_browser_driven_operation(ctx):
            return PolicyDecision(allowed=True, code="OK", reason="Site auth check not required")
        state = str(ctx.domain_auth_state or SiteAuthState.UNCLASSIFIED.value)
        if state == SiteAuthState.BLOCKED.value:
            return PolicyDecision(
                allowed=False,
                code="DOMAIN_BLOCKED",
                reason=f"Domain '{ctx.target_domain}' is blocked",
            )
        if cfg.autonomy_tier == AutonomyTier.FULL_AUTOPILOT:
            return PolicyDecision(
                allowed=True,
                code="OK",
                reason="full_autopilot permits autonomous signup, Vault auth, OTP, and Google SSO",
            )
        if state == SiteAuthState.LOGGED_IN.value and ctx.domain_auto_run_supported:
            return PolicyDecision(allowed=True, code="OK", reason="Site is logged_in and auto-run supported")
        if (
            state == SiteAuthState.PUBLIC_SUPPORTED.value
            and ctx.domain_auto_run_supported
            and cfg.funnel_allow_public_no_login_auto
        ):
            return PolicyDecision(allowed=True, code="OK", reason="Site is public_supported and auto-run enabled")
        if state in {SiteAuthState.UNCLASSIFIED.value, SiteAuthState.LOGIN_REQUIRED.value}:
            return PolicyDecision(
                allowed=False,
                code="SITE_LOGIN_CLASSIFICATION_REQUIRED",
                reason=(
                    f"Domain '{ctx.target_domain}' auth_state is '{state}'; classify as logged_in "
                    f"(or public_supported) or approve manually in queue"
                ),
            )
        return PolicyDecision(
            allowed=False,
            code="SITE_NOT_SUPPORTED_FOR_AUTO_RUN",
            reason=(
                f"Domain '{ctx.target_domain}' is not enabled for auto-run "
                f"(auth_state='{state}', auto_run_supported={ctx.domain_auto_run_supported})"
            ),
        )

    @classmethod
    def _eval_backlink_preview(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        safety_decision = cls._eval_backlink_content_safety(ctx)
        if not safety_decision.allowed:
            return safety_decision

        has_owner_scope = cls._is_owner_actor(ctx)
        if ctx.backlink_is_auto_cycle or not has_owner_scope:
            auth_decision = cls._eval_site_auth_for_browser_auto(ctx, cfg)
            if not auth_decision.allowed:
                return auth_decision
        return PolicyDecision(allowed=True, code="OK", reason="Backlink browser preview allowed")

    @classmethod
    def _eval_backlink_domain_quality(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        """Enforce HTTPS, non-blocked domain/preflight, 90-day domain cap, and velocity ramp for auto approvals."""
        if not ctx.backlink_is_auto_cycle:
            return PolicyDecision(allowed=True, code="OK", reason="Manual approval skips auto quality gate")

        target_url = (ctx.backlink_target_url or "").strip().lower()
        if target_url and not target_url.startswith("https://"):
            return PolicyDecision(
                allowed=False,
                code="BACKLINK_HTTPS_REQUIRED",
                reason="Autonomous backlink approvals require HTTPS target URLs",
            )

        if str(ctx.domain_auth_state or "") == SiteAuthState.BLOCKED.value:
            return PolicyDecision(
                allowed=False,
                code="DOMAIN_BLOCKED",
                reason=f"Domain '{ctx.target_domain}' is blocked",
            )

        if ctx.backlink_funnel_check_status in {"dead_404", "robots_disallowed", "toxic_link_farm"}:
            return PolicyDecision(
                allowed=False,
                code="BACKLINK_PREFLIGHT_REJECTED",
                reason=f"Action failed Sentinel preflight ({ctx.backlink_funnel_check_status})",
            )

        dom_clean = (ctx.target_domain or "").strip().lower()
        if ctx.domain_backlinks_submitted_90d >= 1 and dom_clean != "github.com":
            return PolicyDecision(
                allowed=False,
                code="BACKLINK_DOMAIN_COOLDOWN_90D",
                reason=f"Domain '{ctx.target_domain}' already received a submission within 90 days",
            )

        if ctx.backlink_funnel in {
            BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            BacklinkFunnel.BRAND_PROFILE.value,
        }:
            eff_cap = (
                ctx.backlink_velocity_daily_cap
                if ctx.backlink_velocity_daily_cap is not None
                else cfg.backlink_daily_directory_cap
            )
            if ctx.backlink_directory_used_today >= eff_cap:
                return PolicyDecision(
                    allowed=False,
                    code="BACKLINK_DAILY_VELOCITY_CAP",
                    reason=(
                        f"Autonomous directory/profile velocity cap ({ctx.backlink_directory_used_today}/{eff_cap}) reached"
                    ),
                )

        return PolicyDecision(allowed=True, code="OK", reason="Backlink domain quality gate passed")

    @classmethod
    def _eval_backlink_approve(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        has_owner_scope = cls._is_owner_actor(ctx)
        tier2_auto_pr = (
            cfg.autonomy_tier in {AutonomyTier.TIER2, AutonomyTier.TIER3}
            and cfg.auto_execute_awesome_draft_prs
            and ctx.backlink_funnel == BacklinkFunnel.GITHUB_AWESOME.value
            and ctx.backlink_action_type == BacklinkActionType.GITHUB_PR.value
            and ctx.backlink_is_draft_pr
        )
        tier2_auto_syndicate = (
            cfg.autonomy_tier in {AutonomyTier.TIER2, AutonomyTier.TIER3}
            and cfg.auto_execute_canonical_syndication_drafts
            and ctx.backlink_funnel == BacklinkFunnel.SYNDICATION_RECLAIM.value
            and ctx.backlink_action_type == BacklinkActionType.API_SYNDICATE.value
        )
        tier2_auto_safe_directory_rule = (
            cfg.autonomy_tier in {AutonomyTier.TIER2, AutonomyTier.TIER3}
            and cfg.funnel_auto_approve_safe_directories
            and ctx.backlink_funnel
            in {
                BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                BacklinkFunnel.BRAND_PROFILE.value,
                BacklinkFunnel.CONTACT_FORM.value,
            }
            and not ctx.backlink_requires_reciprocal
        )
        site_auth_dec = (
            cls._eval_site_auth_for_browser_auto(ctx, cfg)
            if tier2_auto_safe_directory_rule and cls._is_browser_driven_operation(ctx)
            else PolicyDecision(allowed=True, code="OK", reason="OK")
        )
        tier2_auto_safe_directory = tier2_auto_safe_directory_rule and site_auth_dec.allowed
        full_autopilot_auto = (
            cfg.autonomy_tier == AutonomyTier.FULL_AUTOPILOT
            and ctx.backlink_action_type != BacklinkActionType.HUMAN_CHECKLIST.value
            and not ctx.backlink_requires_reciprocal
        )
        if not has_owner_scope and not (
            tier2_auto_pr or tier2_auto_syndicate or tier2_auto_safe_directory or full_autopilot_auto
        ):
            if tier2_auto_safe_directory_rule and not site_auth_dec.allowed:
                return site_auth_dec
            return PolicyDecision(
                allowed=False,
                code="OWNER_APPROVAL_REQUIRED",
                reason="Actor lacks owner approval scope and Tier 2 opt-in auto-execute rule does not match",
            )

        if ctx.backlink_action_status not in {
            BacklinkActionStatus.DISCOVERED.value,
            BacklinkActionStatus.PENDING_APPROVAL.value,
        }:
            return PolicyDecision(
                allowed=False,
                code="INVALID_BACKLINK_ACTION_STATE",
                reason=f"Action status '{ctx.backlink_action_status}' cannot be approved",
            )

        quality_dec = cls._eval_backlink_domain_quality(ctx, cfg)
        if not quality_dec.allowed:
            return quality_dec

        return cls._eval_backlink_content_safety(ctx)

    @classmethod
    def _eval_backlink_execute(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        if ctx.backlink_action_status not in {
            BacklinkActionStatus.APPROVED.value,
            BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
        }:
            return PolicyDecision(
                allowed=False,
                code="BACKLINK_APPROVAL_REQUIRED",
                reason=f"Action must be approved before execution (got '{ctx.backlink_action_status}')",
            )

        safety_decision = cls._eval_backlink_content_safety(ctx)
        if not safety_decision.allowed:
            return safety_decision

        is_browser = cls._is_browser_driven_operation(ctx)
        if is_browser and cfg.funnel_auto_run_logged_in_only:
            site_auth_dec = cls._eval_site_auth_for_browser_auto(ctx, cfg)
            if not site_auth_dec.allowed:
                allow_manual_override = (
                    not ctx.backlink_is_auto_cycle
                    and (cls._is_owner_actor(ctx) or cls._is_owner_approved(ctx))
                )
                if not allow_manual_override:
                    return site_auth_dec

        if (
            cfg.browser_use_daily_limit > 0
            and ctx.backlink_action_type
            in {
                BacklinkActionType.BROWSER_FORM.value,
                BacklinkActionType.DIRECTORY_SUBMIT.value,
                BacklinkActionType.PROFILE_CREATE.value,
            }
            and ctx.backlink_browser_used_today >= cfg.browser_use_daily_limit
        ):
            return PolicyDecision(
                allowed=False,
                code="BROWSER_USE_DAILY_CAP_REACHED",
                reason=f"Daily browser-use limit ({cfg.browser_use_daily_limit}) reached",
            )

        if (
            ctx.backlink_funnel
            in {
                BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                BacklinkFunnel.BRAND_PROFILE.value,
            }
            and ctx.backlink_directory_used_today >= cfg.backlink_daily_directory_cap
        ):
            return PolicyDecision(
                allowed=False,
                code="DIRECTORY_DAILY_CAP_REACHED",
                reason=f"Daily directory/profile cap ({cfg.backlink_daily_directory_cap}) reached under 2026 anti-spam policy",
            )

        return PolicyDecision(allowed=True, code="OK", reason="Backlink action execution allowed")

    @classmethod
    def _eval_toolbox24_seo_write(cls, ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
        if ctx.onpage_edits_today >= cfg.onpage_daily_edit_cap:
            return PolicyDecision(
                allowed=False,
                code="ONPAGE_DAILY_EDIT_CAP_REACHED",
                reason=f"Daily live On-Page SEO edit cap ({cfg.onpage_daily_edit_cap}) reached",
            )
        if not ctx.onpage_payload_valid:
            return PolicyDecision(
                allowed=False,
                code="ONPAGE_PAYLOAD_INVALID",
                reason="On-Page SEO payload failed HTML/JSON-LD/Scientific Integrity validation",
            )
        if not ctx.indexable_swap_valid:
            return PolicyDecision(
                allowed=False,
                code="INDEXABLE_CAP_500_VIOLATION",
                reason="Promoting converter above 500 is_indexable requires paired swap_out_slug",
            )
        return PolicyDecision(allowed=True, code="OK", reason="ToolBox24 live SEO write allowed")
