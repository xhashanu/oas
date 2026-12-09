"""Multi-provider search router (Serper Google Search, SerpAPI, Brave, Legacy Google CSE, DuckDuckGo)."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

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


def _unwrap_ddg_url(href: str) -> str:
    """Unwrap DuckDuckGo uddg= redirect links to direct HTTPS URLs."""
    raw = href.strip()
    if raw.startswith("//"):
        raw = f"https:{raw}"
    parsed = urlparse(raw)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return raw


class SerperProvider:
    """Google Search results via Serper.dev (2,500 free queries on signup)."""

    name = "serper"

    def __init__(self, api_key: str, http_client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._http = http_client

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        try:
            resp = await client.post(
                "https://google.serper.dev/search",
                headers={"X-API-KEY": self._api_key, "Content-Type": "application/json"},
                json={"q": query, "num": min(limit, 100)},
            )
            resp.raise_for_status()
            data = resp.json()
        finally:
            if close_after:
                await client.aclose()

        results: list[SearchResult] = []
        for idx, item in enumerate(data.get("organic", [])[:limit], start=1):
            link = item.get("link")
            if link:
                results.append(
                    SearchResult(
                        url=str(link),
                        title=str(item.get("title") or ""),
                        snippet=str(item.get("snippet") or ""),
                        rank=int(item.get("position") or idx),
                        provider=self.name,
                    )
                )
        return results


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


class SerpApiProvider:
    name = "serpapi"

    def __init__(self, api_key: str, http_client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._http = http_client

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        try:
            resp = await client.get(
                "https://serpapi.com/search.json",
                params={"q": query, "api_key": self._api_key, "num": min(limit, 100), "engine": "google"},
            )
            resp.raise_for_status()
            data = resp.json()
        finally:
            if close_after:
                await client.aclose()

        results: list[SearchResult] = []
        for idx, item in enumerate(data.get("organic_results", [])[:limit], start=1):
            link = item.get("link")
            if link:
                results.append(
                    SearchResult(
                        url=str(link),
                        title=str(item.get("title") or ""),
                        snippet=str(item.get("snippet") or ""),
                        rank=int(item.get("position") or idx),
                        provider=self.name,
                    )
                )
        return results


class BraveSearchProvider:
    name = "brave"

    def __init__(self, api_key: str, http_client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._http = http_client

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        try:
            resp = await client.get(
                "https://api.search.brave.com/res/v1/web/search",
                headers={"X-Subscription-Token": self._api_key, "Accept": "application/json"},
                params={"q": query, "count": min(limit, 20)},
            )
            resp.raise_for_status()
            data = resp.json()
        finally:
            if close_after:
                await client.aclose()

        results: list[SearchResult] = []
        for idx, item in enumerate(data.get("web", {}).get("results", [])[:limit], start=1):
            url = item.get("url")
            if url:
                results.append(
                    SearchResult(
                        url=str(url),
                        title=str(item.get("title") or ""),
                        snippet=str(item.get("description") or ""),
                        rank=idx,
                        provider=self.name,
                    )
                )
        return results


class DuckDuckGoHtmlProvider:
    name = "ddg"

    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._http = http_client

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        client = self._http or httpx.AsyncClient(timeout=20.0)
        close_after = self._http is None
        html = ""
        try:
            for attempt in range(3):
                resp = await client.post(
                    "https://html.duckduckgo.com/html/",
                    data={"q": query},
                    headers={"User-Agent": "Mozilla/5.0 (compatible; OAS/2.0)"},
                )
                if resp.status_code in {202, 429} and attempt < 2:
                    await asyncio.sleep(2.0 * (attempt + 1))
                    continue
                resp.raise_for_status()
                html = resp.text
                break
        finally:
            if close_after:
                await client.aclose()

        soup = BeautifulSoup(html, "html.parser")
        results: list[SearchResult] = []
        for idx, block in enumerate(soup.select("div.result")[:limit], start=1):
            title_anchor = block.select_one("a.result__a")
            snippet_el = block.select_one(".result__snippet")
            if title_anchor is None:
                continue
            href = str(title_anchor.get("href") or "")
            url = _unwrap_ddg_url(href)
            if not url.startswith(("http://", "https://")):
                continue
            results.append(
                SearchResult(
                    url=url,
                    title=title_anchor.get_text(strip=True),
                    snippet=snippet_el.get_text(strip=True) if snippet_el else "",
                    rank=idx,
                    provider=self.name,
                )
            )
        return results


class SearchRouter:
    """Routes search queries across configured providers with fallback."""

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
        if settings.serper_api_key:
            self._providers["serper"] = SerperProvider(
                settings.serper_api_key.get_secret_value(), http_client=http_client
            )
        if settings.serpapi_key:
            self._providers["serpapi"] = SerpApiProvider(
                settings.serpapi_key.get_secret_value(), http_client=http_client
            )
        if settings.brave_api_key:
            self._providers["brave"] = BraveSearchProvider(
                settings.brave_api_key.get_secret_value(), http_client=http_client
            )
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
        self._providers["ddg"] = DuckDuckGoHtmlProvider(http_client=http_client)

    @property
    def configured_providers(self) -> list[str]:
        return [
            name
            for name in ("serper", "serpapi", "brave", "google_cse", "ddg")
            if name in self._providers
        ]

    async def search_with_meta(
        self,
        query: str,
        *,
        limit: int = 10,
        provider_hint: str | None = None,
        bypass_cache: bool = False,
    ) -> tuple[list[SearchResult], bool]:
        order: list[str] = []
        if provider_hint and provider_hint in self._providers:
            order.append(provider_hint)
        for key in ("serper", "serpapi", "brave", "google_cse", "ddg"):
            if key in self._providers and key not in order:
                order.append(key)

        last_err: Exception | None = None
        for name in order:
            if not bypass_cache and self._cache_ttl_seconds > 0:
                cached = await _get_cached_search_results(
                    self._uow_factory, name, query, limit
                )
                if cached is not None:
                    logger.info("search_cache_hit", provider=name, query=_normalize_search_query(query))
                    return cached, True
            try:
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
            except Exception as exc:
                logger.warning("search_provider_failed", provider=name, error=str(exc))
                last_err = exc
        if last_err is not None:
            raise last_err
        return [], False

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
