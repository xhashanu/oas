"""Unit tests for canonical ActionPayloadV2 schema, URL/slug sanitization, and playbooks."""

from __future__ import annotations

import pytest

from oas.domain.backlink_payload import (
    ActionPayloadV2,
    SiteType,
    normalize_and_upgrade_payload,
)
from oas.infra._browser_use_runner import SITE_TYPE_PLAYBOOKS, compile_browser_task_prompt
from oas.infra.browser_use_adapter import compute_allowed_domains
from oas.infra.site_adapters.static_catalog import StaticJsonCatalogAdapter


class _MockCatalog:
    def __init__(self, items: list[dict[str, str]]) -> None:
        self._by_slug = {item["slug"]: item for item in items}

    def has_slug(self, slug: str) -> dict[str, str] | None:
        return self._by_slug.get(slug)


def test_legacy_flat_pypi_v1_payload_upcasts_and_sanitizes_bogus_slug() -> None:
    legacy_pypi_v1 = {
        "site_name": "Toolbox24",
        "site_url": "https://toolbox24.org/oas-backlink-funnels",
        "tool_slug": "oas-backlink-funnels",
        "tool_name": "oas-backlink-funnels",
        "tagline": "Free browser utilities",
        "pricing_model": "Free",
        "screenshots": ["https://toolbox24.org/shot.png"],
        "requires_reciprocal_link": False,
    }
    kit = {
        "site_name": "Toolbox24",
        "site_url": "https://toolbox24.org",
        "support_email": "tania@toolbox24.me",
        "github_url": "https://github.com/xhashanu/toolbox24",
        "tagline": "118,000+ free instant browser utilities.",
        "short_description": "Fast privacy-friendly browser tools.",
        "long_description": "Browser-based utility suite for unit conversions and dev tools.",
    }
    catalog = StaticJsonCatalogAdapter(base_url="https://toolbox24.org")

    v2 = normalize_and_upgrade_payload(
        legacy_pypi_v1,
        funnel="brand_profile",
        target_url="https://pypi.org/manage/account/",
        brand_kit=kit,
        catalog=catalog,
        default_email="tania@toolbox24.me",
        action_type="profile_create",
    )

    assert isinstance(v2, ActionPayloadV2)
    assert v2.schema_version == 2
    assert v2.site_type in {SiteType.PACKAGE_REGISTRY, SiteType.PROFILE_BACKLINK}
    assert v2.target_asset.target_url == "https://toolbox24.org"
    assert v2.target_asset.tool_slug is None
    assert v2.target_asset.anchor_text == "Toolbox24"
    assert v2.field_mapping_policy.ignore_missing_optional_fields is True
    assert v2.field_mapping_policy.never_abort_for_missing_directory_fields is True
    assert v2.completion_criteria.do_not_update_oas_in_browser is True
    assert v2.auth_plan.google_sso_email == "tania@toolbox24.me"
    assert v2.auth_plan.account_identity.email == "tania@toolbox24.me"
    assert v2.auth_plan.otp_broker.mailbox == "tania@toolbox24.me"
    assert v2.entry_urls.login_url == "https://pypi.org/account/login/"
    assert v2.entry_urls.register_url == "https://pypi.org/account/register/"
    assert v2.entry_urls.target_action_url == "https://pypi.org/manage/account/"


def test_valid_catalog_slug_preserves_tool_url() -> None:
    kit = {
        "site_name": "Toolbox24",
        "site_url": "https://toolbox24.org",
        "support_email": "tania@toolbox24.me",
    }
    catalog = _MockCatalog(
        [
            {
                "slug": "json-formatter",
                "title": "JSON Formatter",
                "url": "https://toolbox24.org/json-formatter",
                "category": "Developer Tools",
            }
        ]
    )

    v2 = normalize_and_upgrade_payload(
        {"tool_slug": "json-formatter", "site_url": "https://toolbox24.org/json-formatter"},
        funnel="directory_launchpad",
        target_url="https://alternativeto.net/submit/",
        brand_kit=kit,
        catalog=catalog,
        default_email="tania@toolbox24.me",
    )

    assert v2.site_type == SiteType.DIRECTORY_LISTING
    assert v2.target_asset.tool_slug == "json-formatter"
    assert v2.target_asset.target_url == "https://toolbox24.org/json-formatter"
    assert v2.target_asset.anchor_text == "Toolbox24 — JSON Formatter"


@pytest.mark.parametrize("site_type", list(SiteType))
def test_prompt_compiler_handles_all_eight_site_types(site_type: SiteType) -> None:
    payload_data: dict[str, object] = {
        "site_type": site_type.value,
    }
    if site_type in {SiteType.SOCIAL_POST, SiteType.GUEST_POST}:
        payload_data["content"] = {
            "post_content": {
                "platform": "linkedin" if site_type == SiteType.SOCIAL_POST else "dev.to",
                "title": "Why Client-Side Tools Win",
                "body_markdown": "Run conversions privately in your browser.",
                "cta_url": "https://toolbox24.org",
                "canonical_url": (
                    "https://toolbox24.org/blog/client-side"
                    if site_type == SiteType.GUEST_POST
                    else None
                ),
                "hashtags": ["#WebDev", "#Tools"],
            }
        }

    v2 = normalize_and_upgrade_payload(
        payload_data,
        funnel="social_community" if site_type == SiteType.SOCIAL_POST else "brand_profile",
        target_url="https://example.org/action",
        default_email="tania@toolbox24.me",
    )
    prompt = compile_browser_task_prompt(v2)

    assert f"SITE TYPE: {site_type.value} ({SITE_TYPE_PLAYBOOKS[site_type.value]['title']})" in prompt
    assert f"PLAYBOOK ({site_type.value}):" in prompt
    assert SITE_TYPE_PLAYBOOKS[site_type.value]["workflow"] in prompt
    assert "Google SSO" in prompt
    assert "tania@toolbox24.me" in prompt
    assert "https://toolbox24.org" in prompt
    assert "complete_task(" in prompt
    assert "NEVER try to open OAS" in prompt
    if site_type == SiteType.GUEST_POST:
        assert "https://toolbox24.org/blog/client-side" in prompt
    if site_type in {SiteType.SOCIAL_POST, SiteType.GUEST_POST}:
        assert "Run conversions privately in your browser." in prompt


def test_compute_allowed_domains_gates_google_sso_domain() -> None:
    with_google = compute_allowed_domains(
        "https://pypi.org/manage/account/",
        preferred_auth_methods=["existing_session", "google_sso", "email_password_login"],
    )
    without_google = compute_allowed_domains(
        "https://pypi.org/manage/account/",
        preferred_auth_methods=["existing_session", "email_password_login"],
    )

    assert "pypi.org" in with_google
    assert "accounts.google.com" in with_google
    assert "pypi.org" in without_google
    assert "accounts.google.com" not in without_google


def test_pypi_dev_marketplace_register_url_normalizes_and_regenerate_strips_stale_copy() -> None:
    stale_v2_or_v1 = {
        "schema_version": 2,
        "registry_name": "PyPI Package Index",
        "site_url": "https://toolbox24.org/oas-backlink-funnels",
        "tool_slug": "oas-backlink-funnels",
        "entry_urls": {
            "start_url": "https://pypi.org/account/register/",
            "login_url": "https://pypi.org/account/login/",
            "register_url": "https://pypi.org/account/register/",
            "target_action_url": "https://pypi.org/manage/account/",
        },
        "content": {
            "tagline": "STALE_TAGLINE_MUST_CLEAR",
            "short_bio": "STALE_BIO_MUST_CLEAR",
            "long_description": "STALE_DESC_MUST_CLEAR",
        },
        "milestones": [{"stage": "profile_saved", "profile_url": "https://pypi.org/user/old"}],
        "rescued_from_timeout": True,
        "last_stage": "profile_saved",
        "auth_method_used": "password",
        "username_used": "olduser",
        "profile_url": "https://pypi.org/user/old",
    }
    kit = {
        "site_name": "Toolbox24",
        "site_url": "https://toolbox24.org",
        "support_email": "tania@toolbox24.me",
        "tagline": "Fresh BrandKit Tagline",
        "short_description": "Fresh BrandKit Short Bio",
        "long_description": "Fresh BrandKit Long Description",
    }

    regenerated = normalize_and_upgrade_payload(
        stale_v2_or_v1,
        funnel="dev_marketplace",
        target_url="https://pypi.org/account/register/",
        brand_kit=kit,
        catalog=StaticJsonCatalogAdapter(base_url="https://toolbox24.org"),
        default_email="tania@toolbox24.me",
        action_type="profile_create",
        regenerate=True,
    )

    assert regenerated.site_type == SiteType.PACKAGE_REGISTRY
    assert regenerated.entry_urls.start_url == "https://pypi.org/manage/account/"
    assert regenerated.target_asset.target_url == "https://toolbox24.org"
    assert regenerated.target_asset.tool_slug is None
    assert regenerated.content.tagline == "Fresh BrandKit Tagline"
    assert regenerated.content.short_bio == "Fresh BrandKit Short Bio"
    assert regenerated.milestones == []
    assert regenerated.rescued_from_timeout is False
    assert regenerated.last_stage is None
    assert regenerated.profile_url is None
    assert regenerated.platform_name == "PyPI Package Index"
