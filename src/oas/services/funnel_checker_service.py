"""Sentinel — 100% deterministic Python Funnel Checker & Backlink DOM Verifier."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from bs4 import BeautifulSoup

from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.enums import BacklinkActionStatus, BacklinkActionType, SiteAuthState
from oas.domain.urls import canonical_domain
from oas.infra.http_safe import SafeHttpClient
from oas.infra.politeness import DomainPolitenessLimiter, RobotsDisallowedError
from oas.observability import get_logger
from oas.services.memory_rag_service import MemoryRagService
from oas.services.shared_context_service import SharedContextService

if TYPE_CHECKING:
    from oas.infra.github_sync import GitHubSyncClient

logger = get_logger(__name__)

_CAPTCHA_RE = re.compile(
    r"(recaptcha|g-recaptcha|hcaptcha|h-captcha|cf-turnstile|turnstile|verify you are human|arkoselabs)",
    re.IGNORECASE,
)
_LOGIN_WALL_RE = re.compile(
    r"(sign in to continue|log in to continue|must be logged in|create an account to submit)",
    re.IGNORECASE,
)
_SOFT_404_RE = re.compile(
    r"(page not found|404 not found|this page doesn't exist|no longer available|domain is for sale)",
    re.IGNORECASE,
)
_TOXIC_FARM_RE = re.compile(
    r"(buy backlinks|paid guest post|link farm|pbn links|buy dofollow|casino link directory|cheap seo links)",
    re.IGNORECASE,
)


class FunnelCheckerService:
    """Deterministic pre-flight & post-submission DOM verification for backlink funnels (0 LLM tokens)."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        http_client: SafeHttpClient,
        politeness: DomainPolitenessLimiter | None = None,
        shared_context: SharedContextService | None = None,
        memory_rag: MemoryRagService | None = None,
        github_sync: GitHubSyncClient | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._http = http_client
        self._politeness = politeness
        self._shared_context = shared_context
        self._memory_rag = memory_rag
        self._github = github_sync

    async def check_funnel_preflight(self, action_id: int) -> dict[str, Any]:
        """Verify target funnel URL is live and submittable before Navigator launches a browser."""
        async with self._uow_factory() as uow:
            action = await uow.backlinks.get_by_id(action_id)
            if action is None:
                raise ValueError(f"BacklinkAction #{action_id} not found")

        target_url = str(action.get("target_url") or "").strip()
        domain = str(action.get("target_domain") or canonical_domain(target_url))
        action_type = str(action.get("action_type") or "")
        payload = action.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        status_code: int | None = None
        funnel_status = "preflight_ok"
        reason = "reachable"
        has_form = False
        has_captcha = False
        has_login_wall = False
        is_toxic_farm = False
        robots_blocked = False

        if action_type == BacklinkActionType.GITHUB_PR.value:
            if bool(payload.get("archived")) or bool(payload.get("disabled")):
                funnel_status = "dead_404"
                reason = "github_repo_archived"
            elif payload.get("allow_forking") is False:
                funnel_status = "github_fork_disabled"
                reason = "github_fork_disabled"

        if funnel_status == "preflight_ok" and self._politeness is not None:
            try:
                await self._politeness.acquire(
                    target_url,
                    user_agent="Mozilla/5.0 (compatible; OAS-LinkChecker/2.0)",
                    check_robots=True,
                )
            except RobotsDisallowedError as exc:
                robots_blocked = True
                funnel_status = "robots_disallowed"
                reason = str(exc)[:180]

        if funnel_status == "preflight_ok" and not robots_blocked:
            try:
                resp = await self._http.get(target_url, timeout=12.0, max_read_bytes=262_144)
                status_code = int(resp.status_code)
                html = resp.text or ""
                if status_code >= 400:
                    funnel_status = "dead_404" if status_code in {404, 410} else "blocked"
                    reason = f"http_{status_code}"
                elif _SOFT_404_RE.search(html[:20_000]):
                    funnel_status = "dead_404"
                    reason = "soft_404_detected"
                else:
                    has_captcha = bool(_CAPTCHA_RE.search(html))
                    has_login_wall = bool(_LOGIN_WALL_RE.search(html))
                    soup = BeautifulSoup(html, "html.parser")
                    has_form = bool(soup.find("form"))
                    ext_domains = {
                        canonical_domain(str(a.get("href") or ""))
                        for a in soup.find_all("a", href=True)
                        if str(a.get("href") or "").startswith(("http://", "https://"))
                    }
                    ext_domains.discard("")
                    ext_domains.discard(canonical_domain(target_url))
                    # Awesome-lists on GitHub/GitLab naturally link to >250 external domains
                    is_git_curated = action_type == BacklinkActionType.GITHUB_PR.value or domain in {
                        "github.com",
                        "gitlab.com",
                    }
                    is_toxic_farm = bool(_TOXIC_FARM_RE.search(html[:30_000])) or (
                        not is_git_curated and len(ext_domains) > 250
                    )
                    if is_toxic_farm:
                        funnel_status = "toxic_link_farm"
                        reason = (
                            f"toxic_link_farm_detected (ext_domains={len(ext_domains)})"
                        )
                    elif has_captcha:
                        funnel_status = "captcha_required"
                        reason = "captcha_wall_detected"
                    elif has_login_wall:
                        funnel_status = "login_required"
                        reason = "login_wall_detected"
            except Exception as exc:
                funnel_status = "blocked"
                reason = f"fetch_error: {str(exc)[:140]}"

        evidence = {
            "phase": "preflight",
            "target_url": target_url,
            "http_status": status_code,
            "has_form": has_form,
            "has_captcha": has_captcha,
            "has_login_wall": has_login_wall,
            "is_toxic_farm": is_toxic_farm,
            "robots_blocked": robots_blocked,
            "reason": reason,
        }
        checked_at = utcnow()
        current_status = str(action.get("status") or "")
        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_funnel_check(
                action_id,
                status=funnel_status,
                checked_at=checked_at,
                evidence=evidence,
            )
            # URL-level vs Domain-level handling:
            # 1) 404/410 & path-specific robots_disallowed reject ONLY the action URL (never block whole domain)
            if funnel_status in {"dead_404", "robots_disallowed"}:
                updated = await uow.backlinks.update_fields(
                    action_id,
                    status=BacklinkActionStatus.REJECTED.value,
                )
            # 2) CAPTCHA/Turnstile or disabled GitHub forking parks ONLY the action in needs_human_action
            elif funnel_status in {"captcha_required", "github_fork_disabled"}:
                updated = await uow.backlinks.update_fields(
                    action_id,
                    status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                    needs_human_reason=(
                        "captcha_wall_detected"
                        if funnel_status == "captcha_required"
                        else "github_fork_disabled"
                    ),
                )
            # 3) Confirmed toxic link farm rejects action AND blocks TargetDomain
            elif funnel_status == "toxic_link_farm":
                updated = await uow.backlinks.update_fields(
                    action_id,
                    status=BacklinkActionStatus.REJECTED.value,
                )
                td = await uow.target_domains.get_by_domain(domain)
                if td is not None:
                    await uow.target_domains.update_fields(
                        int(td["id"]),
                        auth_state=SiteAuthState.BLOCKED.value,
                        auto_run_supported=False,
                        blocked_reason="toxic_link_farm",
                        auth_checked_at=checked_at,
                    )
            # 4) Login wall classifies unclassified domain as LOGIN_REQUIRED and advances discovered -> pending_approval
            elif funnel_status == "login_required":
                td = await uow.target_domains.get_by_domain(domain)
                if td is not None and td.get("auth_state") == SiteAuthState.UNCLASSIFIED.value:
                    await uow.target_domains.update_fields(
                        int(td["id"]),
                        auth_state=SiteAuthState.LOGIN_REQUIRED.value,
                        auto_run_supported=False,
                        auth_checked_at=checked_at,
                    )
                if current_status == BacklinkActionStatus.DISCOVERED.value:
                    updated = await uow.backlinks.update_fields(
                        action_id,
                        status=BacklinkActionStatus.PENDING_APPROVAL.value,
                    )
            # 5) Clean reachable form classifies unclassified domain as PUBLIC_SUPPORTED and advances discovered -> pending_approval
            elif funnel_status == "preflight_ok":
                if has_form and not has_captcha and not has_login_wall:
                    td = await uow.target_domains.get_by_domain(domain)
                    if td is not None and td.get("auth_state") == SiteAuthState.UNCLASSIFIED.value:
                        await uow.target_domains.update_fields(
                            int(td["id"]),
                            auth_state=SiteAuthState.PUBLIC_SUPPORTED.value,
                            auto_run_supported=True,
                            auth_checked_at=checked_at,
                        )
                if current_status == BacklinkActionStatus.DISCOVERED.value:
                    updated = await uow.backlinks.update_fields(
                        action_id,
                        status=BacklinkActionStatus.PENDING_APPROVAL.value,
                    )
            await uow.commit()

        if funnel_status in {"dead_404", "blocked", "robots_disallowed", "toxic_link_farm"} and self._memory_rag is not None:
            await self._memory_rag.ingest(
                memory_type="domain_gotcha",
                author_agent="sentinel",
                domain=domain,
                entity_type="backlink_action",
                entity_id=action_id,
                content_text=f"Preflight {funnel_status} on {domain}: {reason} (HTTP {status_code}).",
                importance=7,
                ttl_days=45,
            )

        return {"action": updated, "funnel_check_status": funnel_status, "evidence": evidence}

    async def verify_live_backlink_dom(
        self,
        action_id: int,
        *,
        expected_target_domain: str | None = None,
    ) -> dict[str, Any]:
        """Fetch result_url (or target_url) and verify target link, rel attribute, and indexability."""
        async with self._uow_factory() as uow:
            action = await uow.backlinks.get_by_id(action_id)
            if action is None:
                raise ValueError(f"BacklinkAction #{action_id} not found")

        payload = action.get("payload") or {}
        asset = payload.get("target_asset") or {}
        target_asset_url = str(asset.get("target_url") or "").strip()
        expected_dom = (
            expected_target_domain
            or (canonical_domain(target_asset_url) if target_asset_url else "")
            or ""
        ).lower()

        check_url = str(action.get("result_url") or action.get("target_url") or "").strip()
        source_domain = str(action.get("target_domain") or canonical_domain(check_url))

        status_code: int | None = None
        funnel_status = "link_missing"
        matched_href: str | None = None
        anchor_text: str | None = None
        rel_attr: str | None = None
        noindex = False
        reason = "link_not_found_in_dom"

        try:
            resp = await self._http.get(check_url, timeout=15.0, max_read_bytes=524_288)
            status_code = int(resp.status_code)
            x_robots = str(resp.headers.get("x-robots-tag") or "").lower()
            html = resp.text or ""
            if status_code in {404, 410}:
                funnel_status = "dead_404"
                reason = f"http_{status_code}"
            elif status_code >= 400:
                funnel_status = "blocked"
                reason = f"http_{status_code}"
            else:
                soup = BeautifulSoup(html, "html.parser")
                meta_robots = soup.find("meta", attrs={"name": re.compile(r"^robots$", re.I)})
                meta_content = str(meta_robots.get("content") or "").lower() if meta_robots else ""
                noindex = ("noindex" in x_robots) or ("noindex" in meta_content)

                for a_tag in soup.find_all("a", href=True):
                    href = str(a_tag.get("href") or "").strip()
                    if not href.startswith(("http://", "https://")):
                        continue
                    href_dom = canonical_domain(href).lower()
                    if expected_dom and (href_dom == expected_dom or href_dom.endswith("." + expected_dom)):
                        matched_href = href
                        anchor_text = a_tag.get_text(" ", strip=True)[:160]
                        raw_rel = a_tag.get("rel")
                        if isinstance(raw_rel, list):
                            rel_tokens = [str(r).lower() for r in raw_rel]
                        elif isinstance(raw_rel, str):
                            rel_tokens = [r.lower() for r in raw_rel.split()]
                        else:
                            rel_tokens = []
                        if any(r in rel_tokens for r in ("nofollow", "ugc", "sponsored")):
                            rel_attr = ",".join(rel_tokens)
                            funnel_status = "nofollow_only"
                            reason = f"live_link_with_{rel_attr}"
                        else:
                            rel_attr = "dofollow"
                            funnel_status = "verified_live"
                            reason = "live_dofollow_link_verified"
                        break

                if matched_href is None:
                    body_txt = soup.get_text(" ", strip=True)[:4000].lower()
                    if any(
                        kw in body_txt
                        for kw in ("under review", "pending moderation", "awaiting approval", "thank you for submitting")
                    ):
                        funnel_status = "pending_moderation"
                        reason = "moderation_queue_detected"
        except Exception as exc:
            funnel_status = "blocked"
            reason = f"fetch_error: {str(exc)[:140]}"

        evidence = {
            "phase": "post_verify",
            "checked_url": check_url,
            "expected_domain": expected_dom,
            "http_status": status_code,
            "matched_href": matched_href,
            "anchor_text": anchor_text,
            "rel": rel_attr,
            "noindex": noindex,
            "reason": reason,
        }
        checked_at = utcnow()
        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_funnel_check(
                action_id,
                status=funnel_status,
                checked_at=checked_at,
                evidence=evidence,
            )
            await uow.commit()

        if self._shared_context is not None:
            await self._shared_context.publish(
                author_agent_slug="sentinel",
                category="funnel_audit",
                entity_type="backlink_action",
                entity_id=action_id,
                summary_text=f"Funnel check on {source_domain}: {funnel_status} ({reason}).",
                payload=evidence,
                importance=8 if funnel_status == "verified_live" else 6,
                ttl_hours=72,
            )

        if self._memory_rag is not None and funnel_status in {"verified_live", "nofollow_only", "link_missing"}:
            await self._memory_rag.ingest(
                memory_type="domain_gotcha" if funnel_status == "link_missing" else "episodic",
                author_agent="sentinel",
                domain=source_domain,
                entity_type="backlink_action",
                entity_id=action_id,
                content_text=f"Sentinel verified {source_domain}: {funnel_status} ({rel_attr or reason}).",
                importance=7,
                ttl_days=90,
            )

        return {"action": updated, "funnel_check_status": funnel_status, "evidence": evidence}

    async def run_sweep(self, *, limit: int = 20) -> dict[str, Any]:
        """Sweep submitted/verified BacklinkActions that have not been funnel-checked recently (oldest-checked first)."""
        async with self._uow_factory() as uow:
            targets = await uow.backlinks.list_pending_moderation_fair(limit=limit)

        results: list[dict[str, Any]] = []
        for act in targets:
            res = await self.verify_live_backlink_dom(int(act["id"]))
            results.append(
                {
                    "action_id": act["id"],
                    "domain": act.get("target_domain"),
                    "funnel_check_status": res["funnel_check_status"],
                }
            )
        return {"checked": len(results), "results": results}

    async def verify_onpage_live_dom(
        self,
        page_url: str,
        *,
        expected_title: str | None = None,
        expected_h1: str | None = None,
        expect_indexable: bool | None = None,
    ) -> dict[str, Any]:
        """0-token Wave-1 SSR DOM check after Sage/Nova DB writes (HTTP 200, robots, JSON-LD, no placeholders)."""
        status_code: int | None = None
        reasons: list[str] = []
        title_found: str | None = None
        h1_found: str | None = None
        is_noindex = False
        invalid_jsonld = 0
        has_placeholder = False

        try:
            resp = await self._http.get(page_url, timeout=12.0, max_read_bytes=524_288)
            status_code = int(resp.status_code)
            html = resp.text or ""
            x_robots = str(resp.headers.get("x-robots-tag") or "").lower()
            if status_code >= 400:
                reasons.append(f"http_{status_code}")
            else:
                soup = BeautifulSoup(html, "html.parser")
                title_el = soup.find("title")
                title_found = title_el.get_text(" ", strip=True) if title_el else None
                h1_el = soup.find("h1")
                h1_found = h1_el.get_text(" ", strip=True) if h1_el else None
                meta_robots = soup.find("meta", attrs={"name": re.compile(r"^robots$", re.I)})
                meta_content = str(meta_robots.get("content") or "").lower() if meta_robots else ""
                is_noindex = ("noindex" in x_robots) or ("noindex" in meta_content)

                if expect_indexable is True and is_noindex:
                    reasons.append("accidental_noindex")
                if expect_indexable is False and not is_noindex:
                    reasons.append("expected_noindex_missing")
                if expected_title and title_found and expected_title.lower() not in title_found.lower():
                    reasons.append("title_cache_mismatch")
                if expected_h1 and h1_found and expected_h1.lower() not in h1_found.lower():
                    reasons.append("h1_cache_mismatch")

                if re.search(r"\{\{[^}]+\}\}|\[INSERT[^\]]*\]", html):
                    has_placeholder = True
                    reasons.append("template_placeholder_leaked")

                for script in soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}):
                    raw_j = (script.string or script.get_text() or "").strip()
                    if not raw_j:
                        continue
                    try:
                        json.loads(raw_j)
                    except ValueError:
                        invalid_jsonld += 1
                if invalid_jsonld > 0:
                    reasons.append("invalid_jsonld")
        except Exception as exc:
            reasons.append(f"fetch_error:{str(exc)[:100]}")

        ok = len(reasons) == 0
        if self._shared_context is not None:
            await self._shared_context.publish(
                author_agent_slug="sentinel",
                category="funnel_audit",
                summary_text=f"On-page DOM parity on {page_url}: {'OK' if ok else ','.join(reasons)}",
                payload={"page_url": page_url, "http_status": status_code, "ok": ok, "reasons": reasons},
                importance=8 if not ok else 5,
                ttl_hours=48,
            )
        return {
            "ok": ok,
            "page_url": page_url,
            "http_status": status_code,
            "title": title_found,
            "h1": h1_found,
            "is_noindex": is_noindex,
            "invalid_jsonld": invalid_jsonld,
            "has_placeholder": has_placeholder,
            "reason": reasons[0] if reasons else "ok",
            "reasons": reasons,
        }
