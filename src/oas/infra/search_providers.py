"""Google Custom Search JSON API router with Pacific quota guard and 24h DB cache."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import httpx

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.domain.errors import ExternalRateLimitError
from oas.observability import get_logger

logger = get_logger(__name__)

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")


def current_pacific_date_str() -> str:
    """Return YYYY-MM-DD in America/Los_Angeles (Google Cloud quota reset timezone)."""
    return datetime.now(PACIFIC_TZ).strftime("%Y-%m-%d")


def _normalize_search_query(query: str) -> str:
    return " ".join(query.strip().split()).lower()


def _search_cache_key(provider_name: str, query: str, limit: int) -> str:
    norm = _normalize_search_query(query)
    digest = hashlib.sha256(f"{provider_name}:{norm}:{limit}".encode()).hexdigest()
    return f"search:{provider_name}:{digest}"


async def _get_cached_search_results(
    uow_factory: UoWFactory | None,
    provider_name: str,
    query: str,
    limit: int,
) -> list[SearchResult] | None:
    if uow_factory is None:
        return None
    key = _search_cache_key(provider_name, query, limit)
    async with uow_factory() as uow:
        cached = await uow.api_cache.get(key)
    if not isinstance(cached, list):
        return None
    out: list[SearchResult] = []
    for item in cached:
        if not isinstance(item, dict):
            continue
        out.append(
            SearchResult(
                url=str(item.get("url") or ""),
                title=str(item.get("title") or ""),
                snippet=str(item.get("snippet") or ""),
                rank=int(item.get("rank") or len(out) + 1),
                provider=str(item.get("provider") or provider_name),
            )
        )
    return out


async def _store_cached_search_results(
    uow_factory: UoWFactory | None,
    provider_name: str,
    query: str,
    limit: int,
    results: list[SearchResult],
    ttl_seconds: int,
) -> None:
    if uow_factory is None or ttl_seconds <= 0:
        return
    key = _search_cache_key(provider_name, query, limit)
    payload: list[dict[str, Any]] = [
        {
            "url": r.url,
            "title": r.title,
            "snippet": r.snippet,
            "rank": r.rank,
            "provider": r.provider,
        }
        for r in results
    ]
    async with uow_factory() as uow:
        await uow.api_cache.set(key, namespace="search", payload=payload, ttl_seconds=ttl_seconds)


@dataclass(frozen=True)
class SearchResult:
    """Normalized organic search result."""

    url: str
    title: str
    snippet: str
    rank: int
    provider: str


class SearchProvider(Protocol):
    """Search provider interface."""

    name: str

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        ...


class GoogleCustomSearchProvider:
    """Google Custom Search JSON API (100 free queries/day reset at midnight PT)."""

    name = "google_cse"

    def __init__(
        self,
        api_key: str,
        cx: str,
        http_client: httpx.AsyncClient | None = None,
        uow_factory: UoWFactory | None = None,
        daily_limit: int = 100,
        date_fn: Callable[[], str] = current_pacific_date_str,
        cache_ttl_seconds: int = 86400,
    ) -> None:
        self._api_key = api_key
        self._cx = cx
        self._http = http_client
        self._uow_factory = uow_factory
        self._daily_limit = daily_limit
        self._date_fn = date_fn
        self._cache_ttl_seconds = cache_ttl_seconds

    def _today_key(self) -> str:
        return f"cse_quota:{self._date_fn()}"

    async def search(
        self, query: str, limit: int = 10, *, bypass_cache: bool = False
    ) -> list[SearchResult]:
        if not bypass_cache and self._cache_ttl_seconds > 0:
            cached = await _get_cached_search_results(
                self._uow_factory, self.name, query, limit
            )
            if cached is not None:
                return cached

        day_key = self._today_key()
        if self._uow_factory is not None:
            async with self._uow_factory() as uow:
                allowed, used = await uow.config.try_increment_quota(
                    day_key, limit=self._daily_limit, amount=1
                )
            if not allowed:
                logger.warning(
                    "google_cse_daily_quota_reached",
                    day_key=day_key,
                    used=used,
                    limit=self._daily_limit,
                )
                raise ExternalRateLimitError(
                    f"Google Custom Search daily limit reached ({used}/{self._daily_limit} for {self._date_fn()} PT)",
                    retry_after_seconds=3600,
                )

        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        try:
            resp = await client.get(
                "https://www.googleapis.com/customsearch/v1",
                params={
                    "key": self._api_key,
                    "cx": self._cx,
                    "q": query,
                    "num": min(limit, 10),
                },
            )
            if resp.status_code == 429 or (
                resp.status_code == 403
                and any(
                    tok in resp.text
                    for tok in (
                        "dailyLimitExceeded",
                        "rateLimitExceeded",
                        "quotaExceeded",
                        "userRateLimitExceeded",
                    )
                )
            ):
                if self._uow_factory is not None:
                    async with self._uow_factory() as uow:
                        await uow.config.force_exhaust_quota(day_key, limit=self._daily_limit)
                logger.warning(
                    "google_cse_upstream_quota_tripped",
                    day_key=day_key,
                    status_code=resp.status_code,
                )
                raise ExternalRateLimitError(
                    f"Google Custom Search upstream quota hit ({resp.status_code})",
                    retry_after_seconds=3600,
                )
            resp.raise_for_status()
            data = resp.json()
        finally:
            if close_after:
                await client.aclose()

        results: list[SearchResult] = []
        for idx, item in enumerate(data.get("items", [])[:limit], start=1):
            link = item.get("link")
            if link:
                results.append(
                    SearchResult(
                        url=str(link),
                        title=str(item.get("title") or ""),
                        snippet=str(item.get("snippet") or ""),
                        rank=idx,
                        provider=self.name,
                    )
                )
        await _store_cached_search_results(
            self._uow_factory, self.name, query, limit, results, self._cache_ttl_seconds
        )
        return results


class SearchRouter:
    """Routes search queries through Google Custom Search (GCP) with 24h DB cache."""

    def __init__(
        self,
        settings: Settings,
        http_client: httpx.AsyncClient | None = None,
        uow_factory: UoWFactory | None = None,
        quota_date_fn: Callable[[], str] = current_pacific_date_str,
        cache_ttl_seconds: int | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._cache_ttl_seconds = (
            settings.search_cache_ttl_hours * 3600
            if cache_ttl_seconds is None
            else cache_ttl_seconds
        )
        self._providers: dict[str, SearchProvider] = {}
        if settings.google_cse_api_key and settings.google_cse_cx:
            self._providers["google_cse"] = GoogleCustomSearchProvider(
                settings.google_cse_api_key.get_secret_value(),
                settings.google_cse_cx,
                http_client=http_client,
                uow_factory=uow_factory,
                daily_limit=settings.google_cse_daily_limit,
                date_fn=quota_date_fn,
                cache_ttl_seconds=self._cache_ttl_seconds,
            )

    @property
    def configured_providers(self) -> list[str]:
        return ["google_cse"] if "google_cse" in self._providers else []

    async def search_with_meta(
        self,
        query: str,
        *,
        limit: int = 10,
        provider_hint: str | None = None,
        bypass_cache: bool = False,
    ) -> tuple[list[SearchResult], bool]:
        _ = provider_hint
        if "google_cse" not in self._providers:
            return [], False

        name = "google_cse"
        if not bypass_cache and self._cache_ttl_seconds > 0:
            cached = await _get_cached_search_results(self._uow_factory, name, query, limit)
            if cached is not None:
                logger.info("search_cache_hit", provider=name, query=_normalize_search_query(query))
                return cached, True

        provider = self._providers[name]
        if isinstance(provider, GoogleCustomSearchProvider):
            results = await provider.search(query, limit=limit, bypass_cache=True)
        else:
            results = await provider.search(query, limit=limit)
            await _store_cached_search_results(
                self._uow_factory,
                name,
                query,
                limit,
                results,
                self._cache_ttl_seconds,
            )
        return results, False

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        provider_hint: str | None = None,
        bypass_cache: bool = False,
    ) -> list[SearchResult]:
        results, _ = await self.search_with_meta(
            query,
            limit=limit,
            provider_hint=provider_hint,
            bypass_cache=bypass_cache,
        )
        return results
