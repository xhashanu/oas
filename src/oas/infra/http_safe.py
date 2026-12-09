"""SSRF-hardened async HTTP client with DNS IP validation, pinning, and size limits."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpx

from oas.domain.errors import SSRFBlockedError

MAX_REDIRECTS = 3
MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB
BLOCKED_METADATA_IPS = frozenset({"169.254.169.254", "fd00:ec2::254", "100.100.100.200"})


def is_ip_unsafe(raw_ip: str) -> bool:
    """Return True if IP address belongs to private, loopback, link-local, or metadata ranges."""
    addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    if str(addr) in BLOCKED_METADATA_IPS:
        return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def resolve_and_validate_host(host: str, port: int) -> str:
    """Resolve hostname via DNS and verify every returned IP is globally routable."""
    # Direct IP literal check first
    try:
        ip_obj = ipaddress.ip_address(host.strip("[]"))
        if is_ip_unsafe(str(ip_obj)):
            raise SSRFBlockedError(f"Blocked unsafe IP target: {host}")
        return str(ip_obj)
    except ValueError:
        pass

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(
            host,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise SSRFBlockedError(f"DNS resolution failed for '{host}': {exc}") from exc

    ips: list[str] = []
    for _family, _type, _proto, _canonname, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if is_ip_unsafe(ip_str):
            raise SSRFBlockedError(f"Host '{host}' resolved to unsafe IP '{ip_str}'")
        if ip_str not in ips:
            ips.append(ip_str)

    if not ips:
        raise SSRFBlockedError(f"Host '{host}' returned no DNS records")
    return ips[0]


def validate_http_url(url: str) -> tuple[str, str, int]:
    """Validate URL scheme/credentials and return (normalized_url, hostname, port)."""
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        raise SSRFBlockedError(f"Disallowed URL scheme: '{parsed.scheme}'")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("Embedded URL credentials are forbidden")
    if not parsed.hostname:
        raise SSRFBlockedError("URL missing hostname")
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    return url.strip(), parsed.hostname, port


@dataclass
class SafeHttpResponse:
    """Bounded response returned by SafeHttpClient."""

    url: str
    status_code: int
    headers: dict[str, str]
    text: str
    redirect_chain: list[dict[str, Any]] = field(default_factory=list)


class DomainPolitenessLimiter:
    """Per-domain async crawl politeness limiter enforcing minimum delay between requests."""

    def __init__(self, *, min_interval_seconds: float = 0.25) -> None:
        self._min_interval = max(0.0, float(min_interval_seconds))
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._next_allowed: dict[str, float] = {}

    async def wait_turn(self, url_or_host: str) -> None:
        if self._min_interval <= 0.0:
            return
        parsed = urlparse(url_or_host)
        host = (parsed.hostname or url_or_host).strip().lower() or "default"
        lock = self._locks[host]
        async with lock:
            now = time.monotonic()
            target = self._next_allowed.get(host, 0.0)
            if target > now:
                await asyncio.sleep(target - now)
            self._next_allowed[host] = time.monotonic() + self._min_interval

    def note_backoff(self, url_or_host: str, seconds: float) -> None:
        parsed = urlparse(url_or_host)
        host = (parsed.hostname or url_or_host).strip().lower() or "default"
        until = time.monotonic() + max(0.0, float(seconds))
        if until > self._next_allowed.get(host, 0.0):
            self._next_allowed[host] = until


class SafeHttpClient:
    """SSRF-protected async HTTP client enforcing DNS pinning, redirect validation, and byte caps."""

    def __init__(
        self,
        *,
        user_agent: str = "OAS-LinkChecker/2.0 (+https://toolbox24.org)",
        connect_timeout: float = 5.0,
        read_timeout: float = 10.0,
        max_bytes: int = MAX_BODY_BYTES,
        http_client: httpx.AsyncClient | None = None,
        resolve_host_override: bool = False,
    ) -> None:
        self._headers = {"User-Agent": user_agent}
        self._timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
        self._max_bytes = max_bytes
        self._external_client = http_client
        # Set True in unit tests using respx mocked transports without real DNS lookups
        self._skip_dns_pinning = resolve_host_override

    async def request(
        self,
        method: str,
        url: str,
        *,
        max_read_bytes: int | None = None,
        timeout: float | None = None,
        respect_politeness: bool = True,
    ) -> SafeHttpResponse:
        """Perform SSRF-validated HTTP request with manual redirect validation."""
        _ = respect_politeness
        current_url = url
        cap = max_read_bytes if max_read_bytes is not None else self._max_bytes
        req_timeout = httpx.Timeout(timeout, connect=min(5.0, timeout)) if timeout is not None else self._timeout
        client = self._external_client or httpx.AsyncClient(
            timeout=req_timeout,
            follow_redirects=False,
        )
        close_after = self._external_client is None

        try:
            redirect_chain: list[dict[str, Any]] = []
            for hop in range(MAX_REDIRECTS + 1):
                validated_url, host, port = validate_http_url(current_url)
                pinned_ip = await resolve_and_validate_host(host, port)

                req_url = validated_url
                req_headers = dict(self._headers)
                extensions: dict[str, Any] = {}

                if not self._skip_dns_pinning:
                    parsed = urlparse(validated_url)
                    ip_netloc = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
                    if parsed.port is not None:
                        ip_netloc = f"{ip_netloc}:{parsed.port}"
                    req_url = urlunparse(parsed._replace(netloc=ip_netloc))
                    req_headers["Host"] = parsed.netloc
                    if parsed.scheme.lower() == "https":
                        extensions["sni_hostname"] = host

                async with client.stream(
                    method.upper(),
                    req_url,
                    headers=req_headers,
                    extensions=extensions or None,
                    follow_redirects=False,
                ) as resp:
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("location")
                        if not location:
                            return SafeHttpResponse(
                                url=validated_url,
                                status_code=resp.status_code,
                                headers=dict(resp.headers),
                                text="",
                                redirect_chain=redirect_chain,
                            )
                        next_url = urljoin(validated_url, location)
                        redirect_chain.append(
                            {
                                "hop": hop + 1,
                                "status_code": resp.status_code,
                                "from_url": validated_url,
                                "to_url": next_url,
                            }
                        )
                        current_url = next_url
                        continue

                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > cap:
                            if max_read_bytes is not None:
                                chunks.append(chunk[: cap - (total - len(chunk))])
                                break
                            raise SSRFBlockedError(
                                f"Response from '{validated_url}' exceeded {cap} byte cap"
                            )
                        chunks.append(chunk)

                    raw = b"".join(chunks)
                    charset = resp.encoding or "utf-8"
                    return SafeHttpResponse(
                        url=validated_url,
                        status_code=resp.status_code,
                        headers={k.lower(): v for k, v in resp.headers.items()},
                        text=raw.decode(charset, errors="replace"),
                        redirect_chain=redirect_chain,
                    )

            raise SSRFBlockedError(f"Exceeded max redirects ({MAX_REDIRECTS}) for '{url}'")
        finally:
            if close_after:
                await client.aclose()

    async def get(
        self,
        url: str,
        *,
        max_read_bytes: int | None = None,
        max_bytes: int | None = None,
        timeout: float | None = None,
        respect_politeness: bool = True,
    ) -> SafeHttpResponse:
        effective_cap = max_read_bytes if max_read_bytes is not None else max_bytes
        return await self.request(
            "GET",
            url,
            max_read_bytes=effective_cap,
            timeout=timeout,
            respect_politeness=respect_politeness,
        )

    async def head(
        self,
        url: str,
        *,
        timeout: float | None = None,
        respect_politeness: bool = True,
    ) -> SafeHttpResponse:
        return await self.request(
            "HEAD",
            url,
            max_read_bytes=0,
            timeout=timeout,
            respect_politeness=respect_politeness,
        )
