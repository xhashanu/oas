"""Unit tests for Growth OS settings validation and pluggable Google Keyword Planner SeoIntelProvider."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from oas.config import Settings
from oas.container import ServiceContainer
from oas.infra.google_keyword_planner_client import GoogleKeywordPlannerClient
from oas.infra.seo_intel_provider import (
    GoogleKeywordPlannerProvider,
    NullSeoIntelProvider,
    build_seo_intel_provider,
)


def test_growth_os_settings_validation_and_coercion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OAS_GA4_PROPERTY_ID", "properties/123456789")
    monkeypatch.setenv("OAS_GSC_SITE_URL", "sc-domain:toolbox24.org")
    monkeypatch.setenv("OAS_GOOGLE_CALENDAR_ID", "")
    monkeypatch.setenv("OAS_GOOGLE_SHEET_ID", "   ")
    monkeypatch.setenv("OAS_GOOGLE_ADS_DEVELOPER_TOKEN", "")
    monkeypatch.setenv("OAS_GOOGLE_ADS_CUSTOMER_ID", "")

    cfg = Settings(_env_file=None)  # type: ignore[call-arg]
    assert cfg.ga4_property_id == "123456789"
    assert cfg.gsc_site_url == "sc-domain:toolbox24.org"
    assert cfg.google_calendar_id is None
    assert cfg.google_sheet_id is None
    assert cfg.google_ads_developer_token is None
    assert cfg.google_ads_customer_id is None
    assert cfg.goal_timezone == "Asia/Kolkata"

    with pytest.raises(ValidationError, match="OAS_GOAL_TIMEZONE"):
        Settings(_env_file=None, goal_timezone="Invalid/Nowhere_Zone")  # type: ignore[call-arg]


async def test_null_seo_intel_provider_and_google_keyword_planner_provider(
    container: ServiceContainer,
) -> None:
    null_provider = build_seo_intel_provider(container.settings, uow_factory=container.uow_factory)
    assert isinstance(null_provider, NullSeoIntelProvider)
    assert null_provider.is_configured() is False
    assert await null_provider.fetch_keyword_metrics(["json formatter"]) == []
    assert await null_provider.fetch_serp_competitors("json formatter") == []
    assert await null_provider.fetch_backlink_summary("toolbox24.org") is None

    ads_cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        google_ads_developer_token="ads-dev-token",
        google_ads_customer_id="123-456-7890",
        google_ads_daily_limit=2,
    )
    gkp_client = GoogleKeywordPlannerClient(
        container.gmail,
        settings=ads_cfg,
        uow_factory=container.uow_factory,
    )
    built = build_seo_intel_provider(
        ads_cfg,
        uow_factory=container.uow_factory,
        gkp_client=gkp_client,
        search_router=container.search_router,
    )
    assert isinstance(built, GoogleKeywordPlannerProvider)
    assert built.is_configured() is True
