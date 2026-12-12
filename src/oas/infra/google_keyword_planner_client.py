"""Async Google Ads Keyword Planner API client with PT quota guard and 24h DB cache."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.domain.enums import GOOGLE_ADS_SCOPE
from oas.domain.errors import ExternalRateLimitError, ValidationError
from oas.infra.gmail_client import WorkspaceApiClient
from oas.infra.search_providers import current_pacific_date_str


def _normalize_customer_id(raw: str | None) -> str:
    if not raw:
        return ""
    return re.sub(r"\D", "", raw)


_COMPETITION_WEIGHT: dict[str, float] = {
    "LOW": 1.0,
    "MEDIUM": 0.55,
    "HIGH": 0.2,
    "UNSPECIFIED": 0.5,
    "UNKNOWN": 0.5,
}


def _competition_to_float(level: str, index: int | None) -> float | None:
    if index is not None:
        return round(max(0.0, min(1.0, float(index) / 100.0)), 3)
    if level == "LOW":
        return 0.2
    if level == "MEDIUM":
        return 0.55
    if level == "HIGH":
        return 0.85
    return None


def compute_low_hanging_score(
    *,
    avg_monthly_searches: int,
    competition_level: str,
    competition_index: int | None,
    gsc_position: float | None = None,
    gsc_impressions: int = 0,
    weak_serp_slots: int = 0,
) -> float:
    """
    Deterministic 0-100 score prioritizing high search volume + low competition
    + striking-distance GSC positions (4-25) + weak SERP slots (forums/directories).
    """
    if avg_monthly_searches <= 0 and gsc_impressions <= 0:
        return 0.0

    # Volume component (0..40): log10(10)=1 -> 10, log10(10000)=4 -> 40
    vol_score = min(40.0, math.log10(max(1, avg_monthly_searches) + 1) * 10.0)

    # Low-competition component (0..35)
    if competition_index is not None:
        comp_score = max(0.0, (100.0 - float(competition_index)) * 0.35)
    else:
        comp_score = _COMPETITION_WEIGHT.get(competition_level.upper(), 0.5) * 35.0

    # GSC striking-distance boost (0..15)
    gsc_boost = 0.0
    if gsc_position is not None:
        if 4.0 <= gsc_position <= 15.0:
            gsc_boost = 15.0
        elif 15.0 < gsc_position <= 30.0:
            gsc_boost = 10.0
        elif gsc_position > 30.0:
            gsc_boost = 5.0
    elif gsc_impressions == 0 and avg_monthly_searches >= 100:
        # Uncaptured high-volume gap
        gsc_boost = 6.0

    # SERP weakness boost (0..10)
    serp_boost = min(10.0, float(max(0, weak_serp_slots)) * 3.5)

    return round(min(100.0, vol_score + comp_score + gsc_boost + serp_boost), 1)


@dataclass(frozen=True)
class KeywordIdea:
    """Normalized Google Keyword Planner idea or historical metric."""

    keyword: str
    avg_monthly_searches: int
    competition: str
    competition_index: int | None
    low_top_of_page_bid: float | None
    high_top_of_page_bid: float | None
    low_hanging_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "keyword": self.keyword,
            "avg_monthly_searches": self.avg_monthly_searches,
            "competition": self.competition,
            "competition_index": self.competition_index,
            "low_top_of_page_bid": self.low_top_of_page_bid,
            "high_top_of_page_bid": self.high_top_of_page_bid,
            "low_hanging_score": self.low_hanging_score,
        }


class GoogleKeywordPlannerClient:
    """Async Google Ads KeywordPlanIdeaService adapter."""

    def __init__(
        self,
        workspace_api: WorkspaceApiClient,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        date_fn: Callable[[], str] = current_pacific_date_str,
        cache_ttl_seconds: int = 86400,
    ) -> None:
        self._api = workspace_api
        self._settings = settings
        self._uow_factory = uow_factory
        self._date_fn = date_fn
        self._cache_ttl_seconds = cache_ttl_seconds

    @property
    def customer_id(self) -> str:
        return _normalize_customer_id(self._settings.google_ads_customer_id)

    @property
    def login_customer_id(self) -> str:
        return _normalize_customer_id(self._settings.google_ads_login_customer_id)

    @property
    def developer_token(self) -> str:
        tok = self._settings.google_ads_developer_token
        return tok.get_secret_value().strip() if tok else ""

    @property
    def api_version(self) -> str:
        ver = (self._settings.google_ads_api_version or "v21").strip().lower()
        return ver if ver.startswith("v") else f"v{ver}"

    @property
    def api_base(self) -> str:
        return f"https://googleads.googleapis.com/{self.api_version}"

    def is_configured(self) -> bool:
        return bool(self.customer_id and self.developer_token)

    def _headers(self) -> dict[str, str]:
        headers = {"developer-token": self.developer_token}
        if self.login_customer_id:
            headers["login-customer-id"] = self.login_customer_id
        return headers

    @staticmethod
    def _raise_for_ads_error(resp: httpx.Response) -> None:
        if resp.is_success:
            return
        body_text = resp.text[:600]
        upper = body_text.upper()
        if "DEVELOPER_TOKEN_NOT_APPROVED" in upper or "TEST_ACCOUNT" in upper:
            raise ValidationError(
                "Google Ads developer token is restricted to Test accounts. "
                "Apply for Basic Access in Google Ads API Center or target a test MCC customer ID."
            )
        if "UNSUPPORTED_VERSION" in upper:
            raise ValidationError(
                f"Google Ads API version is unsupported/sunset ({resp.status_code}). "
                "Update OAS_GOOGLE_ADS_API_VERSION in .env."
            )
        if resp.status_code in {400, 403}:
            raise ValidationError(f"Google Ads API error ({resp.status_code}): {body_text[:250]}")
        resp.raise_for_status()

    @staticmethod
    def _parse_idea_row(row: dict[str, Any]) -> KeywordIdea | None:
        kw = str(row.get("text") or "").strip()
        if not kw:
            return None
        metrics = row.get("keywordIdeaMetrics") or row.get("keywordMetrics") or {}
        vol = int(metrics.get("avgMonthlySearches") or 0)
        comp = str(metrics.get("competition") or "UNSPECIFIED").upper()
        comp_idx_raw = metrics.get("competitionIndex")
        comp_idx = int(comp_idx_raw) if comp_idx_raw is not None else None

        low_micros = metrics.get("lowTopOfPageBidMicros")
        high_micros = metrics.get("highTopOfPageBidMicros")
        low_bid = round(float(low_micros) / 1_000_000.0, 2) if low_micros is not None else None
        high_bid = round(float(high_micros) / 1_000_000.0, 2) if high_micros is not None else None

        score = compute_low_hanging_score(
            avg_monthly_searches=vol,
            competition_level=comp,
            competition_index=comp_idx,
        )
        return KeywordIdea(
            keyword=kw,
            avg_monthly_searches=vol,
            competition=comp,
            competition_index=comp_idx,
            low_top_of_page_bid=low_bid,
            high_top_of_page_bid=high_bid,
            low_hanging_score=score,
        )

    async def _check_and_consume_quota(self) -> None:
        day_pt = self._date_fn()
        limit = self._settings.google_ads_daily_limit
        async with self._uow_factory() as uow:
            allowed, used = await uow.config.consume_daily_quota(
                "google_ads",
                day_pt,
                limit=limit,
                amount=1,
                actor_id="system:google_ads",
            )
        if not allowed:
            raise ExternalRateLimitError(
                f"Google Keyword Planner daily quota reached ({used}/{limit} for {day_pt} PT)",
                retry_after_seconds=3600,
            )

    async def generate_keyword_ideas(
        self,
        *,
        account_id: int,
        seed_keywords: list[str] | None = None,
        page_url: str | None = None,
        geo_target_id: str = "2840",
        language_id: str = "1000",
        limit: int = 50,
        bypass_cache: bool = False,
    ) -> list[KeywordIdea]:
        """Call Google Ads KeywordPlanIdeaService:generateKeywordIdeas."""
        if not self.is_configured():
            return []

        cleaned_seeds = [s.strip() for s in (seed_keywords or []) if s and s.strip()][:20]
        clean_url = page_url.strip() if page_url and page_url.strip() else None
        if not cleaned_seeds and not clean_url:
            return []

        cache_payload = {
            "seeds": [s.lower() for s in cleaned_seeds],
            "url": clean_url or "",
            "geo": geo_target_id,
            "lang": language_id,
            "limit": limit,
        }
        cache_hash = hashlib.sha256(json.dumps(cache_payload, sort_keys=True).encode()).hexdigest()
        cache_key = f"gkp:ideas:{cache_hash}"

        if not bypass_cache and self._cache_ttl_seconds > 0:
            async with self._uow_factory() as uow:
                cached = await uow.api_cache.get(cache_key)
            if isinstance(cached, list):
                return [
                    KeywordIdea(
                        keyword=str(item["keyword"]),
                        avg_monthly_searches=int(item.get("avg_monthly_searches") or 0),
                        competition=str(item.get("competition") or "UNSPECIFIED"),
                        competition_index=(
                            int(item["competition_index"])
                            if item.get("competition_index") is not None
                            else None
                        ),
                        low_top_of_page_bid=item.get("low_top_of_page_bid"),
                        high_top_of_page_bid=item.get("high_top_of_page_bid"),
                        low_hanging_score=float(item.get("low_hanging_score") or 0.0),
                    )
                    for item in cached
                    if isinstance(item, dict) and item.get("keyword")
                ]

        await self._check_and_consume_quota()

        body: dict[str, Any] = {
            "language": f"languageConstants/{language_id}",
            "geoTargetConstants": [f"geoTargetConstants/{geo_target_id}"],
            "keywordPlanNetwork": "GOOGLE_SEARCH",
            "pageSize": max(1, min(limit, 200)),
        }
        if cleaned_seeds and clean_url:
            body["keywordAndUrlSeed"] = {"keywords": cleaned_seeds, "url": clean_url}
        elif cleaned_seeds:
            body["keywordSeed"] = {"keywords": cleaned_seeds}
        else:
            body["urlSeed"] = {"url": clean_url}

        endpoint = f"{self.api_base}/customers/{self.customer_id}:generateKeywordIdeas"
        resp = await self._api.request_google_api(
            account_id,
            "POST",
            endpoint,
            required_scope=GOOGLE_ADS_SCOPE,
            json_body=body,
            extra_headers=self._headers(),
        )
        self._raise_for_ads_error(resp)
        data = resp.json()

        ideas: list[KeywordIdea] = []
        for row in data.get("results", [])[:limit]:
            if not isinstance(row, dict):
                continue
            parsed = self._parse_idea_row(row)
            if parsed is not None:
                ideas.append(parsed)

        ideas.sort(key=lambda i: (i.low_hanging_score, i.avg_monthly_searches), reverse=True)
        if self._cache_ttl_seconds > 0:
            async with self._uow_factory() as uow:
                await uow.api_cache.set(
                    cache_key,
                    namespace="gkp",
                    payload=[i.to_dict() for i in ideas],
                    ttl_seconds=self._cache_ttl_seconds,
                )
        return ideas

    async def fetch_historical_metrics(
        self,
        *,
        account_id: int,
        keywords: list[str],
        geo_target_id: str = "2840",
        language_id: str = "1000",
        bypass_cache: bool = False,
    ) -> list[KeywordIdea]:
        """Call Google Ads KeywordPlanIdeaService:generateKeywordHistoricalMetrics."""
        if not self.is_configured():
            return []
        cleaned = [k.strip() for k in keywords if k and k.strip()][:100]
        if not cleaned:
            return []

        cache_hash = hashlib.sha256(
            json.dumps(
                {"kw": [k.lower() for k in cleaned], "geo": geo_target_id, "lang": language_id},
                sort_keys=True,
            ).encode()
        ).hexdigest()
        cache_key = f"gkp:hist:{cache_hash}"
        if not bypass_cache and self._cache_ttl_seconds > 0:
            async with self._uow_factory() as uow:
                cached = await uow.api_cache.get(cache_key)
            if isinstance(cached, list):
                return [
                    KeywordIdea(
                        keyword=str(item["keyword"]),
                        avg_monthly_searches=int(item.get("avg_monthly_searches") or 0),
                        competition=str(item.get("competition") or "UNSPECIFIED"),
                        competition_index=(
                            int(item["competition_index"])
                            if item.get("competition_index") is not None
                            else None
                        ),
                        low_top_of_page_bid=item.get("low_top_of_page_bid"),
                        high_top_of_page_bid=item.get("high_top_of_page_bid"),
                        low_hanging_score=float(item.get("low_hanging_score") or 0.0),
                    )
                    for item in cached
                    if isinstance(item, dict) and item.get("keyword")
                ]

        await self._check_and_consume_quota()
        endpoint = f"{self.api_base}/customers/{self.customer_id}:generateKeywordHistoricalMetrics"
        resp = await self._api.request_google_api(
            account_id,
            "POST",
            endpoint,
            required_scope=GOOGLE_ADS_SCOPE,
            json_body={
                "keywords": cleaned,
                "language": f"languageConstants/{language_id}",
                "geoTargetConstants": [f"geoTargetConstants/{geo_target_id}"],
                "keywordPlanNetwork": "GOOGLE_SEARCH",
            },
            extra_headers=self._headers(),
        )
        self._raise_for_ads_error(resp)
        data = resp.json()

        ideas: list[KeywordIdea] = []
        for row in data.get("results", []):
            if not isinstance(row, dict):
                continue
            parsed = self._parse_idea_row(row)
            if parsed is not None:
                ideas.append(parsed)

        if self._cache_ttl_seconds > 0:
            async with self._uow_factory() as uow:
                await uow.api_cache.set(
                    cache_key,
                    namespace="gkp",
                    payload=[i.to_dict() for i in ideas],
                    ttl_seconds=self._cache_ttl_seconds,
                )
        return ideas
