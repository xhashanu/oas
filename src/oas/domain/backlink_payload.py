"""Canonical Actionable payload_json v2 schema, site-type playbooks metadata, and v1->v2 normalizer."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from oas.domain.urls import canonical_domain, clean_url


class SiteType(StrEnum):
    """Supported backlink target website archetypes compiled into browser playbooks."""

    PROFILE_CREATION = "profile_creation"
    PROFILE_BACKLINK = "profile_backlink"
    DIRECTORY_LISTING = "directory_listing"
    CONTACT_FORM = "contact_form"
    SOCIAL_POST = "social_post"
    GUEST_POST = "guest_post"
    COMMENT_TIP = "comment_tip"
    PACKAGE_REGISTRY = "package_registry"


_BOGUS_SLUG_PREFIXES = (
    "oas-",
    "oas_",
    "backlink-funnel",
    "backlink_funnel",
    "api/",
    "api-",
    "admin",
)
_BOGUS_EXACT_SLUGS = frozenset(
    {
        "oas-backlink-funnels",
        "backlink-funnels",
        "backlinks",
        "live-browser",
        "domains",
        "prospects",
        "settings",
        "dashboard",
        "overview",
        "mailbox",
        "drafts",
        "replies",
        "analytics",
        "workflows",
        "jobs",
        "credentials",
        "profiles-vault",
        "seo-audit",
        "catalog",
        "login",
    }
)
_SLUG_CHAR_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,118}$")

# Legacy flat v1 keys that belong inside nested ActionPayloadV2 sections rather than top-level.
_LEGACY_V1_FLATTENED_KEYS = frozenset(
    {
        "site_name",
        "site_url",
        "tool_slug",
        "tool_name",
        "tool_url",
        "handle",
        "tagline",
        "short_description",
        "long_description",
        "categories",
        "tags",
        "founder_name",
        "founder_bio",
        "support_email",
        "pricing_model",
        "location",
        "github_url",
        "twitter_url",
        "linkedin_url",
        "youtube_url",
        "discord_url",
        "logo_asset",
        "screenshot_assets",
        "screenshots",
        "suggested_tool_url",
        "reference_url",
        "pitch",
        "message",
        "body_markdown",
        "cta_url",
        "hashtags",
        "include_link_in_first_comment",
        "post_content",
        "google_sso_email",
        "login_url",
        "register_url",
        "target_action_url",
    }
)


class EntryUrls(BaseModel):
    """Canonical navigation URLs for a backlink action."""

    start_url: str
    login_url: str | None = None
    register_url: str | None = None
    target_action_url: str | None = None


class AccountIdentity(BaseModel):
    """Account registration/login identity hints used by the Auth Ladder."""

    email: str = "owner@toolbox24.org"
    full_name: str = "Ashanul"
    preferred_username: str = "toolbox24"
    fallback_usernames: list[str] = Field(
        default_factory=lambda: ["toolbox24org", "toolbox24_tools"]
    )


class OtpBrokerConfig(BaseModel):
    """Workspace email OTP/magic-link retrieval parameters."""

    enabled: bool = True
    mailbox: str | None = None
    max_wait_seconds: int = Field(default=90, ge=5, le=600)
    allow_resend_once: bool = True


class AuthPlan(BaseModel):
    """Ordered authentication ladder parameters including Google SSO."""

    check_existing_session_first: bool = True
    allow_registration: bool = True
    allow_password_signup: bool = True
    preferred_methods: list[str] = Field(
        default_factory=lambda: [
            "existing_session",
            "google_sso",
            "email_password_login",
            "email_otp_or_magic_link",
            "register_and_verify_otp",
        ]
    )
    google_sso_email: str | None = None
    account_identity: AccountIdentity = Field(default_factory=AccountIdentity)
    otp_broker: OtpBrokerConfig = Field(default_factory=OtpBrokerConfig)
    stop_on_captcha_or_2fa: bool = True


class TargetAsset(BaseModel):
    """Verified brand/tool link target placed on the external website."""

    brand_name: str = "Toolbox24"
    target_url: str = "https://toolbox24.org"
    tool_slug: str | None = None
    anchor_text: str = "Toolbox24"
    expected_rel: str = "nofollow"
    github_url: str = "https://github.com/xhashanu/toolbox24"
    support_email: str = "owner@toolbox24.org"


class PostContent(BaseModel):
    """Ready-to-publish copy for social_post and guest_post actions."""

    platform: str = "linkedin"
    title: str | None = None
    body_markdown: str = ""
    cta_url: str | None = None
    canonical_url: str | None = None
    hashtags: list[str] = Field(default_factory=list)
    include_link_in_first_comment: bool = False


class ActionContent(BaseModel):
    """Structured copy and categorization fields mapped only to fields present on page."""

    tagline: str = ""
    short_bio: str = ""
    long_description: str = ""
    categories: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    short_pitch: str | None = None
    post_content: PostContent | None = None


class FieldMappingPolicy(BaseModel):
    """Adaptive form-mapping rules preventing aborts over missing optional directory fields."""

    mode: str = "adaptive_best_effort"
    required_outcomes: list[str] = Field(
        default_factory=lambda: ["account_authenticated", "target_url_saved_or_submitted"]
    )
    ignore_missing_optional_fields: bool = True
    never_abort_for_missing_directory_fields: bool = True


class CompletionCriteria(BaseModel):
    """Deterministic stop conditions telling the browser agent to call complete_task and exit."""

    stop_immediately_when: list[str] = Field(
        default_factory=lambda: [
            "Public profile or listing URL is visible and saved with brand link",
            "Post/article/comment is published and canonical URL is visible",
            "Submission confirmation banner/message is shown",
        ]
    )
    extract_fields: list[str] = Field(
        default_factory=lambda: [
            "result_url",
            "profile_url",
            "auth_method_used",
            "username_used",
            "backlink_placed",
        ]
    )
    do_not_update_oas_in_browser: bool = True


class DbCommitPlan(BaseModel):
    """Declarative post-completion commit plan executed deterministically by OAS parent."""

    mark_action_status: str = "submitted"
    save_credential_to_vault: bool = True
    mark_domain_logged_in: bool = True
    schedule_link_verify_days: list[int] = Field(default_factory=lambda: [3, 14, 30])


class ActionPayloadV2(BaseModel):
    """Canonical actionable payload_json v2 stored on backlink_actions."""

    model_config = ConfigDict(extra="allow")

    schema_version: Literal[2] = 2
    site_type: SiteType = SiteType.DIRECTORY_LISTING
    funnel: str = "directory_launchpad"
    objective: str = ""
    entry_urls: EntryUrls
    auth_plan: AuthPlan = Field(default_factory=AuthPlan)
    target_asset: TargetAsset = Field(default_factory=TargetAsset)
    content: ActionContent = Field(default_factory=ActionContent)
    field_mapping_policy: FieldMappingPolicy = Field(default_factory=FieldMappingPolicy)
    completion_criteria: CompletionCriteria = Field(default_factory=CompletionCriteria)
    db_commit_plan: DbCommitPlan = Field(default_factory=DbCommitPlan)

    # Operational metadata & runtime outcome fields
    platform_name: str | None = None
    requires_reciprocal_link: bool = False
    ip_block_suspected: bool = False
    gsc_indexed_days: int | None = None
    draft: bool = True
    embed_html: str | None = None
    milestones: list[dict[str, Any]] = Field(default_factory=list)
    rescued_from_timeout: bool = False
    last_stage: str | None = None
    auth_method_used: str | None = None
    username_used: str | None = None
    profile_url: str | None = None


def _is_bogus_slug(slug: str) -> bool:
    low = slug.strip("/").lower()
    if not low or "/" in low:
        return True
    if low in _BOGUS_EXACT_SLUGS:
        return True
    if any(low.startswith(pref) for pref in _BOGUS_SLUG_PREFIXES):
        return True
    if "backlink-funnel" in low or "backlink_funnel" in low:
        return True
    return not bool(_SLUG_CHAR_RE.match(low))


def _lookup_catalog_slug(slug: str, catalog: Any) -> tuple[bool, str | None]:
    """Check whether `slug` exists in `catalog`, returning (is_valid, matched_title)."""
    clean = slug.strip("/").lower()
    if _is_bogus_slug(clean):
        return False, None
    if catalog is None:
        return True, None

    if hasattr(catalog, "has_slug"):
        found = catalog.has_slug(clean)
        if isinstance(found, dict):
            return True, str(found.get("title") or "").strip() or None
        if found is False:
            return False, None
        if found is True:
            return True, None

    if isinstance(catalog, (set, list, tuple, frozenset)):
        for item in catalog:
            if isinstance(item, str) and item.strip("/").lower() == clean:
                return True, None
            if isinstance(item, dict) and str(item.get("slug") or "").strip("/").lower() == clean:
                return True, str(item.get("title") or "").strip() or None
        return False, None

    items = getattr(catalog, "_items", None)
    if not items and hasattr(catalog, "_cached_items"):
        items = getattr(catalog, "_cached_items", None)
    if isinstance(items, list) and items:
        for item in items:
            if isinstance(item, dict) and str(item.get("slug") or "").strip("/").lower() == clean:
                return True, str(item.get("title") or "").strip() or None
        return False, None

    return True, None


def _extract_slug_from_brand_url(raw_url: str | None, brand_domain: str) -> str | None:
    if not raw_url or not isinstance(raw_url, str):
        return None
    val = raw_url.strip()
    if not val.startswith(("http://", "https://")):
        return None
    if canonical_domain(val) != brand_domain:
        return None
    path = urlparse(val).path.strip("/")
    return path or None


def sanitize_target_asset(
    *,
    brand_kit: dict[str, Any] | None = None,
    catalog: Any = None,
    explicit_tool_slug: str | None = None,
    raw_site_url: str | None = None,
    raw_tool_url: str | None = None,
    raw_target_asset: dict[str, Any] | None = None,
    default_email: str | None = None,
) -> TargetAsset:
    """Validate tool_slug & target_url against BrandKit + Catalog, rejecting bogus internal slugs."""
    kit = dict(brand_kit or {})
    asset_in = dict(raw_target_asset or {})
    brand_name = str(
        asset_in.get("brand_name") or kit.get("site_name") or "Toolbox24"
    ).strip() or "Toolbox24"
    brand_root = str(kit.get("site_url") or "https://toolbox24.org").strip().rstrip("/")
    if not brand_root.startswith(("http://", "https://")):
        brand_root = "https://toolbox24.org"
    brand_domain = canonical_domain(brand_root) or "toolbox24.org"

    candidate_urls = [
        str(asset_in.get("target_url") or "").strip(),
        str(raw_tool_url or "").strip(),
        str(raw_site_url or "").strip(),
    ]
    raw_slug = (
        str(explicit_tool_slug or "").strip()
        or str(asset_in.get("tool_slug") or "").strip()
    )
    if not raw_slug:
        for cu in candidate_urls:
            extracted = _extract_slug_from_brand_url(cu, brand_domain)
            if extracted:
                raw_slug = extracted
                break

    valid_slug: str | None = None
    matched_title: str | None = None
    if raw_slug:
        clean_slug = raw_slug.strip("/").lower()
        ok, title = _lookup_catalog_slug(clean_slug, catalog)
        if ok:
            valid_slug = clean_slug
            matched_title = title

    if valid_slug:
        final_url = f"{brand_root}/{valid_slug}"
        default_anchor = f"{brand_name} — {matched_title}" if matched_title else brand_name
    else:
        final_url = brand_root
        default_anchor = brand_name

    anchor_in = str(asset_in.get("anchor_text") or "").strip()
    if anchor_in and ("oas-backlink" in anchor_in.lower() or (raw_slug and not valid_slug and raw_slug in anchor_in.lower())):
        anchor_in = ""

    support_email = (
        str(asset_in.get("support_email") or "").strip()
        or str(default_email or "").strip()
        or str(kit.get("support_email") or "").strip()
        or "owner@toolbox24.org"
    ).lower()

    return TargetAsset(
        brand_name=brand_name,
        target_url=final_url,
        tool_slug=valid_slug,
        anchor_text=anchor_in or default_anchor,
        expected_rel=str(asset_in.get("expected_rel") or "nofollow").strip() or "nofollow",
        github_url=str(asset_in.get("github_url") or kit.get("github_url") or "https://github.com/xhashanu/toolbox24").strip(),
        support_email=support_email,
    )


def infer_site_type(
    *,
    funnel: str,
    target_url: str,
    action_type: str | None = None,
    raw_payload: dict[str, Any] | None = None,
) -> SiteType:
    """Infer deterministic SiteType playbook from explicit field, domain, funnel, and action_type."""
    payload = dict(raw_payload or {})
    explicit = payload.get("site_type")
    if isinstance(explicit, str) and explicit.strip():
        try:
            return SiteType(explicit.strip().lower())
        except ValueError:
            pass

    dom = canonical_domain(target_url) or ""
    path = urlparse(target_url).path.lower()
    fn = (funnel or "").strip().lower()
    at = (action_type or "").strip().lower()

    has_post_content = isinstance(payload.get("post_content"), dict) or bool(
        payload.get("body_markdown")
    )

    if dom in {"linkedin.com", "x.com", "twitter.com", "reddit.com", "mastodon.social", "bsky.app", "threads.net"}:
        if fn == "brand_profile" and any(seg in path for seg in ("/in/", "/company/", "/settings")):
            return SiteType.PROFILE_BACKLINK
        return SiteType.SOCIAL_POST

    if dom in {"dev.to", "hashnode.com", "medium.com", "substack.com"}:
        if fn == "brand_profile" and any(seg in path for seg in ("/enter", "/onboard", "/settings")):
            return SiteType.PROFILE_BACKLINK
        return SiteType.GUEST_POST

    if has_post_content:
        return SiteType.GUEST_POST if fn == "syndication_reclaim" else SiteType.SOCIAL_POST

    if dom == "pypi.org":
        if fn == "dev_marketplace" or "/project/" in path:
            return SiteType.PACKAGE_REGISTRY
        return SiteType.PROFILE_BACKLINK

    if dom in {
        "npmjs.com",
        "chrome.google.com",
        "chromewebstore.google.com",
        "addons.mozilla.org",
        "marketplace.visualstudio.com",
    }:
        return SiteType.PACKAGE_REGISTRY

    if dom in {
        "alternativeto.net",
        "futurepedia.io",
        "saashub.com",
        "toolify.ai",
        "uneed.best",
        "fazier.com",
        "theresanaiforthat.com",
        "futuretools.io",
        "topai.tools",
        "producthunt.com",
        "devpost.com",
        "microlaunch.net",
        "startupstash.com",
        "betalist.com",
    }:
        return SiteType.DIRECTORY_LISTING

    if dom in {
        "github.com",
        "gravatar.com",
        "about.me",
        "peerlist.io",
        "crunchbase.com",
        "indiehackers.com",
        "f6s.com",
        "wellfound.com",
        "g2.com",
        "capterra.com",
        "sourceforge.net",
        "trustpilot.com",
    }:
        return SiteType.DIRECTORY_LISTING if fn == "directory_launchpad" else SiteType.PROFILE_BACKLINK

    if fn == "dev_marketplace":
        return SiteType.PACKAGE_REGISTRY
    if fn in {"contact_form", "digital_pr"}:
        return SiteType.CONTACT_FORM
    if fn == "listicle_roundup":
        return SiteType.CONTACT_FORM if payload.get("contact_form_url") else SiteType.COMMENT_TIP
    if fn == "syndication_reclaim":
        return SiteType.GUEST_POST if at == "api_syndicate" else SiteType.CONTACT_FORM
    if fn == "brand_profile":
        return SiteType.PROFILE_BACKLINK
    if fn == "directory_launchpad" or at == "directory_submit":
        return SiteType.DIRECTORY_LISTING
    if at == "browser_form":
        return SiteType.CONTACT_FORM
    if at == "profile_create":
        return SiteType.PROFILE_BACKLINK
    return SiteType.DIRECTORY_LISTING


def infer_entry_urls(
    *,
    target_url: str,
    site_type: SiteType,
    raw_entry: dict[str, Any] | None = None,
    raw_payload: dict[str, Any] | None = None,
) -> EntryUrls:
    """Build deterministic entry/login/register/target_action URLs for common portals."""
    entry_in = dict(raw_entry or {})
    payload = dict(raw_payload or {})
    cleaned_target = clean_url(target_url) if target_url.startswith(("http://", "https://")) else target_url
    dom = canonical_domain(cleaned_target) or ""

    domain_defaults: dict[str, dict[str, str]] = {
        "pypi.org": {
            "login_url": "https://pypi.org/account/login/",
            "register_url": "https://pypi.org/account/register/",
            "target_action_url": "https://pypi.org/manage/account/",
        },
        "github.com": {
            "login_url": "https://github.com/login",
            "register_url": "https://github.com/signup",
            "target_action_url": "https://github.com/settings/profile",
        },
        "dev.to": {
            "login_url": "https://dev.to/enter",
            "register_url": "https://dev.to/enter?state=new-user",
            "target_action_url": "https://dev.to/new" if site_type == SiteType.GUEST_POST else "https://dev.to/settings",
        },
        "hashnode.com": {
            "login_url": "https://hashnode.com/onboard",
            "register_url": "https://hashnode.com/onboard",
            "target_action_url": cleaned_target,
        },
        "peerlist.io": {
            "login_url": "https://peerlist.io/login",
            "register_url": "https://peerlist.io/signup",
            "target_action_url": cleaned_target,
        },
        "linkedin.com": {
            "login_url": "https://www.linkedin.com/login",
            "target_action_url": "https://www.linkedin.com/feed/" if site_type == SiteType.SOCIAL_POST else cleaned_target,
        },
    }
    defaults = domain_defaults.get(dom, {})

    start_url = str(entry_in.get("start_url") or cleaned_target).strip()
    if (
        dom == "pypi.org"
        and site_type in {SiteType.PROFILE_BACKLINK, SiteType.PACKAGE_REGISTRY}
        and start_url.rstrip("/") == "https://pypi.org/account/register"
    ):
        start_url = "https://pypi.org/manage/account/"

    login_url = str(entry_in.get("login_url") or payload.get("login_url") or defaults.get("login_url") or "").strip() or None
    register_url = str(entry_in.get("register_url") or payload.get("register_url") or defaults.get("register_url") or "").strip() or None
    target_action_url = (
        str(
            entry_in.get("target_action_url")
            or payload.get("target_action_url")
            or defaults.get("target_action_url")
            or start_url
        ).strip()
        or start_url
    )
    return EntryUrls(
        start_url=start_url,
        login_url=login_url,
        register_url=register_url,
        target_action_url=target_action_url,
    )


def build_default_objective(
    *,
    site_type: SiteType,
    target_url: str,
    brand_name: str,
    target_asset_url: str,
) -> str:
    dom = canonical_domain(target_url) or target_url
    templates = {
        SiteType.PROFILE_CREATION: (
            f"Ensure logged into {dom}, create/complete the {brand_name} profile, save changes, and return the public profile URL."
        ),
        SiteType.PROFILE_BACKLINK: (
            f"Ensure logged into {dom}, complete account creation/verification if needed, then add {brand_name} bio and homepage URL ({target_asset_url}) in account/profile settings and return the public profile URL."
        ),
        SiteType.DIRECTORY_LISTING: (
            f"Authenticate if required on {dom}, open the submission form, map ONLY fields present on the page for {brand_name} ({target_asset_url}), submit free listing, and return the confirmation/listing URL."
        ),
        SiteType.CONTACT_FORM: (
            f"Open the contact/suggestion form on {dom}, fill Name, Email, {brand_name} URL ({target_asset_url}), and contextual pitch, submit, and confirm delivery."
        ),
        SiteType.SOCIAL_POST: (
            f"Ensure logged into {dom} (preferring existing session or Google SSO), publish the prepared post with {brand_name} link ({target_asset_url}), and return the post permalink."
        ),
        SiteType.GUEST_POST: (
            f"Ensure logged into {dom}, open the article editor, publish or save the prepared article linking {target_asset_url} (with canonical URL if specified), and return the article URL."
        ),
        SiteType.COMMENT_TIP: (
            f"Open {dom}, locate the comment/tip form (authenticating if needed), post the helpful suggestion referencing {target_asset_url}, and confirm submission."
        ),
        SiteType.PACKAGE_REGISTRY: (
            f"Authenticate/register on {dom} (including OTP verification if requested), save publisher profile URL ({target_asset_url}) if available, and capture profile URL or hand off cleanly if package artifact upload is required."
        ),
    }
    return templates[site_type]


def _as_dict(value: Any) -> dict[str, Any]:
    """Return a shallow dict copy when `value` is a dict, otherwise an empty dict."""
    return dict(value) if isinstance(value, dict) else {}


_REGENERATE_PRESERVED_KEYS = frozenset(
    {
        "platform_name",
        "directory_name",
        "registry_name",
        "portal_name",
        "partner_title",
        "article_title",
        "repository_name",
        "requires_reciprocal_link",
        "draft",
        "gsc_indexed_days",
        "embed_html",
        "source_page_url",
        "page_title",
        "contact_form_url",
        "broken_url",
        "repo_slug",
        "file_path",
        "branch_name",
        "entry_markdown",
        "pr_title",
        "pr_body",
        "contributing_excerpt",
        "checklist",
        "dataset_title",
        "license",
    }
)


def _strip_for_regeneration(
    raw: dict[str, Any],
    *,
    catalog: Any = None,
    explicit_site_type: str | None = None,
) -> dict[str, Any]:
    """Keep only structural discovery context so a fresh ActionPayloadV2 is rebuilt from live config."""
    preserved: dict[str, Any] = {
        k: raw[k] for k in _REGENERATE_PRESERVED_KEYS if k in raw and raw[k] is not None
    }
    if not preserved.get("platform_name"):
        for alias in ("directory_name", "registry_name", "portal_name", "partner_title", "article_title", "repository_name"):
            val = raw.get(alias)
            if isinstance(val, str) and val.strip():
                preserved["platform_name"] = val.strip()
                break

    cand_slug = str(raw.get("tool_slug") or _as_dict(raw.get("target_asset")).get("tool_slug") or "").strip().strip("/").lower()
    if cand_slug:
        ok, _ = _lookup_catalog_slug(cand_slug, catalog)
        if ok:
            preserved["tool_slug"] = cand_slug

    if explicit_site_type and explicit_site_type.strip():
        preserved["site_type"] = explicit_site_type.strip().lower()
    return preserved


def normalize_and_upgrade_payload(
    raw_payload: dict[str, Any] | None,
    *,
    funnel: str,
    target_url: str,
    brand_kit: dict[str, Any] | None = None,
    catalog: Any = None,
    default_email: str | None = None,
    action_type: str | None = None,
    allow_password_signup: bool = True,
    regenerate: bool = False,
    explicit_site_type: str | None = None,
    explicit_post_content: dict[str, Any] | None = None,
) -> ActionPayloadV2:
    """Upcast legacy v1 flat payload dicts or validate/regenerate v2 dicts into ActionPayloadV2."""
    raw = (
        _strip_for_regeneration(
            dict(raw_payload or {}),
            catalog=catalog,
            explicit_site_type=explicit_site_type,
        )
        if regenerate
        else dict(raw_payload or {})
    )
    if explicit_site_type and explicit_site_type.strip():
        raw["site_type"] = explicit_site_type.strip().lower()
    if explicit_post_content is not None:
        raw["post_content"] = dict(explicit_post_content)
        content_blk = _as_dict(raw.get("content"))
        content_blk["post_content"] = dict(explicit_post_content)
        raw["content"] = content_blk
    kit = dict(brand_kit or {})

    site_type = infer_site_type(
        funnel=funnel,
        target_url=target_url,
        action_type=action_type,
        raw_payload=raw,
    )

    raw_target_asset = _as_dict(raw.get("target_asset"))
    target_asset = sanitize_target_asset(
        brand_kit=kit,
        catalog=catalog,
        explicit_tool_slug=str(raw.get("tool_slug") or "") or None,
        raw_site_url=str(raw.get("site_url") or "") or None,
        raw_tool_url=str(raw.get("tool_url") or raw.get("suggested_tool_url") or raw.get("reference_url") or "") or None,
        raw_target_asset=raw_target_asset,
        default_email=default_email,
    )

    raw_auth = _as_dict(raw.get("auth_plan"))
    raw_ident = _as_dict(raw_auth.get("account_identity"))
    raw_otp = _as_dict(raw_auth.get("otp_broker"))

    explicit_sso = str(raw_auth.get("google_sso_email") or raw.get("google_sso_email") or "").strip()
    raw_email = str(raw_ident.get("email") or raw.get("support_email") or raw.get("sender_email") or "").strip()
    kit_email = str(kit.get("support_email") or "").strip()
    eff_auth_email = (
        explicit_sso
        or str(default_email or "").strip()
        or raw_email
        or kit_email
        or "owner@toolbox24.org"
    ).lower()

    raw_full_name = str(
        raw_ident.get("full_name") or raw.get("founder_name") or raw.get("sender_name") or kit.get("founder_name") or "Ashanul"
    ).strip() or "Ashanul"
    raw_username = (
        str(raw_ident.get("preferred_username") or raw.get("handle") or kit.get("handle") or "toolbox24")
        .strip()
        .lower()
    )
    raw_username = re.sub(r"[^a-z0-9_-]+", "", raw_username) or "toolbox24"
    fallback_usernames = list(
        raw_ident.get("fallback_usernames")
        or [
            f"{raw_username}org" if not raw_username.endswith("org") else f"{raw_username}_app",
            f"{raw_username}_tools",
        ]
    )

    preferred_methods = list(
        raw_auth.get("preferred_methods")
        or [
            "existing_session",
            "google_sso",
            "email_password_login",
            "email_otp_or_magic_link",
            "register_and_verify_otp",
        ]
    )

    auth_plan = AuthPlan(
        check_existing_session_first=bool(raw_auth.get("check_existing_session_first", True)),
        allow_registration=bool(raw_auth.get("allow_registration", True)),
        allow_password_signup=bool(raw_auth.get("allow_password_signup", allow_password_signup)),
        preferred_methods=preferred_methods,
        google_sso_email=explicit_sso.lower() if explicit_sso else eff_auth_email,
        account_identity=AccountIdentity(
            email=str(raw_ident.get("email") or eff_auth_email).strip().lower(),
            full_name=raw_full_name,
            preferred_username=raw_username,
            fallback_usernames=[str(u).strip() for u in fallback_usernames if str(u).strip()],
        ),
        otp_broker=OtpBrokerConfig(
            enabled=bool(raw_otp.get("enabled", True)),
            mailbox=str(raw_otp.get("mailbox") or eff_auth_email).strip().lower(),
            max_wait_seconds=int(raw_otp.get("max_wait_seconds") or 90),
            allow_resend_once=bool(raw_otp.get("allow_resend_once", True)),
        ),
        stop_on_captcha_or_2fa=bool(raw_auth.get("stop_on_captcha_or_2fa", True)),
    )

    raw_content = _as_dict(raw.get("content"))
    raw_post_cand = raw_content.get("post_content")
    if isinstance(raw_post_cand, dict):
        raw_post: dict[str, Any] | None = dict(raw_post_cand)
    elif isinstance(raw.get("post_content"), dict):
        raw_post = dict(raw["post_content"])
    else:
        raw_post = None
    post_content_obj: PostContent | None = None
    if raw_post is not None:
        post_content_obj = PostContent(
            platform=str(raw_post.get("platform") or canonical_domain(target_url) or "linkedin"),
            title=str(raw_post["title"]).strip() if raw_post.get("title") else None,
            body_markdown=str(raw_post.get("body_markdown") or ""),
            cta_url=str(raw_post.get("cta_url") or target_asset.target_url),
            canonical_url=str(raw_post["canonical_url"]).strip() if raw_post.get("canonical_url") else None,
            hashtags=[str(h).strip() for h in (raw_post.get("hashtags") or []) if str(h).strip()],
            include_link_in_first_comment=bool(raw_post.get("include_link_in_first_comment", False)),
        )
    elif site_type in {SiteType.SOCIAL_POST, SiteType.GUEST_POST}:
        dom = canonical_domain(target_url) or "web"
        platform_map = {
            "linkedin.com": "linkedin",
            "x.com": "x",
            "twitter.com": "x",
            "reddit.com": "reddit",
            "dev.to": "devto",
            "hashnode.com": "hashnode",
            "medium.com": "medium",
            "substack.com": "substack",
        }
        body_src = str(
            raw.get("body_markdown")
            or raw.get("pitch")
            or raw_content.get("long_description")
            or raw.get("long_description")
            or kit.get("long_description")
            or kit.get("short_description")
            or ""
        ).strip()
        if target_asset.target_url not in body_src:
            body_src = f"{body_src}\n\nTry it free at {target_asset.target_url}".strip()
        post_content_obj = PostContent(
            platform=platform_map.get(dom, dom.split(".")[0]),
            title=str(raw.get("title") or f"{target_asset.brand_name}: {kit.get('tagline') or 'Free Browser Utilities'}").strip()[:140],
            body_markdown=body_src,
            cta_url=target_asset.target_url,
            canonical_url=str(raw["canonical_url"]).strip() if raw.get("canonical_url") else None,
            hashtags=["#WebDev", "#DeveloperTools", "#Productivity"],
            include_link_in_first_comment=False,
        )

    tagline = str(raw_content.get("tagline") or raw.get("tagline") or kit.get("tagline") or "").strip()
    short_bio = str(
        raw_content.get("short_bio")
        or raw.get("short_description")
        or raw.get("founder_bio")
        or kit.get("short_description")
        or ""
    ).strip()
    long_description = str(
        raw_content.get("long_description")
        or raw.get("long_description")
        or kit.get("long_description")
        or short_bio
    ).strip()
    categories = [
        str(c).strip()
        for c in (raw_content.get("categories") or raw.get("categories") or kit.get("categories") or [])
        if str(c).strip()
    ]
    tags = [
        str(t).strip()
        for t in (raw_content.get("tags") or raw.get("tags") or ["utilities", "converters", "devtools"])
        if str(t).strip()
    ]
    short_pitch = (
        str(
            raw_content.get("short_pitch")
            or raw.get("short_pitch")
            or raw.get("pitch")
            or raw.get("message")
            or ""
        ).strip()
        or None
    )

    content = ActionContent(
        tagline=tagline,
        short_bio=short_bio,
        long_description=long_description,
        categories=categories,
        tags=tags,
        short_pitch=short_pitch,
        post_content=post_content_obj,
    )

    raw_entry = raw.get("entry_urls") if isinstance(raw.get("entry_urls"), dict) else None
    entry_urls = infer_entry_urls(
        target_url=target_url,
        site_type=site_type,
        raw_entry=raw_entry,
        raw_payload=raw,
    )

    objective = str(raw.get("objective") or "").strip() or build_default_objective(
        site_type=site_type,
        target_url=target_url,
        brand_name=target_asset.brand_name,
        target_asset_url=target_asset.target_url,
    )

    raw_fmp = _as_dict(raw.get("field_mapping_policy"))
    field_mapping_policy = FieldMappingPolicy(
        mode=str(raw_fmp.get("mode") or "adaptive_best_effort"),
        required_outcomes=list(
            raw_fmp.get("required_outcomes") or ["account_authenticated", "target_url_saved_or_submitted"]
        ),
        ignore_missing_optional_fields=bool(raw_fmp.get("ignore_missing_optional_fields", True)),
        never_abort_for_missing_directory_fields=bool(
            raw_fmp.get("never_abort_for_missing_directory_fields", True)
        ),
    )

    raw_cc = _as_dict(raw.get("completion_criteria"))
    completion_criteria = CompletionCriteria(
        stop_immediately_when=list(
            raw_cc.get("stop_immediately_when")
            or CompletionCriteria().stop_immediately_when
        ),
        extract_fields=list(
            raw_cc.get("extract_fields") or CompletionCriteria().extract_fields
        ),
        do_not_update_oas_in_browser=bool(raw_cc.get("do_not_update_oas_in_browser", True)),
    )

    raw_dbp = _as_dict(raw.get("db_commit_plan"))
    db_commit_plan = DbCommitPlan(
        mark_action_status=str(raw_dbp.get("mark_action_status") or "submitted"),
        save_credential_to_vault=bool(raw_dbp.get("save_credential_to_vault", True)),
        mark_domain_logged_in=bool(raw_dbp.get("mark_domain_logged_in", True)),
        schedule_link_verify_days=[
            int(d) for d in (raw_dbp.get("schedule_link_verify_days") or [3, 14, 30])
        ],
    )

    platform_name = (
        str(
            raw.get("platform_name")
            or raw.get("directory_name")
            or raw.get("registry_name")
            or raw.get("portal_name")
            or raw.get("partner_title")
            or raw.get("article_title")
            or ""
        ).strip()
        or None
    )

    # Preserve non-legacy operational extras (github PR fields, checklist, embed_html, etc.)
    known_top_keys = set(ActionPayloadV2.model_fields.keys()) | _LEGACY_V1_FLATTENED_KEYS | {"schema_version"}
    extras = {k: v for k, v in raw.items() if k not in known_top_keys}

    model_kwargs: dict[str, Any] = {
        "schema_version": 2,
        "site_type": site_type,
        "funnel": str(raw.get("funnel") or funnel),
        "objective": objective,
        "entry_urls": entry_urls,
        "auth_plan": auth_plan,
        "target_asset": target_asset,
        "content": content,
        "field_mapping_policy": field_mapping_policy,
        "completion_criteria": completion_criteria,
        "db_commit_plan": db_commit_plan,
        "platform_name": platform_name,
        "requires_reciprocal_link": bool(raw.get("requires_reciprocal_link", False)),
        "ip_block_suspected": bool(raw.get("ip_block_suspected", False)),
        "gsc_indexed_days": raw.get("gsc_indexed_days"),
        "draft": bool(raw.get("draft", True)),
        "embed_html": raw.get("embed_html"),
        "milestones": list(raw.get("milestones") or []) if isinstance(raw.get("milestones"), list) else [],
        "rescued_from_timeout": bool(raw.get("rescued_from_timeout", False)),
        "last_stage": str(raw["last_stage"]) if raw.get("last_stage") else None,
        "auth_method_used": str(raw["auth_method_used"]) if raw.get("auth_method_used") else None,
        "username_used": str(raw["username_used"]) if raw.get("username_used") else None,
        "profile_url": str(raw["profile_url"]) if raw.get("profile_url") else None,
        **extras,
    }
    return ActionPayloadV2.model_validate(model_kwargs)
