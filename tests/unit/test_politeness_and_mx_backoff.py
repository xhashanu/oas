"""Unit tests for DomainPolitenessLimiter (robots.txt + Crawl-Delay + Retry-After) and MxProbeLimiter."""

from __future__ import annotations

import pytest

from oas.domain.errors import ExternalRateLimitError
from oas.infra.email_verifier import MxProbeLimiter
from oas.infra.http_safe import SafeHttpResponse
from oas.infra.politeness import (
    DomainPolitenessLimiter,
    RobotsDisallowedError,
    parse_retry_after_seconds,
)
from oas.infra.redis_client import EventBusClient


class _FakeHttpClient:
    def __init__(self, robots_map: dict[str, str]) -> None:
        self._robots_map = robots_map
        self.calls: list[tuple[str, bool]] = []

    async def get(self, url: str, *, respect_politeness: bool = False, **_kw: object) -> SafeHttpResponse:
        self.calls.append((url, respect_politeness))
        body = self._robots_map.get(url, "")
        status = 200 if url in self._robots_map else 404
        return SafeHttpResponse(status_code=status, url=url, headers={}, text=body)


async def test_politeness_limiter_enforces_robots_disallow_no_recursion_and_delay_clamp() -> None:
    fake_http = _FakeHttpClient(
        {
            "https://strict.example.org/robots.txt": (
                "User-agent: *\nDisallow: /private/\nCrawl-delay: 1\n"
            ),
            "https://slow.example.org/robots.txt": "User-agent: *\nCrawl-delay: 45\n",
        }
    )
    limiter = DomainPolitenessLimiter(
        bus=EventBusClient(None),
        http_client=fake_http,  # type: ignore[arg-type]
        default_delay_seconds=0.05,
        max_wait_seconds=10.0,
    )

    # Disallowed URL raises RobotsDisallowedError; fetching robots.txt bypassed limiter (respect_politeness=False)
    with pytest.raises(RobotsDisallowedError):
        await limiter.acquire("https://strict.example.org/private/secret.html")
    assert fake_http.calls == [("https://strict.example.org/robots.txt", False)]

    # Excessive Crawl-delay > max_wait_seconds triggers ExternalRateLimitError cleanly without stalling
    with pytest.raises(ExternalRateLimitError, match="Crawl-Delay"):
        await limiter.acquire("https://slow.example.org/page1")


def test_parse_retry_after_seconds_clamps_bounds() -> None:
    assert parse_retry_after_seconds("2") == 5.0
    assert parse_retry_after_seconds("120") == 120.0
    assert parse_retry_after_seconds("9999") == 900.0
    assert parse_retry_after_seconds("invalid", default_seconds=25.0) == 25.0


async def test_mx_probe_limiter_backoff_on_greylist() -> None:
    limiter = MxProbeLimiter(bus=EventBusClient(None))
    assert await limiter.is_backed_off("mx1.example.org") is False
    delay = await limiter.record_transient_failure("mx1.example.org", smtp_code=450)
    assert delay >= 60.0
    assert await limiter.is_backed_off("mx1.example.org") is True
