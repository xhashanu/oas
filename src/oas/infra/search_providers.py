"""Multi-provider search router (Serper Google Search, SerpAPI, Brave, Legacy Google CSE, DuckDuckGo)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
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
    ) -> None:
        self._api_key = api_key
        self._cx = cx
        self._http = http_client
        self._uow_factory = uow_factory
        self._daily_limit = daily_limit
        self._date_fn = date_fn

    def _today_key(self) -> str:
        return f"cse_quota:{self._date_fn()}"

    async def search(self, query: str, limit: int = 10) -> list[SearchResult]:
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
    ) -> None:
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
            )
        self._providers["ddg"] = DuckDuckGoHtmlProvider(http_client=http_client)

    @property
    def configured_providers(self) -> list[str]:
        return [
            name
            for name in ("serper", "serpapi", "brave", "google_cse", "ddg")
            if name in self._providers
        ]

    async def search(
        self,
        query: str,
        *,
        limit: int = 10,
        provider_hint: str | None = None,
    ) -> list[SearchResult]:
        order: list[str] = []
        if provider_hint and provider_hint in self._providers:
            order.append(provider_hint)
        for key in ("serper", "serpapi", "brave", "google_cse", "ddg"):
            if key in self._providers and key not in order:
                order.append(key)

        last_err: Exception | None = None
        for name in order:
            try:
                return await self._providers[name].search(query, limit=limit)
            except Exception as exc:
                logger.warning("search_provider_failed", provider=name, error=str(exc))
                last_err = exc
        if last_err is not None:
            raise last_err
        return []
