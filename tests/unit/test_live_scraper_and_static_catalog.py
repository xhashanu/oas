"""Unit tests for live toolbox24.org catalog scraper and scaled StaticJsonCatalogAdapter."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import respx

from oas.infra.site_adapters.live_scraper import (
    parse_converter_bundle_js,
    scrape_live_catalog,
    write_catalog_json,
)
from oas.infra.site_adapters.static_catalog import StaticJsonCatalogAdapter


def test_parse_converter_bundle_js_ignores_trailing_engine_bootstrap() -> None:
    bundle_js = (
        'window.__TB24_CAT__=window.__TB24_CAT__||{};'
        'window.__TB24_CAT__["weight"]={"cleanCatName":"Weight","allPairsActive":false,'
        '"unitsData":{"kilogram":{"name":"Kilogram","symbol":"kg","factor":1}},'
        '"activePairs":{"kg":{"lbs":true,"gram":true}}};'
        'if(window.ConverterEngine&&typeof window.ConverterEngine.attemptInit==="function")'
        '{window.ConverterEngine.attemptInit("weight");}'
    )
    parsed = parse_converter_bundle_js(bundle_js)
    assert parsed["cleanCatName"] == "Weight"
    assert parsed["activePairs"]["kg"]["lbs"] is True


async def test_scrape_live_catalog_combines_sitemaps_bundles_and_currency(
    tmp_path: Path,
) -> None:
    sitemap_index = """<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://toolbox24.org/sitemap_main.xml</loc></sitemap>
      <sitemap><loc>https://toolbox24.org/sitemap_converters_top500.xml</loc></sitemap>
    </sitemapindex>"""

    sitemap_main = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://toolbox24.org/</loc></url>
      <url><loc>https://toolbox24.org/weight</loc></url>
    </urlset>"""

    sitemap_top = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://toolbox24.org/kg-to-lbs</loc></url>
    </urlset>"""

    ai_catalog = {
        "name": "ToolBox24",
        "scientific_disciplines": {
            "mechanics-metrology": {
                "name": "Mechanics & Metrology",
                "slug": "mechanics-metrology",
                "hub_url": "https://toolbox24.org/discipline/mechanics-metrology",
                "faculty": "Faculty of Mechanics",
                "iso_standard": "ISO 80000-3",
            }
        },
        "standalone_suites": {
            "checker": {
                "name": "Checker Tools",
                "slug": "checker",
                "hub_url": "https://toolbox24.org/checker",
                "tools": [
                    {"slug": "dns-lookup", "url": "https://toolbox24.org/dns-lookup"},
                ],
            }
        },
        "categories": {
            "weight": {
                "name": "Weight",
                "slug": "weight",
                "hub_url": "https://toolbox24.org/weight",
                "discipline": "mechanics-metrology",
                "si_unit": "kilogram",
                "si_symbol": "kg",
            },
            "torque": {
                "name": "Torque",
                "slug": "torque",
                "hub_url": "https://toolbox24.org/torque",
                "discipline": "mechanics-metrology",
                "si_unit": "newton meter",
                "si_symbol": "N·m",
            },
            "currency": {
                "name": "Currency",
                "slug": "currency",
                "hub_url": "https://toolbox24.org/currency",
                "discipline": "computing-information",
                "units": {
                    "usd": {"name": "US Dollar", "symbol": "$"},
                    "eur": {"name": "Euro", "symbol": "EUR"},
                    "inr": {"name": "Indian Rupee", "symbol": "INR"},
                },
            },
        },
    }

    weight_js = (
        'window.__TB24_CAT__=window.__TB24_CAT__||{};'
        'window.__TB24_CAT__["weight"]={"cleanCatName":"Weight","allPairsActive":false,'
        '"unitsData":{"kilogram":{"name":"Kilogram","symbol":"kg"},'
        '"pound":{"name":"Pound","symbol":"lbs"}},'
        '"activePairs":{"kg":{"lbs":true},"kilogram":{"pound":true}}};'
    )
    torque_js = (
        'window.__TB24_CAT__=window.__TB24_CAT__||{};'
        'window.__TB24_CAT__["torque"]={"cleanCatName":"Torque","allPairsActive":true,'
        '"unitsData":{"newton_meter":{"name":"Newton-meter","symbol":"N·m"},'
        '"foot_pound":{"name":"Foot-pound","symbol":"ft·lb"}},'
        '"activePairs":null};'
    )

    with respx.mock(assert_all_called=False) as mock_http:
        mock_http.get("https://toolbox24.org/sitemap.xml").mock(
            return_value=httpx.Response(200, text=sitemap_index)
        )
        mock_http.get("https://toolbox24.org/sitemap_main.xml").mock(
            return_value=httpx.Response(200, text=sitemap_main)
        )
        mock_http.get("https://toolbox24.org/sitemap_converters_top500.xml").mock(
            return_value=httpx.Response(200, text=sitemap_top)
        )
        mock_http.get("https://toolbox24.org/ai-catalog.json").mock(
            return_value=httpx.Response(200, json=ai_catalog)
        )
        mock_http.get("https://toolbox24.org/uploads/cache/converters/weight.js").mock(
            return_value=httpx.Response(200, text=weight_js)
        )
        mock_http.get("https://toolbox24.org/uploads/cache/converters/torque.js").mock(
            return_value=httpx.Response(200, text=torque_js)
        )
        mock_http.get("https://toolbox24.org/uploads/cache/converters/currency.js").mock(
            return_value=httpx.Response(404, text="Not Found")
        )

        payload = await scrape_live_catalog(
            "https://toolbox24.org",
            include_currency_pairs=True,
            resolve_host_override=True,
        )
        out_path = write_catalog_json(payload, tmp_path / "toolbox24_catalog.json")
        assert out_path.exists()

        no_cur = await scrape_live_catalog(
            "https://toolbox24.org",
            include_currency_pairs=False,
            resolve_host_override=True,
        )

    assert payload["stats"]["indexable_routes"] == 3
    assert payload["stats"]["currency_pairs"] == 6  # 3 * 2 ordered currency pairs
    assert payload["stats"]["physical_converter_pairs"] == 4  # 2 weight + 2 torque
    assert payload["stats"]["missing_bundles"] == ["currency"]
    assert no_cur["stats"]["currency_pairs"] == 0

    adapter = StaticJsonCatalogAdapter(base_url="https://toolbox24.org", json_path=out_path)
    indexable = await adapter.list_indexable_urls()
    assert indexable == {
        "https://toolbox24.org/",
        "https://toolbox24.org/weight",
        "https://toolbox24.org/kg-to-lbs",
    }
    stats = await adapter.get_crawl_budget_stats()
    assert stats["source"] == "live_json_catalog"
    assert stats["indexable_routes"] == 3
    assert stats["total_routes"] == payload["stats"]["total_routes"]

    matches = await adapter.search(
        anchor_text="newton meter to foot pound converter",
        page_section="Physics",
        broken_url=None,
        limit=3,
    )
    assert matches
    assert matches[0].slug == "newton-meter-to-foot-pound"
    assert matches[0].score >= 0.1


async def test_static_catalog_large_index_pruning_indexable_tiebreak_and_legacy_list(
    tmp_path: Path,
) -> None:
    # Build >200 synthetic docs with ubiquitous "to" & "converter" tokens to exercise bisect path
    items: list[dict[str, object]] = [
        {
            "slug": f"unit-{i}-to-unit-{i + 1}",
            "title": f"Unit {i} to Unit {i + 1} Converter",
            "route_type": "converter_pair",
            "category": "generic",
            "is_indexable": False,
            "tags": ["generic", "converter"],
        }
        for i in range(250)
    ]
    items.extend(
        [
            {
                "slug": "",
                "title": "ToolBox24 Home",
                "route_type": "main",
                "is_indexable": True,
            },
            {
                "slug": "kilogram-to-pound",
                "title": "Kilogram to Pound Converter",
                "route_type": "converter_pair",
                "category": "weight",
                "is_indexable": False,
                "tags": ["weight", "kilogram", "pound"],
            },
            {
                "slug": "kg-to-lbs",
                "title": "Kilogram to Pound Converter",
                "route_type": "converter_pair",
                "category": "weight",
                "is_indexable": True,
                "tags": ["weight", "kilogram", "pound"],
            },
        ]
    )

    structured_path = tmp_path / "structured.json"
    structured_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "scraped_at": "2026-12-09T14:00:00+00:00",
                "items": items,
            }
        ),
        encoding="utf-8",
    )

    adapter = StaticJsonCatalogAdapter(base_url="https://toolbox24.org", json_path=structured_path)
    stats = await adapter.get_crawl_budget_stats()
    assert stats["total_routes"] == 253
    assert stats["indexable_routes"] == 2
    assert stats["indexable_pct"] == 0.79
    assert stats["scraped_at"] == "2026-12-09T14:00:00+00:00"

    ping = await adapter.ping()
    assert ping["status"] == "json_catalog"
    assert ping["indexable_routes"] == 2

    indexable_urls = await adapter.list_indexable_urls()
    assert indexable_urls == {
        "https://toolbox24.org/",
        "https://toolbox24.org/kg-to-lbs",
    }

    matches = await adapter.search(
        anchor_text="kilogram to pound converter",
        page_section="Resources",
        broken_url=None,
        limit=2,
    )
    assert len(matches) == 2
    # Canonical indexable route wins tie over non-indexable synonym
    assert matches[0].slug == "kg-to-lbs"
    assert matches[0].score >= 0.1

    # Legacy plain JSON array remains backward compatible (defaults is_indexable=True)
    legacy_path = tmp_path / "legacy.json"
    legacy_path.write_text(
        json.dumps([{"slug": "torque-converter", "title": "Torque Converter", "tags": ["torque"]}]),
        encoding="utf-8",
    )
    legacy_adapter = StaticJsonCatalogAdapter(base_url="https://toolbox24.org", json_path=legacy_path)
    assert await legacy_adapter.list_indexable_urls() == {"https://toolbox24.org/torque-converter"}
    legacy_stats = await legacy_adapter.get_crawl_budget_stats()
    assert legacy_stats["indexable_routes"] == 1
