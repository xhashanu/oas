"""Sentinel — 100% deterministic Python Funnel Checker & Backlink DOM Verifier."""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

from oas.db.models import utcnow
from oas.db.uow import UoWFactory
from oas.domain.urls import canonical_domain
from oas.infra.http_safe import SafeHttpClient
from oas.observability import get_logger
from oas.services.memory_rag_service import MemoryRagService
from oas.services.shared_context_service import SharedContextService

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


class FunnelCheckerService:
    """Deterministic pre-flight & post-submission DOM verification for backlink funnels (0 LLM tokens)."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        http_client: SafeHttpClient,
        shared_context: SharedContextService | None = None,
        memory_rag: MemoryRagService | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._http = http_client
        self._shared_context = shared_context
        self._memory_rag = memory_rag

    async def check_funnel_preflight(self, action_id: int) -> dict[str, Any]:
        """Verify target funnel URL is live and submittable before Navigator launches a browser."""
        async with self._uow_factory() as uow:
            action = await uow.backlinks.get_by_id(action_id)
            if action is None:
                raise ValueError(f"BacklinkAction #{action_id} not found")

        target_url = str(action.get("target_url") or "").strip()
        domain = str(action.get("target_domain") or canonical_domain(target_url))
        status_code: int | None = None
        funnel_status = "preflight_ok"
        reason = "reachable"
        has_form = False
        has_captcha = False
        has_login_wall = False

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
                if has_captcha:
                    funnel_status = "blocked"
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

        if funnel_status in {"dead_404", "blocked"} and self._memory_rag is not None:
            await self._memory_rag.ingest(
                memory_type="domain_gotcha",
                author_agent="sentinel",
                domain=domain,
                entity_type="backlink_action",
                entity_id=action_id,
                content_text=f"Preflight blocked on {domain}: {reason} (HTTP {status_code}).",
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
        """Sweep submitted/verified BacklinkActions that have not been funnel-checked recently."""
        async with self._uow_factory() as uow:
            actions, _ = await uow.backlinks.list_filtered(limit=limit * 2)

        targets = [
            a
            for a in actions
            if a.get("status") in {"submitted", "verified_live"}
            and a.get("funnel_check_status") in {None, "pending_moderation"}
        ][:limit]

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
