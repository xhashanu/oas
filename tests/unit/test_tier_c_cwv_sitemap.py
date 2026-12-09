"""Unit tests for Tier C: PSI v5/CrUX, SPA drift, redirect/hreflang, sitemap parity, and SQL guards."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from oas.db.engine import create_db_engine, create_session_factory
from oas.db.models import Base
from oas.db.uow import make_uow_factory
from oas.domain.errors import SSRFBlockedError
from oas.infra.http_safe import SafeHttpClient
from oas.infra.pagespeed_client import PageSpeedClient, parse_pagespeed_response
from oas.infra.politeness import DomainPolitenessLimiter
from oas.infra.seo_auditor import SeoAuditor
from oas.infra.site_adapters.git_updater import _validate_sql_text
from oas.infra.spa_renderer import SpaRenderer, SpaRenderResult
from oas.services.seo_audit_service import sql_quote_str


def test_pagespeed_crux_and_lab_parsing() -> None:
    crux_payload = {
        "loadingExperience": {
            "metrics": {
                "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 2100, "category": "FAST"},
                "INTERACTION_TO_NEXT_PAINT": {"percentile": 140, "category": "FAST"},
                "CUMULATIVE_LAYOUT_SHIFT_SCORE": {"percentile": 8, "category": "FAST"},
                "FIRST_CONTENTFUL_PAINT_MS": {"percentile": 1100, "category": "FAST"},
                "EXPERIMENTAL_TIME_TO_FIRST_BYTE": {"percentile": 320, "category": "FAST"},
            }
        },
        "lighthouseResult": {"categories": {"performance": {"score": 0.94}}},
    }
    res = parse_pagespeed_response(crux_payload, strategy="mobile")
    assert res.source == "crux_field"
    assert res.lcp_ms == 2100.0
    assert res.inp_ms == 140.0
    assert res.cls == 0.08
    assert res.performance_score == 94

    lab_payload = {
        "lighthouseResult": {
            "categories": {"performance": {"score": 0.62}},
            "audits": {
                "largest-contentful-paint": {"numericValue": 4300.5},
                "total-blocking-time": {"numericValue": 310.0},
                "cumulative-layout-shift": {"numericValue": 0.28},
            },
        }
    }
    lab_res = parse_pagespeed_response(lab_payload, strategy="mobile")
    assert lab_res.source == "psi_lab"
    assert lab_res.lcp_ms == 4300.5
    assert lab_res.inp_ms == 310.0
    assert lab_res.cls == 0.28
    assert lab_res.performance_score == 62


async def test_pagespeed_quota_cache_and_429_degradation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.pagespeed_client.resolve_and_validate_host", fake_resolve)
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'psi.db'}"
    engine = create_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    uow_factory = make_uow_factory(create_session_factory(engine))

    try:
        async with httpx.AsyncClient() as raw_http:
            psi = PageSpeedClient(
                enabled=True,
                daily_limit=5,
                uow_factory=uow_factory,
                http_client=raw_http,
            )
            with respx.mock(assert_all_called=True) as router:
                route = router.get("https://www.googleapis.com/pagespeedonline/v5/runPagespeed").mock(
                    return_value=httpx.Response(
                        200,
                        json={
                            "loadingExperience": {
                                "metrics": {
                                    "LARGEST_CONTENTFUL_PAINT_MS": {"percentile": 1800, "category": "FAST"}
                                }
                            },
                            "lighthouseResult": {"categories": {"performance": {"score": 0.91}}},
                        },
                    )
                )
                first = await psi.fetch_cwv("https://toolbox24.org/torque-converter")
                assert first.source == "crux_field"
                assert first.cached is False
                assert route.call_count == 1

                # Second call served from 24h DB cache without HTTP hit
                second = await psi.fetch_cwv("https://toolbox24.org/torque-converter")
                assert second.cached is True
                assert second.lcp_ms == 1800.0
                assert route.call_count == 1

            # 429 on another URL auto-exhausts quota cleanly without raising
            with respx.mock(assert_all_called=True) as router:
                router.get("https://www.googleapis.com/pagespeedonline/v5/runPagespeed").mock(
                    return_value=httpx.Response(429)
                )
                rate_limited = await psi.fetch_cwv("https://toolbox24.org/pressure-converter")
                assert rate_limited.source is None
                assert "429" in (rate_limited.error or "")

            status = await psi.get_quota_status()
            assert status["remaining"] == 0

            # SSRF check still raises
            with pytest.raises(SSRFBlockedError):
                await psi.fetch_cwv("file:///etc/passwd")
    finally:
        await engine.dispose()


async def test_spa_drift_cwv_redirect_chain_and_hreflang_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)

    class FakeSpaRenderer(SpaRenderer):
        @staticmethod
        def is_available() -> bool:
            return True

        async def render_url(self, url: str) -> SpaRenderResult:
            hydrated_html = """
            <html lang="en">
              <head>
                <title>Torque Converter - ToolBox24 Precision Utility</title>
                <meta name="description" content="Convert torque units accurately with ISO 80000 conversion formulas and tables." />
                <link rel="canonical" href="https://toolbox24.org/other-target" />
                <script type="application/ld+json">{"@context":"https://schema.org","@type":"WebApplication","name":"Torque"}</script>
              </head>
              <body><h1>Torque Converter</h1><p>Post-JS content loaded dynamically.</p></body>
            </html>
            """
            return SpaRenderResult(available=True, final_url=url, rendered_html=hydrated_html)

    class FakePsi(PageSpeedClient):
        async def fetch_cwv(self, url: str, **_kwargs: Any) -> Any:
            from oas.infra.pagespeed_client import CwvMetricsResult

            return CwvMetricsResult(
                lcp_ms=4200.0,
                inp_ms=260.0,
                cls=0.28,
                performance_score=55,
                source="crux_field",
            )

    ssr_html = """
    <html lang="en">
      <head>
        <title>Torque Converter - ToolBox24 Precision Utility</title>
        <meta name="description" content="Convert torque units accurately with ISO 80000 conversion formulas and tables." />
        <link rel="canonical" href="https://toolbox24.org/torque-converter" />
        <link rel="alternate" hreflang="en" href="https://toolbox24.org/torque-converter" />
        <link rel="alternate" hreflang="en" href="/es/torque-converter" />
        <link rel="alternate" hreflang="invalid_lang_code" href="https://toolbox24.org/bad" />
      </head>
      <body><h1>Torque Converter</h1><p>Fast online calculator.</p></body>
    </html>
    """
    async with httpx.AsyncClient() as raw_client:
        safe = SafeHttpClient(http_client=raw_client, resolve_host_override=True)
        auditor = SeoAuditor(
            http_client=safe,
            pagespeed_client=FakePsi(enabled=True),
            spa_renderer=FakeSpaRenderer(),
            politeness_limiter=DomainPolitenessLimiter(min_interval_seconds=0.0),
        )
        with respx.mock(assert_all_called=True) as router:
            router.get("https://toolbox24.org/old-torque").mock(
                return_value=httpx.Response(301, headers={"Location": "https://toolbox24.org/mid-torque"})
            )
            router.get("https://toolbox24.org/mid-torque").mock(
                return_value=httpx.Response(302, headers={"Location": "https://toolbox24.org/torque-converter"})
            )
            router.get("https://toolbox24.org/torque-converter").mock(
                return_value=httpx.Response(200, text=ssr_html)
            )
            router.get("https://toolbox24.org/robots.txt").mock(
                return_value=httpx.Response(200, text="User-agent: *\nAllow: /\n")
            )
            router.get("https://toolbox24.org/llms.txt").mock(
                return_value=httpx.Response(200, text="# ToolBox24\n")
            )

            res = await auditor.audit_url(
                "https://toolbox24.org/old-torque",
                check_spa=True,
                fetch_cwv=True,
            )

    rules = {i.rule_id for i in res.issues}
    assert "TECH_REDIRECT_CHAIN" in rules
    assert "TECH_HREFLANG_INVALID_CODE" in rules
    assert "TECH_HREFLANG_DUPLICATE" in rules
    assert "TECH_HREFLANG_RELATIVE_URL" in rules
    assert "TECH_HREFLANG_MISSING_XDEFAULT" in rules
    assert "TECH_SPA_CANONICAL_DRIFT" in rules
    assert "SCHEMA_SPA_ONLY_JSONLD" in rules
    assert "TECH_CWV_POOR_LCP" in rules
    assert "TECH_CWV_POOR_INP" in rules
    assert "TECH_CWV_POOR_CLS" in rules
    assert res.spa_hydration["canonical_drift"] is True
    assert res.cwv_metrics["source"] == "crux_field"


async def test_sitemap_parity_and_scale_safe_leak_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)

    sitemap_index = """<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://toolbox24.org/sitemap_top500.xml</loc></sitemap>
      <sitemap><loc>https://toolbox24.org/sitemap_retired.xml</loc></sitemap>
    </sitemapindex>
    """
    child_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://toolbox24.org/torque-converter</loc></url>
      <url><loc>https://toolbox24.org/leaked-longtail</loc></url>
      <url><loc>https://toolbox24.org/broken-tool</loc></url>
    </urlset>
    """
    async with httpx.AsyncClient() as raw_client:
        safe = SafeHttpClient(http_client=raw_client, resolve_host_override=True)
        auditor = SeoAuditor(
            http_client=safe,
            politeness_limiter=DomainPolitenessLimiter(min_interval_seconds=0.0),
        )

        async def _verify_leaks(slugs: list[str]) -> set[str]:
            return {s for s in slugs if s == "leaked-longtail"}

        with respx.mock(assert_all_called=True) as router:
            router.get("https://toolbox24.org/sitemap.xml").mock(
                return_value=httpx.Response(200, text=sitemap_index)
            )
            router.get("https://toolbox24.org/sitemap_top500.xml").mock(
                return_value=httpx.Response(200, text=child_xml)
            )
            router.get("https://toolbox24.org/sitemap_retired.xml").mock(
                return_value=httpx.Response(410, text="Gone")
            )
            router.get("https://toolbox24.org/pressure-converter").mock(
                return_value=httpx.Response(
                    200,
                    text="<html><head><link rel='canonical' href='https://toolbox24.org/pressure-converter'/></head></html>",
                )
            )
            router.get("https://toolbox24.org/torque-converter").mock(
                return_value=httpx.Response(
                    200,
                    text="<html><head><meta name='robots' content='noindex'/><link rel='canonical' href='https://toolbox24.org/torque-converter'/></head></html>",
                )
            )
            router.get("https://toolbox24.org/leaked-longtail").mock(
                return_value=httpx.Response(
                    200,
                    text="<html><head><link rel='canonical' href='https://toolbox24.org/other'/></head></html>",
                )
            )
            router.get("https://toolbox24.org/broken-tool").mock(
                return_value=httpx.Response(404, text="Not Found")
            )

            res = await auditor.audit_sitemap_parity(
                "https://toolbox24.org",
                expected_indexable_urls={
                    "https://toolbox24.org/torque-converter",
                    "https://toolbox24.org/pressure-converter",
                },
                verify_non_indexable_slugs=_verify_leaks,
                probe_limit=10,
            )

    rules = {i.rule_id for i in res.issues}
    assert res.audit_type == "sitemap_parity"
    assert "SITEMAP_CHILD_ERROR" in rules
    assert "SITEMAP_MISSING_INDEXABLE" in rules
    assert "SITEMAP_NON_INDEXABLE_LEAK" in rules
    assert "TECH_BULK_ACCIDENTAL_NOINDEX" in rules
    assert "TECH_SITEMAP_ERROR_URL" in rules
    assert "TECH_SITEMAP_NON_SELF_CANONICAL" in rules
    assert res.sitemap_parity["confirmed_non_indexable_leaks_sample"] == [
        "https://toolbox24.org/leaked-longtail"
    ]
    assert res.sitemap_parity["missing_from_sitemap_sample"] == [
        "https://toolbox24.org/pressure-converter"
    ]


def test_sql_quoting_and_git_updater_sql_validation() -> None:
    quoted = sql_quote_str("O'Brien \\ 100%\nLine2\x00")
    assert quoted == "'O''Brien \\\\ 100%\\nLine2'"

    safe_sql = (
        "-- Safe migration\n"
        "UPDATE `tools_registry` SET `is_indexable` = 1 WHERE `tool_slug` = 'torque-converter';\n"
        "INSERT INTO `tools_seo_content` (`tool_id`, `language`, `meta_description`, `updated_at`)\n"
        "SELECT r.`tool_id`, 'english', 'O''Brien torque calc', NOW() FROM `tools_registry` r\n"
        "WHERE r.`tool_slug` = 'torque-converter'\n"
        "ON DUPLICATE KEY UPDATE `meta_description` = VALUES(`meta_description`), `updated_at` = NOW();\n"
    )
    assert _validate_sql_text(safe_sql, "safe.sql") == []

    for bad_sql in (
        "DROP TABLE tools_registry;",
        "UPDATE tools_registry SET is_indexable = 1;",
        "SELECT LOAD_FILE('/etc/passwd');",
        "SELECT SLEEP(5);",
        "SELECT BENCHMARK(1000000, MD5('a'));",
        "SELECT 'unterminated;",
    ):
        assert len(_validate_sql_text(bad_sql, "bad.sql")) >= 1
