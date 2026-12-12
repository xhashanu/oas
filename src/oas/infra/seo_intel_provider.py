"""Pluggable SEO Intelligence Provider (Google Keyword Planner + Google CSE SERP, NullSeoIntelProvider fallback)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.domain.enums import GOOGLE_ADS_SCOPE, AccountRole
from oas.infra.google_keyword_planner_client import (
    GoogleKeywordPlannerClient,
    _competition_to_float,
)
from oas.infra.search_providers import SearchRouter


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
    """Normalized referring backlink page."""

    url_from: str
    domain_from: str
    url_to: str
    anchor: str
    page_from_title: str
    is_broken: bool
    dofollow: bool
    provider: str


class SeoIntelProvider(Protocol):
    """Pluggable interface for SEO keyword & SERP intelligence."""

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
    """Default zero-network provider when Google Ads Keyword Planner / CSE are unset."""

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


class GoogleKeywordPlannerProvider:
    """Google-native SEO intelligence backed by Google Keyword Planner + Google Custom Search."""

    provider_name = "google_keyword_planner"

    def __init__(
        self,
        *,
        gkp_client: GoogleKeywordPlannerClient,
        search_router: SearchRouter | None = None,
        uow_factory: UoWFactory | None = None,
    ) -> None:
        self._gkp = gkp_client
        self._search = search_router
        self._uow_factory = uow_factory

    def is_configured(self) -> bool:
        return self._gkp.is_configured()

    async def _resolve_ads_account_id(self) -> int | None:
        if self._uow_factory is None:
            return None
        async with self._uow_factory() as uow:
            accts = await uow.workspaces.list_active_syncable()
        for acct in accts:
            if acct.account_role in {AccountRole.WORKSPACE_OPS.value, AccountRole.BOTH.value}:
                if GOOGLE_ADS_SCOPE in (acct.scopes_json or ""):
                    return int(acct.id)
        for acct in accts:
            if acct.account_role in {AccountRole.WORKSPACE_OPS.value, AccountRole.BOTH.value}:
                return int(acct.id)
        return None

    async def fetch_keyword_metrics(
        self,
        keywords: list[str],
        location_code: int = 2840,
        *,
        bypass_cache: bool = False,
    ) -> list[KeywordMetric]:
        if not self._gkp.is_configured():
            return []
        account_id = await self._resolve_ads_account_id()
        if account_id is None:
            return []
        ideas = await self._gkp.fetch_historical_metrics(
            account_id=account_id,
            keywords=keywords,
            geo_target_id=str(location_code),
            bypass_cache=bypass_cache,
        )
        return [
            KeywordMetric(
                keyword=idea.keyword,
                search_volume=idea.avg_monthly_searches,
                cpc=idea.high_top_of_page_bid or idea.low_top_of_page_bid,
                competition=_competition_to_float(idea.competition, idea.competition_index),
                keyword_difficulty=(
                    float(idea.competition_index) if idea.competition_index is not None else None
                ),
                provider=self.provider_name,
            )
            for idea in ideas
        ]

    async def fetch_serp_competitors(
        self,
        keyword: str,
        limit: int = 10,
        location_code: int = 2840,
        *,
        bypass_cache: bool = False,
    ) -> list[SerpEntry]:
        _ = location_code
        if self._search is None or "google_cse" not in self._search.configured_providers:
            return []
        results = await self._search.search(
            keyword,
            limit=limit,
            provider_hint="google_cse",
            bypass_cache=bypass_cache,
        )
        out: list[SerpEntry] = []
        for r in results[:limit]:
            dom = urlparse(r.url).netloc.lower().removeprefix("www.")
            out.append(
                SerpEntry(
                    rank=r.rank,
                    url=r.url,
                    domain=dom,
                    title=r.title,
                    description=r.snippet,
                    provider=r.provider,
                )
            )
        return out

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


def build_seo_intel_provider(
    settings: Settings,
    *,
    uow_factory: UoWFactory | None = None,
    gkp_client: GoogleKeywordPlannerClient | None = None,
    search_router: SearchRouter | None = None,
) -> SeoIntelProvider:
    """Instantiate GoogleKeywordPlannerProvider if configured, else NullSeoIntelProvider."""
    _ = settings
    if gkp_client is not None and gkp_client.is_configured():
        return GoogleKeywordPlannerProvider(
            gkp_client=gkp_client,
            search_router=search_router,
            uow_factory=uow_factory,
        )
    return NullSeoIntelProvider()
