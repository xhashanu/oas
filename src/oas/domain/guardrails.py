"""Pure declarative GuardrailPolicyEngine (zero I/O)."""

from __future__ import annotations

from oas.domain.enums import TIER_MAX_PR_PAGES, AccountRole, AccountStatus, DraftStatus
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
        if "admin:*" not in ctx.actor_scopes and "outreach:approve" not in ctx.actor_scopes:
            return PolicyDecision(
                allowed=False,
                code="OWNER_APPROVAL_REQUIRED",
                reason="Actor lacks outreach:approve or admin:* scope",
            )

        if ctx.draft_status != DraftStatus.PENDING:
            return PolicyDecision(
                allowed=False,
                code="INVALID_DRAFT_STATE",
                reason=f"Draft must be 'pending' to approve (got '{ctx.draft_status}')",
            )

        return cls._eval_draft_create_without_daily_cap(ctx, cfg)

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
    def _eval_deploy_pr(ctx: PolicyContext, cfg: RuntimeConfig) -> PolicyDecision:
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

        return PolicyDecision(allowed=True, code="OK", reason="PR deployment allowed")

    @staticmethod
    def _eval_workspace_tool(ctx: PolicyContext) -> PolicyDecision:
        if ctx.account_status != AccountStatus.ACTIVE:
            return PolicyDecision(
                allowed=False,
                code="WORKSPACE_ACCOUNT_INACTIVE",
                reason=f"Workspace account status is '{ctx.account_status}'",
            )
        if ctx.required_google_scope and ctx.required_google_scope not in ctx.account_scopes:
            return PolicyDecision(
                allowed=False,
                code="MISSING_GOOGLE_SCOPE",
                reason=f"Workspace account lacks required scope '{ctx.required_google_scope}'",
            )
        return PolicyDecision(allowed=True, code="OK", reason="Workspace tool allowed")
