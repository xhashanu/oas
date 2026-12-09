"""Unit tests for Sellbird obfuscation decoders, pattern inference, and 4-tier verifier waterfall."""

from __future__ import annotations

import httpx
import pytest
import respx

from oas.domain.enums import EmailVerificationStatus
from oas.domain.errors import TransientVerificationError
from oas.infra.email_verifier import (
    EmailVerifier,
    SmtpProbeOutcome,
    classify_mx_provider,
    decode_cloudflare_email,
    deobfuscate_emails_from_html,
    generate_pattern_candidate,
    infer_email_pattern,
)


def _encode_cloudflare_email(addr: str, key: int = 0x2A) -> str:
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in addr)


def test_cloudflare_hex_and_html_deobfuscation() -> None:
    encoded = _encode_cloudflare_email("editor@physics.edu", key=0x5B)
    assert decode_cloudflare_email(encoded) == "editor@physics.edu"
    assert decode_cloudflare_email("bad") is None

    html = (
        f'<a href="/cdn-cgi/l/email-protection#{encoded}">Email</a>'
        '<span data-cfemail="'
        + _encode_cloudflare_email("curator@library.org", key=0x13)
        + '"></span>'
        "<p>Reach out at team [at] science (dot) org</p>"
    )
    extracted = deobfuscate_emails_from_html(html)
    assert "editor@physics.edu" in extracted
    assert "curator@library.org" in extracted
    assert "team@science.org" in extracted


def test_domain_pattern_inference_and_generation() -> None:
    assert infer_email_pattern("Dr. Jane Doe", "jane.doe@mit.edu") == "{first}.{last}"
    assert infer_email_pattern("Jane Doe", "jdoe@mit.edu") == "{f}{last}"
    assert infer_email_pattern("Jane Doe", "j.doe@mit.edu") == "{f}.{last}"
    assert generate_pattern_candidate("Alan Turing", "cam.ac.uk", "{first}.{last}") == "alan.turing@cam.ac.uk"
    assert generate_pattern_candidate("Alan Turing", "cam.ac.uk", "{f}{last}") == "aturing@cam.ac.uk"


def test_mx_provider_classification() -> None:
    assert classify_mx_provider(["aspmx.l.google.com", "alt1.aspmx.l.google.com"]) == "google_workspace"
    assert classify_mx_provider(["contoso-com.mail.protection.outlook.com"]) == "microsoft_365"
    assert classify_mx_provider(["mxa-00123.gslb.pphosted.com"]) == "proofpoint_mimecast"
    assert classify_mx_provider(["mail.custom-uni.edu"]) == "custom"
    assert classify_mx_provider([]) == "none"


async def test_verifier_waterfall_hygiene_mx_routing_and_transient_errors() -> None:
    async def fake_mx(domain: str) -> tuple[list[str], str]:
        if domain == "dead-domain.invalid":
            return [], "none"
        if domain == "corp.com":
            return ["corp-com.mail.protection.outlook.com"], "microsoft_365"
        return ["mail.custom.org"], "custom"

    verifier = EmailVerifier(
        reoon_api_key="reoon-k",
        zerobounce_api_key="zb-k",
        smtp_control_probe=False,
        mx_resolver=fake_mx,
    )

    # Tier 0 catches disposable, invalid syntax, and trap prefixes immediately
    assert verifier.check_local_hygiene("test@mailinator.com") is not None
    assert verifier.check_local_hygiene("noreply@mit.edu") is not None
    assert verifier.check_local_hygiene("bad-email") is not None
    assert verifier.check_local_hygiene("editor@mit.edu") is None

    # Tier 1 catches dead MX
    mx_dead, _, _ = await verifier.check_mx_and_probe("alice@dead-domain.invalid")
    assert mx_dead is not None
    assert mx_dead.status == EmailVerificationStatus.INVALID

    # Tier 2 routes Microsoft 365 to ZeroBounce first
    with respx.mock(assert_all_called=True) as router:
        router.get("https://api.zerobounce.net/v2/validate").mock(
            return_value=httpx.Response(
                200, json={"address": "ceo@corp.com", "status": "valid", "sub_status": ""}
            )
        )
        res_m365 = await verifier.verify_external_api("ceo@corp.com", mx_provider="microsoft_365")
        assert res_m365 is not None
        assert res_m365.status == EmailVerificationStatus.VERIFIED
        assert res_m365.provider == "zerobounce"

    # Non-M365/Workspace routes to Reoon first and maps catch-all -> risky
    with respx.mock(assert_all_called=True) as router:
        router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
            return_value=httpx.Response(
                200, json={"status": "catch_all", "is_catch_all": True, "is_safe_to_send": False}
            )
        )
        res_custom = await verifier.verify_external_api("hi@custom.org", mx_provider="custom")
        assert res_custom is not None
        assert res_custom.status == EmailVerificationStatus.RISKY
        assert res_custom.is_catch_all is True

    # Transient 5xx across providers raises TransientVerificationError (never false invalid)
    with respx.mock(assert_all_called=True) as router:
        router.get("https://emailverifier.reoon.com/api/v1/verify").mock(
            return_value=httpx.Response(503, text="Upstream down")
        )
        router.get("https://api.zerobounce.net/v2/validate").mock(
            return_value=httpx.Response(502, text="Bad gateway")
        )
        with pytest.raises(TransientVerificationError):
            await verifier.verify_external_api("hi@custom.org", mx_provider="custom")


async def test_smtp_control_probe_catch_all_vs_verified() -> None:
    async def fake_mx(_domain: str) -> tuple[list[str], str]:
        return ["mail.custom.org"], "custom"

    async def fake_probe_catchall(_email: str, _mx: str) -> SmtpProbeOutcome:
        return SmtpProbeOutcome(EmailVerificationStatus.RISKY, True, "control_accepted")

    verifier = EmailVerifier(
        smtp_control_probe=True,
        mx_resolver=fake_mx,
        smtp_prober=fake_probe_catchall,
    )
    res, _, _ = await verifier.check_mx_and_probe("info@custom.org")
    assert res is not None
    assert res.status == EmailVerificationStatus.RISKY
    assert res.is_catch_all is True
