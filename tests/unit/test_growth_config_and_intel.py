"""Unit tests for Growth OS settings validation and pluggable SeoIntelProvider (Null + DataForSEO)."""

from __future__ import annotations

import httpx
import pytest
import respx
from pydantic import ValidationError

from oas.config import Settings
from oas.container import ServiceContainer
from oas.domain.errors import ExternalRateLimitError
from oas.infra.seo_intel_provider import (
    DataForSeoProvider,
    NullSeoIntelProvider,
    build_seo_intel_provider,
)


def test_growth_os_settings_validation_and_coercion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OAS_GA4_PROPERTY_ID", "properties/123456789")
    monkeypatch.setenv("OAS_GSC_SITE_URL", "sc-domain:toolbox24.org")
    monkeypatch.setenv("OAS_GOOGLE_CALENDAR_ID", "")
    monkeypatch.setenv("OAS_GOOGLE_SHEET_ID", "   ")
    monkeypatch.setenv("OAS_DATAFORSEO_LOGIN", "")
    monkeypatch.setenv("OAS_DATAFORSEO_PASSWORD", "")

    cfg = Settings(_env_file=None)  # type: ignore[call-arg]
    assert cfg.ga4_property_id == "123456789"
    assert cfg.gsc_site_url == "sc-domain:toolbox24.org"
    assert cfg.google_calendar_id is None
    assert cfg.google_sheet_id is None
    assert cfg.dataforseo_login is None
    assert cfg.dataforseo_password is None
    assert cfg.goal_timezone == "Asia/Kolkata"

    with pytest.raises(ValidationError, match="OAS_GOAL_TIMEZONE"):
        Settings(_env_file=None, goal_timezone="Invalid/Nowhere_Zone")  # type: ignore[call-arg]


async def test_null_seo_intel_provider_and_dataforseo_quota_ceiling(
    container: ServiceContainer,
) -> None:
    null_provider = build_seo_intel_provider(container.settings, uow_factory=container.uow_factory)
    assert isinstance(null_provider, NullSeoIntelProvider)
    assert null_provider.is_configured() is False
    assert await null_provider.fetch_keyword_metrics(["json formatter"]) == []
    assert await null_provider.fetch_serp_competitors("json formatter") == []
    assert await null_provider.fetch_backlink_summary("toolbox24.org") is None

    dfs_cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        dataforseo_login="dfs-user",
        dataforseo_password="dfs-secret-password",
        dataforseo_daily_request_limit=2,
    )
    dfs_built = build_seo_intel_provider(dfs_cfg, uow_factory=container.uow_factory)
    assert isinstance(dfs_built, DataForSeoProvider)
    assert dfs_built.is_configured() is True

    provider = DataForSeoProvider(
        login="dfs-user",
        password="dfs-secret-password",
        uow_factory=container.uow_factory,
        daily_limit=2,
        date_fn=lambda: "2026-12-08",
    )

    with respx.mock(assert_all_called=True) as mock_http:
        kw_route = mock_http.post(
            "https://api.dataforseo.com/v3/keywords_data/google_ads/search_volume/live"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "tasks": [
                        {
                            "result": [
                                {
                                    "keyword": "json formatter",
                                    "search_volume": 74000,
                                    "cpc": 0.45,
                                    "competition_index": 12,
                                }
                            ]
                        }
                    ]
                },
            )
        )
        serp_route = mock_http.post(
            "https://api.dataforseo.com/v3/serp/google/organic/live/advanced"
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "tasks": [
                        {
                            "result": [
                                {
                                    "items": [
                                        {
                                            "type": "organic",
                                            "rank_absolute": 1,
                                            "url": "https://toolbox24.org/json-formatter",
                                            "domain": "toolbox24.org",
                                            "title": "JSON Formatter",
                                            "description": "Fast JSON tool",
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                },
            )
        )

        kws = await provider.fetch_keyword_metrics(["json formatter"])
        assert len(kws) == 1
        assert kws[0].search_volume == 74000

        serps = await provider.fetch_serp_competitors("json formatter", limit=5)
        assert len(serps) == 1
        assert serps[0].rank == 1

        # 3rd call must be blocked locally by daily quota ceiling before any HTTP request
        with pytest.raises(ExternalRateLimitError, match="daily request ceiling"):
            await provider.fetch_backlink_summary("toolbox24.org")

        assert kw_route.call_count == 1
        assert serp_route.call_count == 1
