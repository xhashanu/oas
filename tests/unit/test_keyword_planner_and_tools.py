"""Unit & integration tests for Google Keyword Planner, Indexing API, Google-only SearchRouter, and AgentToolExecutor."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from oas.agents.tool_executor import AgentToolExecutor
from oas.config import Settings
from oas.domain.errors import PolicyDeniedError
from oas.infra.google_keyword_planner_client import (
    GoogleKeywordPlannerClient,
    compute_low_hanging_score,
)
from oas.infra.search_providers import SearchResult, SearchRouter
from oas.infra.seo_intel_provider import (
    GoogleKeywordPlannerProvider,
    NullSeoIntelProvider,
    build_seo_intel_provider,
)
from oas.services.keyword_research_service import KeywordResearchService


def test_compute_low_hanging_score_favors_high_vol_low_comp_and_striking_distance() -> None:
    low_comp = compute_low_hanging_score(
        avg_monthly_searches=5000,
        competition_level="LOW",
        competition_index=15,
        gsc_position=8.0,
        gsc_impressions=400,
        weak_serp_slots=2,
    )
    high_comp = compute_low_hanging_score(
        avg_monthly_searches=50,
        competition_level="HIGH",
        competition_index=95,
        gsc_position=None,
        gsc_impressions=0,
        weak_serp_slots=0,
    )
    assert low_comp > high_comp
    assert low_comp >= 70.0


def test_search_router_only_registers_google_cse() -> None:
    cfg = Settings(google_cse_api_key="k", google_cse_cx="cx")
    router = SearchRouter(cfg)
    assert router.configured_providers == ["google_cse"]

    empty_cfg = Settings()
    empty_router = SearchRouter(empty_cfg)
    assert empty_router.configured_providers == []


def test_build_seo_intel_provider_uses_google_keyword_planner_or_null() -> None:
    cfg = Settings()
    assert isinstance(build_seo_intel_provider(cfg), NullSeoIntelProvider)

    ads_cfg = Settings(google_ads_developer_token="dev-tok", google_ads_customer_id="123-456-7890")
    gkp = GoogleKeywordPlannerClient(
        workspace_api=MagicMock(),
        settings=ads_cfg,
        uow_factory=MagicMock(),
    )
    assert gkp.customer_id == "1234567890"
    assert gkp.api_version == "v21"
    provider = build_seo_intel_provider(ads_cfg, gkp_client=gkp)
    assert isinstance(provider, GoogleKeywordPlannerProvider)
    assert provider.is_configured() is True


@pytest.mark.asyncio
async def test_agent_tool_executor_enforces_allowlist_and_routes_tools() -> None:
    container = MagicMock()
    container.keyword_research = AsyncMock()
    container.keyword_research.research_keywords = AsyncMock(
        return_value={"total": 1, "keywords": [{"keyword": "pdf to word", "low_hanging_score": 82.0}]}
    )
    container.keyword_research.request_indexing = AsyncMock(
        return_value={"total": 1, "submitted": 1, "results": [{"url": "https://toolbox24.org/pdf"}]}
    )
    container.search_router = AsyncMock()
    container.search_router.search_with_meta = AsyncMock(
        return_value=(
            [SearchResult(url="https://reddit.com/r/tools", title="Tools", snippet="...", rank=1, provider="google_cse")],
            False,
        )
    )

    executor = AgentToolExecutor(container)

    # Allowed tool for sage
    kw_res = await executor.execute("sage", "research_keywords", {"seed_keywords": ["pdf to word"]})
    assert kw_res["total"] == 1
    container.keyword_research.research_keywords.assert_awaited_once()

    idx_res = await executor.execute(
        "sage", "inspect_and_index_urls", {"urls": ["https://www.toolbox24.org/pdf"]}
    )
    assert idx_res["submitted"] == 1

    # Allowed tool for scout
    serp_res = await executor.execute("scout", "search_google_serp", {"query": "pdf to word"})
    assert serp_res["results"][0]["provider"] == "google_cse"

    # Disallowed tool for quill (quill cannot call inspect_and_index_urls)
    with pytest.raises(PolicyDeniedError):
        await executor.execute("quill", "inspect_and_index_urls", {"urls": ["https://www.toolbox24.org/pdf"]})


@pytest.mark.asyncio
async def test_keyword_research_service_combines_gkp_gsc_and_serp() -> None:
    cfg = Settings(
        google_ads_developer_token="dev-tok",
        google_ads_customer_id="1234567890",
        google_cse_api_key="cse-key",
        google_cse_cx="cx",
    )

    uow = MagicMock()
    uow.__aenter__ = AsyncMock(return_value=uow)
    uow.__aexit__ = AsyncMock(return_value=False)
    acct = MagicMock()
    acct.id = 1
    acct.label = "ops"
    acct.email_address = "ops@toolbox24.org"
    acct.status = "active"
    acct.account_role = "workspace_ops"
    acct.scopes_json = '["https://www.googleapis.com/auth/adwords","https://www.googleapis.com/auth/indexing"]'
    uow.workspaces.list_all = AsyncMock(return_value=[acct])
    uow.config.get_counter = AsyncMock(return_value=0)
    uow.sync_bindings.list_by_type = AsyncMock(return_value=[])
    uow.seo_audits.get_latest_for_url = AsyncMock(return_value=None)
    uow.api_cache.get = AsyncMock(return_value=None)
    uow.api_cache.set = AsyncMock(return_value=None)
    uow.analytics.list_page_opportunities = AsyncMock(
        return_value=(
            [{"top_query": "json formatter", "gsc_position": 7.5, "gsc_impressions": 600, "page_url": "https://toolbox24.org/json"}],
            1,
        )
    )
    uow_factory = MagicMock(return_value=uow)

    gkp = MagicMock()
    gkp.is_configured.return_value = True
    from oas.infra.google_keyword_planner_client import KeywordIdea
    gkp.generate_keyword_ideas = AsyncMock(
        return_value=[
            KeywordIdea(
                keyword="json formatter",
                avg_monthly_searches=12000,
                competition="LOW",
                competition_index=18,
                low_top_of_page_bid=0.25,
                high_top_of_page_bid=0.9,
                low_hanging_score=70.0,
            )
        ]
    )

    search_router = MagicMock()
    search_router.configured_providers = ["google_cse"]
    search_router.search_with_meta = AsyncMock(
        return_value=(
            [
                SearchResult(url="https://reddit.com/r/webdev/1", title="JSON", snippet="...", rank=1, provider="google_cse"),
            ],
            False,
        )
    )

    gsc_mock = MagicMock()
    gsc_mock.inspect_url = AsyncMock(return_value={"index_verdict": "NEUTRAL"})
    gsc_mock.publish_url_notification = AsyncMock(return_value={"url": "https://toolbox24.org/json", "type": "URL_UPDATED"})

    svc = KeywordResearchService(
        settings=cfg,
        uow_factory=uow_factory,
        gkp_client=gkp,
        gsc_client=gsc_mock,
        search_router=search_router,
        shared_context=MagicMock(),
    )
    res = await svc.research_keywords(seed_keywords=["json formatter"], include_serp=True)
    assert res["total"] == 1
    assert res["low_hanging_count"] == 1
    kw = res["keywords"][0]
    assert kw["gsc_position"] == 7.5
    assert kw["weak_serp_slots"] == 1
    assert kw["is_low_hanging"] is True

    # Canonical host guard blocks mismatched host
    idx_bad = await svc.request_indexing(urls=["https://evil.example.com/spam"])
    assert idx_bad["submitted"] == 0
    assert idx_bad["results"][0]["skipped_reason"] == "non_canonical_host"

    # noindex guard blocks known noindex page
    uow.seo_audits.get_latest_for_url = AsyncMock(return_value={"robots_meta": "noindex, follow", "is_indexable": False})
    idx_noindex = await svc.request_indexing(urls=["https://toolbox24.org/longtail-noindex"])
    assert idx_noindex["submitted"] == 0
    assert idx_noindex["results"][0]["skipped_reason"] == "noindex_page"


@pytest.mark.asyncio
async def test_keyword_research_service_falls_back_to_gsc_when_gkp_unconfigured() -> None:
    cfg = Settings()  # No Google Ads developer token or customer ID
    uow = MagicMock()
    uow.__aenter__ = AsyncMock(return_value=uow)
    uow.__aexit__ = AsyncMock(return_value=False)
    acct = MagicMock()
    acct.id = 1
    acct.label = "ops"
    acct.email_address = "ops@toolbox24.org"
    acct.status = "active"
    acct.account_role = "both"
    acct.scopes_json = '["https://www.googleapis.com/auth/webmasters.readonly"]'
    uow.workspaces.list_all = AsyncMock(return_value=[acct])
    uow.config.get_counter = AsyncMock(return_value=0)
    uow.analytics.list_page_opportunities = AsyncMock(
        return_value=(
            [
                {
                    "top_query": "json formatter online",
                    "gsc_position": 8.2,
                    "gsc_impressions": 500,
                    "page_url": "https://toolbox24.org/json-formatter",
                }
            ],
            1,
        )
    )
    uow_factory = MagicMock(return_value=uow)

    gkp = MagicMock()
    gkp.is_configured.return_value = False
    search_router = MagicMock()
    search_router.configured_providers = []
    gsc_mock = MagicMock()

    svc = KeywordResearchService(
        settings=cfg,
        uow_factory=uow_factory,
        gkp_client=gkp,
        gsc_client=gsc_mock,
        search_router=search_router,
        shared_context=MagicMock(),
    )
    res = await svc.research_keywords(seed_keywords=["json formatter"], include_serp=False)
    assert res["source"] == "gsc_fallback"
    assert res["warning"] is not None
    assert res["total"] >= 1
    assert any(k["keyword"] == "json formatter online" for k in res["keywords"])
