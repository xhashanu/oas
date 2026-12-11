"""Unit tests for multi-funnel guardrails, canonical dedup, and DB quota isolation."""

from __future__ import annotations

from oas.container import ServiceContainer
from oas.domain.enums import (
    AutonomyTier,
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
)
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.domain.urls import canonical_url_key
from oas.infra.search_providers import current_pacific_date_str


def test_canonical_url_key_deduplicates_scheme_www_and_tracking() -> None:
    k1 = canonical_url_key("http://www.Example.com/submit/?utm_source=x#top")
    k2 = canonical_url_key("https://example.com/submit")
    assert k1 == k2 == "example.com/submit"


def test_backlink_guardrails_enforce_scope_spam_and_caps() -> None:
    cfg = RuntimeConfig(
        autonomy_tier=AutonomyTier.TIER1,
        browser_use_daily_limit=15,
    )

    # Agent cannot approve backlink action in Tier 1
    ctx_agent = PolicyContext(
        actor_id="agent:hermes",
        actor_scopes={"agent:mcp", "prospects:write"},
        target_domain="example.org",
        backlink_funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
        backlink_action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
        backlink_action_status=BacklinkActionStatus.PENDING_APPROVAL.value,
    )
    dec_agent = GuardrailPolicyEngine.evaluate("backlink_action.approve", ctx_agent, cfg)
    assert not dec_agent.allowed
    assert dec_agent.code == "OWNER_APPROVAL_REQUIRED"

    # Owner approval succeeds when compliant
    ctx_owner = ctx_agent.model_copy(update={"actor_scopes": {"outreach:approve"}})
    assert GuardrailPolicyEngine.evaluate("backlink_action.approve", ctx_owner, cfg).allowed

    # Forced reciprocal link directories are rejected
    ctx_recip = ctx_owner.model_copy(update={"backlink_requires_reciprocal": True})
    dec_recip = GuardrailPolicyEngine.evaluate("backlink_action.approve", ctx_recip, cfg)
    assert not dec_recip.allowed
    assert dec_recip.code == "RECIPROCAL_LINK_FARM_REJECTED"

    # Embed widget without rel=nofollow is rejected
    ctx_embed = ctx_owner.model_copy(
        update={
            "backlink_funnel": BacklinkFunnel.EMBED_WIDGET.value,
            "backlink_embed_has_nofollow": False,
        }
    )
    dec_embed = GuardrailPolicyEngine.evaluate("backlink_action.approve", ctx_embed, cfg)
    assert not dec_embed.allowed
    assert dec_embed.code == "EMBED_REQUIRES_NOFOLLOW"

    # Canonical syndication requires >= 2 days GSC indexed
    ctx_synd = ctx_owner.model_copy(
        update={
            "backlink_funnel": BacklinkFunnel.SYNDICATION_RECLAIM.value,
            "backlink_action_type": BacklinkActionType.API_SYNDICATE.value,
            "backlink_gsc_indexed_days": 1,
        }
    )
    dec_synd = GuardrailPolicyEngine.evaluate("backlink_action.approve", ctx_synd, cfg)
    assert not dec_synd.allowed
    assert dec_synd.code == "SYNDICATION_REQUIRES_GSC_INDEX"

    # Tier 2 opt-in auto-execute applies ONLY when explicitly enabled
    cfg_t2 = RuntimeConfig(
        autonomy_tier=AutonomyTier.TIER2,
        auto_execute_awesome_draft_prs=True,
    )
    ctx_t2_pr = ctx_agent.model_copy(
        update={
            "backlink_funnel": BacklinkFunnel.GITHUB_AWESOME.value,
            "backlink_action_type": BacklinkActionType.GITHUB_PR.value,
            "backlink_is_draft_pr": True,
        }
    )
    assert GuardrailPolicyEngine.evaluate("backlink_action.approve", ctx_t2_pr, cfg_t2).allowed

    # Unauthenticated/unclassified browser action cannot be auto-executed by worker
    ctx_exec_unauth = PolicyContext(
        actor_id="worker:1",
        actor_scopes={"worker"},
        target_domain="example.org",
        backlink_funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
        backlink_action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
        backlink_action_status=BacklinkActionStatus.APPROVED.value,
        backlink_browser_used_today=0,
    )
    dec_unauth = GuardrailPolicyEngine.evaluate("backlink_action.execute", ctx_exec_unauth, cfg)
    assert not dec_unauth.allowed
    assert dec_unauth.code == "SITE_LOGIN_CLASSIFICATION_REQUIRED"

    # Non-browser actions (github_pr, api_syndicate) keep working even when domain is unclassified
    ctx_gh_unauth = ctx_exec_unauth.model_copy(
        update={
            "backlink_funnel": BacklinkFunnel.GITHUB_AWESOME.value,
            "backlink_action_type": BacklinkActionType.GITHUB_PR.value,
        }
    )
    assert GuardrailPolicyEngine.evaluate("backlink_action.execute", ctx_gh_unauth, cfg).allowed

    # Blocked domains fail universally across BOTH browser and non-browser actions
    ctx_blocked = ctx_gh_unauth.model_copy(update={"domain_auth_state": "blocked"})
    dec_blocked = GuardrailPolicyEngine.evaluate("backlink_action.execute", ctx_blocked, cfg)
    assert not dec_blocked.allowed
    assert dec_blocked.code == "DOMAIN_BLOCKED"

    # Execution blocks at daily cap for logged-in supported domain
    ctx_exec_cap = PolicyContext(
        actor_id="worker:1",
        actor_scopes={"worker"},
        target_domain="example.org",
        domain_auth_state="logged_in",
        domain_auto_run_supported=True,
        backlink_funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
        backlink_action_type=BacklinkActionType.DIRECTORY_SUBMIT.value,
        backlink_action_status=BacklinkActionStatus.APPROVED.value,
        backlink_browser_used_today=15,
    )
    dec_cap = GuardrailPolicyEngine.evaluate("backlink_action.execute", ctx_exec_cap, cfg)
    assert not dec_cap.allowed
    assert dec_cap.code == "BROWSER_USE_DAILY_CAP_REACHED"

    # daily_limit=0 means unlimited browser executions
    dec_unlim = GuardrailPolicyEngine.evaluate(
        "backlink_action.execute",
        ctx_exec_cap,
        cfg.model_copy(update={"browser_use_daily_limit": 0}),
    )
    assert dec_unlim.allowed


async def test_config_repository_excludes_backlink_quotas_and_brand_kit(
    container: ServiceContainer,
) -> None:
    day_pt = current_pacific_date_str()
    async with container.uow_factory() as uow:
        ok, used = await uow.config.consume_daily_quota(
            "browser_use", day_pt, limit=2, actor_id="test"
        )
        assert ok and used == 1
        ok2, used2 = await uow.config.consume_daily_quota(
            "backlink_funnel:directory_launchpad", day_pt, limit=1, actor_id="test"
        )
        assert ok2 and used2 == 1
        await uow.config.set_json("backlinks:brand_kit", {"site_name": "Toolbox24"}, actor_id="test")

    # RuntimeConfig loading must ignore quota, deprecated keys, & backlinks:* keys without ValidationError
    runtime_cfg = await container.config.get_runtime_config()
    assert runtime_cfg.browser_use_daily_limit == 0
    assert runtime_cfg.browser_use_driver == "auto"
