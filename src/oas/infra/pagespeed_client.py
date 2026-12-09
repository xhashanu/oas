"""Google PageSpeed Insights v5 & CrUX field telemetry client with daily quota & 24h caching."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

from oas.db.uow import UoWFactory
from oas.domain.errors import SSRFBlockedError
from oas.infra.http_safe import resolve_and_validate_host, validate_http_url
from oas.infra.search_providers import current_pacific_date_str
from oas.observability import get_logger

logger = get_logger(__name__)

PAGESPEED_V5_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


def _norm_url(url: str) -> str:
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((scheme, netloc, path, "", parsed.query, ""))


@dataclass
class CwvMetricsResult:
    """Normalized CrUX field or Lighthouse lab Core Web Vitals metrics."""

    lcp_ms: float | None = None
    inp_ms: float | None = None
    cls: float | None = None
    fcp_ms: float | None = None
    ttfb_ms: float | None = None
    performance_score: int | None = None
    source: str | None = None  # "crux_field" | "psi_lab" | None
    strategy: str = "mobile"
    ratings: dict[str, str] = field(default_factory=dict)
    cached: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "lcp_ms": self.lcp_ms,
            "inp_ms": self.inp_ms,
            "cls": self.cls,
            "fcp_ms": self.fcp_ms,
            "ttfb_ms": self.ttfb_ms,
            "performance_score": self.performance_score,
            "source": self.source,
            "strategy": self.strategy,
            "ratings": self.ratings,
            "cached": self.cached,
            "error": self.error,
        }


def parse_pagespeed_response(payload: dict[str, Any], *, strategy: str = "mobile") -> CwvMetricsResult:
    """Extract CrUX field metrics (preferred) and Lighthouse lab performance metrics."""
    lh = payload.get("lighthouseResult") or {}
    cats = lh.get("categories") or {}
    perf_raw = (cats.get("performance") or {}).get("score")
    perf_score = int(round(float(perf_raw) * 100)) if perf_raw is not None else None

    loading = payload.get("loadingExperience") or {}
    metrics = loading.get("metrics") or {}
    origin_loading = payload.get("originLoadingExperience") or {}
    if not metrics and origin_loading.get("metrics"):
        metrics = origin_loading.get("metrics") or {}

    if isinstance(metrics, dict) and metrics:
        lcp_entry = metrics.get("LARGEST_CONTENTFUL_PAINT_MS") or {}
        inp_entry = metrics.get("INTERACTION_TO_NEXT_PAINT") or {}
        cls_entry = metrics.get("CUMULATIVE_LAYOUT_SHIFT_SCORE") or {}
        fcp_entry = metrics.get("FIRST_CONTENTFUL_PAINT_MS") or {}
        ttfb_entry = metrics.get("EXPERIMENTAL_TIME_TO_FIRST_BYTE") or {}

        cls_raw = cls_entry.get("percentile")
        cls_val = round(float(cls_raw) / 100.0, 3) if cls_raw is not None else None
        ratings: dict[str, str] = {}
        for key, entry in (
            ("lcp", lcp_entry),
            ("inp", inp_entry),
            ("cls", cls_entry),
            ("fcp", fcp_entry),
            ("ttfb", ttfb_entry),
        ):
            cat = entry.get("category")
            if isinstance(cat, str) and cat:
                ratings[key] = cat

        lcp_val = float(lcp_entry["percentile"]) if lcp_entry.get("percentile") is not None else None
        inp_val = float(inp_entry["percentile"]) if inp_entry.get("percentile") is not None else None
        fcp_val = float(fcp_entry["percentile"]) if fcp_entry.get("percentile") is not None else None
        ttfb_val = float(ttfb_entry["percentile"]) if ttfb_entry.get("percentile") is not None else None
        if lcp_val is not None or inp_val is not None or cls_val is not None:
            return CwvMetricsResult(
                lcp_ms=lcp_val,
                inp_ms=inp_val,
                cls=cls_val,
                fcp_ms=fcp_val,
                ttfb_ms=ttfb_val,
                performance_score=perf_score,
                source="crux_field",
                strategy=strategy,
                ratings=ratings,
            )

    # Fallback to Lighthouse lab audits
    audits = lh.get("audits") or {}
    lcp_lab = (audits.get("largest-contentful-paint") or {}).get("numericValue")
    inp_lab = (audits.get("interaction-to-next-paint") or audits.get("total-blocking-time") or {}).get("numericValue")
    cls_lab = (audits.get("cumulative-layout-shift") or {}).get("numericValue")
    fcp_lab = (audits.get("first-contentful-paint") or {}).get("numericValue")
    ttfb_lab = (audits.get("server-response-time") or {}).get("numericValue")

    if any(v is not None for v in (lcp_lab, inp_lab, cls_lab, perf_score)):
        return CwvMetricsResult(
            lcp_ms=round(float(lcp_lab), 1) if lcp_lab is not None else None,
            inp_ms=round(float(inp_lab), 1) if inp_lab is not None else None,
            cls=round(float(cls_lab), 3) if cls_lab is not None else None,
            fcp_ms=round(float(fcp_lab), 1) if fcp_lab is not None else None,
            ttfb_ms=round(float(ttfb_lab), 1) if ttfb_lab is not None else None,
            performance_score=perf_score,
            source="psi_lab",
            strategy=strategy,
        )

    return CwvMetricsResult(source=None, strategy=strategy, error="No CrUX or Lighthouse metrics returned")


class PageSpeedClient:
    """Quota-gated, DB-cached Google PageSpeed Insights v5 / CrUX client."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        enabled: bool = True,
        daily_limit: int = 100,
        strategy: str = "mobile",
        uow_factory: UoWFactory | None = None,
        http_client: httpx.AsyncClient | None = None,
        cache_ttl_hours: int = 24,
    ) -> None:
        self._api_key = api_key
        self._enabled = enabled
        self._daily_limit = max(1, daily_limit)
        self._strategy = strategy if strategy in {"mobile", "desktop"} else "mobile"
        self._uow_factory = uow_factory
        self._http = http_client
        self._cache_ttl_seconds = max(3600, int(cache_ttl_hours) * 3600)

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def get_quota_status(self) -> dict[str, Any]:
        day_pt = current_pacific_date_str()
        used = 0
        if self._uow_factory is not None:
            async with self._uow_factory() as uow:
                used = await uow.config.get_counter(f"pagespeed_v5_quota:{day_pt}")
        return {
            "enabled": self._enabled,
            "has_api_key": bool(self._api_key),
            "date_pt": day_pt,
            "used": used,
            "daily_limit": self._daily_limit,
            "remaining": max(0, self._daily_limit - used),
        }

    async def fetch_cwv(
        self,
        url: str,
        *,
        strategy: str | None = None,
        bypass_cache: bool = False,
    ) -> CwvMetricsResult:
        """Fetch CrUX/PSI v5 CWV metrics safely; degrades gracefully on quota/429/errors."""
        eff_strategy = strategy if strategy in {"mobile", "desktop"} else self._strategy
        if not self._enabled:
            return CwvMetricsResult(source=None, strategy=eff_strategy, error="PageSpeed disabled")

        try:
            _, host, port = validate_http_url(url)
            await resolve_and_validate_host(host, port)
        except SSRFBlockedError:
            raise
        except Exception as exc:
            return CwvMetricsResult(source=None, strategy=eff_strategy, error=str(exc))

        norm_target = _norm_url(url)
        cache_key = f"psi:{eff_strategy}:{norm_target}"

        if self._uow_factory is not None and not bypass_cache:
            async with self._uow_factory() as uow:
                cached = await uow.api_cache.get(cache_key)
            if isinstance(cached, dict):
                res = CwvMetricsResult(
                    lcp_ms=cached.get("lcp_ms"),
                    inp_ms=cached.get("inp_ms"),
                    cls=cached.get("cls"),
                    fcp_ms=cached.get("fcp_ms"),
                    ttfb_ms=cached.get("ttfb_ms"),
                    performance_score=cached.get("performance_score"),
                    source=cached.get("source"),
                    strategy=str(cached.get("strategy") or eff_strategy),
                    ratings=dict(cached.get("ratings") or {}),
                    cached=True,
                    error=cached.get("error"),
                )
                return res

        day_pt = current_pacific_date_str()
        if self._uow_factory is not None:
            async with self._uow_factory() as uow:
                allowed, _used = await uow.config.consume_daily_quota(
                    "pagespeed_v5", day_pt, limit=self._daily_limit, actor_id="system:pagespeed"
                )
            if not allowed:
                return CwvMetricsResult(
                    source=None,
                    strategy=eff_strategy,
                    error=f"PageSpeed v5 daily quota exhausted ({self._daily_limit}/day PT)",
                )

        params: list[tuple[str, str | int | float | bool | None]] = [
            ("url", norm_target),
            ("strategy", eff_strategy),
            ("category", "performance"),
        ]
        if self._api_key:
            params.append(("key", self._api_key))

        client = self._http or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=8.0))
        close_after = self._http is None
        try:
            resp = await client.get(PAGESPEED_V5_ENDPOINT, params=params)
            if resp.status_code == 429:
                if self._uow_factory is not None:
                    async with self._uow_factory() as uow:
                        await uow.config.force_exhaust_quota(
                            f"pagespeed_v5_quota:{day_pt}",
                            limit=self._daily_limit,
                            actor_id="system:pagespeed_429",
                        )
                logger.warning("pagespeed_rate_limited", url=norm_target)
                return CwvMetricsResult(
                    source=None,
                    strategy=eff_strategy,
                    error="PageSpeed v5 HTTP 429 rate-limited",
                )
            if resp.status_code >= 400:
                return CwvMetricsResult(
                    source=None,
                    strategy=eff_strategy,
                    error=f"PageSpeed v5 HTTP {resp.status_code}",
                )
            payload = resp.json()
            result = parse_pagespeed_response(payload, strategy=eff_strategy)
            if self._uow_factory is not None and result.source is not None:
                async with self._uow_factory() as uow:
                    await uow.api_cache.set(
                        cache_key,
                        namespace="pagespeed_v5",
                        payload=result.to_dict(),
                        ttl_seconds=self._cache_ttl_seconds,
                    )
            return result
        except Exception as exc:
            logger.warning("pagespeed_fetch_failed", url=norm_target, error=str(exc))
            return CwvMetricsResult(
                source=None,
                strategy=eff_strategy,
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            if close_after:
                await client.aclose()
