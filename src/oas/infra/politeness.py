"""Target-domain robots.txt politeness limiter and Retry-After / 429 adaptive throttling."""

from __future__ import annotations

import asyncio
import email.utils
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from oas.db.uow import UoWFactory
from oas.domain.errors import ExternalRateLimitError, PolicyDeniedError
from oas.infra.redis_client import EventBusClient
from oas.observability import get_logger

if TYPE_CHECKING:
    from oas.infra.http_safe import SafeHttpClient

logger = get_logger(__name__)


class RobotsDisallowedError(PolicyDeniedError):
    """Raised when target domain robots.txt disallows crawling the requested URL."""

    def __init__(self, url: str, user_agent: str) -> None:
        super().__init__(
            "ROBOTS_DISALLOWED",
            f"Target robots.txt disallows '{user_agent}' from crawling {url}",
            status_code=403,
        )


def parse_retry_after_seconds(raw_value: str | None, *, default_seconds: float = 30.0) -> float:
    """Parse HTTP Retry-After (integer seconds or RFC 7231 date) and clamp to [5, 900]s."""
    if not raw_value:
        return default_seconds
    cleaned = raw_value.strip()
    if not cleaned:
        return default_seconds
    try:
        secs = float(int(cleaned))
        return max(5.0, min(900.0, secs))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt - datetime.now(UTC)).total_seconds()
        return max(5.0, min(900.0, delta))
    except Exception:
        return default_seconds


class DomainPolitenessLimiter:
    """
    Enforces target-domain robots.txt directives, Crawl-Delay, and 429/503 Retry-After backoff.

    Compatible with both SeoAuditor's `wait_turn(url)`/`note_backoff(url, seconds)` interface
    and DiscoveryService's full `acquire(url)`/`record_response(url, status, headers)` flow.
    """

    def __init__(
        self,
        *,
        bus: EventBusClient | None = None,
        http_client: SafeHttpClient | None = None,
        uow_factory: UoWFactory | None = None,
        user_agent: str = "OAS-LinkChecker/2.0",
        default_delay_seconds: float | None = None,
        min_interval_seconds: float = 0.25,
        max_wait_seconds: float = 15.0,
        robots_cache_ttl_seconds: int = 86400,
    ) -> None:
        self._bus = bus
        self._http = http_client
        self._uow_factory = uow_factory
        self._user_agent = user_agent
        delay = min_interval_seconds if default_delay_seconds is None else default_delay_seconds
        self._default_delay = max(0.0, float(delay))
        self._max_wait = max(1.0, float(max_wait_seconds))
        self._robots_ttl = max(60, int(robots_cache_ttl_seconds))

        self._robots_mem: dict[str, tuple[str, float]] = {}
        self._domain_next_allowed: dict[str, float] = {}
        self._domain_backoff_level: dict[str, int] = {}
        self._domain_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def configure(
        self,
        *,
        bus: EventBusClient | None = None,
        http_client: SafeHttpClient | None = None,
        uow_factory: UoWFactory | None = None,
        default_delay_seconds: float | None = None,
    ) -> None:
        if bus is not None:
            self._bus = bus
        if http_client is not None:
            self._http = http_client
        if uow_factory is not None:
            self._uow_factory = uow_factory
        if default_delay_seconds is not None:
            self._default_delay = max(0.0, float(default_delay_seconds))

    @staticmethod
    def _origin_and_domain(url_or_host: str) -> tuple[str, str]:
        raw = url_or_host.strip()
        if "://" not in raw:
            host = raw.split("/", 1)[0].split(":", 1)[0].lower() or "default"
            return f"https://{host}", host
        parsed = urlparse(raw)
        scheme = parsed.scheme.lower() or "https"
        netloc = parsed.netloc.lower()
        domain = (parsed.hostname or netloc.split(":", 1)[0]).lower() or "default"
        return f"{scheme}://{netloc}", domain

    async def _fetch_robots_txt(self, origin: str) -> str:
        now = time.monotonic()
        mem = self._robots_mem.get(origin)
        if mem is not None and now < mem[1]:
            return mem[0]

        cache_key = f"robots_txt:{origin}"
        if self._uow_factory is not None:
            async with self._uow_factory() as uow:
                cached = await uow.api_cache.get(cache_key)
            if isinstance(cached, dict) and isinstance(cached.get("text"), str):
                text = str(cached["text"])
                self._robots_mem[origin] = (text, now + min(3600, self._robots_ttl))
                return text

        if self._http is None:
            return ""

        robots_url = f"{origin}/robots.txt"
        robots_text = ""
        try:
            # Recursion guard: robots.txt fetch itself MUST bypass politeness limiter!
            resp = await self._http.get(robots_url, max_read_bytes=65536, respect_politeness=False)
            if 200 <= resp.status_code < 300:
                robots_text = resp.text
        except Exception as exc:
            logger.debug("robots_txt_fetch_skipped", origin=origin, error=str(exc))

        self._robots_mem[origin] = (robots_text, now + min(3600, self._robots_ttl))
        if self._uow_factory is not None:
            try:
                async with self._uow_factory() as uow:
                    await uow.api_cache.set(
                        cache_key,
                        namespace="robots_txt",
                        payload={"text": robots_text},
                        ttl_seconds=self._robots_ttl,
                    )
            except Exception:
                pass
        return robots_text

    async def _get_parser(self, origin: str) -> RobotFileParser:
        raw = await self._fetch_robots_txt(origin)
        rp = RobotFileParser()
        rp.set_url(f"{origin}/robots.txt")
        if raw.strip():
            rp.parse(raw.splitlines())
        else:
            rp.parse(["User-agent: *", "Allow: /"])
        return rp

    async def _get_next_allowed_ts(self, domain: str) -> float:
        local_ts = self._domain_next_allowed.get(domain, 0.0)
        if self._bus is not None and self._bus._redis is not None:  # noqa: SLF001
            try:
                raw = await self._bus._redis.get(f"oas:politeness:next:{domain}")  # noqa: SLF001
                if raw is not None:
                    wall_wait = float(raw) - time.time()
                    if wall_wait > 0:
                        return max(local_ts, time.monotonic() + wall_wait)
            except Exception:
                pass
        return local_ts

    async def _set_next_allowed_delta(self, domain: str, delay_seconds: float) -> None:
        if delay_seconds <= 0:
            return
        mono_target = time.monotonic() + delay_seconds
        prev = self._domain_next_allowed.get(domain, 0.0)
        if mono_target > prev:
            self._domain_next_allowed[domain] = mono_target
        if self._bus is not None and self._bus._redis is not None:  # noqa: SLF001
            try:
                wall_target = time.time() + delay_seconds
                ttl = max(5, int(delay_seconds) + 5)
                await self._bus._redis.set(f"oas:politeness:next:{domain}", str(wall_target), ex=ttl)  # noqa: SLF001
            except Exception:
                pass

    async def acquire(
        self,
        url: str,
        *,
        user_agent: str | None = None,
        check_robots: bool = True,
    ) -> None:
        """Validate robots.txt permission and enforce per-domain Crawl-Delay / Retry-After wait."""
        parsed = urlparse(url)
        if parsed.path == "/robots.txt":
            return
        origin, domain = self._origin_and_domain(url)
        if not domain:
            return

        ua = user_agent or self._user_agent
        crawl_delay = 0.0
        if check_robots and self._http is not None and "://" in url:
            rp = await self._get_parser(origin)
            if not rp.can_fetch(ua, url):
                raise RobotsDisallowedError(url, ua)
            crawl_delay_raw = rp.crawl_delay(ua)
            crawl_delay = float(crawl_delay_raw) if crawl_delay_raw is not None else 0.0

        effective_delay = max(self._default_delay, crawl_delay)
        if effective_delay > self._max_wait:
            raise ExternalRateLimitError(
                f"Target '{domain}' robots.txt Crawl-Delay ({effective_delay:.1f}s) exceeds max wait ({self._max_wait:.1f}s)",
                retry_after_seconds=int(min(900.0, effective_delay)),
            )

        lock = self._domain_locks[domain]
        async with lock:
            next_ts = await self._get_next_allowed_ts(domain)
            now = time.monotonic()
            wait_sec = next_ts - now
            if wait_sec > self._max_wait:
                raise ExternalRateLimitError(
                    f"Target '{domain}' adaptive backoff active ({wait_sec:.1f}s remaining)",
                    retry_after_seconds=int(min(900.0, max(5.0, wait_sec))),
                )
            if wait_sec > 0:
                await asyncio.sleep(wait_sec)
            await self._set_next_allowed_delta(domain, effective_delay)

    async def wait_turn(self, url_or_host: str) -> None:
        """Backwards-compatible per-domain wait helper (skips robots.txt if no http_client attached)."""
        await self.acquire(url_or_host, check_robots=False)

    def note_backoff(self, url_or_host: str, seconds: float) -> None:
        """Synchronously schedule domain backoff in local state (for callers without async)."""
        _, domain = self._origin_and_domain(url_or_host)
        until = time.monotonic() + max(0.0, float(seconds))
        if until > self._domain_next_allowed.get(domain, 0.0):
            self._domain_next_allowed[domain] = until

    async def record_response(self, url: str, status_code: int, headers: dict[str, str]) -> None:
        """Apply adaptive domain backoff when target responds with 429 or 503."""
        _, domain = self._origin_and_domain(url)
        if not domain or domain == "default":
            return
        if status_code in {429, 503}:
            level = self._domain_backoff_level.get(domain, 0) + 1
            self._domain_backoff_level[domain] = min(level, 5)
            default_backoff = min(300.0, 30.0 * (2 ** (level - 1)))
            lowered = {k.lower(): v for k, v in headers.items()}
            backoff = parse_retry_after_seconds(
                lowered.get("retry-after"), default_seconds=default_backoff
            )
            await self._set_next_allowed_delta(domain, backoff)
            logger.warning(
                "domain_politeness_backoff",
                domain=domain,
                status_code=status_code,
                backoff_seconds=backoff,
            )
        elif status_code < 400:
            self._domain_backoff_level.pop(domain, None)
