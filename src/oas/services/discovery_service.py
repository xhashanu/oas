"""SSRF-safe discovery, broken-link verification, tiered contact extraction, and MX validation."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import urljoin, urlparse

import dns.asyncresolver
import dns.exception
from bs4 import BeautifulSoup

from oas.config import Settings
from oas.db.models import Prospect
from oas.db.uow import UoWFactory
from oas.domain.enums import ProspectStatus
from oas.domain.errors import NotFoundError, SSRFBlockedError
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.infra.http_safe import SafeHttpClient, SafeHttpResponse
from oas.infra.redis_client import EventBusClient
from oas.infra.search_providers import SearchRouter, current_pacific_date_str
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.observability import get_logger

logger = get_logger(__name__)

_CONVERTER_KEYWORDS = ("converter", "calculator", "conversion", "unit", "convert")
_SOFT_404_RE = re.compile(r"(?:404|not found|page removed|domain for sale|expired)", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b([a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})\b")
_DEOBFUSCATE_AT_RE = re.compile(r"\s*(?:\[at\]|\(at\)|\{at\})\s*", re.IGNORECASE)
_DEOBFUSCATE_DOT_RE = re.compile(r"\s*(?:\[dot\]|\(dot\))\s*", re.IGNORECASE)
_IGNORED_EMAIL_PREFIXES = ("noreply@", "no-reply@", "donotreply@", "mailer-daemon@", "privacy@")
_IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")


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

    # Priority 2: visible text regex with [at]/[dot] de-obfuscation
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
    ) -> None:
        self._uow_factory = uow_factory
        self._http = http_client
        self._search = search_router
        self._catalog = catalog
        self._bus = bus
        self._settings = settings or Settings()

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
    ) -> dict[str, Any]:
        results = await self._search.search(
            query.strip(), limit=min(limit, 10), provider_hint=provider_hint
        )
        status = await self.get_search_status()
        return {
            "query": query.strip(),
            "provider_used": results[0].provider if results else None,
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
            domain = urlparse(link).netloc.lower()
            allowed = await self._bus.allow_rate_limit(
                f"oas:crawl:{domain}", limit=1, window_seconds=2
            )
            if not allowed:
                await asyncio.sleep(2.0)
            try:
                sub_resp = await self._http.get(link)
                if sub_resp.status_code < 400:
                    sub_parsed = extract_contacts_from_html(
                        sub_resp.text, page_url=link, source_label="contact_page"
                    )[0]
                    contacts.extend(sub_parsed["contacts"])
            except Exception:
                continue

        if contacts:
            contacts.sort(key=lambda c: float(c["confidence"]), reverse=True)
            best = contacts[0]
            return {
                "email": best["email"],
                "name": best["name"],
                "source": best["source"],
                "confidence": float(best["confidence"]),
                "contact_form_urls": contact_links,
            }

        return {
            "email": None,
            "name": None,
            "source": "role_fallback",
            "confidence": 0.25 if contact_links else 0.0,
            "contact_form_urls": contact_links,
        }

    async def run_queries(
        self,
        *,
        query_ids: list[int] | None = None,
        max_queries: int = 3,
        max_results_per_query: int = 10,
    ) -> dict[str, Any]:
        """Execute discovery for specific or due queries and persist qualified/needs_review prospects."""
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
                domain = urlparse(sr.url).netloc.lower().split(":", 1)[0]
                if not domain:
                    continue
                if not await self._bus.allow_rate_limit(f"oas:crawl:{domain}", limit=1, window_seconds=2):
                    await asyncio.sleep(2.0)

                try:
                    page_resp = await self._http.get(sr.url)
                except Exception:
                    continue
                if page_resp.status_code >= 400:
                    continue

                page_title, candidate_links = extract_outbound_links_with_sections(
                    page_resp.text, sr.url
                )
                if not candidate_links:
                    continue

                contact_info: dict[str, Any] | None = None
                for link in candidate_links[:10]:
                    link_check = await self.check_broken_link(link["url"])
                    if not link_check["is_broken"]:
                        continue

                    matches = await self._catalog.search(
                        anchor_text=link["anchor_text"],
                        page_section=link["page_section"],
                        broken_url=link["url"],
                        limit=1,
                    )
                    best_match = matches[0] if matches and matches[0].score >= 0.35 else None

                    if contact_info is None:
                        contact_info = await self.discover_contact(page_resp.text, sr.url)

                    email_addr = contact_info["email"]
                    mx_valid: bool | None = None
                    if email_addr:
                        mx_valid = await check_mx_valid(email_addr.split("@", 1)[1])

                    async with self._uow_factory() as uow:
                        existing = await uow.prospects.find_by_target_and_broken(sr.url, link["url"])
                        if existing is not None:
                            continue

                        sup = await uow.suppression.find_matching_values(email_addr or domain)
                        if email_addr:
                            sup |= await uow.suppression.find_matching_values(domain)
                        decision = GuardrailPolicyEngine.evaluate(
                            "prospect.create",
                            PolicyContext(
                                target_email=email_addr,
                                target_domain=domain,
                                suppressed_values=sup,
                            ),
                            RuntimeConfig(),
                        )
                        if not decision.allowed:
                            continue

                        is_qualified = bool(email_addr and mx_valid and best_match is not None)
                        status = (
                            ProspectStatus.QUALIFIED.value
                            if is_qualified
                            else ProspectStatus.NEEDS_REVIEW.value
                        )
                        notes_data = {
                            "contact_form_urls": contact_info["contact_form_urls"],
                            "broken_reason": link_check["reason"],
                            "catalog_score": best_match.score if best_match else 0.0,
                        }
                        await uow.prospects.create(
                            Prospect(
                                domain=domain,
                                target_url=sr.url,
                                broken_url=link["url"],
                                broken_http_status=int(link_check["status"] or 0),
                                page_title=page_title,
                                page_section=link["page_section"] or None,
                                anchor_text=link["anchor_text"] or None,
                                suggested_tool_slug=best_match.slug if best_match else None,
                                suggested_tool_url=best_match.url if best_match else None,
                                contact_email=email_addr,
                                contact_name=contact_info["name"],
                                contact_source=str(contact_info["source"]),
                                contact_confidence=float(contact_info["confidence"]),
                                mx_valid=mx_valid,
                                status=status,
                                source_query_id=int(q["id"]),
                                notes=json.dumps(notes_data),
                            )
                        )
                        added_for_query += 1
                        prospects_created += 1

            async with self._uow_factory() as uow:
                await uow.queries.mark_run_completed(int(q["id"]), added_for_query)

        return {
            "queries_processed": queries_processed,
            "prospects_created": prospects_created,
        }
