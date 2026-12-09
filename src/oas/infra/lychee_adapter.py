"""SSRF-safe Lychee Rust CLI adapter with SafeHttpClient fallback for broken-link discovery."""

from __future__ import annotations

import asyncio
import contextlib
import html as html_lib
import ipaddress
import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from oas.domain.errors import SSRFBlockedError
from oas.infra.http_safe import SafeHttpClient, SafeHttpResponse, is_ip_unsafe
from oas.observability import get_logger

logger = get_logger(__name__)

_SOFT_404_RE = re.compile(r"(?:404|not found|page removed|domain for sale|expired)", re.IGNORECASE)
_HTTP_STATUS_RE = re.compile(r"\b([45]\d{2})\b")
_UNSAFE_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
    }
)


def is_unsafe_link_host(hostname: str) -> bool:
    """Return True if hostname is a loopback/private/link-local IP literal or internal host."""
    clean = hostname.strip().lower().strip("[]").rstrip(".")
    if not clean:
        return True
    if clean in _UNSAFE_HOSTNAMES or clean.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        ip_obj = ipaddress.ip_address(clean)
        return is_ip_unsafe(str(ip_obj))
    except ValueError:
        return False


@dataclass(frozen=True)
class LycheeLinkFinding:
    """Broken link detected by lychee or SafeHttpClient fallback paired with page context."""

    url: str
    status_code: int
    reason: str
    anchor_text: str
    page_section: str


@dataclass(frozen=True)
class LycheeScanResult:
    """Structured scan output from LycheeAdapter."""

    base_url: str
    page_title: str | None
    broken_links: list[LycheeLinkFinding]
    checked_count: int
    filtered_unsafe_count: int
    engine: str


@dataclass(frozen=True)
class SanitizedHtmlBundle:
    """Sanitized link-only HTML plus anchor/heading metadata for safe lychee execution."""

    stub_html: str
    page_title: str | None
    link_meta: dict[str, tuple[str, str]]
    checked_urls: list[str]
    filtered_unsafe_count: int


def sanitize_html_for_lychee(
    raw_html: str,
    *,
    base_url: str,
    max_links: int = 200,
    include_internal: bool = False,
) -> SanitizedHtmlBundle:
    """
    Extract safe http(s) <a> links paired with <h1-h3> context into a stripped HTML stub.

    Strips non-http(s) schemes (file:, javascript:, mailto:, data:), embedded credentials,
    and private/loopback/metadata IP literals or internal hostnames, capping outbound targets.
    """
    soup = BeautifulSoup(raw_html, "html.parser")
    title_el = soup.find("title")
    page_title = title_el.get_text(" ", strip=True)[:250] if title_el else None
    source_domain = urlparse(base_url).netloc.lower().split(":", 1)[0]

    link_meta: dict[str, tuple[str, str]] = {}
    checked_urls: list[str] = []
    filtered_unsafe = 0

    for anchor in soup.find_all("a", href=True):
        raw_href = str(anchor["href"]).strip()
        if not raw_href or raw_href.startswith("#"):
            continue
        low_href = raw_href.lower()
        if low_href.startswith("mailto:"):
            # Mail addresses are extracted in Python; never probe via lychee
            continue

        abs_url = urljoin(base_url, raw_href)
        parsed = urlparse(abs_url)
        scheme = parsed.scheme.lower()
        if scheme not in {"http", "https"}:
            filtered_unsafe += 1
            continue
        if parsed.username or parsed.password or not parsed.hostname:
            filtered_unsafe += 1
            continue
        if is_unsafe_link_host(parsed.hostname):
            filtered_unsafe += 1
            continue

        target_domain = parsed.netloc.lower().split(":", 1)[0]
        if not include_internal and target_domain == source_domain:
            continue

        if abs_url in link_meta:
            continue
        if len(checked_urls) >= max_links:
            break

        anchor_text = anchor.get_text(" ", strip=True)[:200]
        heading = anchor.find_previous(["h1", "h2", "h3"])
        page_section = heading.get_text(" ", strip=True)[:200] if heading else ""
        link_meta[abs_url] = (anchor_text, page_section)
        checked_urls.append(abs_url)

    anchors_html = "\n".join(
        f'<li><a href="{html_lib.escape(u, quote=True)}">'
        f"{html_lib.escape(link_meta[u][0] or u)}</a></li>"
        for u in checked_urls
    )
    stub_html = (
        "<!doctype html><html><head><meta charset='utf-8'></head>"
        f"<body><ul>\n{anchors_html}\n</ul></body></html>\n"
    )
    return SanitizedHtmlBundle(
        stub_html=stub_html,
        page_title=page_title,
        link_meta=link_meta,
        checked_urls=checked_urls,
        filtered_unsafe_count=filtered_unsafe,
    )


def _extract_status_and_reason(status_val: Any, fallback_code: Any = None) -> tuple[bool, int, str]:
    """Normalize lychee JSON status objects across v0.15-v0.18+ schemas."""
    if fallback_code is not None and isinstance(fallback_code, int):
        if fallback_code >= 400:
            return True, fallback_code, f"HTTP {fallback_code}"

    if isinstance(status_val, dict):
        if "Ok" in status_val:
            return False, int(status_val["Ok"] or 200), "OK"
        if "Excluded" in status_val or "Cached" in status_val:
            return False, 0, "SKIPPED"
        # Error variants: {"Error": "..."} or {"Fail": ...} or {"HttpError": 404}
        raw_err = status_val.get("Error") or status_val.get("Fail") or status_val
        serialized = json.dumps(raw_err, default=str) if not isinstance(raw_err, str) else raw_err
        m = _HTTP_STATUS_RE.search(serialized)
        code = int(m.group(1)) if m else 0
        return True, code, serialized[:240]

    if isinstance(status_val, str):
        low = status_val.lower()
        if low.startswith("ok"):
            return False, 200, "OK"
        m = _HTTP_STATUS_RE.search(status_val)
        code = int(m.group(1)) if m else 0
        return True, code, status_val[:240]

    return False, 0, "UNKNOWN"


def parse_lychee_json_report(
    raw_json: str,
    *,
    link_meta: dict[str, tuple[str, str]],
) -> list[LycheeLinkFinding]:
    """Parse lychee --format json output (error_map, fail_map, or results list)."""
    payload = json.loads(raw_json)
    findings: list[LycheeLinkFinding] = []
    seen_urls: set[str] = set()

    def _append(url_val: str, status_code: int, reason: str) -> None:
        clean_url = url_val.strip()
        if not clean_url or clean_url in seen_urls or clean_url not in link_meta:
            return
        parsed = urlparse(clean_url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return
        if is_unsafe_link_host(parsed.hostname):
            return
        seen_urls.add(clean_url)
        anchor_text, page_section = link_meta[clean_url]
        findings.append(
            LycheeLinkFinding(
                url=clean_url,
                status_code=status_code,
                reason=reason,
                anchor_text=anchor_text,
                page_section=page_section,
            )
        )

    if isinstance(payload, dict):
        # Support lychee >=0.18 (error_map) and older lychee (fail_map)
        for map_key in ("error_map", "fail_map"):
            err_map = payload.get(map_key)
            if isinstance(err_map, dict):
                for _source, entries in err_map.items():
                    if not isinstance(entries, list):
                        continue
                    for item in entries:
                        if not isinstance(item, dict):
                            continue
                        url_val = str(item.get("url") or "")
                        _is_err, code, reason = _extract_status_and_reason(
                            item.get("status"), item.get("code")
                        )
                        _append(url_val, code, reason or "BROKEN_LINK")

        results = payload.get("results")
        if isinstance(results, list):
            for item in results:
                if not isinstance(item, dict):
                    continue
                url_val = str(item.get("url") or "")
                is_err, code, reason = _extract_status_and_reason(
                    item.get("status"), item.get("code")
                )
                if is_err:
                    _append(url_val, code, reason)

    return findings


class LycheeAdapter:
    """Async wrapper around the Rust `lychee` binary with SSRF pre-filtering and HTTP fallback."""

    def __init__(
        self,
        *,
        binary: str = "lychee",
        cache_dir: Path | None = None,
        http_client: SafeHttpClient | None = None,
        max_links_per_page: int = 200,
    ) -> None:
        self._binary = binary
        self._cache_dir = cache_dir or Path("./data/lychee-cache")
        self._http = http_client or SafeHttpClient()
        self._max_links = max_links_per_page

    def resolve_binary(self) -> str | None:
        explicit = Path(self._binary)
        if explicit.is_file():
            return str(explicit)
        from oas.infra.browser_runtime import vendor_bin_paths

        for vbin in vendor_bin_paths():
            for cand in (self._binary, f"{self._binary}.exe"):
                candidate = vbin / cand
                if candidate.is_file():
                    return str(candidate)
        return shutil.which(self._binary)

    def is_available(self) -> bool:
        return self.resolve_binary() is not None

    async def _check_link_safe_http(self, url: str) -> tuple[bool, int, str]:
        for attempt in range(2):
            try:
                resp: SafeHttpResponse = await self._http.head(url)
                if resp.status_code in {403, 405, 501}:
                    resp = await self._http.get(url, max_read_bytes=8192)
                if resp.status_code >= 500 and attempt == 0:
                    await asyncio.sleep(0.3)
                    continue
                if resp.status_code >= 400:
                    return True, resp.status_code, f"HTTP {resp.status_code}"
                if resp.status_code == 200 and resp.text:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    title = soup.find("title")
                    if title and _SOFT_404_RE.search(title.get_text(" ", strip=True)):
                        return True, 200, "SOFT_404"
                return False, resp.status_code, "OK"
            except SSRFBlockedError:
                return False, 0, "SSRF_OR_DNS_BLOCKED"
            except Exception as exc:
                if attempt == 0:
                    await asyncio.sleep(0.3)
                    continue
                return True, 0, f"NETWORK_ERROR: {type(exc).__name__}"
        return False, 0, "UNKNOWN"

    async def _fallback_scan(
        self, bundle: SanitizedHtmlBundle, *, base_url: str
    ) -> LycheeScanResult:
        sem = asyncio.Semaphore(8)

        async def _probe(u: str) -> LycheeLinkFinding | None:
            async with sem:
                is_broken, code, reason = await self._check_link_safe_http(u)
                if not is_broken:
                    return None
                anchor_text, page_section = bundle.link_meta[u]
                return LycheeLinkFinding(
                    url=u,
                    status_code=code,
                    reason=reason,
                    anchor_text=anchor_text,
                    page_section=page_section,
                )

        raw = await asyncio.gather(*(_probe(u) for u in bundle.checked_urls))
        findings = [item for item in raw if item is not None]
        return LycheeScanResult(
            base_url=base_url,
            page_title=bundle.page_title,
            broken_links=findings,
            checked_count=len(bundle.checked_urls),
            filtered_unsafe_count=bundle.filtered_unsafe_count,
            engine="safe_http_fallback",
        )

    async def scan_html(
        self,
        html: str,
        *,
        base_url: str,
        timeout_seconds: int = 8,
        max_concurrency: int = 16,
        include_internal: bool = False,
    ) -> LycheeScanResult:
        """Scan pre-fetched HTML for broken links via SSRF-filtered lychee CLI or SafeHttpClient."""
        bundle = sanitize_html_for_lychee(
            html,
            base_url=base_url,
            max_links=self._max_links,
            include_internal=include_internal,
        )
        if not bundle.checked_urls:
            return LycheeScanResult(
                base_url=base_url,
                page_title=bundle.page_title,
                broken_links=[],
                checked_count=0,
                filtered_unsafe_count=bundle.filtered_unsafe_count,
                engine="lychee" if self.is_available() else "safe_http_fallback",
            )

        bin_path = self.resolve_binary()
        if bin_path is None:
            return await self._fallback_scan(bundle, base_url=base_url)

        self._cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="oas-lychee-") as tmp_dir:
            tmp_html = Path(tmp_dir) / "page.html"
            tmp_html.write_text(bundle.stub_html, encoding="utf-8")
            cmd = [
                bin_path,
                "--format",
                "json",
                "--exclude-mail",
                "--exclude-all-private",
                "--max-redirects",
                "3",
                "--cache",
                "--max-cache-age",
                "24h",
                "--max-concurrency",
                str(max_concurrency),
                "--timeout",
                str(timeout_seconds),
                "--no-progress",
                "--base-url",
                base_url,
                str(tmp_html),
            ]
            proc: asyncio.subprocess.Process | None = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=str(self._cache_dir.resolve()),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout_b, stderr_b = await asyncio.wait_for(
                    proc.communicate(),
                    timeout=max(15.0, float(timeout_seconds) * 4.0),
                )
            except Exception as exc:
                if proc is not None and proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                logger.warning("lychee_exec_failed_fallback", error=str(exc), base_url=base_url)
                return await self._fallback_scan(bundle, base_url=base_url)

            if proc.returncode not in {0, 2}:
                logger.warning(
                    "lychee_nonzero_exit_fallback",
                    returncode=proc.returncode,
                    stderr=stderr_b.decode(errors="replace")[:300],
                )
                return await self._fallback_scan(bundle, base_url=base_url)

            stdout_text = stdout_b.decode(encoding="utf-8", errors="replace").strip()
            if not stdout_text:
                return LycheeScanResult(
                    base_url=base_url,
                    page_title=bundle.page_title,
                    broken_links=[],
                    checked_count=len(bundle.checked_urls),
                    filtered_unsafe_count=bundle.filtered_unsafe_count,
                    engine="lychee",
                )
            try:
                findings = parse_lychee_json_report(stdout_text, link_meta=bundle.link_meta)
            except Exception as exc:
                logger.warning("lychee_parse_failed_fallback", error=str(exc))
                return await self._fallback_scan(bundle, base_url=base_url)

            return LycheeScanResult(
                base_url=base_url,
                page_title=bundle.page_title,
                broken_links=findings,
                checked_count=len(bundle.checked_urls),
                filtered_unsafe_count=bundle.filtered_unsafe_count,
                engine="lychee",
            )

    async def verify_domain_backlinks(
        self,
        html: str,
        *,
        base_url: str,
        target_domain: str,
        timeout_seconds: int = 8,
    ) -> dict[str, Any]:
        """
        Verify whether HTML contains an active <a href> pointing to target_domain (www.-normalized).

        Prioritizes 'live' (at least one resolving dofollow link) over 'nofollow' and 'missing'.
        """
        norm_target = target_domain.strip().lower().rstrip(".").removeprefix("www.")
        if not norm_target:
            return {
                "status": "missing",
                "found_url": None,
                "found_urls": [],
                "nofollow_urls": [],
                "broken_target_urls": [],
                "engine": "none",
            }

        soup = BeautifulSoup(html, "html.parser")
        url_dofollow: dict[str, bool] = {}
        url_order: list[str] = []

        for anchor in soup.find_all("a", href=True):
            raw_href = str(anchor["href"]).strip()
            if not raw_href or raw_href.startswith("#") or raw_href.lower().startswith("mailto:"):
                continue
            abs_url = urljoin(base_url, raw_href)
            parsed = urlparse(abs_url)
            if parsed.scheme.lower() not in {"http", "https"}:
                continue
            if parsed.username or parsed.password or not parsed.hostname:
                continue
            if is_unsafe_link_host(parsed.hostname):
                continue

            host_norm = parsed.hostname.strip().lower().rstrip(".").removeprefix("www.")
            if host_norm != norm_target and not host_norm.endswith(f".{norm_target}"):
                continue

            raw_rel = anchor.get("rel")
            if isinstance(raw_rel, (list, tuple)):
                rel_tokens = {str(t).strip().lower() for t in raw_rel if str(t).strip()}
            elif isinstance(raw_rel, str):
                rel_tokens = {t.strip().lower() for t in raw_rel.split() if t.strip()}
            else:
                rel_tokens = set()
            is_dofollow = "nofollow" not in rel_tokens

            if abs_url not in url_dofollow:
                url_dofollow[abs_url] = is_dofollow
                url_order.append(abs_url)
            elif is_dofollow:
                url_dofollow[abs_url] = True

        if not url_order:
            return {
                "status": "missing",
                "found_url": None,
                "found_urls": [],
                "nofollow_urls": [],
                "broken_target_urls": [],
                "engine": "lychee" if self.is_available() else "safe_http_fallback",
            }

        stub_anchors = "\n".join(
            f'<li><a href="{html_lib.escape(u, quote=True)}">{html_lib.escape(u)}</a></li>'
            for u in url_order[:25]
        )
        stub_html = (
            "<!doctype html><html><head><meta charset='utf-8'></head>"
            f"<body><ul>\n{stub_anchors}\n</ul></body></html>\n"
        )
        scan_res = await self.scan_html(
            stub_html,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
            include_internal=True,
        )
        broken_urls = {b.url for b in scan_res.broken_links}
        active_urls = [u for u in url_order[:25] if u not in broken_urls]
        dofollow_active = [u for u in active_urls if url_dofollow.get(u, True)]
        nofollow_active = [u for u in active_urls if not url_dofollow.get(u, True)]

        if dofollow_active:
            status = "live"
            found_url: str | None = dofollow_active[0]
        elif nofollow_active:
            status = "nofollow"
            found_url = nofollow_active[0]
        else:
            status = "missing"
            found_url = None

        return {
            "status": status,
            "found_url": found_url,
            "found_urls": active_urls,
            "nofollow_urls": nofollow_active,
            "broken_target_urls": [u for u in url_order[:25] if u in broken_urls],
            "engine": scan_res.engine,
        }
