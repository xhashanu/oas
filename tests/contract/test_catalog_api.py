"""Contract tests for /api/v1/catalog REST endpoints, pagination, BM25 preview, sync, and RBAC."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from oas.config import Settings
from oas.container import ServiceContainer
from oas.infra.site_adapters.static_catalog import StaticJsonCatalogAdapter
from oas.transport.api.app import create_app


async def test_catalog_rest_endpoints_pagination_match_and_sync(
    container: ServiceContainer,
    migrated_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog_file = tmp_path / "catalog.json"
    catalog_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "scraped_at": "2026-12-09T14:00:00+00:00",
                "stats": {
                    "physical_converter_pairs": 2,
                    "currency_pairs": 1,
                    "standalone_tools": 1,
                    "categories": 2,
                    "disciplines": 1,
                    "sitemaps": {"sitemap_main.xml": 1, "sitemap_converters_top500.xml": 1},
                },
                "items": [
                    {
                        "slug": "",
                        "title": "ToolBox24 Home",
                        "route_type": "main",
                        "is_indexable": True,
                    },
                    {
                        "slug": "kg-to-lbs",
                        "title": "Kilogram to Lbs Converter",
                        "route_type": "converter_pair",
                        "category": "weight",
                        "is_indexable": True,
                        "tags": ["weight", "kilogram", "pound", "kg", "lbs"],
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
                        "slug": "usd-to-eur",
                        "title": "US Dollar to Euro Converter",
                        "route_type": "converter_pair",
                        "category": "currency",
                        "is_indexable": False,
                        "tags": ["currency", "usd", "eur"],
                    },
                    {
                        "slug": "dns-lookup",
                        "title": "DNS Lookup",
                        "route_type": "standalone_tool",
                        "category": "checker",
                        "is_indexable": True,
                        "tags": ["checker", "dns", "lookup"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    # Wire file-backed StaticJsonCatalogAdapter into container
    migrated_settings.catalog_json_path = catalog_file
    file_catalog = StaticJsonCatalogAdapter(
        base_url=migrated_settings.site_base_url,
        json_path=catalog_file,
    )
    container.catalog = file_catalog

    app = create_app(migrated_settings, container=container)
    agent_headers = {"Authorization": f"Bearer {migrated_settings.agent_key.get_secret_value()}"}
    dash_headers = {"Authorization": f"Bearer {migrated_settings.dashboard_key.get_secret_value()}"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://oas.example.org",
    ) as client:
        # RBAC: Hermes agent key lacks dashboard:read / dashboard:write
        assert (await client.get("/api/v1/catalog/summary", headers=agent_headers)).status_code == 403
        assert (await client.get("/api/v1/catalog/routes", headers=agent_headers)).status_code == 403
        assert (
            await client.post(
                "/api/v1/catalog/match",
                headers=agent_headers,
                json={"anchor_text": "kg to lbs"},
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/catalog/sync",
                headers=agent_headers,
                json={"include_currency_pairs": True},
            )
        ).status_code == 403

        # Summary & facets
        sum_resp = await client.get("/api/v1/catalog/summary", headers=dash_headers)
        assert sum_resp.status_code == 200
        sum_data = sum_resp.json()
        assert sum_data["stats"]["total_routes"] == 5
        assert sum_data["stats"]["indexable_routes"] == 3
        assert sum_data["stats"]["source"] == "live_json_catalog"
        assert sum_data["scrape_stats"]["sitemaps"]["sitemap_converters_top500.xml"] == 1
        assert {f["value"] for f in sum_data["facets"]["categories"]} >= {"weight", "currency", "checker"}

        # Filtered & paginated routes
        idx_resp = await client.get(
            "/api/v1/catalog/routes",
            headers=dash_headers,
            params={"is_indexable": "true", "limit": 2, "offset": 0},
        )
        assert idx_resp.status_code == 200
        idx_data = idx_resp.json()
        assert idx_data["total"] == 3
        assert len(idx_data["items"]) == 2
        assert all(item["is_indexable"] is True for item in idx_data["items"])

        weight_resp = await client.get(
            "/api/v1/catalog/routes",
            headers=dash_headers,
            params={"category": "weight", "q": "lbs"},
        )
        assert weight_resp.status_code == 200
        assert [it["slug"] for it in weight_resp.json()["items"]] == ["kg-to-lbs"]

        # Interactive BM25 match preview
        match_resp = await client.post(
            "/api/v1/catalog/match",
            headers=dash_headers,
            json={"anchor_text": "kg to lbs weight converter", "page_section": "Weight", "limit": 3},
        )
        assert match_resp.status_code == 200
        match_data = match_resp.json()
        assert match_data["matches"]
        assert match_data["matches"][0]["slug"] == "kg-to-lbs"
        assert match_data["matches"][0]["passes_threshold"] is True

        # Live sync endpoint refreshes and hot-reloads adapter
        async def fake_resolve(_host: str, _port: int) -> str:
            return "93.184.216.34"

        monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)
        sitemap_urlset = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            "<url><loc>https://toolbox24.org/area</loc></url>"
            "</urlset>"
        )
        ai_catalog = {
            "name": "ToolBox24",
            "scientific_disciplines": {},
            "standalone_suites": {},
            "categories": {
                "area": {
                    "name": "Area",
                    "slug": "area",
                    "hub_url": "https://toolbox24.org/area",
                    "discipline": "mechanics-metrology",
                }
            },
        }
        area_js = (
            'window.__TB24_CAT__["area"]={"cleanCatName":"Area","allPairsActive":true,'
            '"unitsData":{"square_meter":{"name":"Square Meter","symbol":"m2"},'
            '"acre":{"name":"Acre","symbol":"ac"}},"activePairs":null};'
        )
        with respx.mock(assert_all_called=True) as mock_http:
            mock_http.get("https://93.184.216.34/sitemap.xml").mock(
                return_value=httpx.Response(200, text=sitemap_urlset)
            )
            mock_http.get("https://93.184.216.34/ai-catalog.json").mock(
                return_value=httpx.Response(200, json=ai_catalog)
            )
            mock_http.get("https://93.184.216.34/uploads/cache/converters/area.js").mock(
                return_value=httpx.Response(200, text=area_js)
            )
            sync_resp = await client.post(
                "/api/v1/catalog/sync",
                headers=dash_headers,
                json={"include_currency_pairs": True},
            )
        assert sync_resp.status_code == 200
        sync_data = sync_resp.json()
        assert sync_data["synced"] is True
        assert sync_data["summary"]["stats"]["total_routes"] == 3  # area + 2 pairs
        assert sync_data["summary"]["stats"]["indexable_routes"] == 1
        assert await container.catalog.list_indexable_urls() == {"https://toolbox24.org/area"}
