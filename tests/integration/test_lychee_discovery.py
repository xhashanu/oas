"""Integration tests for SSRF-safe DiscoveryService.scan_url_lychee + EmailVerificationService."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr

from oas.config import Settings
from oas.container import build_container
from oas.domain.enums import ProspectStatus
from oas.infra.http_safe import SafeHttpClient
from oas.infra.lychee_adapter import LycheeAdapter
from oas.services.discovery_service import DiscoveryService


def _encode_cf(addr: str, key: int = 0x42) -> str:
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in addr)


async def _fake_mx(domain: str) -> tuple[list[str], str]:
    return [f"mail.{domain}"], "custom"


async def _fake_resolve(_host: str, _port: int) -> str:
    return "93.184.216.34"


async def test_lychee_discovery_pipeline_decodes_cf_verifies_and_matches_catalog(
    migrated_settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", _fake_resolve)
    cfg = migrated_settings.model_copy(update={"reoon_api_key": SecretStr("reoon-key")})
    c = build_container(cfg)
    try:
        c.email_verifier._mx_resolver = _fake_mx  # type: ignore[method-assign]
        safe_http = SafeHttpClient(resolve_host_override=True)
        discovery = DiscoveryService(
            uow_factory=c.uow_factory,
            http_client=safe_http,
            search_router=c.discovery._search,  # noqa: SLF001
            catalog=c.catalog,
            bus=c.bus,
            settings=cfg,
            lychee_adapter=LycheeAdapter(
                binary="missing-lychee-fallback-test",
                cache_dir=tmp_path / "lychee",
                http_client=safe_http,
            ),
            email_verification=c.email_verification,
        )

        cf_hex = _encode_cf("curator@science-portal.org")
        html = f"""
        <html>
          <head><title>Engineering Converters</title></head>
          <body>
            <h2>Torque &amp; Mechanics</h2>
            <a href="http://169.254.169.254/latest/meta-data/">Ignore Metadata</a>
            <a href="https://dead-tools.example/torque">Torque Converter</a>
            <a href="/cdn-cgi/l/email-protection#{cf_hex}">Sarah Connor</a>
          </body>
        </html>
        """
        with respx.mock(assert_all_called=True) as router:
            router.get("https://science-portal.org/resources").mock(
                return_value=httpx.Response(200, text=html)
            )
            router.head("https://dead-tools.example/torque").mock(
                return_value=httpx.Response(404)
            )
            router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
                return_value=httpx.Response(
                    200, json={"status": "safe", "is_safe_to_send": True, "is_catch_all": False}
                )
            )

            out = await discovery.scan_url_lychee(
                "https://science-portal.org/resources",
                persist=True,
                require_converter_anchor=True,
            )

        assert out["filtered_unsafe_links"] == 1
        assert out["prospects_created"] == 1
        prospect = out["prospects"][0]
        assert prospect["contact_email"] == "curator@science-portal.org"
        assert prospect["email_verification_status"] == "verified"
        assert prospect["email_verification_provider"] == "reoon"
        assert prospect["suggested_tool_slug"] == "torque-converter"
        assert prospect["status"] == ProspectStatus.QUALIFIED.value
    finally:
        await c.close()
