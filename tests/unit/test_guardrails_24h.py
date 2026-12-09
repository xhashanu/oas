"""Unit tests for pure GuardrailPolicyEngine (rolling 24h caps, role isolation, suppression)."""

from __future__ import annotations

from oas.domain.enums import (
    DRIVE_READONLY_SCOPE,
    GMAIL_READONLY_SCOPE,
    AccountRole,
    AccountStatus,
    AutonomyTier,
    DraftStatus,
    EmailVerificationStatus,
)
from oas.domain.guardrails import GuardrailPolicyEngine, extract_domain_chain, is_in_quiet_hours
from oas.domain.models import PolicyContext, RuntimeConfig


def test_extract_domain_chain_matches_parent_domains() -> None:
    assert extract_domain_chain("Alice@Sub.Physics.MIT.EDU") == [
        "alice@sub.physics.mit.edu",
        "sub.physics.mit.edu",
        "physics.mit.edu",
        "mit.edu",
    ]


def test_suppression_blocks_subdomain_when_parent_suppressed() -> None:
    decision = GuardrailPolicyEngine.evaluate(
        "prospect.create",
        PolicyContext(
            target_email="prof@lab.mit.edu",
            target_domain="lab.mit.edu",
            suppressed_values={"mit.edu"},
        ),
        RuntimeConfig(),
    )
    assert not decision.allowed
    assert decision.code == "SUPPRESSED_TARGET"


def test_outreach_send_denies_workspace_ops_role() -> None:
    decision = GuardrailPolicyEngine.evaluate(
        "outreach.send",
        PolicyContext(
            account_role=AccountRole.WORKSPACE_OPS,
            account_status=AccountStatus.ACTIVE,
            draft_status=DraftStatus.QUEUED_SEND,
            draft_approved_by="key:dashboard",
        ),
        RuntimeConfig(),
    )
    assert not decision.allowed
    assert decision.code == "ACCOUNT_ROLE_FORBIDDEN"


def test_outreach_send_enforces_rolling_24h_and_trial_ceiling() -> None:
    cfg = RuntimeConfig()
    # Paid account hitting daily_cap=10
    d1 = GuardrailPolicyEngine.evaluate(
        "outreach.send",
        PolicyContext(
            account_role=AccountRole.OUTREACH,
            account_status=AccountStatus.ACTIVE,
            draft_status=DraftStatus.QUEUED_SEND,
            draft_approved_by="key:dashboard",
            email_verification_status=EmailVerificationStatus.VERIFIED,
            account_daily_cap=10,
            account_sent_last_24h=10,
        ),
        cfg,
    )
    assert not d1.allowed
    assert d1.code == "ROLLING_24H_CAP_REACHED"

    # Trial account hard ceiling 500 even if daily_cap=1000
    d2 = GuardrailPolicyEngine.evaluate(
        "outreach.send",
        PolicyContext(
            account_role=AccountRole.OUTREACH,
            account_status=AccountStatus.ACTIVE,
            draft_status=DraftStatus.QUEUED_SEND,
            draft_approved_by="key:dashboard",
            email_verification_status=EmailVerificationStatus.VERIFIED,
            account_daily_cap=1000,
            account_is_trial=True,
            account_sent_last_24h=500,
        ),
        cfg,
    )
    assert not d2.allowed
    assert d2.code == "ROLLING_24H_CAP_REACHED"


def test_outreach_send_requires_matching_claim_state_and_trips_bounce_breaker() -> None:
    cfg = RuntimeConfig(bounce_rate_breaker_pct=3.0)
    wrong_state = GuardrailPolicyEngine.evaluate(
        "outreach.send",
        PolicyContext(
            account_role=AccountRole.OUTREACH,
            account_status=AccountStatus.ACTIVE,
            draft_status=DraftStatus.APPROVED,
            direct_send=False,
            draft_approved_by="key:dashboard",
        ),
        cfg,
    )
    assert not wrong_state.allowed
    assert wrong_state.code == "INVALID_DRAFT_STATE"

    breaker = GuardrailPolicyEngine.evaluate(
        "outreach.send",
        PolicyContext(
            account_role=AccountRole.OUTREACH,
            account_status=AccountStatus.ACTIVE,
            draft_status=DraftStatus.QUEUED_SEND,
            draft_approved_by="key:dashboard",
            email_verification_status=EmailVerificationStatus.VERIFIED,
            account_bounce_rate_7d_pct=3.5,
        ),
        cfg,
    )
    assert not breaker.allowed
    assert breaker.code == "BOUNCE_CIRCUIT_BREAKER"
    assert breaker.trip_circuit_breaker


def test_agent_blocked_from_draft_approval_and_pr_limit_enforced() -> None:
    cfg = RuntimeConfig(autonomy_tier=AutonomyTier.TIER1, max_pages_per_pr=250)
    approve_denied = GuardrailPolicyEngine.evaluate(
        "draft.approve",
        PolicyContext(actor_scopes={"agent:mcp"}, draft_status=DraftStatus.PENDING),
        cfg,
    )
    assert not approve_denied.allowed
    assert approve_denied.code == "OWNER_APPROVAL_REQUIRED"

    pr_denied = GuardrailPolicyEngine.evaluate(
        "deploy.pr_create",
        PolicyContext(changed_pages_count=251, target_branch="oas/update-meta"),
        cfg,
    )
    assert not pr_denied.allowed
    assert pr_denied.code == "PR_PAGE_LIMIT_EXCEEDED"


def test_workspace_tool_scope_enforcement() -> None:
    denied = GuardrailPolicyEngine.evaluate(
        "workspace.tool_call",
        PolicyContext(
            account_status=AccountStatus.ACTIVE,
            account_scopes={GMAIL_READONLY_SCOPE},
            required_google_scope=DRIVE_READONLY_SCOPE,
        ),
        RuntimeConfig(),
    )
    assert not denied.allowed
    assert denied.code == "MISSING_GOOGLE_SCOPE"


def test_email_verification_gate_and_quiet_hours_wrap_around() -> None:
    cfg = RuntimeConfig(require_verified_to_send=True, allow_risky_catchall=False)
    for bad_status in (
        EmailVerificationStatus.GUESS,
        EmailVerificationStatus.INVALID,
        EmailVerificationStatus.RISKY,
    ):
        d = GuardrailPolicyEngine.evaluate(
            "outreach.send",
            PolicyContext(
                account_role=AccountRole.OUTREACH,
                account_status=AccountStatus.ACTIVE,
                draft_status=DraftStatus.QUEUED_SEND,
                draft_approved_by="key:dashboard",
                email_verification_status=bad_status,
            ),
            cfg,
        )
        assert not d.allowed
        assert d.code == "EMAIL_NOT_VERIFIED"

    # Risky allowed only when allow_risky_catchall=True
    risky_ok = GuardrailPolicyEngine.evaluate(
        "outreach.send",
        PolicyContext(
            account_role=AccountRole.OUTREACH,
            account_status=AccountStatus.ACTIVE,
            draft_status=DraftStatus.QUEUED_SEND,
            draft_approved_by="key:dashboard",
            email_verification_status=EmailVerificationStatus.RISKY,
        ),
        RuntimeConfig(require_verified_to_send=True, allow_risky_catchall=True),
    )
    assert risky_ok.allowed

    # Quiet hours midnight wrap-around (22..07) and daytime (09..17)
    assert is_in_quiet_hours(23, 22, 7) is True
    assert is_in_quiet_hours(0, 22, 7) is True
    assert is_in_quiet_hours(6, 22, 7) is True
    assert is_in_quiet_hours(7, 22, 7) is False
    assert is_in_quiet_hours(14, 22, 7) is False


def test_tier2_tier3_policy_gated_followup_and_root_seo_pr_autonomy() -> None:
    # Default toggles are False -> non-owner followup auto-approval denied in Tier 2
    default_t2 = RuntimeConfig(autonomy_tier=AutonomyTier.TIER2)
    assert default_t2.auto_approve_verified_followups is False
    assert default_t2.auto_approve_root_seo_prs is False

    denied_disabled = GuardrailPolicyEngine.evaluate(
        "draft.approve",
        PolicyContext(
            actor_scopes=set(),
            draft_status=DraftStatus.PENDING,
            draft_step_number=2,
            prior_step_human_approved=True,
            email_verification_status=EmailVerificationStatus.VERIFIED,
            quality_blocking_errors=0,
        ),
        default_t2,
    )
    assert not denied_disabled.allowed
    assert denied_disabled.code == "AUTO_APPROVAL_DISABLED"

    enabled_t2 = RuntimeConfig(
        autonomy_tier=AutonomyTier.TIER2,
        auto_approve_verified_followups=True,
        auto_approve_root_seo_prs=True,
    )
    # Tier 1 still strictly ignores auto_approve_verified_followups even if toggled True
    t1_forced = RuntimeConfig(autonomy_tier=AutonomyTier.TIER1, auto_approve_verified_followups=True)
    t1_res = GuardrailPolicyEngine.evaluate(
        "draft.approve",
        PolicyContext(
            actor_scopes=set(),
            draft_status=DraftStatus.PENDING,
            draft_step_number=2,
            prior_step_human_approved=True,
            email_verification_status=EmailVerificationStatus.VERIFIED,
        ),
        t1_forced,
    )
    assert not t1_res.allowed
    assert t1_res.code == "OWNER_APPROVAL_REQUIRED"

    # Step 1 cold outreach always requires human owner approval
    step1_denied = GuardrailPolicyEngine.evaluate(
        "draft.approve",
        PolicyContext(
            actor_scopes=set(),
            draft_status=DraftStatus.PENDING,
            draft_step_number=1,
            prior_step_human_approved=False,
            email_verification_status=EmailVerificationStatus.VERIFIED,
        ),
        enabled_t2,
    )
    assert not step1_denied.allowed
    assert step1_denied.code == "OWNER_APPROVAL_REQUIRED"

    # Blocking lint errors prevent Tier 2 auto-approval
    lint_blocked = GuardrailPolicyEngine.evaluate(
        "draft.approve",
        PolicyContext(
            actor_scopes=set(),
            draft_status=DraftStatus.PENDING,
            draft_step_number=2,
            prior_step_human_approved=True,
            email_verification_status=EmailVerificationStatus.VERIFIED,
            quality_blocking_errors=1,
        ),
        enabled_t2,
    )
    assert not lint_blocked.allowed
    assert lint_blocked.code == "DRAFT_QUALITY_BLOCKED"

    # Valid Tier 2 Step 2 follow-up succeeds
    ok_followup = GuardrailPolicyEngine.evaluate(
        "draft.approve",
        PolicyContext(
            actor_scopes=set(),
            draft_status=DraftStatus.PENDING,
            draft_step_number=2,
            prior_step_human_approved=True,
            email_verification_status=EmailVerificationStatus.VERIFIED,
            quality_blocking_errors=0,
        ),
        enabled_t2,
    )
    assert ok_followup.allowed
    assert ok_followup.details.get("auto_approved") is True

    # Tier 2 root SEO PR opens non-draft only on exact root/public paths (never basename loophole)
    root_ok = GuardrailPolicyEngine.evaluate(
        "deploy.pr_create",
        PolicyContext(
            changed_pages_count=2,
            target_branch="oas/root-ai",
            pr_file_paths=["public/robots.txt", "public/llms.txt"],
            allowed_root_seo_paths=["robots.txt", "llms.txt", "public/robots.txt", "public/llms.txt"],
            pr_validation_passed=True,
        ),
        enabled_t2,
    )
    assert root_ok.allowed
    assert root_ok.details.get("draft_pr") is False

    nested_bypass = GuardrailPolicyEngine.evaluate(
        "deploy.pr_create",
        PolicyContext(
            changed_pages_count=1,
            target_branch="oas/nested-robots",
            pr_file_paths=["app/nested/sub/robots.txt"],
            allowed_root_seo_paths=["robots.txt", "llms.txt", "public/robots.txt", "public/llms.txt"],
            pr_validation_passed=True,
        ),
        enabled_t2,
    )
    assert nested_bypass.allowed
    assert nested_bypass.details.get("draft_pr") is True
    assert is_in_quiet_hours(12, 9, 17) is True
    assert is_in_quiet_hours(18, 9, 17) is False

    qh_denied = GuardrailPolicyEngine.evaluate(
        "outreach.send",
        PolicyContext(
            account_role=AccountRole.OUTREACH,
            account_status=AccountStatus.ACTIVE,
            draft_status=DraftStatus.QUEUED_SEND,
            draft_approved_by="key:dashboard",
            email_verification_status=EmailVerificationStatus.VERIFIED,
            now_local_hour=23,
        ),
        RuntimeConfig(quiet_hours_enabled=True, quiet_hours_start_hour=22, quiet_hours_end_hour=7),
    )
    assert not qh_denied.allowed
    assert qh_denied.code == "QUIET_HOURS_ACTIVE"
