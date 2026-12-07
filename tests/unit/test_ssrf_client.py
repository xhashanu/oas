"""Unit tests for SafeHttpClient SSRF protection."""

from __future__ import annotations

import httpx
import pytest
import respx

from oas.domain.errors import SSRFBlockedError
from oas.infra.http_safe import SafeHttpClient, is_ip_unsafe


@pytest.mark.parametrize(
    "ip",
    ["127.0.0.1", "10.0.0.5", "172.16.1.1", "192.168.1.1", "169.254.169.254", "::1", "fe80::1"],
)
def test_unsafe_ips_detected(ip: str) -> None:
    assert is_ip_unsafe(ip)


async def test_ssrf_blocks_private_schemes_credentials_and_metadata() -> None:
    client = SafeHttpClient()
    for bad_url in (
        "file:///etc/passwd",
        "http://user:pass@example.com/",
        "http://127.0.0.1:8766/health/live",
        "http://169.254.169.254/latest/meta-data/",
    ):
        with pytest.raises(SSRFBlockedError):
            await client.get(bad_url)


@respx.mock
async def test_ssrf_blocks_redirect_into_loopback_and_enforces_size_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_resolve(host: str, port: int) -> str:
        if host in {"127.0.0.1", "localhost"}:
            raise SSRFBlockedError("Blocked loopback")
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)
    respx.get("https://public.example.edu/page").mock(
        return_value=httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})
    )
    respx.get("https://public.example.edu/huge").mock(
        return_value=httpx.Response(200, content=b"x" * 2048)
    )

    async with httpx.AsyncClient() as raw_client:
        safe = SafeHttpClient(max_bytes=512, http_client=raw_client, resolve_host_override=True)
        with pytest.raises(SSRFBlockedError):
            await safe.get("https://public.example.edu/page")
        with pytest.raises(SSRFBlockedError):
            await safe.get("https://public.example.edu/huge")
