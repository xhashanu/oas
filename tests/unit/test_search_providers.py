"""Unit tests for search providers (Serper Google Search, legacy Google CSE, fallback, empty env vars)."""

from __future__ import annotations

import httpx
import pytest
import respx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.domain.errors import ExternalRateLimitError
from oas.infra.search_providers import SearchRouter, current_pacific_date_str


def test_blank_env_values_coerce_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OAS_CATALOG_JSON_PATH", "")
    monkeypatch.setenv("OAS_REDIS_URL", "   ")
    monkeypatch.setenv("OAS_GOOGLE_CSE_API_KEY", "")
    monkeypatch.setenv("OAS_TELEGRAM_BOT_TOKEN", "")
    cfg = Settings(_env_file=None)  # type: ignore[call-arg]
    assert cfg.catalog_json_path is None
    assert cfg.redis_url is None
    assert cfg.google_cse_api_key is None
    assert cfg.telegram_bot_token is None


async def test_google_cse_search_router() -> None:
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        google_cse_api_key="gcse-key-789",
        google_cse_cx="cx-abc",
    )
    router_client = SearchRouter(cfg)
    assert router_client.configured_providers == ["google_cse"]

    with respx.mock(assert_all_called=True) as mock_http:
        mock_http.get("https://www.googleapis.com/customsearch/v1").mock(
            return_value=httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "link": "https://berkeley.edu/guides",
                            "title": "LibGuide",
                            "snippet": "Curated tools",
                        }
                    ]
                },
            )
        )
        res = await router_client.search("unit converter site:.edu", limit=5)
        assert len(res) == 1
        assert res[0].provider == "google_cse"
        assert res[0].url == "https://berkeley.edu/guides"


async def test_google_cse_pacific_quota_guard_and_429_auto_exhaust(
    container: ServiceContainer,
) -> None:
    pt_date = current_pacific_date_str()
    assert len(pt_date) == 10 and pt_date[4] == "-" and pt_date[7] == "-"

    # Quota limit of 2 queries/day on Pacific date key
    cfg = Settings(
        _env_file=None,  # type: ignore[call-arg]
        google_cse_api_key="gcse-key-quota",
        google_cse_cx="cx-quota",
        google_cse_daily_limit=2,
    )
    router = SearchRouter(
        cfg,
        uow_factory=container.uow_factory,
        quota_date_fn=lambda: "2026-12-08",
    )

    with respx.mock(assert_all_called=True) as mock_http:
        cse_route = mock_http.get("https://www.googleapis.com/customsearch/v1").mock(
            return_value=httpx.Response(
                200,
                json={"items": [{"link": "https://mit.edu/calc", "title": "Calc", "snippet": "S"}]},
            )
        )
        r1 = await router.search("q1", limit=5)
        r2 = await router.search("q2", limit=5)
        assert r1[0].provider == "google_cse"
        assert r2[0].provider == "google_cse"
        assert cse_route.call_count == 2

        # 3rd query must hit Google CSE daily quota without calling Google
        with pytest.raises(ExternalRateLimitError):
            await router.search("q3", limit=5)
        assert cse_route.call_count == 2

    # Upstream 429 on next Pacific day fast-forwards that day's counter to limit
    router_day2 = SearchRouter(
        cfg,
        uow_factory=container.uow_factory,
        quota_date_fn=lambda: "2026-12-09",
    )
    with respx.mock(assert_all_called=True) as mock_http:
        cse_429_route = mock_http.get("https://www.googleapis.com/customsearch/v1").mock(
            return_value=httpx.Response(429, text="dailyLimitExceeded")
        )
        with pytest.raises(ExternalRateLimitError):
            await router_day2.search("q4", limit=5)
        assert cse_429_route.call_count == 1

    async with container.uow_factory() as uow:
        day2_used = await uow.config.get_counter("cse_quota:2026-12-09")
    assert day2_used == 2
