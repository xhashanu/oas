"""SSRF-safe discovery, broken-link verification, tiered contact extraction, and MX validation."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import dns.asyncresolver
import dns.exception
from bs4 import BeautifulSoup

from oas.config import Settings
from oas.db.models import Prospect, utcnow
from oas.db.uow import AsyncUnitOfWork, UoWFactory
from oas.domain.enums import (
    BacklinkActionStatus,
    EmailVerificationStatus,
    LinkStatus,
    ProspectStatus,
)
from oas.domain.errors import NotFoundError, SSRFBlockedError, TransientVerificationError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.domain.urls import canonical_domain, clean_url, compute_prospect_canonical_key
from oas.infra.email_verifier import (
    deobfuscate_emails_from_html,
    generate_pattern_candidate,
)
from oas.infra.http_safe import SafeHttpClient, SafeHttpResponse
from oas.infra.lychee_adapter import LycheeAdapter
from oas.infra.politeness import DomainPolitenessLimiter, RobotsDisallowedError
from oas.infra.redis_client import EventBusClient
from oas.infra.search_providers import SearchRouter, current_pacific_date_str
from oas.infra.seo_intel_provider import NullSeoIntelProvider, SeoIntelProvider
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.observability import get_logger
from oas.services.domain_prospect_service import ensure_target_domain_in_uow

if TYPE_CHECKING:
    from oas.services.email_verification_service import EmailVerificationService

logger = get_logger(__name__)

_CONVERTER_KEYWORDS = ("converter", "calculator", "conversion", "unit", "convert")
_SOFT_404_RE = re.compile(r"(?:404|not found|page removed|domain for sale|expired)", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})\b")
_DEOBFUSCATE_AT_RE = re.compile(r"\s*(?:\[at\]|\(at\)|\{at\})\s*", re.IGNORECASE)
_DEOBFUSCATE_DOT_RE = re.compile(r"\s*(?:\[dot\]|\(dot\))\s*", re.IGNORECASE)
_IGNORED_EMAIL_PREFIXES = ("noreply@", "no-reply@", "donotreply@", "mailer-daemon@", "privacy@")
_IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
_LINK_CHECK_DAYS = (3, 14, 30)


def _next_link_checkpoint_at(
    now: datetime, *, completed_day: int | None, prev_check_count: int
) -> datetime | None:
    if completed_day is not None:
        if completed_day <= 3:
            return now + timedelta(days=11)
        if completed_day <= 14:
            return now + timedelta(days=16)
        return None
    if prev_check_count <= 0:
        return now + timedelta(days=11)
    if prev_check_count == 1:
        return now + timedelta(days=16)
    return None


async def schedule_won_link_checks_in_uow(
    uow: AsyncUnitOfWork,
    *,
    prospect_id: int,
    won_at: datetime | None = None,
) -> list[dict[str, Any]]:
    """Idempotently schedule +3d, +14d, and +30d link_verify jobs for a won prospect."""
    base_now = (won_at or utcnow()).replace(tzinfo=None)
    existing = await uow.prospects.get_by_id(prospect_id)
    if existing is not None:
        updates: dict[str, Any] = {"link_next_check_at": base_now + timedelta(days=3)}
        if not existing.get("link_status"):
            updates["link_status"] = LinkStatus.PENDING.value
        await uow.prospects.update_fields(prospect_id, **updates)

    scheduled_jobs: list[dict[str, Any]] = []
    for day in _LINK_CHECK_DAYS:
        job, _ = await uow.jobs.enqueue(
            job_type="link_verify",
            payload_json=json.dumps({"prospect_id": prospect_id, "checkpoint_day": day}),
            priority=45,
            scheduled_at=base_now + timedelta(days=day),
            idempotency_key=f"link_verify:{prospect_id}:d{day}",
        )
        scheduled_jobs.append(job)
    return scheduled_jobs


async def schedule_backlink_action_checks_in_uow(
    uow: AsyncUnitOfWork,
    *,
    action_id: int,
    submitted_at: datetime | None = None,
    days: tuple[int, ...] | list[int] | None = None,
) -> list[dict[str, Any]]:
    """Idempotently schedule +3d, +14d, and +30d link_verify jobs for a submitted BacklinkAction."""
    check_days = tuple(int(d) for d in days if int(d) > 0) if days else _LINK_CHECK_DAYS
    if not check_days:
        check_days = _LINK_CHECK_DAYS
    base_now = (submitted_at or utcnow()).replace(tzinfo=None)
    existing = await uow.backlinks.get_by_id(action_id)
    if existing is not None:
        await uow.backlinks.update_fields(
            action_id,
            link_next_check_at=base_now + timedelta(days=check_days[0]),
        )

    scheduled_jobs: list[dict[str, Any]] = []
    for day in check_days:
        job, _ = await uow.jobs.enqueue(
            job_type="link_verify",
            payload_json=json.dumps({"backlink_action_id": action_id, "checkpoint_day": day}),
            priority=45,
            scheduled_at=base_now + timedelta(days=day),
            idempotency_key=f"link_verify:action:{action_id}:d{day}",
        )
        scheduled_jobs.append(job)
    return scheduled_jobs


async def check_mx_valid(domain: str) -> bool:
    """Verify domain accepts email via MX (or fallback A) DNS lookup without SMTP probes."""
    resolver = dns.asyncresolver.Resolver()
    resolver.lifetime = 5.0
    for rtype in ("MX", "A"):
        try:
            answers = await resolver.resolve(domain, rtype)
            if len(answers) > 0:
                return True
        except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN, dns.exception.DNSException):
            continue
    return False


def _clean_extracted_email(raw: str) -> str | None:
    cleaned = raw.strip().lower()
    if cleaned.startswith("mailto:"):
        cleaned = cleaned[7:].split("?", 1)[0].strip()
    if not _EMAIL_RE.fullmatch(cleaned):
        return None
    if cleaned.startswith(_IGNORED_EMAIL_PREFIXES) or cleaned.endswith(_IGNORED_EMAIL_EXTENSIONS):
        return None
    return cleaned


def extract_contacts_from_html(
    html: str, *, page_url: str, source_label: str
) -> list[dict[str, Any]]:
    """Extract candidate contacts from mailto links or visible page text."""
    soup = BeautifulSoup(html, "html.parser")
    found: list[dict[str, Any]] = []
    seen_emails: set[str] = set()

    # Priority 1: mailto links
    for a in soup.find_all("a", href=True):
        href = str(a["href"])
        if href.lower().startswith("mailto:"):
            addr = _clean_extracted_email(href)
            if addr and addr not in seen_emails:
                seen_emails.add(addr)
                name_text = a.get_text(" ", strip=True)
                contact_name = name_text if name_text and "@" not in name_text else None
                found.append(
                    {
                        "email": addr,
                        "name": contact_name,
                        "source": "mailto" if source_label == "target" else "contact_page",
                        "confidence": 0.95 if source_label == "target" else 0.85,
                    }
                )

    # Priority 2: Cloudflare XOR hex, HTML entities, and [at]/[dot] visible text
    for addr in deobfuscate_emails_from_html(html):
        cleaned = _clean_extracted_email(addr)
        if cleaned and cleaned not in seen_emails:
            seen_emails.add(cleaned)
            found.append(
                {
                    "email": cleaned,
                    "name": None,
                    "source": "contact_page" if source_label != "target" else "page_text",
                    "confidence": 0.80 if source_label != "target" else 0.75,
                }
            )

    text = soup.get_text(" ", strip=True)
    normalized = _DEOBFUSCATE_DOT_RE.sub(".", _DEOBFUSCATE_AT_RE.sub("@", text))
    for match in _EMAIL_RE.finditer(normalized):
        addr = _clean_extracted_email(match.group(1))
        if addr and addr not in seen_emails:
            seen_emails.add(addr)
            found.append(
                {
                    "email": addr,
                    "name": None,
                    "source": "contact_page" if source_label != "target" else "page_text",
                    "confidence": 0.80 if source_label != "target" else 0.75,
                }
            )

    # Secondary contact/about page links
    contact_links: list[str] = []
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        anchor_low = a.get_text(" ", strip=True).lower()
        if any(tok in href.lower() or tok in anchor_low for tok in ("contact", "about", "team")):
            abs_url = urljoin(page_url, href)
            if urlparse(abs_url).netloc == urlparse(page_url).netloc and abs_url not in contact_links:
                contact_links.append(abs_url)

    return [{"contacts": found, "contact_links": contact_links[:2]}]


def extract_outbound_links_with_sections(html: str, page_url: str) -> tuple[str | None, list[dict[str, str]]]:
    """Extract page title and outbound HTTP(S) links paired with nearest heading section."""
    soup = BeautifulSoup(html, "html.parser")
    title_el = soup.find("title")
    page_title = title_el.get_text(" ", strip=True)[:250] if title_el else None
    source_domain = urlparse(page_url).netloc.lower()

    links: list[dict[str, str]] = []
    for a in soup.find_all("a", href=True):
        abs_url = urljoin(page_url, str(a["href"]).strip())
        parsed = urlparse(abs_url)
        if parsed.scheme.lower() not in {"http", "https"}:
            continue
        if parsed.netloc.lower() == source_domain:
            continue
        anchor = a.get_text(" ", strip=True)[:200]
        if not any(kw in anchor.lower() for kw in _CONVERTER_KEYWORDS):
            continue
        heading = a.find_previous(["h1", "h2", "h3"])
        section = heading.get_text(" ", strip=True)[:200] if heading else ""
        links.append({"url": abs_url, "anchor_text": anchor, "page_section": section})
    return page_title, links


def extract_context_snippets_from_html(
    html: str, page_url: str, *, brand_terms: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Extract page title, per-link surrounding paragraph blocks, lead section/paragraph, and brand mentions."""
    soup = BeautifulSoup(html, "html.parser")
    title_el = soup.find("title")
    page_title = title_el.get_text(" ", strip=True)[:250] if title_el else None

    link_contexts: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        abs_url = urljoin(page_url, str(a["href"]).strip())
        if abs_url in link_contexts:
            continue
        block = a.find_parent(["p", "li", "td", "dd", "blockquote", "article", "section", "div"])
        snippet = block.get_text(" ", strip=True)[:400] if block else a.get_text(" ", strip=True)[:200]
        if snippet:
            link_contexts[abs_url] = snippet

    lead_heading = soup.find(["h1", "h2", "h3"])
    lead_section = lead_heading.get_text(" ", strip=True)[:200] if lead_heading else ""
    paragraphs = [
        p.get_text(" ", strip=True)
        for p in soup.find_all(["p", "li"], limit=20)
        if len(p.get_text(" ", strip=True)) >= 25
    ]
    lead_paragraph = " ".join(paragraphs[:3])[:500]

    brand_snippets: list[dict[str, str]] = []
    if brand_terms:
        low_terms = tuple(t.lower() for t in brand_terms if t.strip())
        for block in soup.find_all(["p", "li", "td", "dd", "blockquote", "div"]):
            if block.name == "div" and block.find(["p", "li"]):
                continue
            txt = block.get_text(" ", strip=True)
            low_txt = txt.lower()
            if txt and any(t in low_txt for t in low_terms):
                heading = block.find_previous(["h1", "h2", "h3"])
                sec = heading.get_text(" ", strip=True)[:200] if heading else lead_section
                brand_snippets.append({"section": sec, "paragraph": txt[:400]})
                if len(brand_snippets) >= 3:
                    break

    return {
        "page_title": page_title,
        "link_contexts": link_contexts,
        "lead_section": lead_section,
        "lead_paragraph": lead_paragraph,
        "brand_snippets": brand_snippets,
        "visible_text": soup.get_text(" ", strip=True),
    }


def _domain_matches_exclusion(domain: str, exclusions: list[str]) -> bool:
    clean = domain.strip().lower().removeprefix("www.")
    for exc in exclusions:
        norm = exc.strip().lower().removeprefix("www.")
        if norm and (clean == norm or clean.endswith(f".{norm}")):
            return True
    return False


class DiscoveryService:
    """Query queue CRUD, SSRF-safe crawling, link verification, and contact qualification."""

    def __init__(
        self,
        *,
        uow_factory: UoWFactory,
        http_client: SafeHttpClient,
        search_router: SearchRouter,
        catalog: SiteCatalogAdapter,
        bus: EventBusClient,
        settings: Settings | None = None,
        lychee_adapter: LycheeAdapter | None = None,
        email_verification: EmailVerificationService | None = None,
        seo_intel: SeoIntelProvider | None = None,
        politeness_limiter: DomainPolitenessLimiter | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._http = http_client
        self._search = search_router
        self._catalog = catalog
        self._bus = bus
        self._settings = settings or Settings()
        self._lychee = lychee_adapter or LycheeAdapter(
            binary=self._settings.lychee_bin,
            cache_dir=self._settings.lychee_cache_dir,
            http_client=http_client,
            max_links_per_page=self._settings.lychee_max_links_per_page,
        )
        self._email_verification = email_verification
        self._seo_intel: SeoIntelProvider = seo_intel or NullSeoIntelProvider()
        self._politeness = politeness_limiter

    async def _polite_get(self, url: str) -> SafeHttpResponse:
        if self._politeness is not None:
            await self._politeness.acquire(url)
            resp = await self._http.get(url, respect_politeness=False)
            await self._politeness.record_response(resp.url or url, resp.status_code, resp.headers)
            return resp
        return await self._http.get(url, respect_politeness=True)

    async def get_search_status(self) -> dict[str, Any]:
        date_pt = current_pacific_date_str()
        async with self._uow_factory() as uow:
            used = await uow.config.get_counter(f"cse_quota:{date_pt}")
        limit = self._settings.google_cse_daily_limit
        cse_enabled = "google_cse" in self._search.configured_providers
        return {
            "providers": self._search.configured_providers,
            "google_cse": {
                "enabled": cse_enabled,
                "date_pt": date_pt,
                "used": used,
                "daily_limit": limit,
                "remaining": max(0, limit - used),
            },
        }

    async def test_search(
        self,
        *,
        query: str,
        limit: int = 10,
        provider_hint: str | None = None,
        bypass_cache: bool = False,
    ) -> dict[str, Any]:
        results, cached = await self._search.search_with_meta(
            query.strip(),
            limit=min(limit, 10),
            provider_hint=provider_hint,
            bypass_cache=bypass_cache,
        )
        status = await self.get_search_status()
        return {
            "query": query.strip(),
            "provider_used": results[0].provider if results else None,
            "cached": cached,
            "results": [
                {
                    "url": r.url,
                    "title": r.title,
                    "snippet": r.snippet,
                    "rank": r.rank,
                    "provider": r.provider,
                }
                for r in results
            ],
            "status": status,
        }

    async def list_queries(self) -> list[dict[str, Any]]:
        async with self._uow_factory() as uow:
            return await uow.queries.list_all()

    async def create_query(
        self,
        *,
        query_text: str,
        category: str = "broken_link",
        provider_hint: str | None = None,
        priority: int = 50,
        cadence_hours: int = 168,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            q = await uow.queries.create(
                query_text=query_text,
                category=category,
                provider_hint=provider_hint,
                priority=priority,
                cadence_hours=cadence_hours,
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="query.created",
                entity_type="query_queue",
                entity_id=q["id"],
                after=q,
            )
        return q

    async def update_query(
        self,
        query_id: int,
        updates: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            before = await uow.queries.get_by_id(query_id)
            if before is None:
                raise NotFoundError(f"Query #{query_id} not found")
            after = await uow.queries.update_fields(query_id, **updates)
            assert after is not None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="query.updated",
                entity_type="query_queue",
                entity_id=query_id,
                before=before,
                after=after,
            )
        return after

    async def delete_query(
        self,
        query_id: int,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> bool:
        async with self._uow_factory() as uow:
            before = await uow.queries.get_by_id(query_id)
            if before is None:
                return False
            deleted = await uow.queries.delete_by_id(query_id)
            if deleted:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="query.deleted",
                    entity_type="query_queue",
                    entity_id=query_id,
                    before=before,
                )
        return deleted

    async def check_broken_link(self, url: str) -> dict[str, Any]:
        """Check URL via HEAD with streaming GET fallback and soft-404 detection."""
        for attempt in range(2):
            try:
                resp: SafeHttpResponse = await self._http.head(url)
                if resp.status_code in {403, 405, 501}:
                    resp = await self._http.get(url, max_read_bytes=8192)
                if resp.status_code >= 500 and attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                if resp.status_code >= 400:
                    return {"is_broken": True, "status": resp.status_code, "reason": f"HTTP {resp.status_code}"}
                if resp.status_code == 200 and resp.text:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    title = soup.find("title")
                    if title and _SOFT_404_RE.search(title.get_text(" ", strip=True)):
                        return {"is_broken": True, "status": 200, "reason": "SOFT_404"}
                return {"is_broken": False, "status": resp.status_code, "reason": "OK"}
            except SSRFBlockedError:
                return {"is_broken": False, "status": 0, "reason": "SSRF_OR_DNS_BLOCKED"}
            except Exception as exc:
                if attempt == 0:
                    await asyncio.sleep(0.5)
                    continue
                return {"is_broken": True, "status": 0, "reason": f"NETWORK_ERROR: {type(exc).__name__}"}
        return {"is_broken": False, "status": 0, "reason": "UNKNOWN"}

    async def discover_contact(self, html: str, page_url: str) -> dict[str, Any]:
        """Tiered contact discovery: mailto -> /contact|/about pages -> needs_review (no fake fabrication)."""
        parsed = extract_contacts_from_html(html, page_url=page_url, source_label="target")[0]
        contacts: list[dict[str, Any]] = list(parsed["contacts"])
        contact_links: list[str] = list(parsed["contact_links"])

        for link in contact_links[:2]:
            try:
                sub_resp = await self._polite_get(link)
                if sub_resp.status_code < 400:
                    sub_parsed = extract_contacts_from_html(
                        sub_resp.text, page_url=link, source_label="contact_page"
                    )[0]
                    contacts.extend(sub_parsed["contacts"])
            except Exception:
                continue

        if contacts:
            by_email: dict[str, dict[str, Any]] = {}
            for item in contacts:
                em = str(item.get("email") or "").strip().lower()
                if not em:
                    continue
                conf = float(item.get("confidence") or 0.0)
                prev = by_email.get(em)
                if prev is None or conf > float(prev.get("confidence") or 0.0):
                    by_email[em] = {**item, "email": em, "confidence": conf}
            unique_contacts = sorted(
                by_email.values(), key=lambda c: float(c["confidence"]), reverse=True
            )
            if unique_contacts:
                best = unique_contacts[0]
                return {
                    "email": best["email"],
                    "name": best["name"],
                    "source": best["source"],
                    "confidence": float(best["confidence"]),
                    "contact_form_urls": contact_links,
                    "all_contacts": unique_contacts,
                }

        # Fallback: if <meta name="author"> exists and domain_email_intel has a learned pattern,
        # generate a pattern_guess candidate (never auto-approved; always verified next).
        soup = BeautifulSoup(html, "html.parser")
        author_meta = soup.find("meta", attrs={"name": re.compile(r"^author$", re.IGNORECASE)})
        author_name = (
            str(author_meta.get("content") or "").strip() if author_meta else ""
        )
        domain = canonical_domain(page_url)
        if author_name and domain:
            async with self._uow_factory() as uow:
                intel = await uow.domain_intel.get_by_domain(domain)
            if intel and intel.get("learned_pattern"):
                candidate = generate_pattern_candidate(
                    author_name, domain, str(intel["learned_pattern"])
                )
                if candidate:
                    guess_entry = {
                        "email": candidate,
                        "name": author_name,
                        "source": "pattern_guess",
                        "confidence": min(0.55, float(intel.get("pattern_confidence") or 0.5)),
                    }
                    return {
                        "email": candidate,
                        "name": author_name,
                        "source": "pattern_guess",
                        "confidence": guess_entry["confidence"],
                        "contact_form_urls": contact_links,
                        "all_contacts": [guess_entry],
                    }

        return {
            "email": None,
            "name": None,
            "source": "role_fallback",
            "confidence": 0.25 if contact_links else 0.0,
            "contact_form_urls": contact_links,
            "all_contacts": [],
        }

    async def _verify_discovered_contact(
        self, html: str, page_url: str, domain: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Extract and verify page contact details once per fetched page."""
        contact_info = await self.discover_contact(html, page_url)
        email_addr = contact_info["email"]
        verif_status = EmailVerificationStatus.GUESS
        verif_provider: str | None = None
        verif_at = None
        verif_catch_all: bool | None = None
        verif_mx_provider: str | None = None
        verif_detail: str | None = None
        mx_valid: bool | None = None
        deliverability_score = 0.0

        if email_addr:
            if self._email_verification is not None:
                try:
                    vres = await self._email_verification.verify_email(
                        str(email_addr),
                        contact_source=str(contact_info.get("source") or "unknown"),
                        contact_confidence=float(contact_info.get("confidence") or 0.0),
                        contact_name=str(contact_info["name"]) if contact_info.get("name") else None,
                    )
                    verif_status = vres.status
                    verif_provider = vres.provider
                    verif_at = vres.checked_at
                    verif_catch_all = vres.is_catch_all
                    verif_mx_provider = vres.mx_provider
                    verif_detail = vres.detail
                    deliverability_score = float(vres.deliverability_score)
                    mx_valid = vres.mx_provider not in {None, "none"}
                    if (
                        contact_info.get("name")
                        and contact_info.get("source") != "pattern_guess"
                        and verif_status != EmailVerificationStatus.INVALID
                    ):
                        canon_dom = canonical_domain(domain or page_url)
                        await self._email_verification.record_known_contact_pattern(
                            domain=canon_dom,
                            full_name=str(contact_info["name"]),
                            email=str(email_addr),
                        )
                        for extra in (contact_info.get("all_contacts") or [])[1:]:
                            extra_email = str(extra.get("email") or "").strip().lower()
                            extra_name = str(extra.get("name") or "").strip()
                            if (
                                extra_email
                                and extra_name
                                and extra.get("source") != "pattern_guess"
                            ):
                                await self._email_verification.record_known_contact_pattern(
                                    domain=canon_dom,
                                    full_name=extra_name,
                                    email=extra_email,
                                )
                except TransientVerificationError as exc:
                    verif_status = EmailVerificationStatus.GUESS
                    verif_provider = "transient_error"
                    verif_detail = str(exc)[:300]
            else:
                mx_valid = await check_mx_valid(str(email_addr).split("@", 1)[1])

        return contact_info, {
            "email": email_addr,
            "verif_status": verif_status,
            "verif_provider": verif_provider,
            "verif_at": verif_at,
            "verif_catch_all": verif_catch_all,
            "verif_mx_provider": verif_mx_provider,
            "verif_detail": verif_detail,
            "mx_valid": mx_valid,
            "deliverability_score": deliverability_score,
        }

    async def _persist_discovered_prospect(
        self,
        *,
        domain: str,
        target_url: str,
        broken_url: str | None,
        broken_http_status: int | None,
        page_title: str | None,
        page_section: str | None,
        anchor_text: str | None,
        best_match: Any | None,
        contact_info: dict[str, Any],
        verif: dict[str, Any],
        discovery_mode: str,
        source_query_id: int | None,
        notes_data: dict[str, Any],
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any] | None:
        email_addr = str(verif["email"]).strip().lower() if verif["email"] else None
        verif_status: EmailVerificationStatus = verif["verif_status"]
        if verif_status == EmailVerificationStatus.INVALID:
            return None

        canon_dom = canonical_domain(domain or target_url) or domain.strip().lower()
        clean_target = clean_url(target_url)
        clean_broken = clean_url(broken_url) if broken_url else None
        canon_key = compute_prospect_canonical_key(clean_target, clean_broken)
        all_contacts = [
            {
                "email": str(c.get("email") or "").strip().lower(),
                "name": c.get("name"),
                "source": str(c.get("source") or "unknown"),
                "confidence": float(c.get("confidence") or 0.0),
            }
            for c in (contact_info.get("all_contacts") or [])
            if c.get("email")
        ]
        secondary_contacts = [
            c for c in all_contacts if not email_addr or c["email"] != email_addr
        ]

        async with self._uow_factory() as uow:
            existing = await uow.prospects.find_by_canonical_key(canon_key)
            if existing is None:
                existing = await uow.prospects.find_by_target_and_broken(
                    clean_target, clean_broken
                )
            if existing is not None:
                existing_primary = str(existing.get("contact_email") or "").strip().lower()
                existing_sec: list[dict[str, Any]] = list(existing.get("secondary_contacts") or [])
                seen_emails = {
                    str(c.get("email") or "").strip().lower()
                    for c in existing_sec
                    if isinstance(c, dict) and c.get("email")
                }
                if existing_primary:
                    seen_emails.add(existing_primary)

                updates: dict[str, Any] = {}
                if not existing.get("canonical_key"):
                    updates["canonical_key"] = canon_key
                added_sec = False
                if not existing_primary and email_addr:
                    updates["contact_email"] = email_addr
                    updates["contact_name"] = contact_info.get("name")
                    updates["contact_source"] = str(contact_info.get("source") or "unknown")
                    updates["contact_confidence"] = float(contact_info.get("confidence") or 0.0)
                    updates["mx_valid"] = verif["mx_valid"]
                    updates["email_verification_status"] = verif_status.value
                    updates["email_verification_provider"] = verif["verif_provider"]
                    updates["email_verified_at"] = verif["verif_at"] or (
                        utcnow() if verif["verif_provider"] else None
                    )
                    updates["email_is_catch_all"] = verif["verif_catch_all"]
                    updates["email_mx_provider"] = verif["verif_mx_provider"]
                    updates["email_verification_detail"] = verif["verif_detail"]
                    updates["deliverability_score"] = float(verif["deliverability_score"])
                    seen_emails.add(email_addr)
                for c in all_contacts:
                    if c["email"] and c["email"] not in seen_emails:
                        existing_sec.append(c)
                        seen_emails.add(c["email"])
                        added_sec = True
                if added_sec:
                    updates["secondary_contacts_json"] = json.dumps(existing_sec)
                if updates:
                    await uow.prospects.update_fields(int(existing["id"]), **updates)
                    await uow.audit.record(
                        correlation_id=correlation_id,
                        actor_id=actor_id,
                        actor_scope=actor_scope,
                        action="prospect.merged_contacts",
                        entity_type="prospect",
                        entity_id=existing["id"],
                        after={"merged_fields": sorted(updates.keys()), "secondary_count": len(existing_sec)},
                    )
                return None

            sup = await uow.suppression.find_matching_values(email_addr or canon_dom)
            if email_addr:
                sup |= await uow.suppression.find_matching_values(canon_dom)
            decision = GuardrailPolicyEngine.evaluate(
                "prospect.create",
                PolicyContext(
                    actor_id=actor_id,
                    target_email=email_addr,
                    target_domain=canon_dom,
                    suppressed_values=sup,
                ),
                RuntimeConfig(),
            )
            if not decision.allowed:
                return None

            is_qualified = bool(
                email_addr
                and verif_status == EmailVerificationStatus.VERIFIED
                and best_match is not None
            )
            status = (
                ProspectStatus.QUALIFIED.value
                if is_qualified
                else ProspectStatus.NEEDS_REVIEW.value
            )
            td = await ensure_target_domain_in_uow(
                uow,
                canon_dom,
                display_name=page_title[:255] if page_title else None,
            )
            created, was_inserted = await uow.prospects.create_or_get(
                Prospect(
                    target_domain_id=int(td["id"]) if td else None,
                    domain=canon_dom,
                    target_url=clean_target,
                    broken_url=clean_broken,
                    canonical_key=canon_key,
                    broken_http_status=broken_http_status,
                    page_title=page_title,
                    page_section=page_section,
                    anchor_text=anchor_text,
                    suggested_tool_slug=best_match.slug if best_match else None,
                    suggested_tool_url=best_match.url if best_match else None,
                    contact_email=email_addr,
                    contact_name=contact_info["name"],
                    contact_source=str(contact_info["source"]),
                    contact_confidence=float(contact_info["confidence"]),
                    secondary_contacts_json=json.dumps(secondary_contacts),
                    mx_valid=verif["mx_valid"],
                    email_verification_status=verif_status.value,
                    email_verification_provider=verif["verif_provider"],
                    email_verified_at=verif["verif_at"]
                    or (utcnow() if verif["verif_provider"] else None),
                    email_is_catch_all=verif["verif_catch_all"],
                    email_mx_provider=verif["verif_mx_provider"],
                    email_verification_detail=verif["verif_detail"],
                    deliverability_score=float(verif["deliverability_score"]),
                    discovery_mode=discovery_mode,
                    status=status,
                    source_query_id=source_query_id,
                    notes=json.dumps(notes_data),
                )
            )
            if not was_inserted:
                return None
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="prospect.discovered",
                entity_type="prospect",
                entity_id=created["id"],
                after=created,
            )
            return created

    async def scan_url_lychee(
        self,
        url: str,
        *,
        source_query_id: int | None = None,
        persist: bool = True,
        require_converter_anchor: bool = False,
        discovery_mode: str = "broken_link",
        topic_min_score: float = 0.15,
        actor_id: str = "system",
        actor_scope: str = "agent:mcp",
        correlation_id: str = "lychee-scan",
    ) -> dict[str, Any]:
        """Fetch a page via SafeHttpClient, scan links with LycheeAdapter, verify contacts, and persist."""
        domain = canonical_domain(url)
        if not domain:
            return {
                "url": url,
                "status_code": 0,
                "engine": "none",
                "broken_links": [],
                "prospects_created": 0,
                "prospects": [],
            }

        try:
            page_resp = await self._polite_get(url)
        except RobotsDisallowedError:
            return {
                "url": url,
                "status_code": 403,
                "engine": "robots_disallowed",
                "broken_links": [],
                "prospects_created": 0,
                "prospects": [],
            }
        if page_resp.status_code >= 400:
            return {
                "url": page_resp.url,
                "status_code": page_resp.status_code,
                "engine": "skipped_http_error",
                "broken_links": [],
                "prospects_created": 0,
                "prospects": [],
            }

        ctx_info = extract_context_snippets_from_html(page_resp.text, page_resp.url)
        link_contexts: dict[str, str] = ctx_info["link_contexts"]

        scan_res = await self._lychee.scan_html(page_resp.text, base_url=page_resp.url)
        broken_items = scan_res.broken_links
        if require_converter_anchor:
            broken_items = [
                b
                for b in broken_items
                if any(kw in b.anchor_text.lower() for kw in _CONVERTER_KEYWORDS)
            ]

        if not broken_items and discovery_mode != "topic_match":
            return {
                "url": page_resp.url,
                "status_code": page_resp.status_code,
                "engine": scan_res.engine,
                "checked_links": scan_res.checked_count,
                "filtered_unsafe_links": scan_res.filtered_unsafe_count,
                "broken_links": [],
                "prospects_created": 0,
                "prospects": [],
            }

        contact_info, verif = await self._verify_discovered_contact(
            page_resp.text, page_resp.url, domain
        )
        verif_status: EmailVerificationStatus = verif["verif_status"]
        verif_provider = verif["verif_provider"]
        verif_mx_provider = verif["verif_mx_provider"]

        created_prospects: list[dict[str, Any]] = []
        broken_summary: list[dict[str, Any]] = []

        for finding in broken_items[:10]:
            para_ctx = link_contexts.get(finding.url, "")
            matches = await self._catalog.search(
                anchor_text=finding.anchor_text,
                page_section=finding.page_section,
                broken_url=finding.url,
                page_title=scan_res.page_title,
                context_text=para_ctx,
                limit=1,
            )
            # Filter out weak generic overlaps (e.g. ~0.002 on 'converter' alone)
            best_match = matches[0] if matches and matches[0].score >= 0.1 else None
            broken_summary.append(
                {
                    "broken_url": finding.url,
                    "status_code": finding.status_code,
                    "reason": finding.reason,
                    "anchor_text": finding.anchor_text,
                    "page_section": finding.page_section,
                    "suggested_tool_url": best_match.url if best_match else None,
                    "catalog_score": best_match.score if best_match else 0.0,
                }
            )
            if not persist or verif_status == EmailVerificationStatus.INVALID:
                continue

            notes_data = {
                "contact_form_urls": contact_info["contact_form_urls"],
                "broken_reason": finding.reason,
                "catalog_score": best_match.score if best_match else 0.0,
                "discovery_engine": scan_res.engine,
                "discovery_mode": discovery_mode,
            }
            created = await self._persist_discovered_prospect(
                domain=domain,
                target_url=page_resp.url,
                broken_url=finding.url,
                broken_http_status=finding.status_code,
                page_title=scan_res.page_title,
                page_section=finding.page_section or None,
                anchor_text=finding.anchor_text or None,
                best_match=best_match,
                contact_info=contact_info,
                verif=verif,
                discovery_mode=discovery_mode,
                source_query_id=source_query_id,
                notes_data=notes_data,
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
            if created is not None:
                created_prospects.append(created)

        # Context-aware page-level topic matching when no broken link matched
        if not broken_items and discovery_mode == "topic_match":
            lead_section = str(ctx_info.get("lead_section") or "")
            lead_para = str(ctx_info.get("lead_paragraph") or "")
            topic_matches = await self._catalog.search(
                anchor_text=None,
                page_section=lead_section,
                broken_url=None,
                page_title=scan_res.page_title,
                context_text=lead_para,
                limit=1,
            )
            best_topic = (
                topic_matches[0]
                if topic_matches and topic_matches[0].score >= topic_min_score
                else None
            )
            if persist and best_topic is not None and verif_status != EmailVerificationStatus.INVALID:
                notes_data = {
                    "contact_form_urls": contact_info["contact_form_urls"],
                    "catalog_score": best_topic.score,
                    "discovery_engine": scan_res.engine,
                    "discovery_mode": "topic_match",
                    "matched_paragraph": lead_para[:220],
                }
                created = await self._persist_discovered_prospect(
                    domain=domain,
                    target_url=page_resp.url,
                    broken_url=None,
                    broken_http_status=None,
                    page_title=scan_res.page_title,
                    page_section=lead_section or None,
                    anchor_text=None,
                    best_match=best_topic,
                    contact_info=contact_info,
                    verif=verif,
                    discovery_mode="topic_match",
                    source_query_id=source_query_id,
                    notes_data=notes_data,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    correlation_id=correlation_id,
                )
                if created is not None:
                    created_prospects.append(created)

        return {
            "url": page_resp.url,
            "status_code": page_resp.status_code,
            "engine": scan_res.engine,
            "discovery_mode": discovery_mode,
            "checked_links": scan_res.checked_count,
            "filtered_unsafe_links": scan_res.filtered_unsafe_count,
            "contact": {
                **contact_info,
                "verification_status": verif_status.value,
                "verification_provider": verif_provider,
                "mx_provider": verif_mx_provider,
                "deliverability_score": verif["deliverability_score"],
            },
            "broken_links": broken_summary,
            "prospects_created": len(created_prospects),
            "prospects": created_prospects,
        }

    async def discover_unlinked_brand_mentions(
        self,
        *,
        query: str | None = None,
        source_query_id: int | None = None,
        limit: int = 10,
        persist: bool = True,
        actor_id: str = "worker:discovery",
        actor_scope: str = "worker",
        correlation_id: str = "brand-mention",
    ) -> dict[str, Any]:
        """Find pages mentioning site_name/site_domain without linking to site_domain."""
        site_name = self._settings.site_name.strip()
        site_domain = self._settings.site_domain.strip().lower().removeprefix("www.")
        excluded = [site_domain, *self._settings.brand_mention_exclude_domains]

        base_query = (query or f'"{site_name}" -site:{site_domain}').strip()
        for ex_dom in self._settings.brand_mention_exclude_domains:
            token = f"-site:{ex_dom}"
            if token not in base_query.lower():
                base_query = f"{base_query} {token}"

        try:
            search_results = await self._search.search(base_query, limit=limit)
        except Exception as exc:
            logger.warning("brand_mention_search_failed", query=base_query, error=str(exc))
            search_results = []

        scanned = 0
        skipped_linked = 0
        skipped_noise = 0
        created_prospects: list[dict[str, Any]] = []

        for sr in search_results:
            domain = canonical_domain(sr.url)
            if not domain or _domain_matches_exclusion(domain, excluded):
                skipped_noise += 1
                continue

            try:
                page_resp = await self._polite_get(sr.url)
            except Exception:
                continue
            if page_resp.status_code >= 400:
                continue
            scanned += 1

            backlink_check = await self._lychee.verify_domain_backlinks(
                page_resp.text,
                base_url=page_resp.url,
                target_domain=site_domain,
            )
            if backlink_check["status"] != "missing":
                skipped_linked += 1
                continue

            ctx_info = extract_context_snippets_from_html(
                page_resp.text, page_resp.url, brand_terms=(site_name, site_domain)
            )
            visible_low = str(ctx_info.get("visible_text") or "").lower()
            has_domain_mention = site_domain in visible_low
            has_name_mention = site_name.lower() in visible_low
            if not (has_domain_mention or has_name_mention):
                skipped_noise += 1
                continue

            snippets = ctx_info.get("brand_snippets") or []
            mention_section = str(snippets[0]["section"]) if snippets else str(ctx_info.get("lead_section") or "")
            mention_para = str(snippets[0]["paragraph"]) if snippets else str(ctx_info.get("lead_paragraph") or "")
            matches = await self._catalog.search(
                anchor_text=site_name,
                page_section=mention_section,
                broken_url=None,
                page_title=ctx_info.get("page_title"),
                context_text=mention_para,
                limit=1,
            )
            best_match = matches[0] if matches and matches[0].score >= 0.1 else None
            # Prevent false-positive homonyms (e.g. toolbox24.at): require explicit domain mention OR strong catalog overlap
            if not has_domain_mention and (best_match is None or best_match.score < 0.20):
                skipped_noise += 1
                continue

            if not persist:
                continue

            contact_info, verif = await self._verify_discovered_contact(
                page_resp.text, page_resp.url, domain
            )
            notes_data = {
                "contact_form_urls": contact_info["contact_form_urls"],
                "catalog_score": best_match.score if best_match else 0.0,
                "discovery_mode": "brand_mention",
                "has_domain_mention": has_domain_mention,
                "mention_snippet": mention_para[:220],
            }
            created = await self._persist_discovered_prospect(
                domain=domain,
                target_url=page_resp.url,
                broken_url=None,
                broken_http_status=None,
                page_title=ctx_info.get("page_title"),
                page_section=mention_section or None,
                anchor_text=site_domain if has_domain_mention else site_name,
                best_match=best_match,
                contact_info=contact_info,
                verif=verif,
                discovery_mode="brand_mention",
                source_query_id=source_query_id,
                notes_data=notes_data,
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
            if created is not None:
                created_prospects.append(created)

        return {
            "mode": "brand_mention",
            "query": base_query,
            "scanned": scanned,
            "skipped_already_linked": skipped_linked,
            "skipped_noise": skipped_noise,
            "prospects_created": len(created_prospects),
            "prospects": created_prospects,
        }

    async def discover_competitor_resources(
        self,
        *,
        keyword_or_domain: str,
        source_query_id: int | None = None,
        limit: int = 10,
        max_competitors: int = 3,
        persist: bool = True,
        actor_id: str = "worker:discovery",
        actor_scope: str = "worker",
        correlation_id: str = "competitor-resource",
    ) -> dict[str, Any]:
        """Harvest competitor resource pages via DataForSEO SERP+backlinks (or SearchRouter fallback)."""
        clean_input = keyword_or_domain.strip()
        site_domain = self._settings.site_domain.strip().lower().removeprefix("www.")
        candidate_urls: list[str] = []
        competitor_domains: list[str] = []
        engine_used = "search_fallback"

        looks_like_domain = "." in clean_input and " " not in clean_input
        if self._seo_intel.is_configured():
            engine_used = self._seo_intel.provider_name
            if looks_like_domain:
                competitor_domains = [clean_input.lower().removeprefix("www.")]
            else:
                try:
                    serp_entries = await self._seo_intel.fetch_serp_competitors(
                        clean_input, limit=max_competitors + 2
                    )
                    for entry in serp_entries:
                        comp_dom = entry.domain.strip().lower().removeprefix("www.")
                        if comp_dom and comp_dom != site_domain and comp_dom not in competitor_domains:
                            competitor_domains.append(comp_dom)
                        if len(competitor_domains) >= max_competitors:
                            break
                except Exception as exc:
                    logger.warning("competitor_serp_failed", input=clean_input, error=str(exc))

            for comp_dom in competitor_domains[:max_competitors]:
                try:
                    bl_pages = await self._seo_intel.fetch_backlink_pages(
                        comp_dom, limit=max(5, limit)
                    )
                    for bp in bl_pages:
                        from_dom = bp.domain_from.strip().lower().removeprefix("www.")
                        if from_dom == site_domain or from_dom == comp_dom:
                            continue
                        if bp.url_from not in candidate_urls:
                            candidate_urls.append(bp.url_from)
                except Exception as exc:
                    logger.warning("competitor_backlinks_failed", domain=comp_dom, error=str(exc))

        if not candidate_urls:
            fallback_query = (
                f'"{clean_input}" (resources OR links OR tools) -site:{clean_input} -site:{site_domain}'
                if looks_like_domain
                else f'intitle:resources "{clean_input}" -site:{site_domain}'
            )
            try:
                sr_list = await self._search.search(fallback_query, limit=limit)
                candidate_urls = [sr.url for sr in sr_list]
            except Exception as exc:
                logger.warning("competitor_fallback_search_failed", error=str(exc))

        created_prospects: list[dict[str, Any]] = []
        scanned = 0
        for target_u in candidate_urls[:limit]:
            dom = canonical_domain(target_u)
            if not dom or dom == site_domain:
                continue
            scanned += 1
            try:
                scan_out = await self.scan_url_lychee(
                    target_u,
                    source_query_id=source_query_id,
                    persist=persist,
                    require_converter_anchor=False,
                    discovery_mode="competitor_resource",
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    correlation_id=correlation_id,
                )
                created_prospects.extend(scan_out.get("prospects") or [])
            except Exception:
                continue

        return {
            "mode": "competitor_resource",
            "engine": engine_used,
            "competitor_domains": competitor_domains,
            "urls_scanned": scanned,
            "prospects_created": len(created_prospects),
            "prospects": created_prospects,
        }

    async def run_queries(
        self,
        *,
        query_ids: list[int] | None = None,
        max_queries: int = 3,
        max_results_per_query: int = 10,
    ) -> dict[str, Any]:
        """Execute discovery across broken_link, brand_mention, competitor_resource, and topic_match queries."""
        async with self._uow_factory() as uow:
            if query_ids:
                queries = [q for qid in query_ids if (q := await uow.queries.get_by_id(qid)) is not None]
            else:
                queries = await uow.queries.get_due_queries(max_queries)

        prospects_created = 0
        queries_processed = 0

        for q in queries[:max_queries]:
            queries_processed += 1
            added_for_query = 0
            category = str(q.get("category") or "broken_link").strip().lower()

            if category == "brand_mention":
                res = await self.discover_unlinked_brand_mentions(
                    query=str(q["query_text"]),
                    source_query_id=int(q["id"]),
                    limit=max_results_per_query,
                    persist=True,
                    actor_id="worker:discovery",
                    actor_scope="worker",
                    correlation_id=f"query:{q['id']}",
                )
                added_for_query = int(res["prospects_created"])
                prospects_created += added_for_query
            elif category == "competitor_resource":
                res = await self.discover_competitor_resources(
                    keyword_or_domain=str(q["query_text"]),
                    source_query_id=int(q["id"]),
                    limit=max_results_per_query,
                    persist=True,
                    actor_id="worker:discovery",
                    actor_scope="worker",
                    correlation_id=f"query:{q['id']}",
                )
                added_for_query = int(res["prospects_created"])
                prospects_created += added_for_query
            else:
                is_topic = category == "topic_match"
                try:
                    search_results = await self._search.search(
                        q["query_text"],
                        limit=max_results_per_query,
                        provider_hint=q.get("provider_hint"),
                    )
                except Exception as exc:
                    logger.warning("discovery_search_failed", query_id=q["id"], error=str(exc))
                    search_results = []

                for sr in search_results:
                    domain = canonical_domain(sr.url)
                    if not domain:
                        continue

                    try:
                        scan_out = await self.scan_url_lychee(
                            sr.url,
                            source_query_id=int(q["id"]),
                            persist=True,
                            require_converter_anchor=not is_topic,
                            discovery_mode="topic_match" if is_topic else "broken_link",
                            actor_id="worker:discovery",
                            actor_scope="worker",
                            correlation_id=f"query:{q['id']}",
                        )
                        created_count = int(scan_out["prospects_created"])
                        added_for_query += created_count
                        prospects_created += created_count
                    except Exception:
                        continue

            async with self._uow_factory() as uow:
                await uow.queries.mark_run_completed(int(q["id"]), added_for_query)

        return {
            "queries_processed": queries_processed,
            "prospects_created": prospects_created,
        }

    async def schedule_won_link_checks(
        self,
        prospect_id: int,
        *,
        won_at: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Schedule +3d/+14d/+30d link_verify jobs for an existing won prospect."""
        async with self._uow_factory() as uow:
            prospect = await uow.prospects.get_by_id(prospect_id)
            if prospect is None:
                raise NotFoundError(f"Prospect #{prospect_id} not found")
            return await schedule_won_link_checks_in_uow(
                uow, prospect_id=prospect_id, won_at=won_at
            )

    async def verify_won_prospect_link(
        self,
        prospect_id: int,
        *,
        checkpoint_day: int | None = None,
        force: bool = False,
        actor_id: str = "worker:link_verify",
        actor_scope: str = "worker",
        correlation_id: str = "link-verify",
    ) -> dict[str, Any]:
        """Fetch a won prospect's target_url and verify active/nofollow/missing/unreachable link state."""
        async with self._uow_factory() as uow:
            prospect = await uow.prospects.get_by_id(prospect_id)
        if prospect is None:
            raise NotFoundError(f"Prospect #{prospect_id} not found")
        if prospect["status"] != ProspectStatus.WON.value:
            return {
                "prospect_id": prospect_id,
                "skipped": True,
                "reason": f"status:{prospect['status']}",
            }

        now = utcnow()
        last_verified = prospect.get("link_verified_at")
        if (
            not force
            and isinstance(last_verified, datetime)
            and (now - last_verified) < timedelta(hours=6)
        ):
            return {
                "prospect_id": prospect_id,
                "skipped": True,
                "reason": "recently_verified",
                "link_status": prospect.get("link_status"),
            }

        prev_status = prospect.get("link_status")
        prev_count = int(prospect.get("link_check_count") or 0)
        target_url = str(prospect["target_url"])

        new_status: str
        found_url: str | None = None
        engine = "none"
        detail = ""

        try:
            resp = await self._http.get(target_url)
            if resp.status_code in {404, 410}:
                new_status = LinkStatus.MISSING.value
                engine = "http_status"
                detail = f"http_{resp.status_code}"
            elif resp.status_code >= 400:
                new_status = LinkStatus.UNREACHABLE.value
                engine = "http_status"
                detail = f"http_{resp.status_code}"
            else:
                res = await self._lychee.verify_domain_backlinks(
                    resp.text,
                    base_url=resp.url,
                    target_domain=self._settings.site_domain,
                )
                new_status = str(res["status"])
                found_url = str(res["found_url"]) if res.get("found_url") else None
                engine = str(res.get("engine") or "lychee")
                detail = (
                    f"found={len(res.get('found_urls') or [])};"
                    f"broken={len(res.get('broken_target_urls') or [])}"
                )
        except SSRFBlockedError as exc:
            new_status = LinkStatus.MISSING.value
            engine = "ssrf_blocked"
            detail = f"ssrf_blocked:{str(exc)[:120]}"
        except Exception as exc:
            new_status = LinkStatus.UNREACHABLE.value
            engine = "network_error"
            detail = f"{type(exc).__name__}:{str(exc)[:120]}"

        next_check = _next_link_checkpoint_at(
            now, completed_day=checkpoint_day, prev_check_count=prev_count
        )
        if (
            new_status == LinkStatus.UNREACHABLE.value
            and prev_status != LinkStatus.UNREACHABLE.value
            and next_check is None
        ):
            next_check = now + timedelta(days=1)

        new_count = prev_count + 1
        alert_payload: dict[str, Any] | None = None
        if prev_status == LinkStatus.LIVE.value and new_status == LinkStatus.MISSING.value:
            alert_payload = {
                "severity": "warning",
                "title": f"Backlink Lost: {prospect['domain']}",
                "details": f"Prospect #{prospect_id} ({target_url}) changed live -> missing ({detail})",
            }
        elif prev_status == LinkStatus.LIVE.value and new_status == LinkStatus.NOFOLLOW.value:
            alert_payload = {
                "severity": "warning",
                "title": f"Backlink Downgraded to Nofollow: {prospect['domain']}",
                "details": f"Prospect #{prospect_id} ({target_url}) now carries rel=nofollow ({found_url or ''})",
            }
        elif (
            new_status == LinkStatus.UNREACHABLE.value
            and prev_status == LinkStatus.UNREACHABLE.value
        ):
            alert_payload = {
                "severity": "warning",
                "title": f"Backlink Target Unreachable (2x): {prospect['domain']}",
                "details": f"Prospect #{prospect_id} ({target_url}) failed 2 consecutive checks ({detail})",
            }
        elif new_status == LinkStatus.MISSING.value:
            updated_ref = prospect.get("updated_at")
            elapsed_days = (
                checkpoint_day
                if checkpoint_day is not None
                else (
                    max(0, (now - updated_ref).days)
                    if isinstance(updated_ref, datetime)
                    else 0
                )
            )
            if elapsed_days >= 14 or new_count >= 2:
                alert_payload = {
                    "severity": "warning",
                    "title": f"Backlink Still Missing (>={max(14, elapsed_days)}d): {prospect['domain']}",
                    "details": f"Prospect #{prospect_id} ({target_url}) missing link to {self._settings.site_domain} ({detail})",
                }
            else:
                alert_payload = {
                    "severity": "info",
                    "title": f"Backlink Not Yet Live (+3d): {prospect['domain']}",
                    "details": f"Prospect #{prospect_id} ({target_url}) has no link yet ({detail})",
                }

        async with self._uow_factory() as uow:
            updated = await uow.prospects.update_fields(
                prospect_id,
                link_status=new_status,
                link_verified_at=now,
                link_found_url=found_url,
                link_check_count=new_count,
                link_next_check_at=next_check,
            )
            if updated and updated.get("target_domain_id"):
                await uow.target_domains.recompute_link_counts(int(updated["target_domain_id"]))
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="prospect.link_verified",
                entity_type="prospect",
                entity_id=prospect_id,
                before={"link_status": prev_status, "link_check_count": prev_count},
                after={
                    "link_status": new_status,
                    "link_found_url": found_url,
                    "link_check_count": new_count,
                    "detail": detail,
                },
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "prospect.updated", "payload": updated},
            )
            if alert_payload is not None:
                await uow.outbox.emit("telegram.alert", alert_payload)

        return {
            "prospect_id": prospect_id,
            "target_url": target_url,
            "previous_status": prev_status,
            "link_status": new_status,
            "link_found_url": found_url,
            "link_check_count": new_count,
            "next_check_at": next_check.isoformat() if next_check else None,
            "alert_sent": alert_payload is not None,
            "engine": engine,
            "detail": detail,
        }

    async def verify_due_won_links(
        self,
        *,
        limit: int = 25,
        overdue_grace_hours: int = 6,
        actor_id: str = "worker:link_verify",
        actor_scope: str = "worker",
        correlation_id: str = "link-verify-batch",
    ) -> dict[str, Any]:
        """Sweep overdue won prospects needing backlink verification."""
        async with self._uow_factory() as uow:
            due = await uow.prospects.list_due_won_link_checks(
                overdue_grace_hours=overdue_grace_hours, limit=limit
            )

        results: list[dict[str, Any]] = []
        for row in due:
            res = await self.verify_won_prospect_link(
                int(row["id"]),
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
            results.append(res)

        counts = {
            "checked": len(results),
            "live": sum(1 for r in results if r.get("link_status") == LinkStatus.LIVE.value),
            "nofollow": sum(1 for r in results if r.get("link_status") == LinkStatus.NOFOLLOW.value),
            "missing": sum(1 for r in results if r.get("link_status") == LinkStatus.MISSING.value),
            "unreachable": sum(
                1 for r in results if r.get("link_status") == LinkStatus.UNREACHABLE.value
            ),
            "skipped": sum(1 for r in results if r.get("skipped")),
            "results": results,
        }
        return counts

    async def verify_backlink_action_link(
        self,
        action_id: int,
        *,
        checkpoint_day: int | None = None,
        force: bool = False,
        actor_id: str = "worker:link_verify",
        actor_scope: str = "worker",
        correlation_id: str = "link-verify-action",
    ) -> dict[str, Any]:
        """Verify live backlink / canonical presence for a submitted or live BacklinkAction."""
        async with self._uow_factory() as uow:
            action = await uow.backlinks.get_by_id(action_id)
        if action is None:
            raise NotFoundError(f"BacklinkAction #{action_id} not found")

        if action["status"] not in {
            BacklinkActionStatus.SUBMITTED.value,
            BacklinkActionStatus.VERIFIED_LIVE.value,
        }:
            return {
                "backlink_action_id": action_id,
                "skipped": True,
                "reason": f"status:{action['status']}",
            }

        now = utcnow()
        last_verified = action.get("verified_at")
        if (
            not force
            and isinstance(last_verified, datetime)
            and (now - last_verified) < timedelta(hours=6)
        ):
            return {
                "backlink_action_id": action_id,
                "skipped": True,
                "reason": "recently_verified",
                "rel_attribute": action.get("rel_attribute"),
            }

        prev_status = str(action["status"])
        prev_rel = action.get("rel_attribute")
        prev_count = int(action.get("link_check_count") or 0)
        check_url = str(action.get("result_url") or action.get("target_url"))

        rel_attr = "missing"
        found_url: str | None = None
        engine = "none"
        detail = ""

        try:
            resp = await self._http.get(check_url)
            if resp.status_code in {404, 410}:
                rel_attr = LinkStatus.MISSING.value
                engine = "http_status"
                detail = f"http_{resp.status_code}"
            elif resp.status_code >= 400:
                rel_attr = LinkStatus.UNREACHABLE.value
                engine = "http_status"
                detail = f"http_{resp.status_code}"
            else:
                site_dom = canonical_domain(self._settings.site_domain)
                soup = BeautifulSoup(resp.text, "html.parser")
                for a_tag in soup.find_all("a", href=True):
                    raw_href = str(a_tag.get("href") or "").strip()
                    if not raw_href:
                        continue
                    abs_href = urljoin(resp.url, raw_href)
                    href_dom = canonical_domain(abs_href)
                    if not site_dom or not (href_dom == site_dom or href_dom.endswith(f".{site_dom}")):
                        continue
                    found_url = abs_href
                    raw_rel = a_tag.get("rel")
                    if isinstance(raw_rel, list):
                        rel_tokens = {str(r).strip().lower() for r in raw_rel}
                    elif isinstance(raw_rel, str):
                        rel_tokens = {r.strip().lower() for r in raw_rel.split()}
                    else:
                        rel_tokens = set()
                    if rel_tokens & {"nofollow", "ugc", "sponsored"}:
                        rel_attr = "nofollow"
                    else:
                        rel_attr = "dofollow"
                    engine = "dom_parser"
                    break

                if found_url is None:
                    canonical_tag = soup.find("link", rel=lambda v: v and "canonical" in str(v).lower())
                    canon_href = str(canonical_tag.get("href") or "").strip() if canonical_tag else ""
                    canon_abs = urljoin(resp.url, canon_href) if canon_href else ""
                    if canon_abs and site_dom and canonical_domain(canon_abs) == site_dom:
                        rel_attr = "canonical"
                        found_url = canon_abs
                        engine = "dom_parser"
                        detail = f"canonical={canon_abs}"
                    else:
                        rel_attr = LinkStatus.MISSING.value
                        engine = "dom_parser"

                target_diag = ""
                try:
                    ly_res = await self._lychee.verify_domain_backlinks(
                        resp.text,
                        base_url=resp.url,
                        target_domain=self._settings.site_domain,
                    )
                    target_diag = (
                        f";target_found={len(ly_res.get('found_urls') or [])};"
                        f"target_broken={len(ly_res.get('broken_target_urls') or [])}"
                    )
                except Exception:
                    target_diag = ";target_probe=skipped"
                detail = (detail or f"found_url={found_url or 'none'}") + target_diag
        except SSRFBlockedError as exc:
            rel_attr = LinkStatus.MISSING.value
            engine = "ssrf_blocked"
            detail = f"ssrf_blocked:{str(exc)[:120]}"
        except Exception as exc:
            rel_attr = LinkStatus.UNREACHABLE.value
            engine = "network_error"
            detail = f"{type(exc).__name__}:{str(exc)[:120]}"

        new_count = prev_count + 1
        next_check = _next_link_checkpoint_at(
            now, completed_day=checkpoint_day, prev_check_count=prev_count
        )
        if rel_attr == LinkStatus.UNREACHABLE.value and next_check is None:
            next_check = now + timedelta(days=1)

        if rel_attr in {"dofollow", "nofollow", "canonical"}:
            new_status = BacklinkActionStatus.VERIFIED_LIVE.value
        elif rel_attr == LinkStatus.MISSING.value:
            submitted_ref = action.get("submitted_at")
            elapsed_days = (
                checkpoint_day
                if checkpoint_day is not None
                else (
                    max(0, (now - submitted_ref).days)
                    if isinstance(submitted_ref, datetime)
                    else 0
                )
            )
            if prev_status == BacklinkActionStatus.VERIFIED_LIVE.value or elapsed_days >= 14 or new_count >= 2:
                new_status = BacklinkActionStatus.FAILED.value
            else:
                new_status = BacklinkActionStatus.SUBMITTED.value
        else:
            new_status = prev_status

        alert_payload: dict[str, Any] | None = None
        if prev_status == BacklinkActionStatus.VERIFIED_LIVE.value and rel_attr == LinkStatus.MISSING.value:
            alert_payload = {
                "severity": "warning",
                "title": f"Funnel Backlink Lost ({action['funnel']}): {action['target_domain']}",
                "details": f"Action #{action_id} ({check_url}) changed verified_live -> missing ({detail})",
            }
        elif prev_rel == "dofollow" and rel_attr == "nofollow":
            alert_payload = {
                "severity": "warning",
                "title": f"Funnel Backlink Downgraded to Nofollow: {action['target_domain']}",
                "details": f"Action #{action_id} ({check_url}) downgraded dofollow -> nofollow",
            }
        elif new_status == BacklinkActionStatus.FAILED.value:
            alert_payload = {
                "severity": "warning",
                "title": f"Funnel Backlink Missing ({action['funnel']}): {action['target_domain']}",
                "details": f"Action #{action_id} ({check_url}) did not publish link ({detail})",
            }

        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                status=new_status,
                rel_attribute=rel_attr,
                verified_at=now,
                link_check_count=new_count,
                link_next_check_at=next_check,
            )
            if updated and updated.get("target_domain_id"):
                await uow.target_domains.recompute_link_counts(int(updated["target_domain_id"]))
            await uow.backlinks.append_log(
                action_id,
                {
                    "event": "link_verify",
                    "check_url": check_url,
                    "rel_attribute": rel_attr,
                    "status": new_status,
                    "detail": detail,
                },
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="backlink_action.link_verified",
                entity_type="backlink_action",
                entity_id=action_id,
                before={"status": prev_status, "rel_attribute": prev_rel},
                after={"status": new_status, "rel_attribute": rel_attr, "detail": detail},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )
            if alert_payload is not None:
                await uow.outbox.emit("telegram.alert", alert_payload)

        return {
            "backlink_action_id": action_id,
            "check_url": check_url,
            "previous_status": prev_status,
            "status": new_status,
            "rel_attribute": rel_attr,
            "found_url": found_url,
            "link_check_count": new_count,
            "next_check_at": next_check.isoformat() if next_check else None,
            "alert_sent": alert_payload is not None,
            "engine": engine,
            "detail": detail,
        }

    async def verify_due_backlink_actions(
        self,
        *,
        limit: int = 25,
        overdue_grace_hours: int = 6,
        actor_id: str = "worker:link_verify",
        actor_scope: str = "worker",
        correlation_id: str = "link-verify-actions-batch",
    ) -> dict[str, Any]:
        """Sweep overdue submitted/verified_live BacklinkAction rows needing verification."""
        async with self._uow_factory() as uow:
            due = await uow.backlinks.list_due_link_checks(
                overdue_grace_hours=overdue_grace_hours, limit=limit
            )
        results: list[dict[str, Any]] = []
        for row in due:
            res = await self.verify_backlink_action_link(
                int(row["id"]),
                actor_id=actor_id,
                actor_scope=actor_scope,
                correlation_id=correlation_id,
            )
            results.append(res)
        return {
            "checked": len(results),
            "verified_live": sum(
                1 for r in results if r.get("status") == BacklinkActionStatus.VERIFIED_LIVE.value
            ),
            "failed": sum(
                1 for r in results if r.get("status") == BacklinkActionStatus.FAILED.value
            ),
            "skipped": sum(1 for r in results if r.get("skipped")),
            "results": results,
        }
