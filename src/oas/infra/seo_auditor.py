"""Deterministic claude-seo v2.5.0 On-Page & 5-Pillar GEO auditor with SSRF-safe fetching."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

from bs4 import BeautifulSoup

from oas.domain.errors import SSRFBlockedError
from oas.infra.http_safe import SafeHttpClient
from oas.infra.lychee_adapter import LycheeAdapter
from oas.infra.pagespeed_client import PageSpeedClient
from oas.infra.politeness import DomainPolitenessLimiter
from oas.infra.spa_renderer import SpaRenderer

_AI_SEARCH_BOTS = ("OAI-SearchBot", "ChatGPT-User", "Claude-SearchBot", "PerplexityBot")
_AI_TRAINING_BOTS = ("GPTBot", "Google-Extended", "CCBot", "ClaudeBot", "anthropic-ai")
_SEARCH_INDEX_BOTS = ("Googlebot", "Bingbot")

_PROMPT_INJECTION_RE = re.compile(
    r"(ignore\s+(?:all\s+)?previous\s+instructions"
    r"|disregard\s+(?:all\s+)?prior\s+instructions"
    r"|<\s*\|im_start\|\s*>"
    r"|system\s+prompt\s*:"
    r"|you\s+are\s+now\s+in\s+developer\s+mode)",
    re.IGNORECASE,
)
_HIDDEN_STYLE_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:px|pt|em)?|opacity\s*:\s*0(?:\s|;|$))",
    re.IGNORECASE,
)
_NUMERIC_OR_UNIT_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|nm|ft-lb|psi|bar|pa|kw|hp|kg|g|m|cm|mm|s|ms|hz|°[cf]|k)?\b", re.IGNORECASE)
_HREFLANG_CODE_RE = re.compile(r"^(?:x-default|[a-z]{2}(?:-[a-z0-9]{2,4})?)$", re.IGNORECASE)
_DEFAULT_STATIC_ALLOWLIST_PATHS = frozenset(
    {
        "/",
        "/pages",
        "/blog",
        "/plan",
        "/contact",
        "/affiliate",
        "/api-documentation",
        "/discipline",
    }
)


def normalize_audit_url(url: str) -> str:
    """Normalize URL for consistent comparisons against indexable sets and cooldown keys."""
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunparse((scheme, netloc, path, "", parsed.query, ""))


def _extract_origin(url: str) -> str:
    parsed = urlparse(url)
    return urlunparse((parsed.scheme or "https", parsed.netloc, "", "", "", ""))


@dataclass(frozen=True)
class AuditIssueCandidate:
    """Single deterministic finding produced by the claude-seo auditor."""

    category: str
    rule_id: str
    severity: str
    title: str
    evidence: str
    recommended_fix: str
    auto_fixable: bool = False


@dataclass
class SeoAuditResult:
    """Complete Technical, On-Page, Schema, and 5-Pillar GEO audit summary."""

    page_url: str
    http_status: int
    canonical_url: str | None
    is_noindex: bool
    overall_score: int
    technical_score: int
    onpage_score: int
    schema_score: int
    geo_score: int
    geo_breakdown: dict[str, Any] = field(default_factory=dict)
    detected_schemas: list[str] = field(default_factory=list)
    issues: list[AuditIssueCandidate] = field(default_factory=list)
    title: str | None = None
    meta_description: str | None = None
    word_count: int = 0
    robots_txt: str | None = None
    llms_txt: str | None = None
    audit_type: str = "page"
    cwv_metrics: dict[str, Any] = field(default_factory=dict)
    spa_hydration: dict[str, Any] = field(default_factory=dict)
    redirect_chain: list[dict[str, Any]] = field(default_factory=list)
    hreflang_summary: dict[str, Any] = field(default_factory=dict)
    sitemap_parity: dict[str, Any] = field(default_factory=dict)


def parse_robots_bot_access(robots_text: str | None, bot_name: str, path: str = "/") -> bool:
    """Return True if bot_name is allowed to crawl path under standard longest-match precedence."""
    if not robots_text:
        return True

    groups: dict[str, list[tuple[str, str]]] = {}
    current_agents: list[str] = []
    saw_rule = False

    for raw_line in robots_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        directive, value = [part.strip() for part in line.split(":", 1)]
        key = directive.lower()
        if key == "user-agent":
            if saw_rule:
                current_agents = []
                saw_rule = False
            agent = value.lower()
            current_agents.append(agent)
            groups.setdefault(agent, [])
        elif key in {"allow", "disallow"} and current_agents:
            saw_rule = True
            for agent in current_agents:
                groups.setdefault(agent, []).append((key, value))

    rules = groups.get(bot_name.lower())
    if rules is None:
        rules = groups.get("*", [])
    if not rules:
        return True

    best_len = -1
    best_allowed = True
    for action, pattern in rules:
        if action == "disallow" and pattern == "":
            continue
        if not pattern:
            continue
        match_prefix = pattern.rstrip("$")
        if path.startswith(match_prefix) and len(match_prefix) >= best_len:
            best_len = len(match_prefix)
            best_allowed = action == "allow"
    return best_allowed


def evaluate_crawler_access(robots_text: str | None, path: str = "/") -> dict[str, Any]:
    """Evaluate Google/Bing, AI search-citability bots, and AI training bots independently."""
    search_index = {bot: parse_robots_bot_access(robots_text, bot, path) for bot in _SEARCH_INDEX_BOTS}
    search_citability = {bot: parse_robots_bot_access(robots_text, bot, path) for bot in _AI_SEARCH_BOTS}
    training = {bot: parse_robots_bot_access(robots_text, bot, path) for bot in _AI_TRAINING_BOTS}
    return {
        "robots_txt_present": robots_text is not None,
        "search_index": search_index,
        "search_citability": search_citability,
        "training": training,
        "citability_blocked_bots": [b for b, ok in search_citability.items() if not ok],
        "training_blocked_bots": [b for b, ok in training.items() if not ok],
    }


def _collect_schema_types(payload: Any, out: list[str]) -> None:
    if isinstance(payload, dict):
        raw_type = payload.get("@type")
        if isinstance(raw_type, str) and raw_type.strip():
            out.append(raw_type.strip())
        elif isinstance(raw_type, list):
            for item in raw_type:
                if isinstance(item, str) and item.strip():
                    out.append(item.strip())
        graph = payload.get("@graph")
        if isinstance(graph, list):
            for node in graph:
                _collect_schema_types(node, out)
    elif isinstance(payload, list):
        for item in payload:
            _collect_schema_types(item, out)


def suggest_robots_txt(existing: str | None = None, origin: str = "https://toolbox24.org") -> str:
    """Synthesize an AI-search-friendly robots.txt preserving Googlebot & citability crawlers."""
    sitemap_url = f"{origin.rstrip('/')}/sitemap.xml"
    if existing and existing.strip():
        lines = [ln for ln in existing.splitlines() if ln.strip()]
        has_oai_search = any("oai-searchbot" in ln.lower() for ln in lines)
        has_perplexity = any("perplexitybot" in ln.lower() for ln in lines)
        additions: list[str] = []
        if not has_oai_search:
            additions.extend(["", "User-agent: OAI-SearchBot", "Allow: /"])
        if not has_perplexity:
            additions.extend(["", "User-agent: PerplexityBot", "Allow: /"])
        if not any(ln.lower().startswith("sitemap:") for ln in lines):
            additions.extend(["", f"Sitemap: {sitemap_url}"])
        return "\n".join([*lines, *additions]).strip() + "\n"

    return (
        "User-agent: *\n"
        "Allow: /\n\n"
        "# Allow AI search-citability crawlers\n"
        "User-agent: OAI-SearchBot\n"
        "Allow: /\n\n"
        "User-agent: ChatGPT-User\n"
        "Allow: /\n\n"
        "User-agent: Claude-SearchBot\n"
        "Allow: /\n\n"
        "User-agent: PerplexityBot\n"
        "Allow: /\n\n"
        f"Sitemap: {sitemap_url}\n"
    )


def suggest_llms_txt(
    *,
    origin: str,
    sample_tools: list[tuple[str, str]] | None = None,
    site_name: str = "ToolBox24",
) -> str:
    """Generate a clean markdown llms.txt index following the llms.txt specification."""
    clean_origin = origin.rstrip("/")
    lines = [
        f"# {site_name}",
        "",
        "> Fast online unit converters, physics calculators, and developer utilities built for accuracy.",
        "",
        "## Core Tools",
    ]
    tools = sample_tools or [
        ("Torque Converter", f"{clean_origin}/torque-converter"),
        ("Pressure Converter", f"{clean_origin}/pressure-converter"),
        ("Temperature Converter", f"{clean_origin}/temperature-converter"),
        ("ISO 80000 Unit Converter", f"{clean_origin}/unit-converter"),
    ]
    for title, url in tools[:25]:
        lines.append(f"- [{title}]({url})")
    lines.append("")
    return "\n".join(lines)


class SeoAuditor:
    """Deterministic On-Page, Technical, Schema (v2.5.0), Anti-Gaming, and 5-Pillar GEO auditor."""

    def __init__(
        self,
        *,
        http_client: SafeHttpClient,
        lychee_adapter: LycheeAdapter | None = None,
        pagespeed_client: PageSpeedClient | None = None,
        spa_renderer: SpaRenderer | None = None,
        politeness_limiter: DomainPolitenessLimiter | None = None,
    ) -> None:
        self._http = http_client
        self._lychee = lychee_adapter
        self._pagespeed = pagespeed_client
        self._spa_renderer = spa_renderer
        self._politeness = politeness_limiter or DomainPolitenessLimiter(min_interval_seconds=0.25)

    async def _fetch_optional_text(self, url: str) -> str | None:
        try:
            resp = await self._http.get(url)
            if 200 <= resp.status_code < 300:
                return resp.text
        except Exception:
            return None
        return None

    async def audit_url(
        self,
        url: str,
        *,
        expected_indexable_urls: set[str] | None = None,
        check_internal_links: bool = False,
        check_spa: bool = False,
        fetch_cwv: bool = False,
    ) -> SeoAuditResult:
        """Fetch URL safely via SafeHttpClient and score Technical, On-Page, Schema & GEO pillars."""
        normalized_target = normalize_audit_url(url)
        try:
            resp = await self._http.get(url)
        except SSRFBlockedError:
            raise
        except Exception as exc:
            return SeoAuditResult(
                page_url=normalized_target,
                http_status=0,
                canonical_url=None,
                is_noindex=False,
                overall_score=0,
                technical_score=0,
                onpage_score=0,
                schema_score=0,
                geo_score=0,
                geo_breakdown={"error": str(exc)},
                detected_schemas=[],
                issues=[
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="TECH_FETCH_FAILED",
                        severity="critical",
                        title="Page fetch failed during SEO audit",
                        evidence=f"Error fetching {url}: {type(exc).__name__}: {exc}",
                        recommended_fix="Ensure target URL responds cleanly with HTTP 200.",
                        auto_fixable=False,
                    )
                ],
            )

        origin = _extract_origin(resp.url)
        robots_txt = await self._fetch_optional_text(f"{origin}/robots.txt")
        llms_txt = await self._fetch_optional_text(f"{origin}/llms.txt")

        broken_internal_count = 0
        if check_internal_links and self._lychee is not None and resp.status_code < 400:
            try:
                scan = await self._lychee.scan_html(resp.text, base_url=resp.url)
                target_host = urlparse(resp.url).netloc.lower().split(":", 1)[0]
                broken_internal_count = sum(
                    1
                    for b in scan.broken_links
                    if urlparse(b.url).netloc.lower().split(":", 1)[0] == target_host
                )
            except Exception:
                broken_internal_count = 0

        redirect_chain = list(getattr(resp, "redirect_chain", []) or [])
        result = self.analyze_html(
            html=resp.text,
            page_url=resp.url,
            http_status=resp.status_code,
            response_headers={k.lower(): v for k, v in resp.headers.items()},
            robots_txt=robots_txt,
            llms_txt=llms_txt,
            expected_indexable_urls=expected_indexable_urls,
            broken_internal_links=broken_internal_count,
            redirect_chain=redirect_chain,
        )

        # Optional Headless Chromium SPA Hydration Audit
        if check_spa and self._spa_renderer is not None and resp.status_code < 400:
            spa_res = await self._spa_renderer.render_url(resp.url)
            if not spa_res.available or spa_res.rendered_html is None:
                result.spa_hydration = {
                    "rendered": False,
                    "available": spa_res.available,
                    "error": spa_res.error,
                }
            else:
                post_res = self.analyze_html(
                    html=spa_res.rendered_html,
                    page_url=spa_res.final_url or resp.url,
                    http_status=resp.status_code,
                    response_headers={k.lower(): v for k, v in resp.headers.items()},
                    robots_txt=robots_txt,
                    llms_txt=llms_txt,
                    expected_indexable_urls=expected_indexable_urls,
                )
                pre_canon = normalize_audit_url(result.canonical_url) if result.canonical_url else None
                post_canon = normalize_audit_url(post_res.canonical_url) if post_res.canonical_url else None
                canonical_drift = pre_canon != post_canon
                noindex_drift = (not result.is_noindex) and post_res.is_noindex
                pre_schema_set = set(result.detected_schemas)
                post_schema_set = set(post_res.detected_schemas)
                spa_only_schemas = sorted(post_schema_set - pre_schema_set)
                schema_drift = bool(spa_only_schemas and not pre_schema_set)

                result.spa_hydration = {
                    "rendered": True,
                    "available": True,
                    "final_url": spa_res.final_url,
                    "pre_js_canonical": result.canonical_url,
                    "post_js_canonical": post_res.canonical_url,
                    "canonical_drift": canonical_drift,
                    "pre_js_noindex": result.is_noindex,
                    "post_js_noindex": post_res.is_noindex,
                    "noindex_drift": noindex_drift,
                    "pre_js_schemas": result.detected_schemas,
                    "post_js_schemas": post_res.detected_schemas,
                    "spa_only_schemas": spa_only_schemas,
                    "schema_drift": schema_drift,
                    "pre_js_word_count": result.word_count,
                    "post_js_word_count": post_res.word_count,
                    "word_delta": post_res.word_count - result.word_count,
                    "console_errors": spa_res.console_errors[:10],
                    "subrequests_count": spa_res.subrequests_count,
                    "blocked_subrequests": spa_res.blocked_subrequests,
                }
                if canonical_drift:
                    result.technical_score = max(0, result.technical_score - 20)
                    result.issues.append(
                        AuditIssueCandidate(
                            category="technical",
                            rule_id="TECH_SPA_CANONICAL_DRIFT",
                            severity="high",
                            title="SPA JS hydration altered canonical URL",
                            evidence=f"Pre-JS canonical={result.canonical_url} -> Post-JS={post_res.canonical_url}",
                            recommended_fix="Keep canonical identical between Wave 1 SSR HTML and Wave 2 PJAX/SPA hydration.",
                            auto_fixable=False,
                        )
                    )
                if noindex_drift:
                    result.technical_score = max(0, result.technical_score - 35)
                    result.issues.append(
                        AuditIssueCandidate(
                            category="technical",
                            rule_id="TECH_SPA_NOINDEX_DRIFT",
                            severity="critical",
                            title="SPA JS hydration injected noindex directive",
                            evidence="Pre-JS HTML was indexable, but post-JS DOM carries noindex.",
                            recommended_fix="Remove client-side noindex injection from SPA router.",
                            auto_fixable=False,
                        )
                    )
                if schema_drift:
                    result.schema_score = max(0, result.schema_score - 25)
                    result.issues.append(
                        AuditIssueCandidate(
                            category="schema",
                            rule_id="SCHEMA_SPA_ONLY_JSONLD",
                            severity="high",
                            title="JSON-LD structured data injected only after JS execution",
                            evidence=f"Post-JS added {spa_only_schemas} missing from Wave 1 SSR HTML.",
                            recommended_fix="Render JSON-LD in Wave 1 SSR (wrapper.php / tool_schema.php) so AI & search bots read it on byte 1.",
                            auto_fixable=False,
                        )
                    )
                if result.word_count < 120 and post_res.word_count >= 250:
                    result.onpage_score = max(0, result.onpage_score - 15)
                    result.issues.append(
                        AuditIssueCandidate(
                            category="onpage",
                            rule_id="TECH_SPA_CONTENT_ONLY",
                            severity="medium",
                            title="Primary prose rendered only after client-side JS",
                            evidence=f"SSR word_count={result.word_count}, hydrated word_count={post_res.word_count}.",
                            recommended_fix="Server-render core tool formulas and guide prose in Wave 1 SSR HTML.",
                            auto_fixable=False,
                        )
                    )

        # Optional Core Web Vitals (CrUX / PageSpeed Insights v5)
        if fetch_cwv and self._pagespeed is not None and resp.status_code < 400:
            cwv = await self._pagespeed.fetch_cwv(resp.url)
            cwv_dict = cwv.to_dict()
            result.cwv_metrics = cwv_dict
            if cwv.lcp_ms is not None and cwv.lcp_ms > 2500:
                sev = "high" if cwv.lcp_ms > 4000 else "medium"
                result.technical_score = max(0, result.technical_score - (15 if sev == "high" else 8))
                result.issues.append(
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="TECH_CWV_POOR_LCP",
                        severity=sev,
                        title=f"Poor Core Web Vitals LCP ({round(cwv.lcp_ms)} ms)",
                        evidence=f"CWV source={cwv.source} ({cwv.strategy}) LCP={cwv.lcp_ms} ms (target <= 2500 ms).",
                        recommended_fix="Preload hero/above-the-fold styles, keep EdgeHtmlCache warm, and defer non-critical JS.",
                        auto_fixable=False,
                    )
                )
            if cwv.inp_ms is not None and cwv.inp_ms > 200:
                sev = "high" if cwv.inp_ms > 500 else "medium"
                result.technical_score = max(0, result.technical_score - (15 if sev == "high" else 8))
                result.issues.append(
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="TECH_CWV_POOR_INP",
                        severity=sev,
                        title=f"Poor Core Web Vitals INP ({round(cwv.inp_ms)} ms)",
                        evidence=f"CWV source={cwv.source} ({cwv.strategy}) INP={cwv.inp_ms} ms (target <= 200 ms).",
                        recommended_fix="Break up long converter hydration tasks and reduce main-thread JS listeners.",
                        auto_fixable=False,
                    )
                )
            if cwv.cls is not None and cwv.cls > 0.1:
                sev = "high" if cwv.cls > 0.25 else "medium"
                result.technical_score = max(0, result.technical_score - (12 if sev == "high" else 6))
                result.issues.append(
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="TECH_CWV_POOR_CLS",
                        severity=sev,
                        title=f"Poor Core Web Vitals CLS ({cwv.cls:.3f})",
                        evidence=f"CWV source={cwv.source} ({cwv.strategy}) CLS={cwv.cls:.3f} (target <= 0.100).",
                        recommended_fix="Reserve explicit dimensions for dynamic KaTeX/ad/banner containers.",
                        auto_fixable=False,
                    )
                )

        if result.spa_hydration or result.cwv_metrics:
            result.overall_score = int(
                round(
                    0.25 * result.technical_score
                    + 0.25 * result.onpage_score
                    + 0.20 * result.schema_score
                    + 0.30 * result.geo_score
                )
            )
            result.geo_breakdown["cwv"] = result.cwv_metrics
            result.geo_breakdown["spa_hydration"] = result.spa_hydration

        return result

    def analyze_html(
        self,
        *,
        html: str,
        page_url: str,
        http_status: int = 200,
        response_headers: dict[str, str] | None = None,
        robots_txt: str | None = None,
        llms_txt: str | None = None,
        expected_indexable_urls: set[str] | None = None,
        broken_internal_links: int = 0,
        redirect_chain: list[dict[str, Any]] | None = None,
    ) -> SeoAuditResult:
        """Pure deterministic analyzer operating on already-fetched HTML & root metadata."""
        normalized_url = normalize_audit_url(page_url)
        parsed_url = urlparse(normalized_url)
        origin = _extract_origin(normalized_url)
        headers = response_headers or {}
        soup = BeautifulSoup(html, "html.parser")
        issues: list[AuditIssueCandidate] = []

        # --- Parse core metadata & DOM elements ---
        title_tag = soup.find("title")
        title_text = title_tag.get_text(" ", strip=True) if title_tag else ""
        desc_tag = soup.find("meta", attrs={"name": re.compile(r"^description$", re.IGNORECASE)})
        meta_desc = str(desc_tag.get("content") or "").strip() if desc_tag else ""
        canonical_tag = soup.find("link", rel=lambda v: bool(v and "canonical" in [x.lower() for x in (v if isinstance(v, list) else [v])]))
        canonical_href = str(canonical_tag.get("href") or "").strip() if canonical_tag else None
        if canonical_href:
            canonical_href = urljoin(normalized_url, canonical_href)
        viewport_tag = soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.IGNORECASE)})

        robots_meta_tag = soup.find("meta", attrs={"name": re.compile(r"^robots$", re.IGNORECASE)})
        robots_meta_val = str(robots_meta_tag.get("content") or "").lower() if robots_meta_tag else ""
        x_robots_val = headers.get("x-robots-tag", "").lower()
        is_noindex = ("noindex" in robots_meta_val) or ("noindex" in x_robots_val)

        # Visible prose word count (excluding script/style)
        clean_soup = BeautifulSoup(html, "html.parser")
        for tag in clean_soup(["script", "style", "noscript"]):
            tag.decompose()
        visible_text = " ".join(clean_soup.get_text(" ", strip=True).split())
        words = visible_text.split()
        word_count = len(words)

        # --- Technical checks (100 base) ---
        tech_score = 100
        if http_status != 200:
            tech_score -= 40
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_NON_200",
                    severity="critical" if http_status >= 500 or http_status == 404 else "high",
                    title=f"Page returned HTTP {http_status}",
                    evidence=f"GET {normalized_url} -> status {http_status}",
                    recommended_fix="Restore HTTP 200 response or update internal links/redirects.",
                    auto_fixable=False,
                )
            )
        if parsed_url.scheme != "https":
            tech_score -= 15
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_NON_HTTPS",
                    severity="high",
                    title="Page is not served over HTTPS",
                    evidence=f"URL scheme is '{parsed_url.scheme}'",
                    recommended_fix="Serve all pages over HTTPS with HTTP->HTTPS redirect.",
                    auto_fixable=False,
                )
            )
        if not canonical_href:
            tech_score -= 15
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_MISSING_CANONICAL",
                    severity="high",
                    title="Missing <link rel='canonical'> tag",
                    evidence=f"No canonical link found on {normalized_url}",
                    recommended_fix=f"Add <link rel='canonical' href='{normalized_url}'> in shared view head.",
                    auto_fixable=True,
                )
            )
        elif normalize_audit_url(canonical_href) != normalized_url:
            tech_score -= 12
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_NON_SELF_CANONICAL",
                    severity="high",
                    title="Canonical URL points to a different target",
                    evidence=f"Page {normalized_url} declares canonical '{canonical_href}'.",
                    recommended_fix=f"Align canonical to self-reference '{normalized_url}' or omit non-canonical URL from sitemap.xml.",
                    auto_fixable=True,
                )
            )

        hops = list(redirect_chain or [])
        if len(hops) >= 2:
            tech_score -= 15
            hop_summary = " -> ".join(f"{h.get('from_url')} ({h.get('status_code')})" for h in hops)
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_REDIRECT_CHAIN",
                    severity="high",
                    title=f"Multi-hop redirect chain ({len(hops)} hops)",
                    evidence=f"{hop_summary} -> {normalized_url}",
                    recommended_fix="Collapse intermediate redirects directly to the final canonical URL.",
                    auto_fixable=False,
                )
            )
        elif len(hops) == 1:
            tech_score -= 5
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_REDIRECT_HOP",
                    severity="low",
                    title="Single redirect before landing on canonical URL",
                    evidence=f"{hops[0].get('from_url')} ({hops[0].get('status_code')}) -> {normalized_url}",
                    recommended_fix="Link directly to the final canonical URL in sitemaps and internal links.",
                    auto_fixable=False,
                )
            )

        # Hreflang validation
        hreflang_links: list[dict[str, str]] = []
        seen_hreflang_codes: set[str] = set()
        dup_codes: list[str] = []
        invalid_codes: list[str] = []
        relative_hreflangs: list[str] = []
        for link in soup.find_all("link"):
            rels = [r.lower() for r in (link.get("rel") or [])] if isinstance(link.get("rel"), list) else [str(link.get("rel") or "").lower()]
            if "alternate" not in rels:
                continue
            hl_raw = str(link.get("hreflang") or "").strip()
            if not hl_raw:
                continue
            href_raw = str(link.get("href") or "").strip()
            hl_norm = hl_raw.lower()
            hreflang_links.append({"hreflang": hl_norm, "href": href_raw})
            if not _HREFLANG_CODE_RE.match(hl_norm):
                invalid_codes.append(hl_raw)
            if hl_norm in seen_hreflang_codes:
                dup_codes.append(hl_norm)
            seen_hreflang_codes.add(hl_norm)
            if not href_raw.startswith(("http://", "https://")):
                relative_hreflangs.append(f"{hl_norm}:{href_raw}")

        if invalid_codes:
            tech_score -= 10
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_HREFLANG_INVALID_CODE",
                    severity="medium",
                    title="Invalid hreflang language/region code(s)",
                    evidence=f"Malformed hreflang values: {', '.join(invalid_codes[:6])}",
                    recommended_fix="Use valid ISO 639-1 / BCP-47 codes (e.g., en, es, en-US, x-default).",
                    auto_fixable=False,
                )
            )
        if dup_codes:
            tech_score -= 8
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_HREFLANG_DUPLICATE",
                    severity="medium",
                    title="Duplicate hreflang codes declared on page",
                    evidence=f"Duplicate hreflang codes: {', '.join(sorted(set(dup_codes)))}",
                    recommended_fix="Emit at most one <link rel='alternate' hreflang='...'> per language/region.",
                    auto_fixable=False,
                )
            )
        if relative_hreflangs:
            tech_score -= 8
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_HREFLANG_RELATIVE_URL",
                    severity="medium",
                    title="Relative URL used in hreflang alternate link",
                    evidence=f"Relative hreflang targets: {', '.join(relative_hreflangs[:5])}",
                    recommended_fix="Always use fully-qualified https:// URLs in hreflang href attributes.",
                    auto_fixable=False,
                )
            )
        if hreflang_links:
            abs_targets = {normalize_audit_url(item["href"]) for item in hreflang_links if item["href"].startswith(("http://", "https://"))}
            if normalized_url not in abs_targets:
                tech_score -= 8
                issues.append(
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="TECH_HREFLANG_MISSING_SELF",
                        severity="medium",
                        title="Missing self-referencing hreflang alternate",
                        evidence=f"{normalized_url} declares {len(hreflang_links)} hreflang links without referencing itself.",
                        recommended_fix="Include a self-referencing <link rel='alternate' hreflang='...' href='...'> for the current page.",
                        auto_fixable=False,
                    )
                )
            if len(hreflang_links) >= 2 and "x-default" not in seen_hreflang_codes:
                issues.append(
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="TECH_HREFLANG_MISSING_XDEFAULT",
                        severity="low",
                        title="Missing x-default hreflang fallback",
                        evidence=f"Found {len(hreflang_links)} hreflang alternates without x-default.",
                        recommended_fix="Add <link rel='alternate' hreflang='x-default' href='...'> pointing to the default locale URL.",
                        auto_fixable=False,
                    )
                )
        hreflang_summary = {
            "count": len(hreflang_links),
            "codes": sorted(seen_hreflang_codes),
            "has_x_default": "x-default" in seen_hreflang_codes,
            "invalid_codes": invalid_codes,
            "duplicates": sorted(set(dup_codes)),
        }
        if not viewport_tag:
            tech_score -= 10
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_MISSING_VIEWPORT",
                    severity="medium",
                    title="Missing responsive viewport meta tag",
                    evidence="No <meta name='viewport'> element present.",
                    recommended_fix="Add <meta name='viewport' content='width=device-width, initial-scale=1'>.",
                    auto_fixable=True,
                )
            )

        # Critical top-500 noindex boundary for toolbox24.org
        if is_noindex:
            if expected_indexable_urls is not None:
                norm_expected = {normalize_audit_url(u) for u in expected_indexable_urls}
                is_expected_indexed = normalized_url in norm_expected or parsed_url.path in {"", "/"}
                if is_expected_indexed:
                    tech_score -= 35
                    issues.append(
                        AuditIssueCandidate(
                            category="technical",
                            rule_id="TECH_ACCIDENTAL_NOINDEX",
                            severity="critical",
                            title="Accidental noindex on top indexable page",
                            evidence=f"{normalized_url} is inside top indexable set but carries noindex directive.",
                            recommended_fix="Ensure is_indexable=1 and remove noindex meta/header for this route.",
                            auto_fixable=True,
                        )
                    )
                else:
                    issues.append(
                        AuditIssueCandidate(
                            category="technical",
                            rule_id="TECH_INTENTIONAL_NOINDEX",
                            severity="info",
                            title="Intentional noindex outside top-500 indexable set",
                            evidence="Non-top-500 route carries noindex; crawl budget protected.",
                            recommended_fix="No action required unless promoting this route into top-500 indexable set.",
                            auto_fixable=False,
                        )
                    )
            else:
                sev = "critical" if parsed_url.path in {"", "/"} else "medium"
                tech_score -= 35 if sev == "critical" else 15
                issues.append(
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="TECH_NOINDEX_DETECTED",
                        severity=sev,
                        title="Page carries noindex directive",
                        evidence=f"meta robots='{robots_meta_val}' x-robots-tag='{x_robots_val}'",
                        recommended_fix="Verify whether route should be in indexable set or intentionally noindexed.",
                        auto_fixable=False,
                    )
                )

        if broken_internal_links > 0:
            tech_score -= min(25, broken_internal_links * 10)
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_BROKEN_INTERNAL_LINKS",
                    severity="high",
                    title=f"Detected {broken_internal_links} broken internal link(s)",
                    evidence=f"Lychee scan flagged {broken_internal_links} broken same-host link(s) on {normalized_url}.",
                    recommended_fix="Fix or remove broken internal href targets in template or tool content.",
                    auto_fixable=False,
                )
            )

        crawler_access = evaluate_crawler_access(robots_txt, path=parsed_url.path or "/")
        if robots_txt is None:
            tech_score -= 10
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_MISSING_ROBOTS_TXT",
                    severity="medium",
                    title="Missing or unreachable robots.txt",
                    evidence=f"GET {origin}/robots.txt did not return HTTP 200.",
                    recommended_fix="Create root robots.txt allowing search & AI-citability crawlers with Sitemap reference.",
                    auto_fixable=True,
                )
            )
        citability_blocked = list(crawler_access["citability_blocked_bots"])
        search_blocked = [b for b, ok in crawler_access["search_index"].items() if not ok]
        if search_blocked:
            tech_score -= 35
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_SEARCH_BOT_BLOCKED",
                    severity="critical",
                    title=f"Search crawler blocked in robots.txt: {', '.join(search_blocked)}",
                    evidence=f"robots.txt disallows {', '.join(search_blocked)} for {parsed_url.path or '/'}",
                    recommended_fix="Allow Googlebot and Bingbot access to indexable pages in robots.txt.",
                    auto_fixable=True,
                )
            )
        if citability_blocked:
            issues.append(
                AuditIssueCandidate(
                    category="geo",
                    rule_id="GEO_AI_CRAWLER_BLOCKED",
                    severity="high",
                    title=f"AI search-citability crawler blocked: {', '.join(citability_blocked)}",
                    evidence=f"robots.txt blocks {', '.join(citability_blocked)} while training crawlers remain tracked separately.",
                    recommended_fix="Allow OAI-SearchBot, ChatGPT-User, Claude-SearchBot, and PerplexityBot in robots.txt.",
                    auto_fixable=True,
                )
            )

        # --- On-Page checks ---
        onpage_score = 100
        if not title_text:
            onpage_score -= 25
            issues.append(
                AuditIssueCandidate(
                    category="onpage",
                    rule_id="ONPAGE_MISSING_TITLE",
                    severity="high",
                    title="Missing <title> element",
                    evidence=f"No title text found on {normalized_url}.",
                    recommended_fix="Add concise 30-65 character tool title.",
                    auto_fixable=True,
                )
            )
        elif not (25 <= len(title_text) <= 68):
            onpage_score -= 10
            issues.append(
                AuditIssueCandidate(
                    category="onpage",
                    rule_id="ONPAGE_TITLE_LENGTH",
                    severity="medium",
                    title=f"Suboptimal title length ({len(title_text)} chars)",
                    evidence=f"Title: '{title_text[:80]}'",
                    recommended_fix="Keep <title> between 30 and 65 characters for SERP snippet clarity.",
                    auto_fixable=True,
                )
            )

        if not meta_desc:
            onpage_score -= 20
            issues.append(
                AuditIssueCandidate(
                    category="onpage",
                    rule_id="ONPAGE_MISSING_META_DESC",
                    severity="high",
                    title="Missing meta description",
                    evidence="No <meta name='description'> content present.",
                    recommended_fix="Author a 120-155 character meta description explaining formulas & units.",
                    auto_fixable=True,
                )
            )
        elif not (65 <= len(meta_desc) <= 165):
            onpage_score -= 8
            issues.append(
                AuditIssueCandidate(
                    category="onpage",
                    rule_id="ONPAGE_META_DESC_LENGTH",
                    severity="low",
                    title=f"Suboptimal meta description length ({len(meta_desc)} chars)",
                    evidence=f"Description length={len(meta_desc)} (target 70-160).",
                    recommended_fix="Tighten or expand meta description to 70-160 characters.",
                    auto_fixable=True,
                )
            )

        h1_tags = soup.find_all("h1")
        if len(h1_tags) == 0:
            onpage_score -= 20
            issues.append(
                AuditIssueCandidate(
                    category="onpage",
                    rule_id="ONPAGE_MISSING_H1",
                    severity="high",
                    title="Missing primary <h1> heading",
                    evidence=f"Found 0 <h1> tags on {normalized_url}.",
                    recommended_fix="Ensure page renders one semantic <h1> matching primary user query.",
                    auto_fixable=True,
                )
            )
        elif len(h1_tags) > 1:
            onpage_score -= 10
            issues.append(
                AuditIssueCandidate(
                    category="onpage",
                    rule_id="ONPAGE_MULTIPLE_H1",
                    severity="medium",
                    title=f"Multiple <h1> headings ({len(h1_tags)})",
                    evidence="Pages should expose a single primary <h1> landmark.",
                    recommended_fix="Keep a single <h1> and demote secondary headings to <h2>.",
                    auto_fixable=False,
                )
            )

        if word_count < 250:
            onpage_score -= 20
            issues.append(
                AuditIssueCandidate(
                    category="onpage",
                    rule_id="ONPAGE_THIN_CONTENT",
                    severity="medium" if word_count >= 120 else "high",
                    title=f"Thin visible content ({word_count} words)",
                    evidence=f"Extracted {word_count} visible words (target >= 250 for tool explanation + formulas).",
                    recommended_fix="Add conversion formulas, reference table, and worked examples in tools_content_custom.",
                    auto_fixable=True,
                )
            )

        imgs_missing_alt = [
            img for img in soup.find_all("img") if not str(img.get("alt") or "").strip()
        ]
        if imgs_missing_alt:
            onpage_score -= min(15, len(imgs_missing_alt) * 5)
            issues.append(
                AuditIssueCandidate(
                    category="onpage",
                    rule_id="ONPAGE_MISSING_ALT",
                    severity="low",
                    title=f"{len(imgs_missing_alt)} image(s) missing alt text",
                    evidence=f"{len(imgs_missing_alt)} <img> elements lack descriptive alt attributes.",
                    recommended_fix="Add concise descriptive alt text for diagrams and tool icons.",
                    auto_fixable=False,
                )
            )

        # --- Schema checks (claude-seo v2.5.0) ---
        schema_score = 100
        detected_schemas: list[str] = []
        json_ld_errors = 0
        for script in soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.IGNORECASE)}):
            raw_json = (script.string or script.get_text() or "").strip()
            if not raw_json:
                continue
            try:
                parsed_json = json.loads(raw_json)
                _collect_schema_types(parsed_json, detected_schemas)
            except ValueError:
                json_ld_errors += 1

        if json_ld_errors > 0:
            schema_score -= 35
            issues.append(
                AuditIssueCandidate(
                    category="schema",
                    rule_id="SCHEMA_INVALID_JSONLD",
                    severity="high",
                    title=f"{json_ld_errors} malformed JSON-LD block(s)",
                    evidence="json.loads() failed on <script type='application/ld+json'>.",
                    recommended_fix="Fix JSON syntax in structured data template.",
                    auto_fixable=False,
                )
            )

        unique_schemas = list(dict.fromkeys(detected_schemas))
        if not unique_schemas:
            schema_score -= 45
            issues.append(
                AuditIssueCandidate(
                    category="schema",
                    rule_id="SCHEMA_NONE_DETECTED",
                    severity="high",
                    title="No Schema.org JSON-LD structured data detected",
                    evidence=f"Found 0 valid JSON-LD @types on {normalized_url}.",
                    recommended_fix="Emit WebApplication + BreadcrumbList + Organization JSON-LD.",
                    auto_fixable=True,
                )
            )
        elif not any(t in {"WebApplication", "SoftwareApplication", "Organization", "Article", "HowTo", "Product"} for t in unique_schemas):
            schema_score -= 20
            issues.append(
                AuditIssueCandidate(
                    category="schema",
                    rule_id="SCHEMA_MISSING_CORE_ENTITY",
                    severity="medium",
                    title="Missing WebApplication / Organization Schema.org entity",
                    evidence=f"Detected schemas: {', '.join(unique_schemas)}",
                    recommended_fix="Add WebApplication or SoftwareApplication entity with applicationCategory.",
                    auto_fixable=True,
                )
            )

        # claude-seo v2.5.0: FAQPage retired for non-authority sites -> Info severity only (never High/Critical)
        if "FAQPage" in unique_schemas:
            issues.append(
                AuditIssueCandidate(
                    category="schema",
                    rule_id="SCHEMA_FAQPAGE_RETIRED",
                    severity="info",
                    title="FAQPage rich results retired by Google (May 2026 policy)",
                    evidence="FAQPage JSON-LD detected; Google limits FAQ rich snippets to gov/health authorities.",
                    recommended_fix="Keep QA text visible in HTML for AI search citability; do not expect Google FAQ rich results.",
                    auto_fixable=False,
                )
            )
        if "HowTo" in unique_schemas:
            issues.append(
                AuditIssueCandidate(
                    category="schema",
                    rule_id="SCHEMA_HOWTO_DEPRECATED",
                    severity="info",
                    title="HowTo rich results deprecated by Google",
                    evidence="HowTo JSON-LD detected; retain step structure in semantic HTML headings.",
                    recommended_fix="Prefer WebApplication schema plus clear HTML step lists.",
                    auto_fixable=False,
                )
            )

        # --- Anti-Gaming checks (claude-seo v2.5.0 security guardrails) ---
        anti_gaming_flags: list[str] = []
        if _PROMPT_INJECTION_RE.search(html) or (llms_txt and _PROMPT_INJECTION_RE.search(llms_txt)):
            anti_gaming_flags.append("prompt_injection_pattern")
            tech_score -= 40
            issues.append(
                AuditIssueCandidate(
                    category="anti_gaming",
                    rule_id="ANTI_GAMING_PROMPT_INJECTION",
                    severity="critical",
                    title="Prompt-injection pattern detected in page or llms.txt",
                    evidence="Matched adversarial instruction markers in HTML or /llms.txt.",
                    recommended_fix="Sanitize user-supplied/template text to remove prompt-injection strings immediately.",
                    auto_fixable=False,
                )
            )
        for el in soup.find_all(style=_HIDDEN_STYLE_RE):
            hidden_words = len(el.get_text(" ", strip=True).split())
            if hidden_words >= 35:
                anti_gaming_flags.append("hidden_text_stuffing")
                onpage_score -= 30
                issues.append(
                    AuditIssueCandidate(
                        category="anti_gaming",
                        rule_id="ANTI_GAMING_HIDDEN_TEXT",
                        severity="critical",
                        title=f"Hidden text block detected ({hidden_words} words)",
                        evidence=f"Hidden element via inline CSS contains {hidden_words} words.",
                        recommended_fix="Remove hidden SEO keyword blocks; surface useful guide prose visibly.",
                        auto_fixable=False,
                    )
                )
                break

        # --- 5-Pillar GEO Scoring (claude-seo v2.5.0) ---
        paragraphs = [p.get_text(" ", strip=True) for p in clean_soup.find_all("p")]
        has_definition_lead = any(len(p.split()) >= 35 for p in paragraphs[:3])
        numeric_hits = len(_NUMERIC_OR_UNIT_RE.findall(visible_text))
        h2_h3_tags = clean_soup.find_all(["h2", "h3"])
        question_headings = sum(1 for h in h2_h3_tags if "?" in h.get_text(" ", strip=True))
        citability_score = min(
            100,
            (40 if has_definition_lead else 15)
            + min(35, numeric_hits * 5)
            + (25 if question_headings >= 1 or len(h2_h3_tags) >= 2 else 10),
        )

        has_lists = bool(clean_soup.find(["ul", "ol"]))
        has_tables = bool(clean_soup.find("table"))
        structural_score = min(
            100,
            (25 if len(h1_tags) == 1 else 5)
            + (25 if len(h2_h3_tags) >= 2 else 10)
            + (25 if has_lists or has_tables else 0)
            + (25 if word_count >= 250 else 10),
        )

        has_author = bool(soup.find("meta", attrs={"name": re.compile(r"^author$", re.IGNORECASE)}))
        has_org_schema = any(t in {"Organization", "Person", "WebApplication", "SoftwareApplication"} for t in unique_schemas)
        has_trust_links = any(
            any(tok in str(a.get("href") or "").lower() for tok in ("about", "contact", "privacy", "methodology"))
            for a in soup.find_all("a", href=True)
        )
        authority_score = min(
            100,
            20 + (30 if has_author else 0) + (30 if has_org_schema else 0) + (20 if has_trust_links else 0),
        )

        has_interactive_tool = bool(clean_soup.find(["form", "input", "select"]))
        has_og = bool(
            soup.find("meta", property="og:title") and soup.find("meta", property="og:description")
        )
        all_imgs = soup.find_all("img")
        img_alt_ok = (len(all_imgs) > 0 and not imgs_missing_alt) or has_tables
        multi_modal_score = min(
            100,
            20 + (35 if has_interactive_tool else 0) + (25 if has_og else 0) + (20 if img_alt_ok else 0),
        )

        citability_bots_allowed = len(citability_blocked) == 0
        citability_ratio = (len(_AI_SEARCH_BOTS) - len(citability_blocked)) / len(_AI_SEARCH_BOTS)
        llms_valid = bool(llms_txt and llms_txt.strip() and "#" in llms_txt)
        if not llms_valid:
            issues.append(
                AuditIssueCandidate(
                    category="geo",
                    rule_id="GEO_MISSING_LLMS_TXT",
                    severity="low",
                    title="Missing root /llms.txt index",
                    evidence=f"GET {origin}/llms.txt not found or empty.",
                    recommended_fix=(
                        "Add /llms.txt (emerging non-Google standard used by AI agents and LLM discovery; "
                        "not a ranking factor for Google Search)."
                    ),
                    auto_fixable=True,
                )
            )
        technical_ai_access_score = int(
            round((citability_ratio * 55) + (25 if canonical_href else 0) + (20 if llms_valid else 0))
        )

        if anti_gaming_flags:
            citability_score = max(0, citability_score - 50)
            authority_score = max(0, authority_score - 50)

        geo_score = int(
            round(
                0.25 * citability_score
                + 0.20 * structural_score
                + 0.20 * authority_score
                + 0.15 * multi_modal_score
                + 0.20 * technical_ai_access_score
            )
        )

        tech_score = max(0, min(100, tech_score))
        onpage_score = max(0, min(100, onpage_score))
        schema_score = max(0, min(100, schema_score))
        geo_score = max(0, min(100, geo_score))
        overall_score = int(
            round(0.25 * tech_score + 0.25 * onpage_score + 0.20 * schema_score + 0.30 * geo_score)
        )

        geo_breakdown: dict[str, Any] = {
            "pillars": {
                "citability": citability_score,
                "structural_readability": structural_score,
                "authority_eeat": authority_score,
                "multi_modal": multi_modal_score,
                "technical_ai_access": technical_ai_access_score,
            },
            "crawler_access": crawler_access,
            "llms_txt_present": llms_valid,
            "llms_txt_note": "Non-Google emerging standard helpful for AI agents and RAG citation.",
            "anti_gaming_clean": len(anti_gaming_flags) == 0,
            "anti_gaming_flags": anti_gaming_flags,
            "citability_bots_allowed": citability_bots_allowed,
            "word_count": word_count,
            "has_interactive_tool": has_interactive_tool,
            "redirect_chain": hops,
            "hreflang": hreflang_summary,
        }

        return SeoAuditResult(
            page_url=normalized_url,
            http_status=http_status,
            canonical_url=canonical_href,
            is_noindex=is_noindex,
            overall_score=overall_score,
            technical_score=tech_score,
            onpage_score=onpage_score,
            schema_score=schema_score,
            geo_score=geo_score,
            geo_breakdown=geo_breakdown,
            detected_schemas=unique_schemas,
            issues=issues,
            title=title_text or None,
            meta_description=meta_desc or None,
            word_count=word_count,
            robots_txt=robots_txt,
            llms_txt=llms_txt,
            redirect_chain=hops,
            hreflang_summary=hreflang_summary,
        )

    async def audit_sitemap_parity(
        self,
        origin: str,
        *,
        expected_indexable_urls: set[str] | None = None,
        verify_non_indexable_slugs: Callable[[list[str]], Awaitable[set[str]]] | None = None,
        allowlisted_static_paths: set[str] | None = None,
        probe_limit: int = 50,
        max_child_sitemaps: int = 50,
    ) -> SeoAuditResult:
        """Parse sitemap.xml/index, check parity vs. catalog indexables, and probe for leaks/redirects/noindex."""
        clean_origin = _extract_origin(origin)
        sitemap_root_url = f"{clean_origin}/sitemap.xml"
        issues: list[AuditIssueCandidate] = []
        sitemap_counts: dict[str, int] = {}
        sitemap_fetch_errors: list[dict[str, Any]] = []
        raw_locs: list[str] = []

        try:
            root_resp = await self._http.get(sitemap_root_url)
        except SSRFBlockedError:
            raise
        except Exception as exc:
            return SeoAuditResult(
                page_url=sitemap_root_url,
                http_status=0,
                canonical_url=None,
                is_noindex=False,
                overall_score=0,
                technical_score=0,
                onpage_score=100,
                schema_score=100,
                geo_score=100,
                audit_type="sitemap_parity",
                geo_breakdown={"audit_type": "sitemap_parity", "error": str(exc)},
                issues=[
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="SITEMAP_FETCH_FAILED",
                        severity="critical",
                        title="Failed to fetch /sitemap.xml",
                        evidence=f"Error fetching {sitemap_root_url}: {type(exc).__name__}: {exc}",
                        recommended_fix="Ensure /sitemap.xml responds with HTTP 200 valid XML.",
                        auto_fixable=False,
                    )
                ],
            )

        if root_resp.status_code != 200:
            return SeoAuditResult(
                page_url=sitemap_root_url,
                http_status=root_resp.status_code,
                canonical_url=None,
                is_noindex=False,
                overall_score=20,
                technical_score=20,
                onpage_score=100,
                schema_score=100,
                geo_score=100,
                audit_type="sitemap_parity",
                geo_breakdown={"audit_type": "sitemap_parity", "http_status": root_resp.status_code},
                issues=[
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="SITEMAP_NON_200",
                        severity="critical",
                        title=f"/sitemap.xml returned HTTP {root_resp.status_code}",
                        evidence=f"GET {sitemap_root_url} -> status {root_resp.status_code}",
                        recommended_fix="Restore HTTP 200 XML sitemap response.",
                        auto_fixable=False,
                    )
                ],
            )

        try:
            root_xml = ET.fromstring(root_resp.text)
        except ET.ParseError as exc:
            return SeoAuditResult(
                page_url=sitemap_root_url,
                http_status=root_resp.status_code,
                canonical_url=None,
                is_noindex=False,
                overall_score=20,
                technical_score=20,
                onpage_score=100,
                schema_score=100,
                geo_score=100,
                audit_type="sitemap_parity",
                geo_breakdown={"audit_type": "sitemap_parity", "xml_error": str(exc)},
                issues=[
                    AuditIssueCandidate(
                        category="technical",
                        rule_id="SITEMAP_INVALID_XML",
                        severity="critical",
                        title="Malformed XML in /sitemap.xml",
                        evidence=f"XML parse error: {exc}",
                        recommended_fix="Fix XML escaping/structure in Sitemap controller.",
                        auto_fixable=False,
                    )
                ],
            )

        def _extract_locs(root_node: ET.Element) -> list[str]:
            return [
                el.text.strip()
                for el in root_node.iter()
                if el.tag.endswith("loc") and el.text and el.text.strip()
            ]

        root_locs = _extract_locs(root_xml)
        if root_xml.tag.endswith("sitemapindex"):
            for child_url in root_locs[:max_child_sitemaps]:
                await self._politeness.wait_turn(child_url)
                try:
                    c_resp = await self._http.get(child_url)
                    if c_resp.status_code != 200:
                        sitemap_fetch_errors.append(
                            {"url": child_url, "status_code": c_resp.status_code}
                        )
                        continue
                    c_xml = ET.fromstring(c_resp.text)
                    c_locs = _extract_locs(c_xml)
                    sitemap_counts[urlparse(child_url).path.lstrip("/") or child_url] = len(c_locs)
                    raw_locs.extend(c_locs)
                except SSRFBlockedError:
                    raise
                except Exception as exc:
                    sitemap_fetch_errors.append({"url": child_url, "error": str(exc)})
        else:
            sitemap_counts["sitemap.xml"] = len(root_locs)
            raw_locs.extend(root_locs)

        # Deduplicate while tracking duplicates
        norm_sitemap_set: set[str] = set()
        duplicate_count = 0
        for u in raw_locs:
            nu = normalize_audit_url(u)
            if nu in norm_sitemap_set:
                duplicate_count += 1
            norm_sitemap_set.add(nu)

        allow_paths = allowlisted_static_paths or _DEFAULT_STATIC_ALLOWLIST_PATHS
        norm_expected = {normalize_audit_url(u) for u in (expected_indexable_urls or set())}
        missing_from_sitemap = sorted(norm_expected - norm_sitemap_set) if norm_expected else []

        # Scale-safe leak detection: never load 118k non-indexable rows into RAM.
        # Compute candidate unexpected URLs = sitemap - expected_indexable - static allowlist
        candidate_unexpected = [
            u
            for u in sorted(norm_sitemap_set - norm_expected)
            if (urlparse(u).path or "/") not in allow_paths
            and not any((urlparse(u).path or "/").startswith(p) for p in ("/discipline", "/page/", "/blog/"))
        ]
        confirmed_leaks: list[str] = []
        if candidate_unexpected and verify_non_indexable_slugs is not None:
            slug_map = {
                urlparse(u).path.strip("/"): u
                for u in candidate_unexpected
                if urlparse(u).path.strip("/")
            }
            leaked_slugs = await verify_non_indexable_slugs(list(slug_map.keys()))
            confirmed_leaks = sorted(slug_map[s] for s in leaked_slugs if s in slug_map)

        # Probe up to probe_limit URLs through DomainPolitenessLimiter
        probe_candidates: list[str] = []
        for u in [*missing_from_sitemap[: max(5, probe_limit // 3)], *sorted(norm_sitemap_set)]:
            if u not in probe_candidates:
                probe_candidates.append(u)
            if len(probe_candidates) >= probe_limit:
                break

        redirect_urls: list[dict[str, Any]] = []
        error_urls: list[dict[str, Any]] = []
        non_self_canonical_urls: list[dict[str, Any]] = []
        accidental_noindex_urls: list[str] = []

        for target in probe_candidates:
            await self._politeness.wait_turn(target)
            try:
                p_resp = await self._http.get(target)
            except Exception as exc:
                error_urls.append({"url": target, "error": str(exc)})
                continue

            hops = list(getattr(p_resp, "redirect_chain", []) or [])
            if hops:
                redirect_urls.append(
                    {"url": target, "final_url": p_resp.url, "hops": len(hops)}
                )
            if p_resp.status_code >= 400:
                error_urls.append({"url": target, "status_code": p_resp.status_code})
                continue

            p_soup = BeautifulSoup(p_resp.text, "html.parser")
            c_tag = p_soup.find(
                "link",
                rel=lambda v: bool(v and "canonical" in [x.lower() for x in (v if isinstance(v, list) else [v])]),
            )
            c_href = str(c_tag.get("href") or "").strip() if c_tag else None
            if c_href:
                c_abs = normalize_audit_url(urljoin(p_resp.url, c_href))
                if c_abs != normalize_audit_url(p_resp.url):
                    non_self_canonical_urls.append({"url": target, "canonical": c_abs})

            r_tag = p_soup.find("meta", attrs={"name": re.compile(r"^robots$", re.IGNORECASE)})
            r_val = str(r_tag.get("content") or "").lower() if r_tag else ""
            xr_val = p_resp.headers.get("x-robots-tag", "").lower()
            if "noindex" in r_val or "noindex" in xr_val:
                if target in norm_expected or target in norm_sitemap_set:
                    accidental_noindex_urls.append(target)

        tech_score = 100
        if sitemap_fetch_errors:
            tech_score -= min(25, len(sitemap_fetch_errors) * 10)
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="SITEMAP_CHILD_ERROR",
                    severity="high",
                    title=f"{len(sitemap_fetch_errors)} child sitemap(s) returned non-200 or invalid XML",
                    evidence=json.dumps(sitemap_fetch_errors[:5]),
                    recommended_fix="Remove retired child sitemaps from sitemap index or restore HTTP 200 XML.",
                    auto_fixable=False,
                )
            )
        if missing_from_sitemap:
            tech_score -= min(30, 10 + len(missing_from_sitemap) // 5)
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="SITEMAP_MISSING_INDEXABLE",
                    severity="high",
                    title=f"{len(missing_from_sitemap)} indexable catalog route(s) missing from sitemap.xml",
                    evidence=f"Sample missing: {', '.join(missing_from_sitemap[:8])}",
                    recommended_fix="Sync Taxonomy::get_indexable_converters/standalone_tools with sitemap_converters_top500.xml.",
                    auto_fixable=False,
                )
            )
        if confirmed_leaks:
            tech_score -= 30
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="SITEMAP_NON_INDEXABLE_LEAK",
                    severity="critical",
                    title=f"{len(confirmed_leaks)} non-indexable (is_indexable=0) URL(s) leaked into sitemap.xml",
                    evidence=f"Leaked URLs: {', '.join(confirmed_leaks[:8])}",
                    recommended_fix="Exclude is_indexable=0 routes from Sitemap controller immediately to protect crawl budget.",
                    auto_fixable=False,
                )
            )
        if accidental_noindex_urls:
            tech_score -= 35
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_BULK_ACCIDENTAL_NOINDEX",
                    severity="critical",
                    title=f"Bulk accidental noindex detected on {len(accidental_noindex_urls)} probed sitemap/indexable URL(s)",
                    evidence=f"Affected URLs: {', '.join(accidental_noindex_urls[:8])}",
                    recommended_fix="Ensure tools_registry.is_indexable=1 and remove noindex meta/X-Robots-Tag.",
                    auto_fixable=True,
                )
            )
        if redirect_urls:
            tech_score -= min(20, len(redirect_urls) * 4)
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_SITEMAP_REDIRECT_URL",
                    severity="high",
                    title=f"{len(redirect_urls)} probed sitemap URL(s) returned 3xx redirects",
                    evidence=json.dumps(redirect_urls[:5]),
                    recommended_fix="Emit final canonical URLs directly inside sitemap XML.",
                    auto_fixable=False,
                )
            )
        if error_urls:
            tech_score -= min(30, len(error_urls) * 8)
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_SITEMAP_ERROR_URL",
                    severity="critical",
                    title=f"{len(error_urls)} probed sitemap URL(s) returned 4xx/5xx or failed",
                    evidence=json.dumps(error_urls[:5]),
                    recommended_fix="Remove dead routes from sitemap or restore HTTP 200.",
                    auto_fixable=False,
                )
            )
        if non_self_canonical_urls:
            tech_score -= min(20, len(non_self_canonical_urls) * 4)
            issues.append(
                AuditIssueCandidate(
                    category="technical",
                    rule_id="TECH_SITEMAP_NON_SELF_CANONICAL",
                    severity="high",
                    title=f"{len(non_self_canonical_urls)} probed sitemap URL(s) declare non-self canonical",
                    evidence=json.dumps(non_self_canonical_urls[:5]),
                    recommended_fix="Ensure sitemap URLs match each page's self-referencing <link rel='canonical'>.",
                    auto_fixable=False,
                )
            )

        tech_score = max(0, min(100, tech_score))
        parity_payload: dict[str, Any] = {
            "audit_type": "sitemap_parity",
            "origin": clean_origin,
            "sitemap_url": sitemap_root_url,
            "sitemap_counts": sitemap_counts,
            "sitemap_urls_total": len(norm_sitemap_set),
            "duplicate_urls_count": duplicate_count,
            "catalog_indexable_total": len(norm_expected),
            "missing_from_sitemap_count": len(missing_from_sitemap),
            "missing_from_sitemap_sample": missing_from_sitemap[:25],
            "confirmed_non_indexable_leaks_count": len(confirmed_leaks),
            "confirmed_non_indexable_leaks_sample": confirmed_leaks[:25],
            "uncataloged_sitemap_urls_count": len(candidate_unexpected),
            "probed_count": len(probe_candidates),
            "redirect_urls": redirect_urls[:20],
            "error_urls": error_urls[:20],
            "non_self_canonical_urls": non_self_canonical_urls[:20],
            "accidental_noindex_urls": accidental_noindex_urls[:20],
            "sitemap_fetch_errors": sitemap_fetch_errors[:10],
        }
        return SeoAuditResult(
            page_url=sitemap_root_url,
            http_status=root_resp.status_code,
            canonical_url=sitemap_root_url,
            is_noindex=False,
            overall_score=tech_score,
            technical_score=tech_score,
            onpage_score=100,
            schema_score=100,
            geo_score=100,
            audit_type="sitemap_parity",
            geo_breakdown=parity_payload,
            issues=issues,
            sitemap_parity=parity_payload,
        )
