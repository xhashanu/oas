"""Multi-provider search router (SerpAPI, Brave Search, and fixed DuckDuckGo HTML)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from oas.config import Settings
from oas.observability import get_logger

logger = get_logger(__name__)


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

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self._providers: dict[str, SearchProvider] = {}
        if settings.serpapi_key:
            self._providers["serpapi"] = SerpApiProvider(
                settings.serpapi_key.get_secret_value(), http_client=http_client
            )
        if settings.brave_api_key:
            self._providers["brave"] = BraveSearchProvider(
                settings.brave_api_key.get_secret_value(), http_client=http_client
            )
        self._providers["ddg"] = DuckDuckGoHtmlProvider(http_client=http_client)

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
        for key in ("serpapi", "brave", "ddg"):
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
