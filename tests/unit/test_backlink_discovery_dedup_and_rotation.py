"""Tests for pre-dedup candidate filtering, indexable www rotation, and zero-SERP-scraping safety."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from oas.container import ServiceContainer
from oas.domain.enums import BacklinkActionStatus, BacklinkFunnel
from oas.infra.search_providers import SearchResult


async def test_discover_funnel_advances_past_deduped_curated_seeds_and_never_scrapes_google(
    container: ServiceContainer,
) -> None:
    # First batch of 4 creates first 4 curated seeds with status='discovered'
    with patch.object(
        container.search_router,
        "search",
        new=AsyncMock(return_value=[]),
    ):
        r1 = await container.backlinks.discover_funnel(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            seed_topic="unit conversion",
            limit=4,
            discovery_source="auto",
        )
    assert r1["created"] == 4
    assert all(a["status"] == BacklinkActionStatus.DISCOVERED.value for a in r1["actions"])
    first_urls = {a["target_url"] for a in r1["actions"]}

    # Second batch of 4 must NOT re-slice the same first 4; must advance to seeds #5..#8 + search hits
    search_hit = SearchResult(
        url="https://directory.example.org/submit",
        title="Example Directory",
        snippet="Submit your utility tool",
        rank=1,
        provider="google_cse",
    )
    with (
        patch.object(
            container.search_router,
            "search",
            new=AsyncMock(return_value=[search_hit]),
        ),
        patch(
            "oas.services.backlink_funnel_service.resolve_and_validate_host",
            new=AsyncMock(return_value=[]),
        ),
        patch.object(
            container.browser_use,
            "discover_with_browser",
            new=AsyncMock(side_effect=AssertionError("Must never scrape Google SERPs in Chromium")),
        ),
    ):
        r2 = await container.backlinks.discover_funnel(
            funnel=BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            seed_topic="unit conversion",
            limit=4,
            discovery_source="auto",
        )

    assert r2["created"] == 4
    second_urls = {a["target_url"] for a in r2["actions"]}
    assert first_urls.isdisjoint(second_urls)
    assert "https://directory.example.org/submit" in second_urls


async def test_next_seed_context_rotates_and_filters_non_indexable_to_canonical_www(
    container: ServiceContainer,
) -> None:
    kit = await container.backlinks.get_brand_kit()
    # Non-indexable slug must fall back to canonical https://www.toolbox24.org
    with patch.object(
        container.catalog,
        "list_routes",
        new=AsyncMock(
            return_value={
                "items": [
                    {
                        "slug": "noindex-longtail",
                        "title": "Noindex Tool",
                        "is_indexable": False,
                    }
                ],
                "total": 1,
            }
        ),
    ):
        meta_noindex = await container.backlinks._resolve_tool_target("noindex-longtail", kit)
    assert meta_noindex["tool_slug"] == ""
    assert meta_noindex["tool_url"] == "https://www.toolbox24.org"

    # Indexable slug resolves to https://www.toolbox24.org/{slug}
    meta_ok = await container.backlinks._resolve_tool_target("avif-to-png", kit)
    assert meta_ok["tool_slug"] == "avif-to-png"
    assert meta_ok["tool_url"] == "https://www.toolbox24.org/avif-to-png"

    # Cursor advances across consecutive _next_seed_context calls
    t1, s1 = await container.backlinks._next_seed_context()
    t2, s2 = await container.backlinks._next_seed_context()
    assert (t1, s1) != (t2, s2)
