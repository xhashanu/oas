"""Unit tests for pure GuardrailPolicyEngine (rolling 24h caps, role isolation, suppression)."""

from __future__ import annotations

from oas.domain.enums import (
    DRIVE_READONLY_SCOPE,
    GMAIL_READONLY_SCOPE,
    AccountRole,
    AccountStatus,
    AutonomyTier,
    DraftStatus,
)
from oas.domain.guardrails import GuardrailPolicyEngine, extract_domain_chain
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
