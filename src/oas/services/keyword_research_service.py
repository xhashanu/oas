"""Google Keyword Planner + GSC + Google CSE SERP + Fast Indexing service."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlparse

from oas.config import Settings
from oas.db.uow import UoWFactory
from oas.domain.enums import (
    GOOGLE_ADS_SCOPE,
    INDEXING_SCOPE,
    WEBMASTERS_READONLY_SCOPE,
    AccountRole,
)
from oas.domain.errors import NotFoundError, ValidationError, WorkspaceAuthError
from oas.infra.google_keyword_planner_client import (
    GoogleKeywordPlannerClient,
    KeywordIdea,
    compute_low_hanging_score,
)
from oas.infra.gsc_client import GscClient
from oas.infra.search_providers import SearchRouter, current_pacific_date_str
from oas.observability import get_logger
from oas.services.shared_context_service import SharedContextService

logger = get_logger(__name__)

_WEAK_SERP_DOMAINS: tuple[str, ...] = (
    "reddit.com",
    "quora.com",
    "stackexchange.com",
    "stackoverflow.com",
    "github.com",
    "medium.com",
    "dev.to",
    "pinterest.com",
    "linkedin.com",
    "facebook.com",
)


def _count_weak_serp_slots(urls: list[str]) -> int:
    weak = 0
    for u in urls:
        host = urlparse(u).netloc.lower().removeprefix("www.")
        if any(host == d or host.endswith(f".{d}") for d in _WEAK_SERP_DOMAINS):
            weak += 1
    return weak


def _extract_canonical_host(site_url: str, fallback_base_url: str) -> str:
    raw = site_url.strip()
    if raw.startswith("sc-domain:"):
        domain = raw.removeprefix("sc-domain:").strip().lower()
        fb_host = urlparse(fallback_base_url).netloc.lower()
        if fb_host == f"www.{domain}":
            return fb_host
        return domain
    parsed = urlparse(raw)
    if parsed.netloc:
        return parsed.netloc.lower()
    return urlparse(fallback_base_url).netloc.lower()


class KeywordResearchService:
    """Combines Google Keyword Planner, GSC opportunities, Google CSE SERP, and Indexing API."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        gkp_client: GoogleKeywordPlannerClient,
        gsc_client: GscClient,
        search_router: SearchRouter,
        shared_context: SharedContextService | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._gkp = gkp_client
        self._gsc = gsc_client
        self._search = search_router
        self._shared_context = shared_context

    async def _resolve_ops_account(
        self, required_scope: str | None = None, account_id: int | None = None
    ) -> dict[str, Any] | None:
        async with self._uow_factory() as uow:
            accts = await uow.workspaces.list_all()
        candidates = [
            a
            for a in accts
            if a.status == "active"
            and a.account_role in {AccountRole.WORKSPACE_OPS.value, AccountRole.BOTH.value}
        ]
        if account_id is not None:
            for a in candidates:
                if int(a.id) == account_id:
                    return {
                        "id": int(a.id),
                        "label": a.label,
                        "email": a.email_address,
                        "scopes": set(json.loads(a.scopes_json or "[]")),
                    }
            return None
        if required_scope:
            for a in candidates:
                scopes = set(json.loads(a.scopes_json or "[]"))
                if required_scope in scopes:
                    return {
                        "id": int(a.id),
                        "label": a.label,
                        "email": a.email_address,
                        "scopes": scopes,
                    }
        if candidates:
            a = candidates[0]
            return {
                "id": int(a.id),
                "label": a.label,
                "email": a.email_address,
                "scopes": set(json.loads(a.scopes_json or "[]")),
            }
        return None

    async def get_status(self) -> dict[str, Any]:
        day_pt = current_pacific_date_str()
        async with self._uow_factory() as uow:
            ads_used = await uow.config.get_counter(f"google_ads_quota:{day_pt}")
            idx_used = await uow.config.get_counter(f"google_indexing_quota:{day_pt}")
            cse_used = await uow.config.get_counter(f"cse_quota:{day_pt}")

        ads_acct = await self._resolve_ops_account(GOOGLE_ADS_SCOPE)
        idx_acct = await self._resolve_ops_account(INDEXING_SCOPE)
        base_acct = ads_acct or idx_acct or await self._resolve_ops_account()
        granted = set(base_acct["scopes"]) if base_acct else set()

        missing_scopes: list[str] = []
        if base_acct is not None:
            if GOOGLE_ADS_SCOPE not in granted:
                missing_scopes.append(GOOGLE_ADS_SCOPE)
            if INDEXING_SCOPE not in granted:
                missing_scopes.append(INDEXING_SCOPE)

        cse_limit = self._settings.google_cse_daily_limit
        scout_reserve = max(1, int(cse_limit * 0.30))

        return {
            "date_pt": day_pt,
            "needs_reauth": bool(base_acct is not None and len(missing_scopes) > 0),
            "missing_scopes": missing_scopes,
            "keyword_planner": {
                "configured": self._gkp.is_configured(),
                "api_version": self._gkp.api_version,
                "has_oauth_scope": bool(ads_acct and GOOGLE_ADS_SCOPE in ads_acct["scopes"]),
                "account_label": ads_acct["label"] if ads_acct else None,
                "used_today": ads_used,
                "daily_limit": self._settings.google_ads_daily_limit,
                "remaining": max(0, self._settings.google_ads_daily_limit - ads_used),
            },
            "indexing_api": {
                "has_oauth_scope": bool(idx_acct and INDEXING_SCOPE in idx_acct["scopes"]),
                "account_label": idx_acct["label"] if idx_acct else None,
                "used_today": idx_used,
                "daily_limit": self._settings.google_indexing_daily_limit,
                "remaining": max(0, self._settings.google_indexing_daily_limit - idx_used),
            },
            "google_cse": {
                "configured": "google_cse" in self._search.configured_providers,
                "used_today": cse_used,
                "daily_limit": cse_limit,
                "remaining": max(0, cse_limit - cse_used),
                "scout_reserve": scout_reserve,
            },
        }

    async def research_keywords(
        self,
        *,
        seed_keywords: list[str] | None = None,
        page_url: str | None = None,
        geo_target_id: str = "2840",
        language_id: str = "1000",
        include_serp: bool = False,
        serp_top_n: int = 5,
        limit: int = 30,
        account_id: int | None = None,
        bypass_cache: bool = False,
    ) -> dict[str, Any]:
        """
        Research high-volume & low-hanging-fruit keywords using Google Keyword Planner,
        cross-referenced with existing GSC page/query opportunities and optional Google CSE SERP
        (capped at serp_top_n <= 5 and preserving a 30% daily Google CSE reserve for Scout).
        """
        seeds = [s.strip() for s in (seed_keywords or []) if s and s.strip()]
        clean_url = page_url.strip() if page_url and page_url.strip() else None
        if not seeds and not clean_url:
            raise ValidationError("Provide at least one seed keyword or a target page URL")

        acct = await self._resolve_ops_account(GOOGLE_ADS_SCOPE, account_id=account_id)
        if account_id is not None and acct is None:
            raise NotFoundError("No active Google Workspace ops account connected")

        capped_serp_n = max(1, min(int(serp_top_n), 5))

        # Load GSC existing page/query signals for striking-distance cross-referencing
        async with self._uow_factory() as uow:
            gsc_rows, _ = await uow.analytics.list_page_opportunities(
                min_impressions=1,
                max_ctr=1.0,
                pos_min=1.0,
                pos_max=100.0,
                filter_mode="all",
                limit=250,
            )
        gsc_by_query: dict[str, dict[str, Any]] = {}
        for row in gsc_rows:
            tq = str(row.get("top_query") or "").strip().lower()
            if tq and tq not in gsc_by_query:
                gsc_by_query[tq] = row

        gkp_has_scope = bool(acct is not None and GOOGLE_ADS_SCOPE in acct["scopes"])
        gkp_ready = self._gkp.is_configured() and gkp_has_scope
        source = "google_keyword_planner"
        fallback_reason: str | None = None
        ideas: list[KeywordIdea] = []

        if gkp_ready and acct is not None:
            try:
                ideas = await self._gkp.generate_keyword_ideas(
                    account_id=acct["id"],
                    seed_keywords=seeds,
                    page_url=clean_url,
                    geo_target_id=geo_target_id,
                    language_id=language_id,
                    limit=limit,
                    bypass_cache=bypass_cache,
                )
            except Exception as exc:
                logger.warning("gkp_generate_failed_using_gsc_fallback", error=str(exc))
                fallback_reason = f"Google Keyword Planner error ({str(exc)[:140]}); using GSC + Seed fallback."
        else:
            if not self._gkp.is_configured():
                fallback_reason = (
                    "Google Keyword Planner not configured (set OAS_GOOGLE_ADS_DEVELOPER_TOKEN and "
                    "OAS_GOOGLE_ADS_CUSTOMER_ID); using GSC + Seed fallback."
                )
            elif acct is None:
                fallback_reason = "No active Google Workspace ops account; using GSC + Seed fallback."
            else:
                fallback_reason = (
                    f"Workspace account '{acct['label']}' lacks Google Ads scope ({GOOGLE_ADS_SCOPE}); "
                    "using GSC + Seed fallback."
                )

        if not ideas:
            if fallback_reason is not None:
                source = "gsc_fallback"
            seen_kw: set[str] = set()
            seed_lowers = [s.lower() for s in seeds]
            for row in gsc_rows:
                tq = str(row.get("top_query") or "").strip()
                if not tq:
                    continue
                tq_low = tq.lower()
                if tq_low in seen_kw:
                    continue
                row_url = str(row.get("page_url") or "")
                matches_seed = any(sl in tq_low or tq_low in sl for sl in seed_lowers)
                matches_url = bool(clean_url and clean_url.lower() in row_url.lower())
                if matches_seed or matches_url:
                    seen_kw.add(tq_low)
                    est_vol = max(10, int(row.get("gsc_impressions") or 0) * 10)
                    ideas.append(
                        KeywordIdea(
                            keyword=tq,
                            avg_monthly_searches=est_vol,
                            competition="LOW",
                            competition_index=25,
                            low_top_of_page_bid=None,
                            high_top_of_page_bid=None,
                            low_hanging_score=0.0,
                        )
                    )
            for s in seeds:
                s_low = s.lower()
                if s_low not in seen_kw:
                    seen_kw.add(s_low)
                    gsc_match = gsc_by_query.get(s_low)
                    est_vol = max(0, int(gsc_match.get("gsc_impressions") or 0) * 10) if gsc_match else 0
                    ideas.append(
                        KeywordIdea(
                            keyword=s,
                            avg_monthly_searches=est_vol,
                            competition="UNKNOWN",
                            competition_index=None,
                            low_top_of_page_bid=None,
                            high_top_of_page_bid=None,
                            low_hanging_score=0.0,
                        )
                    )
            ideas = ideas[:limit]

        # Check Google CSE 30% Scout reserve before running any SERP checks
        serp_skipped_reserve = False
        cse_soft_cap = int(self._settings.google_cse_daily_limit * 0.70)
        cse_used = 0
        if include_serp:
            day_pt = current_pacific_date_str()
            async with self._uow_factory() as uow:
                cse_used = await uow.config.get_counter(f"cse_quota:{day_pt}")
            if cse_used >= cse_soft_cap:
                serp_skipped_reserve = True

        items: list[dict[str, Any]] = []
        serp_calls_made = 0
        for idx, idea in enumerate(ideas):
            gsc_match = gsc_by_query.get(idea.keyword.lower())
            gsc_pos = (
                float(gsc_match["gsc_position"])
                if gsc_match and gsc_match.get("gsc_position") is not None
                else None
            )
            gsc_imp = int(gsc_match.get("gsc_impressions") or 0) if gsc_match else 0

            serp_competitors: list[dict[str, Any]] = []
            weak_slots = 0
            can_serp = (
                include_serp
                and not serp_skipped_reserve
                and idx < capped_serp_n
                and (cse_used + serp_calls_made) < cse_soft_cap
                and "google_cse" in self._search.configured_providers
            )
            if can_serp:
                try:
                    serp_hits, was_cached = await self._search.search_with_meta(
                        idea.keyword,
                        limit=10,
                        provider_hint="google_cse",
                        bypass_cache=bypass_cache,
                    )
                    if not was_cached:
                        serp_calls_made += 1
                    weak_slots = _count_weak_serp_slots([h.url for h in serp_hits])
                    serp_competitors = [
                        {
                            "rank": h.rank,
                            "url": h.url,
                            "domain": urlparse(h.url).netloc.lower().removeprefix("www."),
                            "title": h.title,
                        }
                        for h in serp_hits[:5]
                    ]
                except Exception as exc:
                    logger.warning("keyword_serp_lookup_failed", keyword=idea.keyword, error=str(exc))

            final_score = compute_low_hanging_score(
                avg_monthly_searches=idea.avg_monthly_searches,
                competition_level=idea.competition,
                competition_index=idea.competition_index,
                gsc_position=gsc_pos,
                gsc_impressions=gsc_imp,
                weak_serp_slots=weak_slots,
            )
            items.append(
                {
                    **idea.to_dict(),
                    "low_hanging_score": final_score,
                    "gsc_position": gsc_pos,
                    "gsc_impressions": gsc_imp,
                    "gsc_page_url": gsc_match.get("page_url") if gsc_match else None,
                    "weak_serp_slots": weak_slots,
                    "serp_competitors": serp_competitors,
                    "is_low_hanging": final_score >= 60.0,
                }
            )

        items.sort(key=lambda x: (x["low_hanging_score"], x["avg_monthly_searches"]), reverse=True)
        return {
            "configured": self._gkp.is_configured(),
            "source": source,
            "warning": fallback_reason,
            "seeds": seeds,
            "page_url": clean_url,
            "total": len(items),
            "low_hanging_count": sum(1 for i in items if i["is_low_hanging"]),
            "serp_skipped_reserve": serp_skipped_reserve,
            "keywords": items,
        }

    async def request_indexing(
        self,
        *,
        urls: list[str],
        request_indexing: bool = True,
        inspect_first: bool = True,
        account_id: int | None = None,
    ) -> dict[str, Any]:
        """
        Inspect URL index status via GSC and publish URL_UPDATED via Google Indexing API v3
        with canonical host, noindex, and 24h per-URL deduplication guards.
        """
        cleaned_urls = [u.strip() for u in urls if u and u.strip()][:25]
        if not cleaned_urls:
            raise ValidationError("Provide at least one URL to inspect or index")

        acct = await self._resolve_ops_account(INDEXING_SCOPE, account_id=account_id)
        if acct is None:
            raise NotFoundError("No active Google Workspace ops account connected")
        if request_indexing and INDEXING_SCOPE not in acct["scopes"]:
            raise WorkspaceAuthError(
                f"Workspace account '{acct['label']}' is missing required Indexing API scope "
                f"({INDEXING_SCOPE}). Re-authorize in Settings -> Workspaces."
            )

        async with self._uow_factory() as uow:
            gsc_bindings = await uow.sync_bindings.list_by_type("gsc_site")
        site_url = (
            str(gsc_bindings[0]["external_id"]).strip()
            if gsc_bindings and gsc_bindings[0].get("external_id")
            else (self._settings.gsc_site_url or self._settings.site_base_url)
        )
        canonical_host = _extract_canonical_host(site_url, self._settings.site_base_url)

        results: list[dict[str, Any]] = []
        for url in cleaned_urls:
            entry: dict[str, Any] = {
                "url": url,
                "inspection": None,
                "indexing": None,
                "skipped_reason": None,
                "error": None,
            }
            parsed = urlparse(url)
            url_host = parsed.netloc.lower()
            if parsed.scheme not in {"http", "https"} or not url_host or url_host != canonical_host:
                entry["skipped_reason"] = "non_canonical_host"
                entry["error"] = (
                    f"URL host '{url_host or 'invalid'}' does not match canonical host '{canonical_host}'"
                )
                results.append(entry)
                continue

            # Guard 2: Skip known noindex pages from latest SeoAudit
            async with self._uow_factory() as uow:
                latest_audit = await uow.seo_audits.get_latest_for_url(url)
            if latest_audit is not None:
                robots_meta = str(latest_audit.get("robots_meta") or "").lower()
                if "noindex" in robots_meta or latest_audit.get("is_indexable") is False:
                    entry["skipped_reason"] = "noindex_page"
                    entry["error"] = "URL is marked noindex / non-indexable in latest SEO audit"
                    results.append(entry)
                    continue

            # Guard 3: 24h per-URL deduplication cache
            dedup_key = f"gsc_idx_24h:{hashlib.sha256(url.encode()).hexdigest()}"
            if request_indexing:
                async with self._uow_factory() as uow:
                    recent = await uow.api_cache.get(dedup_key)
                if recent is not None:
                    entry["skipped_reason"] = "deduplicated_24h"
                    entry["error"] = "Already submitted to Indexing API within the last 24h"
                    results.append(entry)
                    continue

            if inspect_first and WEBMASTERS_READONLY_SCOPE in acct["scopes"]:
                try:
                    entry["inspection"] = await self._gsc.inspect_url(
                        account_id=acct["id"],
                        site_url=site_url,
                        inspection_url=url,
                    )
                except Exception as exc:
                    entry["inspection_error"] = str(exc)

            if request_indexing:
                try:
                    idx_res = await self._gsc.publish_url_notification(
                        account_id=acct["id"],
                        url=url,
                        notification_type="URL_UPDATED",
                    )
                    entry["indexing"] = idx_res
                    async with self._uow_factory() as uow:
                        await uow.api_cache.set(
                            dedup_key,
                            namespace="indexing",
                            payload={"url": url, "notify_time": idx_res.get("notify_time")},
                            ttl_seconds=86400,
                        )
                except Exception as exc:
                    entry["error"] = str(exc)
            results.append(entry)

        submitted = sum(1 for r in results if r.get("indexing") is not None)
        return {
            "total": len(results),
            "submitted": submitted,
            "canonical_host": canonical_host,
            "site_url": site_url,
            "results": results,
        }

    async def queue_keywords_for_pipeline(
        self,
        *,
        keywords: list[dict[str, Any]],
        actor_id: str = "owner",
    ) -> dict[str, Any]:
        """Publish verified keyword opportunities to SharedContextService for Atlas/Sage/Scout."""
        if not keywords:
            raise ValidationError("Select at least one keyword to queue")
        if self._shared_context is None:
            raise ValidationError("SharedContextService is unavailable")

        top_kws = [str(k.get("keyword") or "").strip() for k in keywords[:10] if k.get("keyword")]
        summary = (
            f"Queued {len(top_kws)} high-volume/low-hanging keywords by {actor_id}: "
            + ", ".join(top_kws[:5])
        )
        entry = await self._shared_context.publish(
            author_agent_slug="sage",
            category="keyword_opportunity",
            summary_text=summary,
            payload={"keywords": keywords[:15], "queued_by": actor_id},
            importance=8,
            ttl_hours=72,
        )
        return {"published": True, "context_id": entry["id"], "count": len(top_kws)}
