"""Pluggable SEO Intelligence Provider (NullSeoIntelProvider default + quota-capped DataForSeoProvider)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import httpx

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.domain.errors import ExternalRateLimitError
from oas.infra.search_providers import current_pacific_date_str


@dataclass(frozen=True)
class KeywordMetric:
    """Normalized keyword volume and CPC/competition metrics."""

    keyword: str
    search_volume: int | None
    cpc: float | None
    competition: float | None
    keyword_difficulty: float | None
    provider: str


@dataclass(frozen=True)
class SerpEntry:
    """Normalized organic SERP competitor result."""

    rank: int
    url: str
    domain: str
    title: str
    description: str
    provider: str


@dataclass(frozen=True)
class BacklinkSummary:
    """Normalized domain backlink authority summary."""

    domain: str
    rank: int | None
    backlinks: int
    referring_domains: int
    broken_backlinks: int
    provider: str


@dataclass(frozen=True)
class BacklinkPage:
    """Normalized referring backlink page from DataForSEO backlinks API."""

    url_from: str
    domain_from: str
    url_to: str
    anchor: str
    page_from_title: str
    is_broken: bool
    dofollow: bool
    provider: str


class SeoIntelProvider(Protocol):
    """Pluggable interface for external SEO keyword, SERP, and backlink intelligence."""

    provider_name: str

    def is_configured(self) -> bool:
        ...

    async def fetch_keyword_metrics(
        self,
        keywords: list[str],
        location_code: int = 2840,
        *,
        bypass_cache: bool = False,
    ) -> list[KeywordMetric]:
        ...

    async def fetch_serp_competitors(
        self,
        keyword: str,
        limit: int = 10,
        location_code: int = 2840,
        *,
        bypass_cache: bool = False,
    ) -> list[SerpEntry]:
        ...

    async def fetch_backlink_summary(
        self, domain: str, *, bypass_cache: bool = False
    ) -> BacklinkSummary | None:
        ...

    async def fetch_backlink_pages(
        self, target_domain: str, limit: int = 20, *, bypass_cache: bool = False
    ) -> list[BacklinkPage]:
        ...


class NullSeoIntelProvider:
    """Default zero-network provider when DataForSEO credentials are unset."""

    provider_name = "null"

    def is_configured(self) -> bool:
        return False

    async def fetch_keyword_metrics(
        self,
        keywords: list[str],
        location_code: int = 2840,
        *,
        bypass_cache: bool = False,
    ) -> list[KeywordMetric]:
        _ = (keywords, location_code, bypass_cache)
        return []

    async def fetch_serp_competitors(
        self,
        keyword: str,
        limit: int = 10,
        location_code: int = 2840,
        *,
        bypass_cache: bool = False,
    ) -> list[SerpEntry]:
        _ = (keyword, limit, location_code, bypass_cache)
        return []

    async def fetch_backlink_summary(
        self, domain: str, *, bypass_cache: bool = False
    ) -> BacklinkSummary | None:
        _ = (domain, bypass_cache)
        return None

    async def fetch_backlink_pages(
        self, target_domain: str, limit: int = 20, *, bypass_cache: bool = False
    ) -> list[BacklinkPage]:
        _ = (target_domain, limit, bypass_cache)
        return []


class DataForSeoProvider:
    """Quota-capped DataForSEO v3 adapter activated via OAS_DATAFORSEO_LOGIN/PASSWORD."""

    provider_name = "dataforseo"
    API_BASE = "https://api.dataforseo.com/v3"

    def __init__(
        self,
        *,
        login: str,
        password: str,
        uow_factory: UoWFactory | None = None,
        daily_limit: int = 50,
        http_client: httpx.AsyncClient | None = None,
        date_fn: Callable[[], str] = current_pacific_date_str,
        cache_ttl_seconds: int = 86400,
    ) -> None:
        self._login = login
        self._password = password
        self._uow_factory = uow_factory
        self._daily_limit = daily_limit
        self._http = http_client
        self._date_fn = date_fn
        self._cache_ttl_seconds = cache_ttl_seconds

    @staticmethod
    def _cache_key(op: str, key_payload: object) -> str:
        raw = json.dumps(key_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return f"seo_intel:{op}:{hashlib.sha256(raw).hexdigest()}"

    def is_configured(self) -> bool:
        return bool(self._login and self._password)

    async def _consume_budget(self) -> None:
        if self._uow_factory is None:
            return
        day_str = self._date_fn()
        async with self._uow_factory() as uow:
            allowed, used = await uow.config.consume_daily_quota(
                "dataforseo",
                day_str,
                limit=self._daily_limit,
                amount=1,
                actor_id="system:dataforseo",
            )
        if not allowed:
            raise ExternalRateLimitError(
                f"DataForSEO daily request ceiling reached ({used}/{self._daily_limit} for {day_str} PT)",
                retry_after_seconds=3600,
            )

    async def _post(
        self,
        path: str,
        payload: list[dict[str, object]],
        *,
        cache_key: str | None = None,
        bypass_cache: bool = False,
    ) -> dict[str, object]:
        if (
            self._uow_factory is not None
            and cache_key
            and not bypass_cache
            and self._cache_ttl_seconds > 0
        ):
            async with self._uow_factory() as uow:
                cached = await uow.api_cache.get(cache_key)
            if isinstance(cached, dict):
                return dict(cached)

        await self._consume_budget()
        client = self._http or httpx.AsyncClient(timeout=25.0)
        close_after = self._http is None
        try:
            resp = await client.post(
                f"{self.API_BASE}{path}",
                auth=(self._login, self._password),
                json=payload,
            )
            if resp.status_code == 429:
                raise ExternalRateLimitError("DataForSEO rate limited (429)", retry_after_seconds=600)
            resp.raise_for_status()
            data = dict(resp.json())
        finally:
            if close_after:
                await client.aclose()

        if self._uow_factory is not None and cache_key and self._cache_ttl_seconds > 0:
            async with self._uow_factory() as uow:
                await uow.api_cache.set(
                    cache_key,
                    namespace="seo_intel",
                    payload=data,
                    ttl_seconds=self._cache_ttl_seconds,
                )
        return data

    async def fetch_keyword_metrics(
        self,
        keywords: list[str],
        location_code: int = 2840,
        *,
        bypass_cache: bool = False,
    ) -> list[KeywordMetric]:
        cleaned = [k.strip() for k in keywords if k.strip()][:100]
        if not cleaned:
            return []
        cache_key = self._cache_key(
            "keywords",
            {"keywords": sorted(k.lower() for k in cleaned), "location": location_code},
        )
        data = await self._post(
            "/keywords_data/google_ads/search_volume/live",
            [{"keywords": cleaned, "location_code": location_code, "language_code": "en"}],
            cache_key=cache_key,
            bypass_cache=bypass_cache,
        )
        out: list[KeywordMetric] = []
        tasks = data.get("tasks")
        if not isinstance(tasks, list):
            return out
        for task in tasks:
            if not isinstance(task, dict):
                continue
            for item in task.get("result") or []:
                if not isinstance(item, dict):
                    continue
                out.append(
                    KeywordMetric(
                        keyword=str(item.get("keyword") or ""),
                        search_volume=(
                            int(item["search_volume"])
                            if item.get("search_volume") is not None
                            else None
                        ),
                        cpc=float(item["cpc"]) if item.get("cpc") is not None else None,
                        competition=(
                            float(item["competition_index"])
                            if item.get("competition_index") is not None
                            else None
                        ),
                        keyword_difficulty=(
                            float(item["keyword_difficulty"])
                            if item.get("keyword_difficulty") is not None
                            else None
                        ),
                        provider=self.provider_name,
                    )
                )
        return out

    async def fetch_serp_competitors(
        self,
        keyword: str,
        limit: int = 10,
        location_code: int = 2840,
        *,
        bypass_cache: bool = False,
    ) -> list[SerpEntry]:
        clean_kw = keyword.strip()
        cache_key = self._cache_key(
            "serp",
            {"keyword": clean_kw.lower(), "limit": limit, "location": location_code},
        )
        data = await self._post(
            "/serp/google/organic/live/advanced",
            [
                {
                    "keyword": clean_kw,
                    "location_code": location_code,
                    "language_code": "en",
                    "depth": max(1, min(limit, 100)),
                }
            ],
            cache_key=cache_key,
            bypass_cache=bypass_cache,
        )
        out: list[SerpEntry] = []
        tasks = data.get("tasks")
        if not isinstance(tasks, list):
            return out
        for task in tasks:
            if not isinstance(task, dict):
                continue
            for res in task.get("result") or []:
                if not isinstance(res, dict):
                    continue
                for item in res.get("items") or []:
                    if not isinstance(item, dict) or item.get("type") != "organic":
                        continue
                    url = str(item.get("url") or "")
                    if not url:
                        continue
                    out.append(
                        SerpEntry(
                            rank=int(item.get("rank_absolute") or item.get("rank_group") or len(out) + 1),
                            url=url,
                            domain=str(item.get("domain") or ""),
                            title=str(item.get("title") or ""),
                            description=str(item.get("description") or ""),
                            provider=self.provider_name,
                        )
                    )
                    if len(out) >= limit:
                        return out
        return out

    async def fetch_backlink_summary(
        self, domain: str, *, bypass_cache: bool = False
    ) -> BacklinkSummary | None:
        clean_dom = domain.strip().lower()
        cache_key = self._cache_key("backlinks", {"domain": clean_dom})
        data = await self._post(
            "/backlinks/summary/live",
            [{"target": clean_dom, "internal_list_limit": 1}],
            cache_key=cache_key,
            bypass_cache=bypass_cache,
        )
        tasks = data.get("tasks")
        if not isinstance(tasks, list):
            return None
        for task in tasks:
            if not isinstance(task, dict):
                continue
            for item in task.get("result") or []:
                if not isinstance(item, dict):
                    continue
                return BacklinkSummary(
                    domain=str(item.get("target") or domain),
                    rank=int(item["rank"]) if item.get("rank") is not None else None,
                    backlinks=int(item.get("backlinks") or 0),
                    referring_domains=int(item.get("referring_domains") or 0),
                    broken_backlinks=int(item.get("broken_backlinks") or 0),
                    provider=self.provider_name,
                )
        return None

    async def fetch_backlink_pages(
        self, target_domain: str, limit: int = 20, *, bypass_cache: bool = False
    ) -> list[BacklinkPage]:
        clean_dom = target_domain.strip().lower().removeprefix("www.")
        if not clean_dom:
            return []
        capped = max(1, min(limit, 100))
        cache_key = self._cache_key(
            "backlink_pages", {"domain": clean_dom, "limit": capped}
        )
        data = await self._post(
            "/backlinks/backlinks/live",
            [
                {
                    "target": clean_dom,
                    "mode": "as_is",
                    "limit": capped,
                    "order_by": ["rank,desc"],
                }
            ],
            cache_key=cache_key,
            bypass_cache=bypass_cache,
        )
        out: list[BacklinkPage] = []
        tasks = data.get("tasks")
        if not isinstance(tasks, list):
            return out
        for task in tasks:
            if not isinstance(task, dict):
                continue
            for res in task.get("result") or []:
                if not isinstance(res, dict):
                    continue
                for item in res.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    url_from = str(item.get("url_from") or "").strip()
                    if not url_from:
                        continue
                    out.append(
                        BacklinkPage(
                            url_from=url_from,
                            domain_from=str(item.get("domain_from") or ""),
                            url_to=str(item.get("url_to") or ""),
                            anchor=str(item.get("anchor") or ""),
                            page_from_title=str(item.get("page_from_title") or ""),
                            is_broken=bool(item.get("is_broken")),
                            dofollow=bool(item.get("dofollow", True)),
                            provider=self.provider_name,
                        )
                    )
                    if len(out) >= capped:
                        return out
        return out


def build_seo_intel_provider(
    settings: Settings, *, uow_factory: UoWFactory | None = None
) -> SeoIntelProvider:
    """Instantiate DataForSeoProvider if configured, else NullSeoIntelProvider."""
    if settings.dataforseo_login and settings.dataforseo_password:
        return DataForSeoProvider(
            login=settings.dataforseo_login,
            password=settings.dataforseo_password.get_secret_value(),
            uow_factory=uow_factory,
            daily_limit=settings.dataforseo_daily_request_limit,
            cache_ttl_seconds=settings.search_cache_ttl_hours * 3600,
        )
    return NullSeoIntelProvider()
