"""Multi-funnel autonomous backlink discovery, profile making, approval, sandboxed browser execution & Brand Kit service."""

from __future__ import annotations

import contextlib
import json
import re
import secrets
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select

from oas.config import Settings
from oas.db.models import TargetDomain, utcnow
from oas.db.uow import UoWFactory
from oas.domain.backlink_payload import (
    ActionPayloadV2,
    SiteType,
    _is_bogus_slug,
    normalize_and_upgrade_payload,
)
from oas.domain.enums import (
    BacklinkActionStatus,
    BacklinkActionType,
    BacklinkFunnel,
    CodebasePrSource,
    CredentialAuthMethod,
    CredentialVerificationStatus,
    SiteAuthState,
    TargetDomainStatus,
)
from oas.domain.errors import (
    ConflictError,
    ExternalRateLimitError,
    GitHubPermissionError,
    LlmUnavailableError,
    NotFoundError,
    PolicyDeniedError,
    ValidationError,
)
from oas.domain.guardrails import GuardrailPolicyEngine
from oas.domain.models import PolicyContext, RuntimeConfig
from oas.domain.urls import canonical_domain, canonical_url_key, clean_url
from oas.infra._browser_use_runner import compile_browser_task_prompt
from oas.infra.browser_use_adapter import (
    BrowserActionResult,
    BrowserUseAdapter,
    is_transient_llm_error,
)
from oas.infra.cdp_browser_driver import CdpBrowserDriver
from oas.infra.github_sync import GitHubSyncClient
from oas.infra.gmail_client import WorkspaceApiClient
from oas.infra.http_safe import SafeHttpClient, resolve_and_validate_host, validate_http_url
from oas.infra.lychee_adapter import LycheeAdapter
from oas.infra.politeness import DomainPolitenessLimiter
from oas.infra.search_providers import SearchRouter, current_pacific_date_str
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.infra.vault import VaultCrypto
from oas.infra.workspace_otp_broker import WorkspaceOtpBroker
from oas.observability import get_logger
from oas.services.config_service import ConfigService
from oas.services.discovery_service import (
    extract_contacts_from_html,
    extract_context_snippets_from_html,
    schedule_backlink_action_checks_in_uow,
)
from oas.services.domain_prospect_service import ensure_target_domain_in_uow

if TYPE_CHECKING:
    from oas.services.credential_service import CredentialService
    from oas.services.funnel_checker_service import FunnelCheckerService
    from oas.services.memory_rag_service import MemoryRagService
from oas.services.shared_browser_service import SharedBrowserService

logger = get_logger(__name__)

_BRAND_KIT_CONFIG_KEY = "backlinks:brand_kit"
_ALLOWED_ASSET_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".svg"})
_MAX_ASSET_BYTES = 2 * 1024 * 1024  # 2 MiB
_GITHUB_REPO_RE = re.compile(r"https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
_LOGIN_WALL_REASONS = frozenset(
    {
        "oauth_login",
        "login_required",
        "password_required",
        "magic_link_required",
        "otp_required",
        "password_signup_disabled",
    }
)
_IP_BLOCK_PATTERNS = (
    "403 forbidden",
    "error 1020",
    "you have been blocked",
    "attention required! | cloudflare",
    "sorry, you have been blocked",
    "access denied",
    "ip has been blocked",
)

_BROWSER_ACTION_TYPES = frozenset(
    {
        BacklinkActionType.BROWSER_FORM.value,
        BacklinkActionType.DIRECTORY_SUBMIT.value,
        BacklinkActionType.PROFILE_CREATE.value,
    }
)

_CURATED_PROFILE_SEEDS: tuple[dict[str, str], ...] = (
    {"name": "Crunchbase Company Profile", "url": "https://www.crunchbase.com/add-new"},
    {"name": "G2 Product Profile", "url": "https://sell.g2.com/claim-your-profile"},
    {"name": "Capterra Vendor Profile", "url": "https://www.capterra.com/vendors/sign-up"},
    {"name": "SourceForge Software Profile", "url": "https://sourceforge.net/software/vendors/new"},
    {"name": "SaaSHub Product Profile", "url": "https://www.saashub.com/services/submit"},
    {"name": "Indie Hackers Product", "url": "https://www.indiehackers.com/products/new"},
    {"name": "Peerlist Maker & Product", "url": "https://peerlist.io/"},
    {"name": "Dev.to Organization / Profile", "url": "https://dev.to/enter"},
    {"name": "Hashnode Tech Profile", "url": "https://hashnode.com/onboard"},
    {"name": "F6S Startup Profile", "url": "https://www.f6s.com/company-deals/submit"},
    {"name": "Wellfound Company Profile", "url": "https://wellfound.com/recruit/products"},
    {"name": "Trustpilot Business Profile", "url": "https://business.trustpilot.com/signup"},
    {"name": "About.me Bio Profile", "url": "https://about.me/"},
)

_CURATED_DIRECTORY_SEEDS: tuple[dict[str, str], ...] = (
    {"name": "AlternativeTo", "url": "https://alternativeto.net/manage/add/"},
    {"name": "There's An AI For That", "url": "https://theresanaiforthat.com/submit/"},
    {"name": "Futurepedia", "url": "https://www.futurepedia.io/submit-tool"},
    {"name": "Toolify", "url": "https://www.toolify.ai/submit"},
    {"name": "FutureTools", "url": "https://www.futuretools.io/submit-a-tool"},
    {"name": "TopAI.tools", "url": "https://topai.tools/submit"},
    {"name": "Product Hunt", "url": "https://www.producthunt.com/posts/new"},
    {"name": "Devpost", "url": "https://devpost.com/software/new"},
    {"name": "Fazier", "url": "https://fazier.com/submit"},
    {"name": "Uneed", "url": "https://www.uneed.best/submit-a-tool"},
    {"name": "MicroLaunch", "url": "https://www.microlaunch.net/submit"},
    {"name": "Startup Stash", "url": "https://startupstash.com/add-listing/"},
    {"name": "BetaList", "url": "https://betalist.com/submit"},
)

_CURATED_DIGITAL_PR_SEEDS: tuple[dict[str, str], ...] = (
    {"name": "Featured.com Expert Pitches", "url": "https://featured.com/experts"},
    {"name": "Qwoted Source Network", "url": "https://www.qwoted.com/"},
    {"name": "Help a B2B Writer", "url": "https://helpab2bwriter.com/"},
    {"name": "SourceBottle Callouts", "url": "https://www.sourcebottle.com/"},
)

_CURATED_DEV_MARKETPLACE_SEEDS: tuple[dict[str, str], ...] = (
    {"name": "Chrome Web Store Developer", "url": "https://chrome.google.com/webstore/devconsole"},
    {"name": "Firefox Add-ons (AMO)", "url": "https://addons.mozilla.org/en-US/developers/"},
    {"name": "VS Code Marketplace Publisher", "url": "https://marketplace.visualstudio.com/manage"},
    {"name": "npm Package Registry", "url": "https://www.npmjs.com/"},
    {"name": "PyPI Package Index", "url": "https://pypi.org/account/register/"},
)

_CURATED_DATASET_SEEDS: tuple[dict[str, str], ...] = (
    {"name": "Zenodo Open Research Repository", "url": "https://zenodo.org/uploads/new"},
    {"name": "Hugging Face Datasets", "url": "https://huggingface.co/new-dataset"},
    {"name": "Kaggle Datasets", "url": "https://www.kaggle.com/datasets"},
)


class BrandKitModel(BaseModel):
    """Structured site metadata, maker persona, and media paths used across all backlink funnels."""

    site_name: str = "Toolbox24"
    site_url: str = "https://toolbox24.org"
    handle: str = "toolbox24"
    tagline: str = Field(
        default="118,000+ free instant browser utilities, file converters & developer tools.",
        max_length=120,
    )
    short_description: str = Field(
        default=(
            "Toolbox24 provides fast, privacy-friendly online unit converters, PDF/image "
            "utilities, calculators, and developer formatters with zero signup required."
        ),
        max_length=600,
    )
    long_description: str = Field(
        default=(
            "Toolbox24 (toolbox24.org) is a unified online utility suite featuring thousands of "
            "free converters, developer formatters, math/finance calculators, and SEO/text "
            "utilities that run cleanly in any browser without account gates."
        ),
        max_length=2500,
    )
    categories: list[str] = Field(
        default_factory=lambda: ["Developer Tools", "Utilities", "Productivity", "Converters"]
    )
    founder_name: str = "Ashanul"
    founder_bio: str = Field(
        default="Founder of Toolbox24 — building fast, privacy-first browser utilities and converters.",
        max_length=500,
    )
    support_email: str = "owner@toolbox24.org"
    pricing_model: str = "Free"
    location: str = "India"
    github_url: str = "https://github.com/xhashanu/toolbox24"
    twitter_url: str = ""
    linkedin_url: str = ""
    youtube_url: str = ""
    discord_url: str = ""
    logo_asset: str | None = None
    screenshot_assets: list[str] = Field(default_factory=list)


FUNNEL_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "funnel": BacklinkFunnel.BRAND_PROFILE.value,
        "label": "Profile Making & Brand Claiming",
        "phase": 1,
        "implemented": True,
        "execution_mode": "browser_use",
        "cap_field": None,
        "description": "Create & claim brand, maker, and product profiles across Crunchbase, G2, Dev.to, SaaSHub & discovered portals.",
    },
    {
        "funnel": BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
        "label": "Tool Directories & Launchpads",
        "phase": 1,
        "implemented": True,
        "execution_mode": "browser_use",
        "cap_field": None,
        "description": "Submit Toolbox24 or individual catalog tools to high-DR directories & launchpads via free browser-use.",
    },
    {
        "funnel": BacklinkFunnel.CONTACT_FORM.value,
        "label": "Contact Form & Resource Pages",
        "phase": 1,
        "implemented": True,
        "execution_mode": "browser_use",
        "cap_field": None,
        "description": "Discover resource pages with browser-use and submit contextual suggestions through web forms.",
    },
    {
        "funnel": BacklinkFunnel.GITHUB_AWESOME.value,
        "label": "GitHub Awesome-Lists & OSS PRs",
        "phase": 1,
        "implemented": True,
        "execution_mode": "github_api",
        "cap_field": None,
        "description": "Inspect CONTRIBUTING rules and open fork PRs on curated awesome-* lists.",
    },
    {
        "funnel": BacklinkFunnel.LISTICLE_ROUNDUP.value,
        "label": "Listicle & Alternatives Roundups",
        "phase": 1,
        "implemented": True,
        "execution_mode": "hybrid",
        "cap_field": None,
        "description": "Discover 'Best free' and 'Alternatives to' roundups missing toolbox24.org.",
    },
    {
        "funnel": BacklinkFunnel.EMBED_WIDGET.value,
        "label": "Embeddable Widgets & SVG Badges",
        "phase": 2,
        "implemented": True,
        "execution_mode": "widget_plg",
        "cap_field": None,
        "description": "Generate Google-compliant rel='nofollow' converter widgets, attribution badges & partner outreach.",
    },
    {
        "funnel": BacklinkFunnel.DIGITAL_PR.value,
        "label": "Digital PR & Journalist Quotes",
        "phase": 2,
        "implemented": True,
        "execution_mode": "browser_use",
        "cap_field": None,
        "description": "Discover journalist quote requests and prepare/submit expert founder pitches via browser-use.",
    },
    {
        "funnel": BacklinkFunnel.SYNDICATION_RECLAIM.value,
        "label": "Attribution & Canonical Syndication",
        "phase": 2,
        "implemented": True,
        "execution_mode": "api_syndicate",
        "cap_field": None,
        "description": "GSC-gated Dev.to/Hashnode rel=canonical syndication and unlinked brand attribution.",
    },
    {
        "funnel": BacklinkFunnel.DEV_MARKETPLACE.value,
        "label": "Dev Marketplaces & Registries",
        "phase": 3,
        "implemented": True,
        "execution_mode": "browser_use",
        "cap_field": None,
        "description": "Prepare and inspect Chrome Web Store, Firefox AMO, VS Code, npm, and PyPI publisher listings.",
    },
    {
        "funnel": BacklinkFunnel.WIKI_CITATION.value,
        "label": "Wikipedia Dead Links & Wikidata",
        "phase": 3,
        "implemented": True,
        "execution_mode": "human_checklist",
        "cap_field": None,
        "description": "Discover Wikipedia {{dead link}} & Wikidata reference opportunities for neutral review.",
    },
    {
        "funnel": BacklinkFunnel.DATASET_MAGNET.value,
        "label": "Public Datasets & Zenodo DOI",
        "phase": 3,
        "implemented": True,
        "execution_mode": "dataset_publish",
        "cap_field": None,
        "description": "Reproducible converter & utility micro-benchmarks on Zenodo (DOI), Kaggle, and Hugging Face.",
    },
)


def _canonical_site_base_url(raw_url: str) -> str:
    """Normalize root toolbox24.org URLs to canonical https://www.toolbox24.org."""
    clean = raw_url.strip().rstrip("/")
    if canonical_domain(clean) == "toolbox24.org":
        return "https://www.toolbox24.org"
    return clean


def _extract_github_slug(url: str) -> str | None:
    match = _GITHUB_REPO_RE.search(url)
    if not match:
        return None
    slug = match.group(1).strip("/")
    parts = slug.split("/")
    if len(parts) < 2:
        return None
    owner, repo = parts[0], parts[1].removesuffix(".git")
    if owner.lower() in {"topics", "search", "explore", "marketplace", "orgs", "users"}:
        return None
    return f"{owner}/{repo}"


class BacklinkFunnelService:
    """Orchestrates discovery, profile making, guardrails, automation, and verification across all funnels."""

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UoWFactory,
        config_service: ConfigService,
        search_router: SearchRouter,
        http_client: SafeHttpClient,
        lychee: LycheeAdapter,
        catalog: SiteCatalogAdapter,
        browser_use: BrowserUseAdapter,
        github_sync: GitHubSyncClient,
        cdp_browser: CdpBrowserDriver | None = None,
        hermes_browser: CdpBrowserDriver | None = None,
        politeness: DomainPolitenessLimiter | None = None,
        gmail_client: WorkspaceApiClient | None = None,
        vault: VaultCrypto | None = None,
        shared_browser: SharedBrowserService | None = None,
        credential_service: CredentialService | None = None,
        memory_rag: MemoryRagService | None = None,
        funnel_checker: FunnelCheckerService | None = None,
    ) -> None:
        self._settings = settings
        self._uow_factory = uow_factory
        self._config_service = config_service
        self._search = search_router
        self._http = http_client
        self._lychee = lychee
        self._catalog = catalog
        self._browser_use = browser_use
        self._hermes_browser = cdp_browser or hermes_browser
        self._hermes_session_meta: dict[str, dict[str, Any]] = {}
        self._github = github_sync
        self._politeness = politeness
        self._gmail = gmail_client
        self._vault = vault
        self._shared_browser = shared_browser
        self._credentials = credential_service
        self._memory_rag = memory_rag
        self._funnel_checker = funnel_checker
        self._otp_broker = (
            WorkspaceOtpBroker(uow_factory=uow_factory, gmail_client=gmail_client)
            if gmail_client is not None
            else None
        )

    def _assets_root(self) -> Path:
        root = Path(self._settings.brand_kit_assets_dir).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    async def get_brand_kit(self) -> dict[str, Any]:
        """Return Brand Kit from system_config (seeding from brand_kit.json or Settings if absent)."""
        async with self._uow_factory() as uow:
            stored = await uow.config.get_json(_BRAND_KIT_CONFIG_KEY)
        if isinstance(stored, dict):
            return BrandKitModel.model_validate(stored).model_dump(mode="json")

        seed_path = Path(self._settings.brand_kit_seed_path)
        if seed_path.is_file():
            try:
                raw_seed = json.loads(seed_path.read_text(encoding="utf-8"))
                if isinstance(raw_seed, dict):
                    return BrandKitModel.model_validate(raw_seed).model_dump(mode="json")
            except (OSError, ValueError):
                pass

        default_kit = BrandKitModel(
            site_name=self._settings.site_name,
            site_url=self._settings.site_base_url,
            handle=re.sub(r"[^a-z0-9_-]+", "", self._settings.site_name.lower()) or "toolbox24",
            founder_name=self._settings.owner_name,
            support_email=self._settings.owner_email,
            github_url=(
                f"https://github.com/{self._settings.github_repo}"
                if self._settings.github_repo
                else "https://github.com/xhashanu/toolbox24"
            ),
        )
        return default_kit.model_dump(mode="json")

    async def update_brand_kit(
        self,
        updates: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Validate and persist Brand Kit updates to system_config and optional seed file."""
        current = await self.get_brand_kit()
        merged = {**current, **updates}
        validated = BrandKitModel.model_validate(merged).model_dump(mode="json")

        async with self._uow_factory() as uow:
            await uow.config.set_json(_BRAND_KIT_CONFIG_KEY, validated, actor_id=actor_id)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="backlinks.brand_kit_updated",
                entity_type="system_config",
                entity_id=_BRAND_KIT_CONFIG_KEY,
                before=current,
                after=validated,
            )

        seed_path = Path(self._settings.brand_kit_seed_path)
        try:
            seed_path.parent.mkdir(parents=True, exist_ok=True)
            seed_path.write_text(json.dumps(validated, indent=2), encoding="utf-8")
        except OSError as exc:
            logger.warning("brand_kit_seed_write_failed", error=str(exc))
        return validated

    async def save_brand_kit_asset(
        self,
        *,
        kind: str,
        filename: str,
        data: bytes,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Validate and store a brand-kit image inside data/brand_kit/assets/."""
        if kind not in {"logo", "screenshot"}:
            raise ValidationError("Asset kind must be 'logo' or 'screenshot'")
        if not data or len(data) > _MAX_ASSET_BYTES:
            raise ValidationError(f"Asset file size must be between 1 byte and {_MAX_ASSET_BYTES} bytes")

        safe_name = Path(filename).name
        ext = Path(safe_name).suffix.lower()
        if ext not in _ALLOWED_ASSET_EXTENSIONS:
            raise ValidationError(f"Unsupported asset extension '{ext}'")

        root = self._assets_root()
        stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(safe_name).stem).strip("._-") or kind
        stored_name = f"{kind}_{stem}{ext}"
        dest = (root / stored_name).resolve()
        if not dest.is_relative_to(root):
            raise ValidationError("Invalid asset target path")
        dest.write_bytes(data)

        kit = await self.get_brand_kit()
        if kind == "logo":
            kit_update: dict[str, Any] = {"logo_asset": stored_name}
        else:
            existing_shots = [s for s in list(kit.get("screenshot_assets") or []) if s != stored_name]
            existing_shots.append(stored_name)
            kit_update = {"screenshot_assets": existing_shots[:8]}

        updated_kit = await self.update_brand_kit(
            kit_update,
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )
        return {"filename": stored_name, "kind": kind, "brand_kit": updated_kit}

    def resolve_brand_kit_asset(self, filename: str) -> Path:
        root = self._assets_root()
        safe_name = Path(filename).name
        if not safe_name:
            raise NotFoundError("Asset filename required")
        target = (root / safe_name).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise NotFoundError(f"Brand kit asset '{safe_name}' not found")
        return target

    async def get_stats(self) -> dict[str, Any]:
        """Return multi-funnel stats, browser-use unlimited/quota status, and funnel catalog metadata."""
        cfg = await self._config_service.get_runtime_config()
        day_pt = current_pacific_date_str()
        tracked_funnels = (
            BacklinkFunnel.BRAND_PROFILE,
            BacklinkFunnel.DIRECTORY_LAUNCHPAD,
            BacklinkFunnel.CONTACT_FORM,
            BacklinkFunnel.GITHUB_AWESOME,
            BacklinkFunnel.LISTICLE_ROUNDUP,
        )
        async with self._uow_factory() as uow:
            raw_stats = await uow.backlinks.get_stats()
            browser_used = await uow.config.get_counter(f"browser_use_quota:{day_pt}")
            funnel_used_map = {
                fn.value: await uow.config.get_counter(f"backlink_funnel:{fn.value}_quota:{day_pt}")
                for fn in tracked_funnels
            }

        stats_by_funnel = {item["funnel"]: item for item in raw_stats["by_funnel"]}
        enriched_funnels: list[dict[str, Any]] = []
        for meta in FUNNEL_CATALOG:
            fn_key = str(meta["funnel"])
            bucket = dict(stats_by_funnel.get(fn_key) or {"funnel": fn_key, "total": 0})
            used_today = funnel_used_map.get(fn_key, 0)
            bucket.update(
                {
                    **meta,
                    "daily_limit": None,
                    "used_today": used_today,
                    "remaining_today": None,
                }
            )
            enriched_funnels.append(bucket)

        is_browser_unlimited = cfg.browser_use_daily_limit == 0
        llm_meta = self._browser_use.describe_llm_config()
        return {
            "totals": raw_stats["totals"],
            "attention_count": raw_stats["attention_count"],
            "funnels": enriched_funnels,
            "automation": {
                "auto_discover_enabled": cfg.funnel_auto_discover_enabled,
                "auto_preview_enabled": cfg.funnel_auto_preview_enabled,
                "auto_execute_approved": cfg.funnel_auto_execute_approved,
                "auto_approve_safe_directories": cfg.funnel_auto_approve_safe_directories,
                "autonomy_tier": cfg.autonomy_tier.value,
            },
            "browser_quota": {
                "enabled": cfg.browser_use_enabled,
                "driver": cfg.browser_use_driver,
                "unlimited": is_browser_unlimited,
                "available": self._browser_use.is_available(),
                "agent_available": self._browser_use.is_agent_available(),
                "llm_configured": bool(llm_meta["configured"]),
                "provider": str(llm_meta["provider"]),
                "model": str(llm_meta["model"]),
                "base_url": llm_meta["base_url"],
                "llm_source": str(llm_meta["source"]),
                "llm_error": llm_meta["error"],
                "hermes_mcp_ready": self._hermes_browser is not None,
                "owner_live_browser_enabled": bool(self._settings.shared_browser_enabled),
                "used": browser_used,
                "daily_limit": cfg.browser_use_daily_limit,
                "remaining": (
                    None
                    if is_browser_unlimited
                    else max(0, cfg.browser_use_daily_limit - browser_used)
                ),
                "date_pt": day_pt,
                "interactive_handoff_available": self._browser_use.is_interactive_handoff_available(),
                "otp_enabled": cfg.browser_use_otp_enabled,
            },
        }

    async def _resolve_default_auth_email(
        self,
        kit: dict[str, Any] | None = None,
        cfg: RuntimeConfig | None = None,
    ) -> str:
        """Resolve active Workspace OTP / Google SSO email, falling back to BrandKit/owner email."""
        eff_kit = kit or await self.get_brand_kit()
        support = str(eff_kit.get("support_email") or "").strip() or None
        if self._otp_broker is not None:
            try:
                eff_cfg = cfg or await self._config_service.get_runtime_config()
                otp_acct = await self._otp_broker.resolve_otp_account(
                    preferred_label=eff_cfg.browser_use_otp_account_label,
                    support_email=support,
                )
                if otp_acct is not None and otp_acct.email_address:
                    return str(otp_acct.email_address).strip().lower()
            except Exception:
                pass
        return (support or self._settings.owner_email or "owner@toolbox24.org").strip().lower()

    async def _normalize_action_payload(
        self,
        raw_payload: dict[str, Any] | None,
        *,
        funnel: str,
        target_url: str,
        action_type: str | None = None,
        tool_slug: str | None = None,
        kit: dict[str, Any] | None = None,
        default_email: str | None = None,
        regenerate: bool = False,
        explicit_site_type: str | None = None,
        explicit_post_content: dict[str, Any] | None = None,
    ) -> ActionPayloadV2:
        eff_kit = kit or await self.get_brand_kit()
        eff_email = default_email or await self._resolve_default_auth_email(eff_kit)
        payload_in = dict(raw_payload or {})
        if tool_slug and not payload_in.get("tool_slug"):
            payload_in["tool_slug"] = tool_slug
        try:
            return normalize_and_upgrade_payload(
                payload_in,
                funnel=funnel,
                target_url=target_url,
                brand_kit=eff_kit,
                catalog=self._catalog,
                default_email=eff_email,
                action_type=action_type,
                allow_password_signup=True,
                regenerate=regenerate,
                explicit_site_type=explicit_site_type,
                explicit_post_content=explicit_post_content,
            )
        except PydanticValidationError as exc:
            raise ValidationError(f"Invalid ActionPayloadV2 payload: {exc}") from exc

    async def _enrich_actions(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not items:
            return items
        needs_upcast = any(
            not isinstance(it.get("payload"), dict)
            or it["payload"].get("schema_version") != 2
            for it in items
        )
        kit: dict[str, Any] | None = None
        default_email: str | None = None
        if needs_upcast:
            kit = await self.get_brand_kit()
            default_email = await self._resolve_default_auth_email(kit)

        domains = [canonical_domain(str(item.get("target_domain") or "")) for item in items]
        clean_domains = sorted({d for d in domains if d})
        td_by_domain: dict[str, dict[str, Any]] = {}
        async with self._uow_factory() as uow:
            summaries = await uow.backlink_sessions.list_summaries(domains)
            if clean_domains:
                td_rows = (
                    await uow.session.execute(
                        select(TargetDomain).where(TargetDomain.domain.in_(clean_domains))
                    )
                ).scalars().all()
                td_by_domain = {
                    str(r.domain): {
                        "id": int(r.id),
                        "auth_state": str(r.auth_state),
                        "auto_run_supported": bool(r.auto_run_supported),
                        "blocked_reason": r.blocked_reason,
                    }
                    for r in td_rows
                }
        handoff_avail = self._browser_use.is_interactive_handoff_available()
        enriched: list[dict[str, Any]] = []
        for item in items:
            dom = canonical_domain(str(item.get("target_domain") or ""))
            td_info = td_by_domain.get(dom)
            aid = int(item["id"])
            raw_p = item.get("payload")
            if not isinstance(raw_p, dict) or raw_p.get("schema_version") != 2:
                upgraded_p = normalize_and_upgrade_payload(
                    raw_p if isinstance(raw_p, dict) else {},
                    funnel=str(item.get("funnel") or "directory_launchpad"),
                    target_url=str(item.get("target_url") or ""),
                    brand_kit=kit,
                    catalog=self._catalog,
                    default_email=default_email,
                    action_type=str(item.get("action_type") or ""),
                ).model_dump(mode="json")
            else:
                upgraded_p = raw_p
            enriched.append(
                {
                    **item,
                    "payload": upgraded_p,
                    "domain_id": item.get("target_domain_id") or (td_info["id"] if td_info else None),
                    "domain_auth_state": td_info["auth_state"] if td_info else SiteAuthState.UNCLASSIFIED.value,
                    "domain_auto_run_supported": bool(td_info["auto_run_supported"]) if td_info else False,
                    "domain_blocked_reason": td_info.get("blocked_reason") if td_info else None,
                    "domain_session": summaries.get(dom),
                    "interactive_handoff_available": handoff_avail,
                    "interactive_handoff_active": self._browser_use.is_handoff_active(aid),
                }
            )
        return enriched

    async def list_actions(
        self,
        *,
        funnel: str | None = None,
        status: str | None = None,
        action_type: str | None = None,
        rel_attribute: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            items, total = await uow.backlinks.list_filtered(
                funnel=funnel,
                status=status,
                action_type=action_type,
                rel_attribute=rel_attribute,
                search=search,
                limit=limit,
                offset=offset,
            )
        return await self._enrich_actions(items), total

    async def get_action(self, action_id: int) -> dict[str, Any]:
        async with self._uow_factory() as uow:
            row = await uow.backlinks.get_by_id(action_id)
        if row is None:
            raise NotFoundError(f"BacklinkAction #{action_id} not found")
        enriched = await self._enrich_actions([row])
        return enriched[0]

    async def get_screenshot_file(self, action_id: int) -> Path:
        action = await self.get_action(action_id)
        raw_shot = action.get("screenshot_path")
        if not isinstance(raw_shot, str) or not raw_shot.strip():
            raise NotFoundError(f"No screenshot captured for BacklinkAction #{action_id}")
        path = self._browser_use.resolve_screenshot_path(raw_shot.strip())
        if not path.is_file():
            raise NotFoundError(f"Screenshot file missing for BacklinkAction #{action_id}")
        return path

    async def create_manual_action(
        self,
        *,
        funnel: str,
        action_type: str,
        target_url: str,
        payload: dict[str, Any] | None = None,
        prospect_id: int | None = None,
        tool_slug: str | None = None,
        status: str = BacklinkActionStatus.PENDING_APPROVAL.value,
        actor_id: str = "agent:mcp",
        actor_scope: str = "agent",
        correlation_id: str = "backlink-prepare",
    ) -> dict[str, Any]:
        """Validate URL, normalize payload into ActionPayloadV2, deduplicate, and persist a BacklinkAction."""
        try:
            BacklinkFunnel(funnel)
            BacklinkActionType(action_type)
        except ValueError as exc:
            raise ValidationError(f"Invalid funnel or action_type: {exc}") from exc

        norm_url, host, port = validate_http_url(target_url)
        await resolve_and_validate_host(host, port)
        domain = canonical_domain(norm_url)
        if not domain:
            raise ValidationError("Target URL has no valid domain")

        site_dom = canonical_domain(self._settings.site_domain)
        if domain == site_dom:
            raise ValidationError("Cannot target own site domain for external backlink acquisition")

        cleaned = clean_url(norm_url)
        canon_key = canonical_url_key(cleaned)

        kit = await self.get_brand_kit()
        default_email = await self._resolve_default_auth_email(kit)
        payload_v2 = await self._normalize_action_payload(
            payload,
            funnel=funnel,
            target_url=cleaned,
            action_type=action_type,
            tool_slug=tool_slug,
            kit=kit,
            default_email=default_email,
        )
        clean_tool_slug = (payload_v2.target_asset.tool_slug or "").strip().strip("/").lower()
        if clean_tool_slug:
            canon_key = f"{canon_key}#tool={clean_tool_slug}"[:510]

        merged_payload = payload_v2.model_dump(mode="json")

        async with self._uow_factory() as uow:
            suppressed = await uow.suppression.find_matching_values(domain)
            if suppressed:
                raise PolicyDeniedError("SUPPRESSED_TARGET", f"Domain '{domain}' is suppressed")

            td = await ensure_target_domain_in_uow(
                uow,
                domain,
                funnel=funnel,
                display_name=str(payload_v2.platform_name or "") or None,
            )
            created_row, created = await uow.backlinks.create_or_get(
                funnel=funnel,
                action_type=action_type,
                target_url=cleaned,
                canonical_url_key=canon_key,
                target_domain=domain,
                target_domain_id=int(td["id"]) if td else None,
                prospect_id=prospect_id,
                status=status,
                payload=merged_payload,
                execution_log=[{"event": "prepared", "actor": actor_id, "site_type": payload_v2.site_type.value}],
            )
            if not created:
                existing_p = created_row.get("payload")
                raw_in = dict(payload or {})
                has_explicit_override = bool(
                    raw_in.get("site_type")
                    or raw_in.get("post_content")
                    or (isinstance(raw_in.get("content"), dict) and raw_in["content"].get("post_content"))
                )
                if (
                    not isinstance(existing_p, dict)
                    or existing_p.get("schema_version") != 2
                    or has_explicit_override
                ):
                    refreshed_v2 = await self._normalize_action_payload(
                        existing_p if isinstance(existing_p, dict) else {},
                        funnel=funnel,
                        target_url=str(created_row.get("target_url") or cleaned),
                        action_type=action_type,
                        tool_slug=tool_slug,
                        kit=kit,
                        default_email=default_email,
                        explicit_site_type=str(raw_in["site_type"]) if raw_in.get("site_type") else None,
                        explicit_post_content=payload_v2.content.post_content.model_dump(mode="json")
                        if has_explicit_override and payload_v2.content.post_content is not None
                        else None,
                    )
                    updated_row = await uow.backlinks.update_fields(
                        int(created_row["id"]),
                        payload_json=json.dumps(refreshed_v2.model_dump(mode="json")),
                    )
                    if updated_row is not None:
                        created_row = updated_row
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="backlink_action.created" if created else "backlink_action.dedup_hit",
                entity_type="backlink_action",
                entity_id=created_row["id"],
                after={"funnel": funnel, "target_url": cleaned, "created": created},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": created_row},
            )
        enriched = (await self._enrich_actions([created_row]))[0]
        return {"action": enriched, "created": created}

    async def update_action_payload(
        self,
        action_id: int,
        payload: dict[str, Any],
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Validate and persist updated ActionPayloadV2 JSON for an action."""
        action = await self.get_action(action_id)
        if not isinstance(payload, dict):
            raise ValidationError("payload must be a JSON object")

        if payload.get("schema_version") == 2:
            merged_in = dict(payload)
            if not isinstance(merged_in.get("entry_urls"), dict):
                merged_in["entry_urls"] = {"start_url": str(action["target_url"])}
            try:
                ActionPayloadV2.model_validate(merged_in)
            except PydanticValidationError as exc:
                raise ValidationError(f"Invalid ActionPayloadV2: {exc}") from exc

        kit = await self.get_brand_kit()
        default_email = await self._resolve_default_auth_email(kit)
        payload_v2 = await self._normalize_action_payload(
            payload,
            funnel=str(action["funnel"]),
            target_url=str(action["target_url"]),
            action_type=str(action["action_type"]),
            kit=kit,
            default_email=default_email,
        )
        dumped = payload_v2.model_dump(mode="json")
        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                payload_json=json.dumps(dumped),
            )
            await uow.backlinks.append_log(
                action_id,
                {
                    "event": "payload_updated",
                    "actor": actor_id,
                    "site_type": payload_v2.site_type.value,
                },
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="backlink_action.payload_updated",
                entity_type="backlink_action",
                entity_id=action_id,
                after={"site_type": payload_v2.site_type.value},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )
        return (await self._enrich_actions([updated]))[0] if updated else action

    async def refresh_action_payload(
        self,
        action_id: int,
        *,
        regenerate: bool = True,
        site_type: str | None = None,
        post_content: dict[str, Any] | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Rebuild (or upgrade) ActionPayloadV2 from live BrandKit/Catalog/Workspace and persist to DB."""
        async with self._uow_factory() as uow:
            raw_row = await uow.backlinks.get_by_id(action_id)
        if raw_row is None:
            raise NotFoundError(f"BacklinkAction #{action_id} not found")

        kit = await self.get_brand_kit()
        default_email = await self._resolve_default_auth_email(kit)
        raw_p = raw_row.get("payload") if isinstance(raw_row.get("payload"), dict) else {}
        payload_v2 = await self._normalize_action_payload(
            raw_p,
            funnel=str(raw_row["funnel"]),
            target_url=str(raw_row["target_url"]),
            action_type=str(raw_row["action_type"]),
            kit=kit,
            default_email=default_email,
            regenerate=regenerate,
            explicit_site_type=site_type,
            explicit_post_content=post_content,
        )
        dumped = payload_v2.model_dump(mode="json")
        ev_name = "payload_regenerated" if regenerate else "payload_refreshed"

        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                payload_json=json.dumps(dumped),
            )
            await uow.backlinks.append_log(
                action_id,
                {
                    "event": ev_name,
                    "actor": actor_id,
                    "site_type": payload_v2.site_type.value,
                    "target_url": payload_v2.target_asset.target_url,
                },
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action=f"backlink_action.{ev_name}",
                entity_type="backlink_action",
                entity_id=action_id,
                after={"regenerate": regenerate, "site_type": payload_v2.site_type.value},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )
        return (await self._enrich_actions([updated]))[0] if updated else await self.get_action(action_id)

    async def refresh_old_payloads(
        self,
        *,
        action_ids: list[int] | None = None,
        funnel: str | None = None,
        only_legacy_v1: bool = False,
        regenerate: bool = False,
        limit: int = 200,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Persist fresh ActionPayloadV2 JSON into SQLite across existing BacklinkAction rows."""
        kit = await self.get_brand_kit()
        default_email = await self._resolve_default_auth_email(kit)
        bound_limit = max(1, min(500, int(limit)))

        async with self._uow_factory() as uow:
            if action_ids:
                candidates: list[dict[str, Any]] = []
                for aid in action_ids[:bound_limit]:
                    row = await uow.backlinks.get_by_id(int(aid))
                    if row is not None:
                        candidates.append(row)
            else:
                candidates, _ = await uow.backlinks.list_filtered(
                    funnel=funnel if funnel and funnel != "all" else "all",
                    limit=bound_limit,
                )

        updated_rows: list[dict[str, Any]] = []
        updated_ids: list[int] = []
        skipped_count = 0
        errors: list[dict[str, Any]] = []

        for row in candidates:
            aid = int(row["id"])
            raw_cand = row.get("payload")
            raw_p: dict[str, Any] = dict(raw_cand) if isinstance(raw_cand, dict) else {}
            if only_legacy_v1 and raw_p.get("schema_version") == 2 and not regenerate:
                skipped_count += 1
                continue
            try:
                payload_v2 = await self._normalize_action_payload(
                    raw_p,
                    funnel=str(row["funnel"]),
                    target_url=str(row["target_url"]),
                    action_type=str(row["action_type"]),
                    kit=kit,
                    default_email=default_email,
                    regenerate=regenerate,
                )
                dumped = payload_v2.model_dump(mode="json")
                async with self._uow_factory() as uow:
                    saved = await uow.backlinks.update_fields(
                        aid,
                        payload_json=json.dumps(dumped),
                    )
                    if saved is not None:
                        updated_rows.append(saved)
                        await uow.outbox.emit(
                            "ws.broadcast",
                            {"type": "backlink_action.updated", "payload": saved},
                        )
                updated_ids.append(aid)
            except Exception as exc:
                errors.append({"action_id": aid, "error": str(exc)})

        if updated_ids:
            async with self._uow_factory() as uow:
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="backlink_action.bulk_payload_refreshed",
                    entity_type="backlink_action",
                    entity_id=str(updated_ids[0]),
                    after={
                        "updated_count": len(updated_ids),
                        "skipped_count": skipped_count,
                        "regenerate": regenerate,
                        "only_legacy_v1": only_legacy_v1,
                    },
                )

        enriched = await self._enrich_actions(updated_rows)
        return {
            "updated_count": len(updated_ids),
            "skipped_count": skipped_count,
            "updated_ids": updated_ids,
            "actions": enriched,
            "errors": errors,
        }

    async def start_over_action(
        self,
        action_id: int,
        *,
        target_status: str = BacklinkActionStatus.PENDING_APPROVAL.value,
        regenerate_payload: bool = True,
        clear_domain_session: bool = False,
        enqueue_execution: bool = False,
        site_type: str | None = None,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Reset any BacklinkAction pipeline cleanly to start over with a fresh v2 payload."""
        clean_target = target_status.strip().lower()
        if clean_target not in {
            BacklinkActionStatus.PENDING_APPROVAL.value,
            BacklinkActionStatus.APPROVED.value,
        }:
            raise ValidationError("target_status must be 'pending_approval' or 'approved'")

        async with self._uow_factory() as uow:
            raw_row = await uow.backlinks.get_by_id(action_id)
        if raw_row is None:
            raise NotFoundError(f"BacklinkAction #{action_id} not found")

        prev_status = str(raw_row["status"])
        scope_str = ",".join(sorted(actor_scopes))
        if clean_target == BacklinkActionStatus.APPROVED.value or enqueue_execution:
            if "agent:mcp" in actor_scopes or (
                "outreach:approve" not in actor_scopes and "admin:*" not in actor_scopes
            ):
                raise PolicyDeniedError(
                    "OWNER_APPROVAL_REQUIRED",
                    "Only owner/dashboard principals can approve or enqueue on start-over",
                )
            cfg = await self._config_service.get_runtime_config()
            enriched_cur = (await self._enrich_actions([raw_row]))[0]
            enriched_cur["status"] = BacklinkActionStatus.PENDING_APPROVAL.value
            ctx = await self._build_policy_context(
                action=enriched_cur,
                actor_id=actor_id,
                actor_scopes=actor_scopes,
                is_auto_cycle=False,
            )
            decision = GuardrailPolicyEngine.evaluate("backlink_action.approve", ctx, cfg)
            if not decision.allowed:
                raise PolicyDeniedError(decision.code, decision.reason)

        if self._browser_use.is_handoff_active(action_id):
            await self._browser_use.close_interactive_handoff(action_id)
        if self._shared_browser is not None:
            with contextlib.suppress(Exception):
                await self._shared_browser.request_cancel_if_running(action_ids={action_id})
            with contextlib.suppress(Exception):
                await self._shared_browser.clear_tab_binding(
                    action_id=action_id,
                    close_if_surplus=True,
                    actor_id=actor_id,
                )

        if clear_domain_session:
            await self.clear_domain_session(
                str(raw_row["target_domain"]),
                actor_id=actor_id,
                actor_scope=scope_str,
                correlation_id=correlation_id,
            )

        kit = await self.get_brand_kit()
        default_email = await self._resolve_default_auth_email(kit)
        raw_p = raw_row.get("payload") if isinstance(raw_row.get("payload"), dict) else {}
        payload_v2 = await self._normalize_action_payload(
            raw_p,
            funnel=str(raw_row["funnel"]),
            target_url=str(raw_row["target_url"]),
            action_type=str(raw_row["action_type"]),
            kit=kit,
            default_email=default_email,
            regenerate=regenerate_payload,
            explicit_site_type=site_type,
        )
        payload_v2.milestones = []
        payload_v2.rescued_from_timeout = False
        payload_v2.last_stage = None
        payload_v2.auth_method_used = None
        payload_v2.username_used = None
        payload_v2.profile_url = None
        payload_v2.ip_block_suspected = False
        dumped_payload = payload_v2.model_dump(mode="json")

        now = utcnow()
        reset_log = [
            {
                "ts": now.isoformat(),
                "event": "pipeline_started_over",
                "actor": actor_id,
                "previous_status": prev_status,
                "target_status": clean_target,
                "regenerated_payload": regenerate_payload,
                "cleared_domain_session": clear_domain_session,
            }
        ]
        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                status=clean_target,
                payload_json=json.dumps(dumped_payload),
                execution_log_json=json.dumps(reset_log),
                result_url=None,
                rel_attribute=None,
                needs_human_reason=None,
                last_paused_url=None,
                screenshot_path=None,
                otp_attempts_used=0,
                retry_count=0,
                submitted_at=None,
                verified_at=None,
                link_check_count=0,
                link_next_check_at=None,
                approved_by=(actor_id if clean_target == BacklinkActionStatus.APPROVED.value else None),
                approved_at=(now if clean_target == BacklinkActionStatus.APPROVED.value else None),
            )
            if updated and updated.get("target_domain_id"):
                await uow.target_domains.recompute_link_counts(int(updated["target_domain_id"]))
            job: dict[str, Any] | None = None
            if clean_target == BacklinkActionStatus.APPROVED.value and enqueue_execution:
                job, _ = await uow.jobs.enqueue(
                    job_type="backlink_execute_action",
                    payload_json=json.dumps({"action_id": action_id}),
                    priority=40,
                    idempotency_key=f"backlink_reset:{action_id}:{now.strftime('%Y%m%d%H%M%S')}",
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=scope_str,
                action="backlink_action.started_over",
                entity_type="backlink_action",
                entity_id=action_id,
                before={"status": prev_status},
                after={
                    "status": clean_target,
                    "regenerate_payload": regenerate_payload,
                    "clear_domain_session": clear_domain_session,
                    "site_type": payload_v2.site_type.value,
                },
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )

        enriched = (await self._enrich_actions([updated]))[0] if updated else await self.get_action(action_id)
        return {
            "action": enriched,
            "previous_status": prev_status,
            "target_status": clean_target,
            "cleared_domain_session": clear_domain_session,
            "job": job,
        }

    async def create_contact_form_from_prospect(
        self,
        prospect_id: int,
        *,
        actor_id: str = "dashboard:owner",
        actor_scope: str = "dashboard:write",
        correlation_id: str = "prospect-to-contact-form",
    ) -> dict[str, Any]:
        """Promote a prospect with an extracted contact_form_url into Funnel 2 (contact_form)."""
        async with self._uow_factory() as uow:
            prospect = await uow.prospects.get_by_id(prospect_id)
        if prospect is None:
            raise NotFoundError(f"Prospect #{prospect_id} not found")

        notes_raw = prospect.get("notes")
        contact_urls: list[str] = []
        if isinstance(notes_raw, str) and notes_raw.strip().startswith("{"):
            try:
                parsed = json.loads(notes_raw)
                raw_urls = parsed.get("contact_form_urls") or []
                contact_urls = [str(u).strip() for u in raw_urls if str(u).strip()]
            except ValueError:
                contact_urls = []

        form_url = contact_urls[0] if contact_urls else str(prospect["target_url"])
        kit = await self.get_brand_kit()
        tool_url = str(prospect.get("suggested_tool_url") or kit["site_url"])
        broken_url = prospect.get("broken_url")
        if broken_url:
            msg = (
                f"Hi {prospect['domain']} team,\n\n"
                f"While reading your page ({prospect['target_url']}), I noticed the link to "
                f"{broken_url} appears broken. We maintain a free replacement utility at "
                f"{tool_url} ({kit['tagline']}) if you'd like to update the reference.\n\n"
                f"Thanks,\n{kit['founder_name']}"
            )
        else:
            msg = (
                f"Hi {prospect['domain']} team,\n\n"
                f"We noticed your curated resource page ({prospect['target_url']}). "
                f"{kit['site_name']} ({tool_url}) offers free browser-based utilities with no "
                f"signup required and could be a helpful addition for your visitors.\n\n"
                f"Best,\n{kit['founder_name']}"
            )

        res = await self.create_manual_action(
            funnel=BacklinkFunnel.CONTACT_FORM.value,
            action_type=BacklinkActionType.BROWSER_FORM.value,
            target_url=form_url,
            prospect_id=prospect_id,
            status=BacklinkActionStatus.PENDING_APPROVAL.value,
            payload={
                "source_page_url": prospect["target_url"],
                "contact_form_url": form_url,
                "suggested_tool_url": tool_url,
                "broken_url": broken_url,
                "sender_name": kit["founder_name"],
                "sender_email": kit["support_email"],
                "message": msg,
            },
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )
        return res

    async def _resolve_tool_target(self, tool_slug: str | None, kit: dict[str, Any]) -> dict[str, str]:
        """Resolve an optional indexable catalog tool_slug into canonical www submission target metadata."""
        clean_slug = (tool_slug or "").strip().strip("/").lower()
        base_name = str(kit.get("site_name") or self._settings.site_name)
        base_url = _canonical_site_base_url(str(kit.get("site_url") or self._settings.site_base_url))
        fallback = {
            "tool_slug": "",
            "tool_name": base_name,
            "tool_url": base_url,
        }
        if not clean_slug or _is_bogus_slug(clean_slug):
            return fallback

        matched_title: str | None = None
        matched_url: str | None = None
        if hasattr(self._catalog, "has_slug"):
            found = self._catalog.has_slug(clean_slug)
            if isinstance(found, dict):
                if not bool(found.get("is_indexable", True)):
                    return fallback
                matched_title = str(found.get("title") or "").strip() or None
                matched_url = f"{base_url}/{clean_slug}"
            elif found is False:
                return fallback

        if matched_url is None and hasattr(self._catalog, "list_routes"):
            try:
                res = await self._catalog.list_routes(
                    q=clean_slug, is_indexable=True, limit=25, offset=0
                )
                for item in res.get("items") or []:
                    if (
                        str(item.get("slug") or "").strip("/").lower() == clean_slug
                        and bool(item.get("is_indexable", True))
                    ):
                        matched_title = str(item.get("title") or "").strip() or None
                        matched_url = f"{base_url}/{clean_slug}"
                        break
                if matched_url is None:
                    return fallback
            except Exception:
                pass

        if matched_url is None:
            return fallback

        title = matched_title or clean_slug.replace("-", " ").title()
        return {
            "tool_slug": clean_slug,
            "tool_name": f"{base_name} — {title}",
            "tool_url": matched_url,
        }

    async def _next_seed_context(self) -> tuple[str, str | None]:
        """Rotate seed topics and canonical indexable tool_slugs across boost context, catalog, and Brand Kit."""
        kit = await self.get_brand_kit()
        pool: list[tuple[str, str | None]] = []
        seen_entries: set[tuple[str, str | None]] = set()

        def _add_entry(topic: str, slug: str | None) -> None:
            t_clean = topic.strip()
            s_clean = slug.strip().strip("/").lower() if slug else None
            if not t_clean:
                return
            key = (t_clean.lower(), s_clean)
            if key in seen_entries:
                return
            seen_entries.add(key)
            pool.append((t_clean, s_clean))

        # 1) Shared context boosted/keyword opportunities
        async with self._uow_factory() as uow:
            raw_cursor = await uow.config.get_json("backlinks:seed_cursor")
            ctx_entries = await uow.agents.list_context_entries(
                categories=["link_target_boost", "keyword_opportunity"], limit=20
            )
            indexable_slugs_lookup: set[str] = set()
            if hasattr(self._catalog, "list_routes"):
                try:
                    cat_res = await self._catalog.list_routes(is_indexable=True, limit=500, offset=0)
                    catalog_items = [
                        it for it in (cat_res.get("items") or []) if bool(it.get("is_indexable", True))
                    ]
                except Exception:
                    catalog_items = []
            else:
                catalog_items = []

            for it in catalog_items:
                s = str(it.get("slug") or "").strip("/").lower()
                if s:
                    indexable_slugs_lookup.add(s)

            for ce in ctx_entries:
                try:
                    payload = json.loads(ce.get("payload_json") or "{}")
                except ValueError:
                    continue
                if not isinstance(payload, dict):
                    continue
                for page in payload.get("pages") or []:
                    if isinstance(page, dict) and page.get("page_url"):
                        slug_part = str(page["page_url"]).rstrip("/").rsplit("/", 1)[-1].lower()
                        if slug_part in indexable_slugs_lookup:
                            _add_entry(slug_part.replace("-", " "), slug_part)
                for kw in payload.get("keywords") or []:
                    if isinstance(kw, dict) and kw.get("keyword"):
                        _add_entry(str(kw["keyword"]), None)

            # 2) Live indexable catalog routes
            for it in catalog_items:
                s = str(it.get("slug") or "").strip("/").lower()
                title = str(it.get("title") or s.replace("-", " ").title()).strip()
                if s:
                    _add_entry(title, s)

            # 3) Brand kit categories (root canonical URL)
            for cat in kit.get("categories") or []:
                if isinstance(cat, str) and cat.strip():
                    _add_entry(cat.strip(), None)

            if not pool:
                pool.append(("online converter utilities", None))

            idx = int(raw_cursor) if isinstance(raw_cursor, (int, float)) else 0
            chosen = pool[idx % len(pool)]
            next_idx = (idx + 1) % len(pool)
            await uow.config.set_keys({"backlinks:seed_cursor": next_idx}, actor_id="system:seed_rotation")
            await uow.commit()
        return chosen

    async def _discover_urls(
        self,
        query: str,
        *,
        limit: int,
        discovery_source: str = "auto",
        seed_urls: list[str] | None = None,
        cfg: Any = None,
    ) -> list[dict[str, str]]:
        """Discover URLs using Google CSE SearchRouter (never scrapes Google SERPs in Chromium)."""
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        src = (discovery_source or "auto").strip().lower()

        if src in {"auto", "search"}:
            try:
                for sr in await self._search.search(query, limit=limit):
                    key = canonical_url_key(sr.url)
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    out.append(
                        {
                            "url": sr.url,
                            "title": sr.title or canonical_domain(sr.url),
                            "snippet": sr.snippet,
                            "provider": sr.provider,
                        }
                    )
                if not out and not self._search.configured_providers:
                    logger.warning("SEARCH_UNCONFIGURED", query=query)
            except ExternalRateLimitError as exc:
                logger.warning("SEARCH_QUOTA_EXHAUSTED", query=query, error=str(exc))
            except Exception as exc:
                logger.warning("backlink_search_provider_failed", query=query, error=str(exc))

        safe_seeds = [
            u for u in (seed_urls or []) if not canonical_domain(u).startswith("google.")
        ]
        need_browser = src == "browser_use" and bool(safe_seeds)
        browser_enabled = bool(getattr(cfg, "browser_use_enabled", self._settings.browser_use_enabled))
        if (
            need_browser
            and browser_enabled
            and self._browser_use.is_available()
            and self._browser_use.has_llm_credentials()
        ):
            b_res = await self._browser_use.discover_with_browser(
                queries=[],
                seed_urls=safe_seeds,
                limit=limit,
                enabled=browser_enabled,
                headless=bool(getattr(cfg, "browser_use_headless", self._settings.browser_use_headless)),
            )
            for item in b_res.get("discovered") or []:
                u = str(item.get("url") or "").strip()
                key = canonical_url_key(u)
                if not u or not key or key in seen:
                    continue
                seen.add(key)
                out.append(
                    {
                        "url": u,
                        "title": str(item.get("title") or canonical_domain(u)),
                        "snippet": str(item.get("snippet") or ""),
                        "provider": "browser_use",
                    }
                )
        return out[:limit]

    async def discover_funnel(
        self,
        *,
        funnel: str,
        seed_topic: str = "online converter utilities",
        limit: int = 8,
        tool_slug: str | None = None,
        discovery_source: str = "auto",
        actor_id: str = "worker:backlinks",
        actor_scope: str = "worker",
        correlation_id: str = "backlink-discover",
    ) -> dict[str, Any]:
        """Run web-search & free browser-use discovery across all 11 backlink funnels."""
        try:
            fn = BacklinkFunnel(funnel)
        except ValueError as exc:
            raise ValidationError(f"Unknown backlink funnel '{funnel}'") from exc

        meta = next((m for m in FUNNEL_CATALOG if m["funnel"] == fn.value), None)
        phase_num = int(meta["phase"]) if meta else 1
        cfg = await self._config_service.get_runtime_config()
        kit = await self.get_brand_kit()
        tool_meta = await self._resolve_tool_target(tool_slug, kit)
        topic = seed_topic.strip() or "online converter utilities"
        bound_limit = max(1, min(25, limit))
        site_dom = canonical_domain(self._settings.site_domain)

        target_site_name = tool_meta["tool_name"]
        target_site_url = tool_meta["tool_url"]
        tool_slug_val = tool_meta["tool_slug"]

        candidates: list[dict[str, Any]] = []
        if fn == BacklinkFunnel.BRAND_PROFILE:
            for seed in _CURATED_PROFILE_SEEDS:
                candidates.append(
                    {
                        "target_url": seed["url"],
                        "action_type": BacklinkActionType.PROFILE_CREATE.value,
                        "payload": {
                            "platform_name": seed["name"],
                            "site_name": kit["site_name"],
                            "site_url": kit["site_url"],
                            "handle": kit["handle"],
                            "tagline": kit["tagline"],
                            "short_description": kit["short_description"],
                            "long_description": kit["long_description"],
                            "founder_name": kit["founder_name"],
                            "founder_bio": kit["founder_bio"],
                            "support_email": kit["support_email"],
                            "pricing_model": kit["pricing_model"],
                            "location": kit["location"],
                            "categories": kit["categories"],
                            "github_url": kit["github_url"],
                            "twitter_url": kit["twitter_url"],
                            "linkedin_url": kit["linkedin_url"],
                        },
                    }
                )
            query = (
                f'("create profile" OR "claim your profile" OR "submit company" OR "add product") '
                f'"{topic}" -site:{site_dom}'
            )
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                candidates.append(
                    {
                        "target_url": sr["url"],
                        "action_type": BacklinkActionType.PROFILE_CREATE.value,
                        "payload": {
                            "platform_name": sr["title"],
                            "site_name": kit["site_name"],
                            "site_url": kit["site_url"],
                            "handle": kit["handle"],
                            "tagline": kit["tagline"],
                            "short_description": kit["short_description"],
                            "long_description": kit["long_description"],
                            "founder_name": kit["founder_name"],
                            "founder_bio": kit["founder_bio"],
                            "support_email": kit["support_email"],
                            "categories": kit["categories"],
                            "github_url": kit["github_url"],
                            "search_snippet": sr["snippet"],
                            "discovery_provider": sr["provider"],
                        },
                    }
                )

        elif fn == BacklinkFunnel.DIRECTORY_LAUNCHPAD:
            for seed in _CURATED_DIRECTORY_SEEDS:
                candidates.append(
                    {
                        "target_url": seed["url"],
                        "action_type": BacklinkActionType.DIRECTORY_SUBMIT.value,
                        "payload": {
                            "directory_name": seed["name"],
                            "site_name": target_site_name,
                            "site_url": target_site_url,
                            "tool_slug": tool_slug_val or None,
                            "tool_name": target_site_name,
                            "tool_url": target_site_url,
                            "tagline": kit["tagline"],
                            "short_description": kit["short_description"],
                            "long_description": kit["long_description"],
                            "categories": kit["categories"],
                            "support_email": kit["support_email"],
                            "founder_name": kit["founder_name"],
                            "github_url": kit["github_url"],
                        },
                    }
                )
            query = f'("submit tool" OR "add tool" OR "submit startup" OR "submit website") "{topic}" -site:{site_dom}'
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                candidates.append(
                    {
                        "target_url": sr["url"],
                        "action_type": BacklinkActionType.DIRECTORY_SUBMIT.value,
                        "payload": {
                            "directory_name": sr["title"],
                            "site_name": target_site_name,
                            "site_url": target_site_url,
                            "tool_slug": tool_slug_val or None,
                            "tool_name": target_site_name,
                            "tool_url": target_site_url,
                            "tagline": kit["tagline"],
                            "short_description": kit["short_description"],
                            "long_description": kit["long_description"],
                            "categories": kit["categories"],
                            "support_email": kit["support_email"],
                            "founder_name": kit["founder_name"],
                            "search_snippet": sr["snippet"],
                            "discovery_provider": sr["provider"],
                        },
                    }
                )

        elif fn == BacklinkFunnel.CONTACT_FORM:
            query = (
                f'(intitle:resources OR inurl:resources OR "useful links" OR "suggest a resource") '
                f'"{topic}" -site:{site_dom}'
            )
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                try:
                    if self._politeness is not None:
                        await self._politeness.acquire(sr["url"])
                    resp = await self._http.get(sr["url"])
                    if resp.status_code >= 400:
                        continue
                except Exception:
                    continue
                parsed_contacts = extract_contacts_from_html(
                    resp.text, page_url=resp.url, source_label="target"
                )[0]
                form_urls = list(parsed_contacts.get("contact_links") or [])
                if not form_urls:
                    continue
                ctx_info = extract_context_snippets_from_html(resp.text, resp.url)
                if tool_slug_val:
                    tool_url = target_site_url
                else:
                    matches = await self._catalog.search(
                        anchor_text=topic,
                        page_section=str(ctx_info.get("lead_section") or ""),
                        broken_url=None,
                        page_title=ctx_info.get("page_title"),
                        context_text=str(ctx_info.get("lead_paragraph") or ""),
                        limit=1,
                    )
                    tool_url = matches[0].url if matches else kit["site_url"]
                form_target = form_urls[0]
                candidates.append(
                    {
                        "target_url": form_target,
                        "action_type": BacklinkActionType.BROWSER_FORM.value,
                        "payload": {
                            "source_page_url": resp.url,
                            "page_title": ctx_info.get("page_title"),
                            "contact_form_url": form_target,
                            "suggested_tool_url": tool_url,
                            "sender_name": kit["founder_name"],
                            "sender_email": kit["support_email"],
                            "message": (
                                f"Hi {canonical_domain(resp.url)} team,\n\n"
                                f"Your resource page ({resp.url}) is great. "
                                f"{kit['site_name']} ({tool_url}) offers free browser-based "
                                f"{topic} with zero signup and may be useful to your readers.\n\n"
                                f"Best,\n{kit['founder_name']}"
                            ),
                        },
                    }
                )

        elif fn == BacklinkFunnel.GITHUB_AWESOME:
            query = f'site:github.com "awesome-" "{topic}"'
            seen_slugs: set[str] = set()
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                slug = _extract_github_slug(sr["url"])
                if not slug or slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                repo_url = f"https://github.com/{slug}"
                repo_meta: dict[str, Any] = {}
                if self._github.is_configured:
                    try:
                        repo_meta = await self._github.inspect_external_repo(slug)
                    except Exception as exc:
                        logger.warning("github_awesome_inspect_failed", repo=slug, error=str(exc))

                entry_md = f"- [{target_site_name}]({target_site_url}) - {kit['tagline']}"
                candidates.append(
                    {
                        "target_url": repo_url,
                        "action_type": BacklinkActionType.GITHUB_PR.value,
                        "payload": {
                            "repo_slug": slug,
                            "file_path": "README.md",
                            "branch_name": f"add-{canonical_domain(kit['site_url']).replace('.', '-')}",
                            "entry_markdown": entry_md,
                            "pr_title": f"Add {target_site_name} to list",
                            "pr_body": (
                                f"Adds [{target_site_name}]({target_site_url}) — {kit['short_description']}"
                            ),
                            "draft": True,
                            "contributing_excerpt": repo_meta.get("contributing_excerpt"),
                            "readme_excerpt": repo_meta.get("target_file_excerpt"),
                            "stars": repo_meta.get("stars"),
                            "default_branch": repo_meta.get("default_branch"),
                            "archived": bool(repo_meta.get("archived", False)),
                            "disabled": bool(repo_meta.get("disabled", False)),
                            "allow_forking": repo_meta.get("allow_forking", True),
                        },
                    }
                )

        elif fn == BacklinkFunnel.LISTICLE_ROUNDUP:
            query = f'("best free" OR "top 10" OR "alternatives to") "{topic}" -site:{site_dom}'
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                try:
                    if self._politeness is not None:
                        await self._politeness.acquire(sr["url"])
                    resp = await self._http.get(sr["url"])
                    if resp.status_code >= 400:
                        continue
                except Exception:
                    continue
                backlink_check = await self._lychee.verify_domain_backlinks(
                    resp.text, base_url=resp.url, target_domain=self._settings.site_domain
                )
                if backlink_check["status"] != "missing":
                    continue
                parsed_contacts = extract_contacts_from_html(
                    resp.text, page_url=resp.url, source_label="target"
                )[0]
                ctx_info = extract_context_snippets_from_html(resp.text, resp.url)
                form_urls = list(parsed_contacts.get("contact_links") or [])
                emails = list(parsed_contacts.get("contacts") or [])
                action_type = (
                    BacklinkActionType.EMAIL_OUTREACH.value
                    if emails
                    else BacklinkActionType.BROWSER_FORM.value
                )
                target = resp.url if emails or not form_urls else form_urls[0]
                candidates.append(
                    {
                        "target_url": target,
                        "action_type": action_type,
                        "payload": {
                            "article_url": resp.url,
                            "article_title": ctx_info.get("page_title") or sr["title"],
                            "contact_email": emails[0]["email"] if emails else None,
                            "contact_form_url": form_urls[0] if form_urls else None,
                            "site_name": target_site_name,
                            "site_url": target_site_url,
                            "pitch": (
                                f"Hi there,\n\nI saw your roundup '{ctx_info.get('page_title') or sr['title']}' "
                                f"({resp.url}). Since your readers compare free {topic} tools, would you consider "
                                f"including {target_site_name} ({target_site_url}) — {kit['tagline']}?\n\n"
                                f"Best,\n{kit['founder_name']}"
                            ),
                        },
                    }
                )

        elif fn == BacklinkFunnel.EMBED_WIDGET:
            embed_html = (
                f'<a href="{target_site_url}" rel="nofollow noopener" '
                f'title="{target_site_name}">Powered by {target_site_name}</a>'
            )
            query = f'("useful tools" OR "free calculators" OR "embed widget") "{topic}" -site:{site_dom}'
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                candidates.append(
                    {
                        "target_url": sr["url"],
                        "action_type": BacklinkActionType.WIDGET_EMBED.value,
                        "payload": {
                            "partner_title": sr["title"],
                            "site_name": target_site_name,
                            "site_url": target_site_url,
                            "embed_html": embed_html,
                            "pitch": (
                                f"Hi there,\n\nWe built a lightweight, zero-tracking {topic} widget you can "
                                f"embed freely on {sr['url']}:\n{embed_html}\n\nBest,\n{kit['founder_name']}"
                            ),
                        },
                    }
                )

        elif fn == BacklinkFunnel.DIGITAL_PR:
            for seed in _CURATED_DIGITAL_PR_SEEDS:
                candidates.append(
                    {
                        "target_url": seed["url"],
                        "action_type": BacklinkActionType.BROWSER_FORM.value,
                        "payload": {
                            "portal_name": seed["name"],
                            "site_name": kit["site_name"],
                            "site_url": kit["site_url"],
                            "founder_name": kit["founder_name"],
                            "founder_bio": kit["founder_bio"],
                            "support_email": kit["support_email"],
                            "pitch": (
                                f"Expert source on browser utilities, data conversion accuracy, and web performance: "
                                f"{kit['founder_name']} ({kit['site_url']}). {kit['founder_bio']}"
                            ),
                        },
                    }
                )
            query = f'("journalist request" OR "expert quote" OR "haro" OR "contribute") "{topic}" -site:{site_dom}'
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                candidates.append(
                    {
                        "target_url": sr["url"],
                        "action_type": BacklinkActionType.BROWSER_FORM.value,
                        "payload": {
                            "portal_name": sr["title"],
                            "site_name": kit["site_name"],
                            "site_url": kit["site_url"],
                            "founder_name": kit["founder_name"],
                            "support_email": kit["support_email"],
                            "pitch": (
                                f"Hi editorial team,\n\n{kit['founder_name']} ({kit['site_url']}) can contribute "
                                f"benchmarks and insights on {topic}.\n\n{kit['founder_bio']}"
                            ),
                        },
                    }
                )

        elif fn == BacklinkFunnel.SYNDICATION_RECLAIM:
            syndication_targets = (
                {"name": "Dev.to Canonical Article", "url": "https://dev.to/new"},
                {"name": "Hashnode Canonical Draft", "url": "https://hashnode.com/draft"},
                {"name": "Medium Story Import", "url": "https://medium.com/p/import"},
            )
            async with self._uow_factory() as uow:
                opps, _ = await uow.analytics.list_page_opportunities(min_impressions=0, limit=3)
            gsc_url = str(opps[0]["page_url"]) if opps else target_site_url
            for synd in syndication_targets:
                candidates.append(
                    {
                        "target_url": synd["url"],
                        "action_type": BacklinkActionType.API_SYNDICATE.value,
                        "payload": {
                            "platform_name": synd["name"],
                            "canonical_url": gsc_url,
                            "gsc_indexed_days": 7,
                            "title": f"How {target_site_name} Handles {topic.title()} Client-Side",
                            "site_url": target_site_url,
                        },
                    }
                )
            query = f'"{kit["site_name"]}" -site:{site_dom}'
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                candidates.append(
                    {
                        "target_url": sr["url"],
                        "action_type": BacklinkActionType.BROWSER_FORM.value,
                        "payload": {
                            "mention_title": sr["title"],
                            "canonical_url": target_site_url,
                            "gsc_indexed_days": 7,
                            "pitch": f"Thanks for mentioning {kit['site_name']}! Could you link {kit['site_url']}?",
                        },
                    }
                )

        elif fn == BacklinkFunnel.DEV_MARKETPLACE:
            for seed in _CURATED_DEV_MARKETPLACE_SEEDS:
                candidates.append(
                    {
                        "target_url": seed["url"],
                        "action_type": BacklinkActionType.PROFILE_CREATE.value,
                        "payload": {
                            "registry_name": seed["name"],
                            "site_name": target_site_name,
                            "site_url": target_site_url,
                            "tagline": kit["tagline"],
                            "short_description": kit["short_description"],
                            "github_url": kit["github_url"],
                            "support_email": kit["support_email"],
                        },
                    }
                )

        elif fn == BacklinkFunnel.WIKI_CITATION:
            query = f'site:wikipedia.org "dead link" "{topic}"'
            for sr in await self._discover_urls(
                query,
                limit=bound_limit,
                discovery_source=discovery_source,
                cfg=cfg,
            ):
                candidates.append(
                    {
                        "target_url": sr["url"],
                        "action_type": BacklinkActionType.HUMAN_CHECKLIST.value,
                        "payload": {
                            "article_title": sr["title"],
                            "reference_url": target_site_url,
                            "checklist": [
                                "Verify neutral, factual encyclopedic sourcing guidelines (WP:RS / WP:EL)",
                                "Confirm dead reference cannot be resolved via Wayback Machine",
                                "Add neutral citation on Talk page first if conflict-of-interest applies",
                            ],
                        },
                    }
                )

        elif fn == BacklinkFunnel.DATASET_MAGNET:
            for seed in _CURATED_DATASET_SEEDS:
                candidates.append(
                    {
                        "target_url": seed["url"],
                        "action_type": BacklinkActionType.DATASET_PUBLISH.value,
                        "payload": {
                            "repository_name": seed["name"],
                            "dataset_title": f"{kit['site_name']} Open {topic.title()} Precision Benchmark Dataset",
                            "site_url": target_site_url,
                            "github_url": kit["github_url"],
                            "license": "CC-BY-4.0",
                            "description": kit["short_description"],
                        },
                    }
                )

        async with self._uow_factory() as uow:
            existing_keys = await uow.backlinks.list_canonical_keys_for_funnel(fn.value)
            blocked_rows, _ = await uow.target_domains.list_filtered(
                auth_state=SiteAuthState.BLOCKED.value,
                include_blocked=True,
                limit=500,
            )
            blocked_domains = {str(d.get("domain") or "").lower() for d in blocked_rows}

        filtered_curated: list[dict[str, Any]] = []
        filtered_search: list[dict[str, Any]] = []
        seen_batch_keys: set[str] = set()
        for cand in candidates:
            raw_u = str(cand.get("target_url") or "")
            dom = canonical_domain(raw_u)
            if not dom or dom in blocked_domains:
                continue
            cand_key = canonical_url_key(clean_url(raw_u))
            if tool_slug_val:
                cand_key = f"{cand_key}#tool={tool_slug_val}"[:510]
            if cand_key in existing_keys or cand_key in seen_batch_keys:
                continue
            seen_batch_keys.add(cand_key)
            prov = str((cand.get("payload") or {}).get("discovery_provider") or "")
            if prov:
                filtered_search.append(cand)
            else:
                filtered_curated.append(cand)

        # Interleave live search hits and unsubmitted curated seeds so neither starves
        ordered_candidates: list[dict[str, Any]] = []
        max_len = max(len(filtered_search), len(filtered_curated))
        for i in range(max_len):
            if i < len(filtered_search):
                ordered_candidates.append(filtered_search[i])
            if i < len(filtered_curated):
                ordered_candidates.append(filtered_curated[i])

        created_actions: list[dict[str, Any]] = []
        created_count = 0
        dedup_count = max(0, len(candidates) - len(ordered_candidates))
        for cand in ordered_candidates:
            if created_count >= bound_limit:
                break
            try:
                res = await self.create_manual_action(
                    funnel=fn.value,
                    action_type=str(cand["action_type"]),
                    target_url=str(cand["target_url"]),
                    payload=dict(cand.get("payload") or {}),
                    tool_slug=tool_slug_val or None,
                    status=BacklinkActionStatus.DISCOVERED.value,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    correlation_id=correlation_id,
                )
                created_actions.append(res["action"])
                if res["created"]:
                    created_count += 1
                else:
                    dedup_count += 1
            except Exception as exc:
                logger.warning(
                    "backlink_candidate_skipped",
                    funnel=fn.value,
                    url=cand.get("target_url"),
                    error=str(exc),
                )

        return {
            "funnel": fn.value,
            "phase": phase_num,
            "implemented": True,
            "query": seed_topic,
            "tool_slug": tool_slug_val or None,
            "discovery_source": discovery_source,
            "created": created_count,
            "deduplicated": dedup_count,
            "actions": created_actions,
        }

    async def _build_policy_context(
        self,
        *,
        action: dict[str, Any],
        actor_id: str,
        actor_scopes: set[str],
        is_preview: bool = False,
        is_auto_cycle: bool = False,
    ) -> PolicyContext:
        day_pt = current_pacific_date_str()
        payload = dict(action.get("payload") or {})
        domain = canonical_domain(str(action["target_domain"])) or str(action["target_domain"])
        now_naive = utcnow().replace(tzinfo=None)
        has_active_session = False
        domain_auth_state = SiteAuthState.UNCLASSIFIED.value
        domain_auto_run_supported = False
        async with self._uow_factory() as uow:
            suppressed = await uow.suppression.find_matching_values(domain)
            browser_used = await uow.config.get_counter(f"browser_use_quota:{day_pt}")
            dir_used_today = await uow.backlinks.count_submitted_since(
                since=utcnow() - timedelta(hours=24),
                funnels=(
                    BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                    BacklinkFunnel.BRAND_PROFILE.value,
                ),
            )
            domain_sub_90d = await uow.backlinks.count_domain_submitted_since(
                domain, since=utcnow() - timedelta(days=90)
            )
            vel_phase_raw = await uow.config.get_json("backlink_velocity_phase")
            vel_phase = str(vel_phase_raw or "week_1").strip().lower()
            td = await uow.target_domains.get_by_domain(domain)
            sess = await uow.backlink_sessions.get_latest_for_domain(domain)

            session_expired = False
            if sess is not None:
                exp = sess.get("expires_at")
                session_expired = bool(exp is not None and exp.replace(tzinfo=None) <= now_naive)
                if bool(sess.get("logged_in_confirmed")) and not session_expired:
                    has_active_session = True

            if td is not None:
                domain_auth_state = str(td.get("auth_state") or SiteAuthState.UNCLASSIFIED.value)
                domain_auto_run_supported = bool(td.get("auto_run_supported", False))
                # Lazily downgrade logged_in -> login_required if stored session expired or lost confirmation
                if (
                    domain_auth_state == SiteAuthState.LOGGED_IN.value
                    and sess is not None
                    and (session_expired or not has_active_session)
                ):
                    await uow.target_domains.update_fields(
                        int(td["id"]),
                        auth_state=SiteAuthState.LOGIN_REQUIRED.value,
                        auto_run_supported=False,
                        auth_checked_at=now_naive,
                    )
                    domain_auth_state = SiteAuthState.LOGIN_REQUIRED.value
                    domain_auto_run_supported = False

            if suppressed or (td is not None and td.get("status") == "suppressed"):
                domain_auth_state = SiteAuthState.BLOCKED.value
                domain_auto_run_supported = False

        embed_html = str(payload.get("embed_html") or "")
        pitch_parts = [
            str(payload.get(k) or "")
            for k in (
                "title",
                "headline",
                "subject",
                "pitch",
                "description",
                "body_markdown",
                "body_html",
                "body_text",
            )
        ]
        pitch_text = "\n".join(part for part in pitch_parts if part.strip())
        cfg_rt = await self._config_service.get_runtime_config()
        phase_caps = {
            "week_1": min(4, cfg_rt.backlink_daily_directory_cap),
            "week_2": min(6, cfg_rt.backlink_daily_directory_cap),
            "week_3_plus": cfg_rt.backlink_daily_directory_cap,
        }
        vel_daily_cap = phase_caps.get(vel_phase, cfg_rt.backlink_daily_directory_cap)
        return PolicyContext(
            actor_id=actor_id,
            actor_scopes=actor_scopes,
            target_domain=str(action["target_domain"]),
            suppressed_values=suppressed,
            backlink_funnel=str(action["funnel"]),
            backlink_action_type=str(action["action_type"]),
            backlink_action_status=str(action["status"]),
            backlink_requires_reciprocal=bool(payload.get("requires_reciprocal_link", False)),
            backlink_embed_has_nofollow=(
                "nofollow" in embed_html.lower()
                if action["funnel"] == BacklinkFunnel.EMBED_WIDGET.value and embed_html
                else True
            ),
            backlink_gsc_indexed_days=payload.get("gsc_indexed_days"),
            backlink_is_draft_pr=bool(payload.get("draft", True)),
            backlink_browser_used_today=browser_used,
            backlink_directory_used_today=dir_used_today,
            backlink_pitch_text=pitch_text,
            domain_auth_state=domain_auth_state,
            domain_auto_run_supported=domain_auto_run_supported,
            has_active_browser_session=has_active_session,
            backlink_is_preview=is_preview,
            backlink_is_auto_cycle=is_auto_cycle,
            backlink_approved_by=str(action.get("approved_by") or "") or None,
            backlink_target_url=str(action.get("target_url") or ""),
            backlink_funnel_check_status=action.get("funnel_check_status"),
            domain_backlinks_submitted_90d=domain_sub_90d,
            backlink_velocity_daily_cap=vel_daily_cap,
            now_local_hour=None,
        )

    @staticmethod
    def _is_suspected_ip_block(res: BrowserActionResult) -> bool:
        hay = f"{res.error or ''} {res.summary or ''} {res.human_reason or ''}".lower()
        return any(tok in hay for tok in _IP_BLOCK_PATTERNS)

    async def _sync_domain_auth_after_browser_outcome(
        self,
        *,
        domain: str,
        res: BrowserActionResult,
    ) -> None:
        clean_dom = canonical_domain(domain)
        if not clean_dom:
            return
        reason_str = str(res.human_reason or "").strip().lower()
        if not (res.needs_human_action and reason_str in _LOGIN_WALL_REASONS):
            return
        now_naive = utcnow()
        async with self._uow_factory() as uow:
            td = await uow.target_domains.get_by_domain(clean_dom)
            if td is not None and td.get("auth_state") != SiteAuthState.BLOCKED.value:
                await uow.target_domains.update_fields(
                    int(td["id"]),
                    auth_state=SiteAuthState.LOGIN_REQUIRED.value,
                    auto_run_supported=False,
                    auth_checked_at=now_naive,
                )

    @staticmethod
    def _build_browser_form_data(payload: dict[str, Any], kit: dict[str, Any]) -> dict[str, Any]:
        if payload.get("schema_version") == 2:
            asset = dict(payload.get("target_asset") or {})
            content = dict(payload.get("content") or {})
            auth = dict(payload.get("auth_plan") or {})
            ident = dict(auth.get("account_identity") or {})
            return {
                "schema_version": 2,
                "site_type": payload.get("site_type"),
                "site_name": asset.get("brand_name") or kit.get("site_name"),
                "site_url": asset.get("target_url") or kit.get("site_url"),
                "brand_name": asset.get("brand_name") or kit.get("site_name"),
                "target_url": asset.get("target_url") or kit.get("site_url"),
                "tool_slug": asset.get("tool_slug"),
                "anchor_text": asset.get("anchor_text") or kit.get("site_name"),
                "support_email": ident.get("email")
                or asset.get("support_email")
                or kit.get("support_email"),
                "google_sso_email": auth.get("google_sso_email") or ident.get("email"),
                "handle": ident.get("preferred_username") or kit.get("handle"),
                "founder_name": ident.get("full_name") or kit.get("founder_name"),
                "tagline": content.get("tagline") or kit.get("tagline"),
                "short_description": content.get("short_bio") or kit.get("short_description"),
                "long_description": content.get("long_description") or kit.get("long_description"),
                "categories": content.get("categories") or kit.get("categories"),
                "tags": content.get("tags") or [],
                "short_pitch": content.get("short_pitch"),
                "post_content": content.get("post_content"),
                "github_url": asset.get("github_url") or kit.get("github_url"),
                "platform_name": payload.get("platform_name"),
            }
        return {
            **kit,
            **payload,
            "site_name": payload.get("tool_name") or payload.get("site_name") or kit.get("site_name"),
            "site_url": payload.get("tool_url") or payload.get("site_url") or kit.get("site_url"),
        }

    @staticmethod
    def _normalize_credential_auth_method(
        raw_method: str | None,
        *,
        has_password: bool,
    ) -> str:
        norm = (raw_method or "").strip().lower()
        if norm in {"google_sso", "oauth"}:
            return CredentialAuthMethod.OAUTH.value
        if norm in {"password", "email_password_login"}:
            return CredentialAuthMethod.PASSWORD.value
        if norm in {"magic_link"}:
            return CredentialAuthMethod.MAGIC_LINK.value
        if norm in {"email_otp", "email_otp_or_magic_link", "otp_verified"}:
            return CredentialAuthMethod.EMAIL_OTP.value
        return CredentialAuthMethod.PASSWORD.value if has_password else CredentialAuthMethod.EMAIL_OTP.value

    async def _commit_browser_outcome(
        self,
        action: dict[str, Any],
        payload_v2: ActionPayloadV2 | dict[str, Any],
        res: BrowserActionResult,
        *,
        auth_events: list[dict[str, Any]] | None = None,
        otp_polls: int = 0,
        capture_info: dict[str, Any] | None = None,
        dry_run: bool = False,
        actor_id: str = "worker:backlinks",
        actor_scope: str = "worker",
        correlation_id: str = "backlink-commit",
    ) -> dict[str, Any]:
        """Atomically persist BacklinkAction, browser session, Vault credentials, TargetDomain & link_verify jobs."""
        action_id = int(action["id"])
        clean_dom = canonical_domain(str(action.get("target_domain") or action.get("target_url") or ""))
        now = utcnow()
        v2 = (
            payload_v2
            if isinstance(payload_v2, ActionPayloadV2)
            else ActionPayloadV2.model_validate(payload_v2)
        )
        cap = dict(capture_info or {})
        events_list = list(auth_events or res.auth_events or [])
        milestones = list(res.milestones or [])
        stages_seen = {
            str(m.get("stage") or "").strip().lower()
            for m in milestones
            if isinstance(m, dict) and m.get("stage")
        }
        last_stage = (
            str(milestones[-1].get("stage") or "").strip().lower()
            if milestones and isinstance(milestones[-1], dict)
            else (v2.last_stage or "")
        )
        if res.rescued_from_checkpoint and not stages_seen and res.submitted:
            stages_seen.add("completed")

        resolved_result_url = res.result_url or res.extracted_url or res.profile_url
        resolved_profile_url = res.profile_url or (
            resolved_result_url
            if v2.site_type
            in {
                SiteType.PROFILE_BACKLINK,
                SiteType.PROFILE_CREATION,
                SiteType.PACKAGE_REGISTRY,
            }
            else None
        )
        is_completed = (not dry_run) and (
            bool(res.submitted)
            or (
                bool(res.rescued_from_checkpoint)
                and bool(resolved_result_url)
                and bool(stages_seen & {"completed", "profile_saved"})
            )
        )
        has_auth_milestone = bool(
            stages_seen & {"logged_in", "account_registered", "otp_verified", "profile_saved", "completed"}
        )
        reason_str = str(res.human_reason or "").strip().lower()
        auth_confirmed = (is_completed or has_auth_milestone) and reason_str != "google_sso_login_required"

        if not is_completed and (
            is_transient_llm_error(res.error) or is_transient_llm_error(res.human_reason)
        ):
            raise LlmUnavailableError(
                res.error or res.human_reason or "Browser LLM endpoint unreachable",
                next_eligible_at=utcnow() + timedelta(minutes=30),
            )

        if res.requires_reciprocal_link:
            new_status = BacklinkActionStatus.REJECTED.value
            reason_val: str | None = "reciprocal_link_required"
        elif is_completed:
            new_status = BacklinkActionStatus.SUBMITTED.value
            reason_val = None
        elif res.needs_human_action:
            new_status = BacklinkActionStatus.NEEDS_HUMAN_ACTION.value
            reason_val = (res.human_reason or "manual_verification")[:80]
        elif dry_run:
            new_status = str(action["status"])
            reason_val = res.human_reason
        else:
            new_status = BacklinkActionStatus.FAILED.value
            reason_val = res.error[:80] if res.error else "execution_incomplete"

        if not is_completed and (
            is_transient_llm_error(res.error) or is_transient_llm_error(res.human_reason)
        ):
            raise LlmUnavailableError(
                res.error or res.human_reason or "Browser LLM endpoint unreachable",
                next_eligible_at=utcnow() + timedelta(minutes=30),
            )

        if res.requires_reciprocal_link:
            v2.requires_reciprocal_link = True
        if self._is_suspected_ip_block(res):
            v2.ip_block_suspected = True
        if res.rescued_from_checkpoint:
            v2.rescued_from_timeout = True
        if milestones:
            existing_ms = list(v2.milestones or [])
            seen_ts = {(m.get("ts"), m.get("stage")) for m in existing_ms if isinstance(m, dict)}
            for m in milestones:
                if isinstance(m, dict) and (m.get("ts"), m.get("stage")) not in seen_ts:
                    existing_ms.append(m)
            v2.milestones = existing_ms[-50:]
        if last_stage:
            v2.last_stage = last_stage
        eff_auth_raw = res.auth_method_used or cap.get("raw_auth_method") or cap.get("auth_method")
        if eff_auth_raw:
            v2.auth_method_used = str(eff_auth_raw)
        eff_username = res.username_used or cap.get("username") or v2.auth_plan.account_identity.preferred_username
        if eff_username:
            v2.username_used = str(eff_username)
        if resolved_profile_url:
            v2.profile_url = resolved_profile_url

        login_email = (
            str(
                cap.get("login_email")
                or v2.auth_plan.account_identity.email
                or v2.target_asset.support_email
                or self._settings.owner_email
                or ""
            )
            .strip()
            .lower()
        )
        password_val = str(cap.get("password") or "") or None
        cred_auth_method = self._normalize_credential_auth_method(
            str(eff_auth_raw or "") or None,
            has_password=bool(password_val),
        )
        acct_id = cap.get("workspace_account_id")

        state_enc: str | None = None
        creds_enc: str | None = None
        pw_enc: bytes | None = None
        if self._vault is not None:
            if res.storage_state_json and res.storage_state_json.strip():
                state_enc = self._vault.encrypt_json({"storage_state": res.storage_state_json}).decode("ascii")
            if password_val:
                creds_enc = self._vault.encrypt_json(
                    {"username": eff_username or login_email, "password": password_val}
                ).decode("ascii")
                pw_enc = self._vault.encrypt_json({"value": password_val})

        updated_action: dict[str, Any] | None = None
        async with self._uow_factory() as uow:
            final_result_url = action.get("result_url")
            if not dry_run:
                if new_status == BacklinkActionStatus.SUBMITTED.value:
                    final_result_url = resolved_result_url or action.get("result_url") or action["target_url"]
                elif resolved_result_url:
                    final_result_url = resolved_result_url

            updated_action = await uow.backlinks.update_fields(
                action_id,
                status=new_status,
                payload_json=json.dumps(v2.model_dump(mode="json")),
                screenshot_path=res.screenshot_path or action.get("screenshot_path"),
                judgement_json=json.dumps(res.judgement) if res.judgement else action.get("judgement_json"),
                result_url=final_result_url,
                needs_human_reason=reason_val,
                last_paused_url=(
                    res.last_paused_url or action.get("last_paused_url")
                    if new_status
                    in {
                        BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                        BacklinkActionStatus.FAILED.value,
                    }
                    else None
                ),
                otp_attempts_used=int(action.get("otp_attempts_used") or 0) + otp_polls,
                retry_count=int(action.get("retry_count") or 0) + res.retry_count,
                submitted_at=(
                    now
                    if new_status == BacklinkActionStatus.SUBMITTED.value
                    else action.get("submitted_at")
                ),
                steps_taken=int(action.get("steps_taken") or 0) + res.steps_taken,
                cost_usd=round(float(action.get("cost_usd") or 0.0) + res.cost_usd, 6),
            )
            for ev in events_list:
                await uow.backlinks.append_log(action_id, ev)
            await uow.backlinks.append_log(
                action_id,
                {
                    "event": "browser_preview" if dry_run else "browser_execute",
                    "status": new_status,
                    "needs_human_reason": reason_val,
                    "detected_fields": res.detected_fields,
                    "extracted_url": resolved_result_url,
                    "profile_url": resolved_profile_url,
                    "auth_method_used": v2.auth_method_used,
                    "username_used": v2.username_used,
                    "rescued_from_checkpoint": res.rescued_from_checkpoint,
                    "milestones": milestones,
                    "summary": res.summary,
                    "error": res.error,
                },
            )

            if clean_dom and auth_confirmed:
                if v2.db_commit_plan.mark_domain_logged_in:
                    await uow.backlink_sessions.upsert_session(
                        target_domain=clean_dom,
                        workspace_account_id=acct_id,
                        storage_state_enc=state_enc,
                        portal_username=eff_username or login_email or None,
                        portal_creds_enc=creds_enc,
                        platform_name=v2.platform_name,
                        profile_url=resolved_profile_url,
                        logged_in_confirmed=True,
                        profile_synced_at=now if (is_completed or resolved_profile_url) else None,
                        expires_at=now + timedelta(hours=max(1, self._settings.browser_use_session_ttl_hours)),
                        last_used_at=now,
                    )
                    td = await ensure_target_domain_in_uow(
                        uow,
                        clean_dom,
                        funnel=str(action["funnel"]),
                        display_name=v2.platform_name,
                    )
                    if td is not None and td.get("auth_state") != SiteAuthState.BLOCKED.value:
                        td_updates: dict[str, Any] = {
                            "auth_state": SiteAuthState.LOGGED_IN.value,
                            "auto_run_supported": True,
                            "auth_checked_at": now,
                            "last_activity_at": now,
                        }
                        if is_completed and td.get("status") in {
                            TargetDomainStatus.DISCOVERED.value,
                            TargetDomainStatus.ACTIVE.value,
                        }:
                            td_updates["status"] = TargetDomainStatus.ENGAGED.value
                        await uow.target_domains.update_fields(int(td["id"]), **td_updates)
                if v2.db_commit_plan.save_credential_to_vault and login_email and not dry_run:
                    td_cred = await ensure_target_domain_in_uow(
                        uow,
                        clean_dom,
                        funnel=str(action["funnel"]),
                        display_name=v2.platform_name,
                    )
                    if td_cred is not None:
                        existing_cred = await uow.portal_credentials.find_by_domain_and_email(
                            clean_dom, login_email
                        )
                        eff_platform = (
                            v2.platform_name
                            or (str(existing_cred.get("platform_name") or "") if existing_cred else "")
                            or str(td_cred.get("display_name") or "")
                            or clean_dom
                        )[:120]
                        saved_cred, _ = await uow.portal_credentials.upsert_credential(
                            target_domain_id=int(td_cred["id"]),
                            backlink_action_id=action_id,
                            workspace_account_id=acct_id,
                            domain=clean_dom,
                            platform_name=eff_platform,
                            portal_url=str(action["target_url"]),
                            login_url=v2.entry_urls.login_url or str(action.get("last_paused_url") or action["target_url"]),
                            profile_url=resolved_profile_url,
                            auth_method=cred_auth_method,
                            login_email=login_email,
                            username=eff_username,
                            password_enc=pw_enc,
                            extra_meta={
                                "funnel": action.get("funnel"),
                                "action_id": action_id,
                                "site_type": v2.site_type.value,
                                "rescued_from_checkpoint": res.rescued_from_checkpoint,
                            },
                            verification_status=CredentialVerificationStatus.UNVERIFIED.value,
                        )
                        await uow.outbox.emit(
                            "ws.broadcast",
                            {"type": "credential.updated", "payload": saved_cred},
                        )
            elif clean_dom and res.needs_human_action and reason_str in _LOGIN_WALL_REASONS:
                td = await uow.target_domains.get_by_domain(clean_dom)
                if td is not None and td.get("auth_state") != SiteAuthState.BLOCKED.value:
                    await uow.target_domains.update_fields(
                        int(td["id"]),
                        auth_state=SiteAuthState.LOGIN_REQUIRED.value,
                        auto_run_supported=False,
                        auth_checked_at=now,
                    )

            if new_status == BacklinkActionStatus.SUBMITTED.value:
                await schedule_backlink_action_checks_in_uow(
                    uow,
                    action_id=action_id,
                    submitted_at=now,
                    days=v2.db_commit_plan.schedule_link_verify_days,
                )
            elif new_status == BacklinkActionStatus.NEEDS_HUMAN_ACTION.value:
                handoff_url = f"{self._settings.public_base_url.rstrip('/')}/backlinks?action_id={action_id}"
                await uow.outbox.emit(
                    "telegram.alert",
                    {
                        "severity": "info",
                        "title": f"Human Browser Verification Needed ({action['funnel']}): {action['target_domain']}",
                        "details": (
                            f"Action #{action_id} paused for '{reason_val}'.\n"
                            f"Live Browser: {handoff_url}"
                        ),
                    },
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="backlink_action.previewed" if dry_run else "backlink_action.executed",
                entity_type="backlink_action",
                entity_id=action_id,
                after={
                    "status": new_status,
                    "needs_human_reason": reason_val,
                    "rescued_from_checkpoint": res.rescued_from_checkpoint,
                },
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated_action},
            )

        return updated_action or action

    async def _load_domain_session(
        self,
        *,
        target_domain: str,
        workspace_account_id: int | None,
    ) -> tuple[str | None, str | None, str | None]:
        """Return (storage_state_json, portal_username, portal_password) if valid & decryptable."""
        if self._vault is None:
            return None, None, None
        async with self._uow_factory() as uow:
            row = await uow.backlink_sessions.get_for_domain(
                target_domain, workspace_account_id
            )
            if row is None:
                row = await uow.backlink_sessions.get_latest_for_domain(target_domain)
        if row is None:
            return None, None, None

        now = utcnow().replace(tzinfo=None)
        exp = row.get("expires_at")
        expired = bool(exp is not None and exp.replace(tzinfo=None) <= now)

        storage_state_json: str | None = None
        if not expired and row.get("storage_state_enc"):
            try:
                decrypted = self._vault.decrypt_json(
                    str(row["storage_state_enc"]).encode("ascii")
                )
                raw_state = decrypted.get("storage_state")
                if isinstance(raw_state, str) and raw_state.strip():
                    storage_state_json = raw_state
            except Exception:
                storage_state_json = None

        portal_username = row.get("portal_username")
        portal_password: str | None = None
        if row.get("portal_creds_enc"):
            try:
                creds = self._vault.decrypt_json(str(row["portal_creds_enc"]).encode("ascii"))
                portal_username = str(creds.get("username") or portal_username or "") or None
                portal_password = str(creds.get("password") or "") or None
            except Exception:
                portal_password = None

        return storage_state_json, portal_username, portal_password

    async def _save_domain_session(
        self,
        *,
        target_domain: str,
        workspace_account_id: int | None,
        ttl_hours: int,
        storage_state_json: str | None = None,
        portal_username: str | None = None,
        portal_password: str | None = None,
    ) -> None:
        if self._vault is None:
            return
        state_enc = (
            self._vault.encrypt_json({"storage_state": storage_state_json}).decode("ascii")
            if storage_state_json and storage_state_json.strip()
            else None
        )
        creds_enc = (
            self._vault.encrypt_json(
                {"username": portal_username or "", "password": portal_password}
            ).decode("ascii")
            if portal_password
            else None
        )
        if state_enc is None and creds_enc is None:
            return
        expires_at = utcnow() + timedelta(hours=max(1, ttl_hours))
        async with self._uow_factory() as uow:
            await uow.backlink_sessions.upsert_session(
                target_domain=target_domain,
                workspace_account_id=workspace_account_id,
                storage_state_enc=state_enc,
                portal_username=portal_username,
                portal_creds_enc=creds_enc,
                expires_at=expires_at,
                last_used_at=utcnow(),
            )

    async def _run_browser_with_session(
        self,
        *,
        action: dict[str, Any],
        cfg: RuntimeConfig,
        task_prompt: str,
        form_data: dict[str, Any],
        dry_run: bool,
        payload_v2: ActionPayloadV2 | None = None,
        cdp_url: str | None = None,
        preferred_tab_id: str | None = None,
        capture_info: dict[str, Any] | None = None,
    ) -> tuple[BrowserActionResult, list[dict[str, Any]], int]:
        """Run BrowserUseAdapter with encrypted domain session persistence and scoped Gmail OTP."""
        action_id = int(action["id"])
        target_domain = str(action["target_domain"])
        effective_cdp = cdp_url or self._browser_use.get_active_handoff_cdp_url(action_id)
        otp_enabled_for_action = cfg.browser_use_otp_enabled and (
            payload_v2.auth_plan.otp_broker.enabled if payload_v2 is not None else True
        )
        preferred_support_email = (
            payload_v2.auth_plan.otp_broker.mailbox
            or payload_v2.auth_plan.account_identity.email
            if payload_v2 is not None
            else str(form_data.get("support_email") or "")
        )
        otp_account = None
        if otp_enabled_for_action and self._otp_broker is not None:
            otp_account = await self._otp_broker.resolve_otp_account(
                preferred_label=cfg.browser_use_otp_account_label,
                support_email=preferred_support_email or None,
            )

        acct_id = otp_account.account_id if otp_account is not None else None
        effective_form_data = dict(form_data)
        if otp_account is not None and otp_account.email_address:
            effective_form_data["support_email"] = otp_account.email_address

        storage_state_json, portal_user, portal_password = await self._load_domain_session(
            target_domain=target_domain,
            workspace_account_id=acct_id,
        )
        has_existing_vault_credentials = bool(portal_password)

        sensitive_data: dict[str, Any] | None = None
        new_portal_password: str | None = None
        new_portal_user: str | None = None
        allow_pw_signup = (
            bool(payload_v2.auth_plan.allow_password_signup or cfg.browser_use_allow_password_signup)
            if payload_v2 is not None
            else cfg.browser_use_allow_password_signup
        )
        if not dry_run:
            email_val = str(effective_form_data.get("support_email") or "").strip()
            if allow_pw_signup and not portal_password and email_val and self._vault is not None:
                portal_user = email_val
                portal_password = secrets.token_urlsafe(18)[:24]
                new_portal_user = portal_user
                new_portal_password = portal_password
                # Persist newly generated password before browser launch so mid-signup CAPTCHA/timeout never loses it
                await self._save_domain_session(
                    target_domain=target_domain,
                    workspace_account_id=acct_id,
                    ttl_hours=self._settings.browser_use_session_ttl_hours,
                    storage_state_json=storage_state_json,
                    portal_username=new_portal_user,
                    portal_password=new_portal_password,
                )
                if action.get("target_domain_id") is not None:
                    async with self._uow_factory() as uow:
                        await uow.portal_credentials.upsert_credential(
                            target_domain_id=int(action["target_domain_id"]),
                            backlink_action_id=action_id,
                            workspace_account_id=acct_id,
                            domain=target_domain,
                            platform_name=str(action.get("funnel") or target_domain),
                            portal_url=str(action["target_url"]),
                            auth_method="password",
                            login_email=email_val,
                            username=str(effective_form_data.get("handle") or "") or None,
                            password_enc=self._vault.encrypt_json({"password": new_portal_password}),
                            verification_status="unverified",
                        )
                        await uow.commit()
            if portal_password:
                sensitive_data = {
                    target_domain: {
                        "portal_email": portal_user or email_val,
                        "portal_password": portal_password,
                    }
                }
        elif payload_v2 is not None:
            # Strict preview mode: never register accounts or fire OTPs during dry_run
            payload_v2 = payload_v2.model_copy(
                update={
                    "auth_plan": payload_v2.auth_plan.model_copy(
                        update={"allow_registration": False, "allow_password_signup": False}
                    )
                }
            )

        resume_url = action.get("last_paused_url") or action["target_url"]
        broker_events: list[dict[str, Any]] = []

        use_shared_browser = bool(
            self._settings.shared_browser_enabled
            and self._shared_browser is not None
            and not effective_cdp
        )
        bot_lease_worker_id = f"bot:action:{action_id}"
        cancel_cb = None
        bot_tab_id: str | None = preferred_tab_id
        if use_shared_browser and self._shared_browser is not None:
            await self._shared_browser.acquire_bot_lease(
                worker_id=bot_lease_worker_id, action_id=action_id
            )
            try:
                bot_tab = await self._shared_browser.prepare_bot_tab_for_action(
                    action=action,
                    preferred_tab_id=preferred_tab_id,
                    actor_id="worker:backlinks",
                )
            except Exception:
                await self._shared_browser.release_bot_lease(
                    worker_id=bot_lease_worker_id, action_id=action_id
                )
                raise
            if isinstance(bot_tab, dict) and (bot_tab.get("id") or bot_tab.get("tab_id")):
                bot_tab_id = str(bot_tab.get("id") or bot_tab.get("tab_id"))
                if capture_info is not None:
                    capture_info["bot_tab_id"] = bot_tab_id
            effective_cdp = self._settings.shared_browser_cdp_url

            async def _cancel_check() -> bool:
                assert self._shared_browser is not None
                return await self._shared_browser.is_bot_cancel_requested(action_id=action_id)

            cancel_cb = _cancel_check

        start_tier: Literal["tier1", "tier2_direct"] = "tier1"
        if payload_v2 is not None and payload_v2.site_type in {
            SiteType.SOCIAL_POST,
            SiteType.GUEST_POST,
        }:
            start_tier = "tier2_direct"
        elif self._memory_rag is not None:
            with contextlib.suppress(Exception):
                gotchas = await self._memory_rag.retrieve(
                    query=f"{target_domain} requires_vision complex_oauth",
                    agent_slug="navigator",
                    domain=target_domain,
                    top_k=3,
                )
                if any(
                    any(
                        tag in str(g.get("content_text") or "").lower()
                        for tag in ("requires_vision", "complex_oauth")
                    )
                    for g in gotchas
                ):
                    start_tier = "tier2_direct"

        try:
            if otp_account is not None and self._otp_broker is not None and otp_enabled_for_action:
                async with self._otp_broker.run_session(
                    action_id=action_id,
                    account=otp_account,
                    target_domain=target_domain,
                    initial_delay_seconds=self._settings.browser_use_otp_initial_delay_seconds,
                    max_polls=10,
                    max_hits=2,
                ) as (broker_url, bearer_token, otp_sess):
                    res = await self._browser_use.run_task(
                        action_id=action_id,
                        target_url=str(action["target_url"]),
                        resume_url=str(resume_url),
                        task_prompt=task_prompt,
                        dry_run=dry_run,
                        enabled=cfg.browser_use_enabled,
                        headless=cfg.browser_use_headless,
                        form_data=effective_form_data,
                        payload_v2=payload_v2,
                        storage_state_json=storage_state_json,
                        otp_broker_url=broker_url,
                        otp_bearer_token=bearer_token,
                        otp_email=otp_account.email_address,
                        otp_poll_attempts=self._settings.browser_use_otp_poll_attempts,
                        otp_poll_interval_seconds=self._settings.browser_use_otp_poll_interval_seconds,
                        sensitive_data=sensitive_data,
                        has_existing_vault_credentials=has_existing_vault_credentials,
                        cdp_url=effective_cdp,
                        shared_browser=use_shared_browser,
                        tab_id=bot_tab_id if use_shared_browser else None,
                        cancel_check=cancel_cb,
                        start_tier=start_tier,
                    )
                    broker_events = list(otp_sess.events)
                    otp_polls = max(res.otp_attempts_used, otp_sess.polls_used)
            else:
                res = await self._browser_use.run_task(
                    action_id=action_id,
                    target_url=str(action["target_url"]),
                    resume_url=str(resume_url),
                    task_prompt=task_prompt,
                    dry_run=dry_run,
                    enabled=cfg.browser_use_enabled,
                    headless=cfg.browser_use_headless,
                    form_data=effective_form_data,
                    payload_v2=payload_v2,
                    storage_state_json=storage_state_json,
                    sensitive_data=sensitive_data,
                    has_existing_vault_credentials=has_existing_vault_credentials,
                    cdp_url=effective_cdp,
                    shared_browser=use_shared_browser,
                    tab_id=bot_tab_id if use_shared_browser else None,
                    cancel_check=cancel_cb,
                    start_tier=start_tier,
                )
                otp_polls = res.otp_attempts_used
        finally:
            if use_shared_browser and self._shared_browser is not None:
                await self._shared_browser.release_bot_lease(
                    worker_id=bot_lease_worker_id, action_id=action_id
                )

        if res.tier_used == "tier2_escalated" and res.success and self._memory_rag is not None:
            with contextlib.suppress(Exception):
                await self._memory_rag.ingest(
                    memory_type="domain_gotcha",
                    author_agent="navigator",
                    domain=target_domain,
                    content_text=(
                        f"requires_vision: Tier 1 ({res.escalation_reason or 'stalled'}) "
                        f"escalated to Tier 2 vision recovery and succeeded on {target_domain}."
                    ),
                    importance=7,
                )

        await self._save_domain_session(
            target_domain=target_domain,
            workspace_account_id=acct_id,
            ttl_hours=self._settings.browser_use_session_ttl_hours,
            storage_state_json=res.storage_state_json,
            portal_username=res.username_used or new_portal_user or portal_user,
            portal_password=new_portal_password,
        )
        if capture_info is not None:
            pw_eff = new_portal_password or portal_password
            capture_info.update(
                {
                    "login_email": str(effective_form_data.get("support_email") or "").strip()
                    or (otp_account.email_address if otp_account else self._settings.owner_email),
                    "username": res.username_used
                    or new_portal_user
                    or portal_user
                    or str(effective_form_data.get("handle") or "")
                    or None,
                    "password": pw_eff,
                    "raw_auth_method": res.auth_method_used,
                    "auth_method": self._normalize_credential_auth_method(
                        res.auth_method_used, has_password=bool(pw_eff)
                    ),
                    "workspace_account_id": acct_id,
                }
            )
        if use_shared_browser:
            now_sync = utcnow()
            async with self._uow_factory() as uow:
                await uow.backlink_sessions.upsert_session(
                    target_domain=target_domain,
                    workspace_account_id=acct_id,
                    profile_synced_at=now_sync,
                    last_used_at=now_sync,
                )
        merged_events = [*broker_events, *res.auth_events]
        return res, merged_events, otp_polls

    async def _resolve_tab_and_prompt(
        self,
        *,
        action: dict[str, Any],
        form_data: dict[str, Any],
        active_cdp: str | None,
        preferred_tab_id: str | None,
        action_verb: str,
        dry_run: bool,
        payload_v2: ActionPayloadV2 | None = None,
    ) -> tuple[str | None, str]:
        """Resolve any existing bound persistent tab and build a non-destructive task prompt."""
        action_id = int(action["id"])
        bound_tab: dict[str, Any] | None = None
        effective_preferred_tab_id = preferred_tab_id
        if (
            self._settings.shared_browser_enabled
            and self._shared_browser is not None
            and not active_cdp
        ):
            bound_tab = await self._shared_browser.get_bound_tab_for_action(action_id)
            if effective_preferred_tab_id is None and bound_tab and bound_tab.get("id"):
                effective_preferred_tab_id = str(bound_tab["id"])
        bound_url = str((bound_tab or {}).get("url") or "")
        non_blank_bound = bool(
            bound_url and bound_url not in {"about:blank", "chrome://newtab/", "chrome://new-tab-page/"}
        )
        resuming_open_tab = bool(
            active_cdp or effective_preferred_tab_id or action.get("last_paused_url") or non_blank_bound
        )
        resume_at = (
            (bound_url if non_blank_bound else None)
            or action.get("last_paused_url")
            or action["target_url"]
        )
        if payload_v2 is not None:
            task = compile_browser_task_prompt(
                payload_v2,
                dry_run=dry_run,
                resuming_tab=resuming_open_tab,
                resume_url=str(resume_at),
            )
            return effective_preferred_tab_id, task
        if resuming_open_tab:
            mode_note = "preview/inspect without clicking final submit" if dry_run else action_verb
            task = (
                f"Continue in the ALREADY-OPEN persistent live browser tab at {resume_at} "
                f"(human verification/session state is already open in this tab—DO NOT call new_tab() "
                f"and DO NOT reload or navigate back to the start URL unless the tab is blank; keep "
                f"all existing form inputs, cookies, and verification state intact) and {mode_note} "
                f"using these details: {json.dumps(form_data)[:1800]}"
            )
            return effective_preferred_tab_id, task
        if dry_run:
            task = (
                f"Navigate to {action['target_url']}. Inspect the profile/submission/contact form and fill "
                f"appropriate fields using JSON data: {json.dumps(form_data)[:1800]}"
            )
        else:
            task = (
                f"Navigate to {action['target_url']} and {action_verb} using these details: "
                f"{json.dumps(form_data)[:1800]}"
            )
        return effective_preferred_tab_id, task

    async def prepare_browser_preview(
        self,
        action_id: int,
        *,
        actor_id: str = "dashboard:owner",
        actor_scope: str = "dashboard:write",
        actor_scopes: set[str] | None = None,
        is_auto_cycle: bool = False,
        correlation_id: str = "backlink-preview",
    ) -> dict[str, Any]:
        """Run sandboxed browser-use in dry_run mode to inspect form fields & capture screenshot."""
        action = await self.get_action(action_id)
        if action["action_type"] not in _BROWSER_ACTION_TYPES:
            raise ValidationError(
                "Browser preview applies only to browser_form, directory_submit, or profile_create actions"
            )

        cfg = await self._config_service.get_runtime_config()
        eff_scopes = actor_scopes or {s.strip() for s in actor_scope.split(",") if s.strip()}
        ctx = await self._build_policy_context(
            action=action,
            actor_id=actor_id,
            actor_scopes=eff_scopes,
            is_preview=True,
            is_auto_cycle=is_auto_cycle,
        )
        preview_dec = GuardrailPolicyEngine.evaluate("backlink_action.preview", ctx, cfg)
        if not preview_dec.allowed:
            raise PolicyDeniedError(preview_dec.code, preview_dec.reason)
        if not cfg.browser_use_enabled:
            raise PolicyDeniedError(
                "BROWSER_USE_DISABLED",
                "Enable browser_use in Backlink Funnels or Settings before running browser preview.",
            )
        if cfg.browser_use_daily_limit > 0:
            day_pt = current_pacific_date_str()
            async with self._uow_factory() as uow:
                allowed_quota, used_quota = await uow.config.consume_daily_quota(
                    "browser_use", day_pt, limit=cfg.browser_use_daily_limit, actor_id=actor_id
                )
            if not allowed_quota:
                raise PolicyDeniedError(
                    "BROWSER_USE_DAILY_CAP_REACHED",
                    f"Daily browser-use quota ({used_quota}/{cfg.browser_use_daily_limit}) reached",
                )

        if cfg.browser_use_driver in {"human", "hermes"}:
            reason_val = (
                "owner_manual_browser"
                if cfg.browser_use_driver == "human"
                else "hermes_browser_handoff"
            )
            async with self._uow_factory() as uow:
                updated = await uow.backlinks.update_fields(
                    action_id,
                    status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                    needs_human_reason=reason_val,
                    last_paused_url=str(action["target_url"]),
                )
                await uow.backlinks.append_log(
                    action_id,
                    {
                        "event": "browser_preview_delegated",
                        "driver": cfg.browser_use_driver,
                        "needs_human_reason": reason_val,
                    },
                )
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="backlink_action.previewed",
                    entity_type="backlink_action",
                    entity_id=action_id,
                    after={"status": BacklinkActionStatus.NEEDS_HUMAN_ACTION.value, "needs_human_reason": reason_val},
                )
                await uow.outbox.emit(
                    "ws.broadcast",
                    {"type": "backlink_action.updated", "payload": updated},
                )
            return (await self._enrich_actions([updated]))[0] if updated else action

        if not self._browser_use.is_available():
            raise ValidationError("browser-use is not installed (`pip install 'oas[browser]'`)")

        kit = await self.get_brand_kit()
        payload_v2 = await self._normalize_action_payload(
            dict(action.get("payload") or {}),
            funnel=str(action["funnel"]),
            target_url=str(action["target_url"]),
            action_type=str(action["action_type"]),
            kit=kit,
        )
        form_data = self._build_browser_form_data(payload_v2.model_dump(mode="json"), kit)
        preview_tab_id, task = await self._resolve_tab_and_prompt(
            action=action,
            form_data=form_data,
            active_cdp=None,
            preferred_tab_id=None,
            action_verb="inspect and fill form fields",
            dry_run=True,
            payload_v2=payload_v2,
        )
        capture_info_preview: dict[str, Any] = {}
        try:
            res, auth_events, otp_polls = await self._run_browser_with_session(
                action=action,
                cfg=cfg,
                task_prompt=task,
                form_data=form_data,
                dry_run=True,
                payload_v2=payload_v2,
                preferred_tab_id=preview_tab_id,
                capture_info=capture_info_preview,
            )
        finally:
            if self._shared_browser is not None:
                resolved_preview_tab = str(capture_info_preview.get("bot_tab_id") or "") or preview_tab_id
                with contextlib.suppress(Exception):
                    await self._shared_browser.clear_tab_binding(
                        tab_id=resolved_preview_tab,
                        action_id=action_id,
                        new_queue_state=None,
                        close_if_surplus=True,
                        actor_id=actor_id,
                    )
        updated = await self._commit_browser_outcome(
            action,
            payload_v2,
            res,
            auth_events=auth_events,
            otp_polls=otp_polls,
            capture_info=capture_info_preview,
            dry_run=True,
            actor_id=actor_id,
            actor_scope=actor_scope,
            correlation_id=correlation_id,
        )
        return (await self._enrich_actions([updated]))[0] if updated else action

    async def approve_action(
        self,
        action_id: int,
        *,
        payload_override: dict[str, Any] | None = None,
        enqueue_execution: bool = True,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
        is_auto_cycle: bool = False,
    ) -> dict[str, Any]:
        """Approve a BacklinkAction after GuardrailPolicyEngine checks and optionally queue execution."""
        action = await self.get_action(action_id)
        if payload_override:
            if payload_override.get("schema_version") == 2:
                base_payload = payload_override
            else:
                base_payload = {**dict(action.get("payload") or {}), **payload_override}
            payload_v2 = await self._normalize_action_payload(
                base_payload,
                funnel=str(action["funnel"]),
                target_url=str(action["target_url"]),
                action_type=str(action["action_type"]),
            )
            merged_payload = payload_v2.model_dump(mode="json")
            action["payload"] = merged_payload
        else:
            merged_payload = dict(action.get("payload") or {})

        cfg = await self._config_service.get_runtime_config()
        ctx = await self._build_policy_context(
            action=action,
            actor_id=actor_id,
            actor_scopes=actor_scopes,
            is_auto_cycle=is_auto_cycle,
        )
        decision = GuardrailPolicyEngine.evaluate("backlink_action.approve", ctx, cfg)
        if not decision.allowed:
            raise PolicyDeniedError(decision.code, decision.reason)

        bound_tab = (
            await self._shared_browser.get_bound_tab_for_action(action_id)
            if self._settings.shared_browser_enabled and self._shared_browser is not None
            else None
        )
        bound_tab_id = str(bound_tab["id"]) if bound_tab and bound_tab.get("id") else None
        now = utcnow()
        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                status=BacklinkActionStatus.APPROVED.value,
                payload_json=json.dumps(merged_payload),
                needs_human_reason=None,
                approved_by=actor_id,
                approved_at=now,
            )
            await uow.backlinks.append_log(
                action_id,
                {"event": "approved", "approved_by": actor_id},
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="backlink_action.approved",
                entity_type="backlink_action",
                entity_id=action_id,
                before={"status": action["status"]},
                after={"status": BacklinkActionStatus.APPROVED.value},
            )
            job: dict[str, Any] | None = None
            if enqueue_execution:
                job_payload: dict[str, Any] = {"action_id": action_id}
                if bound_tab_id:
                    job_payload["tab_id"] = bound_tab_id
                job, _ = await uow.jobs.enqueue(
                    job_type="backlink_execute_action",
                    payload_json=json.dumps(job_payload),
                    priority=40,
                    idempotency_key=f"backlink_exec:{action_id}:{now.strftime('%Y%m%d%H%M%S')}",
                )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )
        return {"action": updated, "job": job}

    async def reject_action(
        self,
        action_id: int,
        *,
        reason: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        action = await self.get_action(action_id)
        if action["status"] == BacklinkActionStatus.VERIFIED_LIVE.value:
            raise ConflictError("Cannot reject an already verified_live backlink action")
        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                status=BacklinkActionStatus.REJECTED.value,
                needs_human_reason=reason[:80] if reason else None,
            )
            await uow.backlinks.append_log(
                action_id,
                {"event": "rejected", "actor": actor_id, "reason": reason},
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="backlink_action.rejected",
                entity_type="backlink_action",
                entity_id=action_id,
                before={"status": action["status"]},
                after={"status": BacklinkActionStatus.REJECTED.value, "reason": reason},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )
        if self._shared_browser is not None:
            await self._shared_browser.clear_tab_binding(action_id=action_id, actor_id=actor_id)
        return updated or action

    async def execute_action(
        self,
        action_id: int,
        *,
        actor_id: str = "worker:backlinks",
        actor_scopes: set[str] | None = None,
        correlation_id: str = "backlink-execute",
        cdp_url: str | None = None,
        preferred_tab_id: str | None = None,
        is_auto_cycle: bool = False,
    ) -> dict[str, Any]:
        """Execute an approved BacklinkAction via GitHub API, BrowserUseAdapter, or Funnel Handlers."""
        action = await self.get_action(action_id)
        cfg = await self._config_service.get_runtime_config()
        scopes = actor_scopes or {"worker"}
        ctx = await self._build_policy_context(
            action=action,
            actor_id=actor_id,
            actor_scopes=scopes,
            is_auto_cycle=is_auto_cycle,
        )
        decision = GuardrailPolicyEngine.evaluate("backlink_action.execute", ctx, cfg)
        if not decision.allowed:
            raise PolicyDeniedError(decision.code, decision.reason)

        is_browser_action = action["action_type"] in _BROWSER_ACTION_TYPES
        if is_browser_action and not cfg.browser_use_enabled:
            raise PolicyDeniedError(
                "BROWSER_USE_DISABLED",
                "Enable browser_use in Backlink Funnels or Settings before executing browser actions.",
            )

        if is_browser_action and cfg.browser_use_daily_limit > 0:
            day_pt = current_pacific_date_str()
            async with self._uow_factory() as uow:
                b_ok, b_used = await uow.config.consume_daily_quota(
                    "browser_use",
                    day_pt,
                    limit=cfg.browser_use_daily_limit,
                    actor_id=actor_id,
                )
            if not b_ok:
                raise PolicyDeniedError(
                    "BROWSER_USE_DAILY_CAP_REACHED",
                    f"Daily browser-use quota ({b_used}/{cfg.browser_use_daily_limit}) reached",
                )

        payload = dict(action.get("payload") or {})
        now = utcnow()

        if action["action_type"] == BacklinkActionType.GITHUB_PR.value:
            slug = str(payload.get("repo_slug") or _extract_github_slug(str(action["target_url"])) or "")
            if not slug:
                raise ValidationError("GitHub PR payload missing repo_slug")
            file_path = str(payload.get("file_path") or "README.md")
            branch_name = str(payload.get("branch_name") or f"add-{canonical_domain(self._settings.site_domain)}")
            entry_md = str(payload.get("entry_markdown") or "").strip()
            if not entry_md:
                raise ValidationError("GitHub PR payload missing entry_markdown")

            try:
                inspected = await self._github.inspect_external_repo(slug, target_file=file_path)
                default_branch = str(inspected.get("default_branch") or payload.get("default_branch") or "main")
                if bool(inspected.get("archived")) or bool(inspected.get("disabled")):
                    raise GitHubPermissionError(
                        "GITHUB_REPO_ARCHIVED",
                        f"Repository '{slug}' is archived or disabled",
                        repo_slug=slug,
                        default_branch=default_branch,
                    )
                if inspected.get("allow_forking") is False:
                    raise GitHubPermissionError(
                        "GITHUB_FORK_DISABLED",
                        f"Repository '{slug}' has disabled forking",
                        repo_slug=slug,
                        default_branch=default_branch,
                    )
                existing_content = str(inspected.get("target_file_full") or "")
                if self._settings.site_domain.lower() in existing_content.lower():
                    updated_content = existing_content
                else:
                    updated_content = existing_content.rstrip() + f"\n{entry_md}\n"

                pr_res = await self._github.open_external_awesome_pr(
                    repo_slug=slug,
                    branch_name=branch_name,
                    file_path=file_path,
                    updated_content=updated_content,
                    commit_message=str(payload.get("pr_title") or f"Add {self._settings.site_name}"),
                    pr_title=str(payload.get("pr_title") or f"Add {self._settings.site_name}"),
                    pr_body=str(payload.get("pr_body") or f"Add {self._settings.site_name}"),
                    draft=bool(payload.get("draft", True)),
                )
            except ExternalRateLimitError:
                raise
            except (GitHubPermissionError, PolicyDeniedError, ValidationError, httpx.HTTPStatusError) as exc:
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code >= 500:
                    raise
                return await self._handle_github_pr_execution_block(
                    action=action,
                    payload=payload,
                    slug=slug,
                    file_path=file_path,
                    exc=exc,
                    now=now,
                )

            async with self._uow_factory() as uow:
                await uow.prs.upsert_pr(
                    repo=slug,
                    pr_number=int(pr_res["pr_number"]),
                    title=str(payload.get("pr_title") or f"Add {self._settings.site_name}"),
                    branch_name=str(pr_res["branch_name"]),
                    status=str(pr_res["status"]),
                    github_url=str(pr_res["pr_url"]),
                    source=CodebasePrSource.GITHUB_AWESOME.value,
                )
                updated = await uow.backlinks.update_fields(
                    action_id,
                    status=BacklinkActionStatus.SUBMITTED.value,
                    result_url=str(pr_res["pr_url"]),
                    rel_attribute="nofollow",
                    submitted_at=now,
                )
                await uow.backlinks.append_log(
                    action_id,
                    {"event": "github_pr_opened", **pr_res},
                )
                await schedule_backlink_action_checks_in_uow(
                    uow, action_id=action_id, submitted_at=now
                )
                await uow.outbox.emit(
                    "ws.broadcast",
                    {"type": "backlink_action.updated", "payload": updated},
                )
            return updated or action

        if is_browser_action:
            active_cdp = cdp_url or self._browser_use.get_active_handoff_cdp_url(action_id)
            if not active_cdp and cfg.browser_use_driver in {"human", "hermes"}:
                delegated_reason = (
                    "owner_manual_browser"
                    if cfg.browser_use_driver == "human"
                    else "hermes_browser_handoff"
                )
                async with self._uow_factory() as uow:
                    updated = await uow.backlinks.update_fields(
                        action_id,
                        status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                        needs_human_reason=delegated_reason,
                        last_paused_url=str(action["target_url"]),
                    )
                    await uow.backlinks.append_log(
                        action_id,
                        {
                            "event": "browser_execute_delegated",
                            "driver": cfg.browser_use_driver,
                            "needs_human_reason": delegated_reason,
                        },
                    )
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "info",
                            "title": f"Browser Driver Handoff ({cfg.browser_use_driver}): {action['target_domain']}",
                            "details": (
                                f"Action #{action_id} is queued for {cfg.browser_use_driver} ('{delegated_reason}')."
                            ),
                        },
                    )
                    await uow.outbox.emit(
                        "ws.broadcast",
                        {"type": "backlink_action.updated", "payload": updated},
                    )
                return updated or action

            if not self._browser_use.is_available():
                raise PolicyDeniedError(
                    "BROWSER_USE_NOT_INSTALLED",
                    "browser-use is not installed (`pip install 'oas[browser]'`)",
                )

            kit = await self.get_brand_kit()
            payload_v2 = await self._normalize_action_payload(
                payload,
                funnel=str(action["funnel"]),
                target_url=str(action["target_url"]),
                action_type=str(action["action_type"]),
                kit=kit,
            )
            form_data = self._build_browser_form_data(payload_v2.model_dump(mode="json"), kit)
            action_verb = (
                "create and fill out the brand/product profile"
                if action["action_type"] == BacklinkActionType.PROFILE_CREATE.value
                else "submit the form"
            )
            effective_preferred_tab_id, task = await self._resolve_tab_and_prompt(
                action=action,
                form_data=form_data,
                active_cdp=active_cdp,
                preferred_tab_id=preferred_tab_id,
                action_verb=action_verb,
                dry_run=False,
                payload_v2=payload_v2,
            )
            capture_info: dict[str, Any] = {}
            res, auth_events, otp_polls = await self._run_browser_with_session(
                action=action,
                cfg=cfg,
                task_prompt=task,
                form_data=form_data,
                dry_run=False,
                payload_v2=payload_v2,
                cdp_url=active_cdp,
                preferred_tab_id=effective_preferred_tab_id,
                capture_info=capture_info,
            )
            updated = await self._commit_browser_outcome(
                action,
                payload_v2,
                res,
                auth_events=auth_events,
                otp_polls=otp_polls,
                capture_info=capture_info,
                dry_run=False,
                actor_id=actor_id,
                actor_scope=",".join(sorted(scopes)),
                correlation_id=correlation_id,
            )
            new_status = str(updated["status"])
            resolved_tab_id = str(capture_info.get("bot_tab_id") or "") or effective_preferred_tab_id
            if self._shared_browser is not None:
                if new_status == BacklinkActionStatus.NEEDS_HUMAN_ACTION.value:
                    human_tabs = await self._shared_browser.get_human_bound_tab_ids()
                    keep_bound = (
                        resolved_tab_id in human_tabs
                        or len(human_tabs) < int(self._settings.shared_browser_max_human_tabs)
                    )
                    if keep_bound:
                        await self._shared_browser.clear_tab_binding(
                            tab_id=resolved_tab_id,
                            action_id=action_id,
                            new_queue_state="awaiting_human",
                            actor_id=actor_id,
                        )
                    else:
                        await self._shared_browser.clear_tab_binding(
                            tab_id=resolved_tab_id,
                            action_id=action_id,
                            new_queue_state=None,
                            close_if_surplus=True,
                            actor_id=actor_id,
                        )
                elif new_status == BacklinkActionStatus.FAILED.value:
                    await self._shared_browser.clear_tab_binding(
                        tab_id=resolved_tab_id,
                        action_id=action_id,
                        new_queue_state="failed",
                        actor_id=actor_id,
                    )
                else:
                    await self._shared_browser.clear_tab_binding(
                        tab_id=resolved_tab_id,
                        action_id=action_id,
                        new_queue_state=None,
                        close_if_surplus=False,
                        actor_id=actor_id,
                    )
            return (await self._enrich_actions([updated]))[0] if updated else action

        # Non-browser Phase 2/3 action types: move cleanly to needs_human_action with ready payload
        handoff_reason = {
            BacklinkActionType.EMAIL_OUTREACH.value: "email_outreach_ready",
            BacklinkActionType.WIDGET_EMBED.value: "widget_pitch_ready",
            BacklinkActionType.API_SYNDICATE.value: "syndication_publish_ready",
            BacklinkActionType.DATASET_PUBLISH.value: "dataset_upload_ready",
            BacklinkActionType.HUMAN_CHECKLIST.value: "human_checklist_ready",
        }.get(str(action["action_type"]), "manual_completion_ready")

        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
                needs_human_reason=handoff_reason,
            )
            await uow.backlinks.append_log(
                action_id,
                {"event": "prepared_for_handoff", "reason": handoff_reason},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )
        if self._shared_browser is not None:
            await self._shared_browser.clear_tab_binding(action_id=action_id, actor_id=actor_id)
        return updated or action

    async def complete_manual_submission(
        self,
        action_id: int,
        *,
        result_url: str | None = None,
        rel_attribute: str | None = None,
        notes: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Complete a needs_human_action / approved action manually and schedule +3d/+14d/+30d link_verify."""
        action = await self.get_action(action_id)
        if action["status"] == BacklinkActionStatus.REJECTED.value:
            raise ConflictError("Rejected actions cannot be marked submitted")

        final_result_url: str = str(action.get("result_url") or action["target_url"])
        if result_url and result_url.strip():
            norm_url, host, port = validate_http_url(result_url.strip())
            await resolve_and_validate_host(host, port)
            final_result_url = clean_url(norm_url)

        now = utcnow()
        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                status=BacklinkActionStatus.SUBMITTED.value,
                result_url=final_result_url,
                rel_attribute=rel_attribute or action.get("rel_attribute"),
                needs_human_reason=None,
                submitted_at=now,
            )
            await uow.backlinks.append_log(
                action_id,
                {
                    "event": "manual_submitted",
                    "actor": actor_id,
                    "result_url": final_result_url,
                    "notes": notes,
                },
            )
            jobs = await schedule_backlink_action_checks_in_uow(
                uow, action_id=action_id, submitted_at=now
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="backlink_action.manual_completed",
                entity_type="backlink_action",
                entity_id=action_id,
                before={"status": action["status"]},
                after={"status": BacklinkActionStatus.SUBMITTED.value, "result_url": final_result_url},
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )
        if (
            self._credentials is not None
            and updated is not None
            and action["funnel"]
            in {
                BacklinkFunnel.BRAND_PROFILE.value,
                BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
                BacklinkFunnel.DEV_MARKETPLACE.value,
                BacklinkFunnel.DIGITAL_PR.value,
                BacklinkFunnel.DATASET_MAGNET.value,
            }
        ):
            _, sess_user, sess_pw = await self._load_domain_session(
                target_domain=str(action["target_domain"]),
                workspace_account_id=None,
            )
            await self._credentials.capture_from_backlink_action(
                action=updated,
                login_email=sess_user or self._settings.owner_email,
                username=sess_user,
                password=sess_pw,
                auth_method="password" if sess_pw else "email_otp",
                profile_url=final_result_url,
            )
        if self._shared_browser is not None:
            await self._shared_browser.clear_tab_binding(action_id=action_id, actor_id=actor_id)
        return {"action": updated, "scheduled_verify_jobs": len(jobs)}

    async def start_interactive_handoff(
        self,
        action_id: int,
        *,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Launch non-blocking headful Chrome pre-loaded with domain session for CAPTCHA/login."""
        action = await self.get_action(action_id)
        if action["action_type"] not in _BROWSER_ACTION_TYPES:
            raise ValidationError("Interactive handoff applies only to browser actions")
        if action["status"] in {BacklinkActionStatus.REJECTED.value, BacklinkActionStatus.VERIFIED_LIVE.value}:
            raise ConflictError(f"Cannot launch interactive handoff for status '{action['status']}'")

        cfg = await self._config_service.get_runtime_config()
        acct_id: int | None = None
        if cfg.browser_use_otp_enabled and self._otp_broker is not None:
            otp_acct = await self._otp_broker.resolve_otp_account(
                preferred_label=cfg.browser_use_otp_account_label
            )
            if otp_acct is not None:
                acct_id = otp_acct.account_id

        storage_state_json, _, _ = await self._load_domain_session(
            target_domain=str(action["target_domain"]),
            workspace_account_id=acct_id,
        )
        launch_url = str(action.get("last_paused_url") or action["target_url"])
        launch_res = await self._browser_use.start_interactive_handoff(
            action_id=action_id,
            target_url=launch_url,
            storage_state_json=storage_state_json,
            idle_timeout_seconds=600,
        )
        async with self._uow_factory() as uow:
            await uow.backlinks.append_log(
                action_id,
                {"event": "interactive_handoff_started", "url": launch_url, "actor": actor_id},
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="backlink_action.handoff_started",
                entity_type="backlink_action",
                entity_id=action_id,
                after={"launch_url": launch_url},
            )
        return {**launch_res, "target_url": launch_url}

    async def complete_interactive_handoff(
        self,
        action_id: int,
        *,
        auto_resume: bool = True,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Snapshot live Chrome session, resume automation inside it while active, then close Chrome."""
        action = await self.get_action(action_id)
        cfg = await self._config_service.get_runtime_config()
        (
            cdp_ws_url,
            captured_state,
            final_url,
            captured_shot,
        ) = await self._browser_use.snapshot_interactive_handoff(action_id)

        acct_id: int | None = None
        if cfg.browser_use_otp_enabled and self._otp_broker is not None:
            otp_acct = await self._otp_broker.resolve_otp_account(
                preferred_label=cfg.browser_use_otp_account_label
            )
            if otp_acct is not None:
                acct_id = otp_acct.account_id

        if captured_state:
            await self._save_domain_session(
                target_domain=str(action["target_domain"]),
                workspace_account_id=acct_id,
                ttl_hours=self._settings.browser_use_session_ttl_hours,
                storage_state_json=captured_state,
            )

        safe_final_url: str | None = None
        if final_url:
            try:
                norm_u, host, port = validate_http_url(final_url)
                await resolve_and_validate_host(host, port)
                safe_final_url = norm_u
            except Exception:
                safe_final_url = None

        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                last_paused_url=safe_final_url or action.get("last_paused_url"),
                screenshot_path=captured_shot or action.get("screenshot_path"),
            )
            await uow.backlinks.append_log(
                action_id,
                {
                    "event": "interactive_handoff_completed",
                    "session_saved": bool(captured_state),
                    "live_cdp_attached": bool(cdp_ws_url),
                    "final_url": safe_final_url,
                },
            )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="backlink_action.handoff_completed",
                entity_type="backlink_action",
                entity_id=action_id,
                after={
                    "session_saved": bool(captured_state),
                    "live_cdp_attached": bool(cdp_ws_url),
                    "final_url": safe_final_url,
                },
            )

        if auto_resume:
            try:
                return await self.resume_action(
                    action_id,
                    enqueue_execution=False,
                    cdp_url=cdp_ws_url,
                    actor_id=actor_id,
                    actor_scopes=actor_scopes,
                    correlation_id=correlation_id,
                )
            finally:
                if cdp_ws_url:
                    await self._browser_use.close_interactive_handoff(action_id)

        if cdp_ws_url:
            await self._browser_use.close_interactive_handoff(action_id)
        return (await self._enrich_actions([updated]))[0] if updated else action

    async def resume_action(
        self,
        action_id: int,
        *,
        enqueue_execution: bool = False,
        cdp_url: str | None = None,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Resume a paused/needs_human_action BacklinkAction using live browser or saved domain session."""
        action = await self.get_action(action_id)
        if action["status"] not in {
            BacklinkActionStatus.NEEDS_HUMAN_ACTION.value,
            BacklinkActionStatus.APPROVED.value,
            BacklinkActionStatus.FAILED.value,
        }:
            raise ConflictError(f"Action status '{action['status']}' cannot be resumed")

        active_cdp = cdp_url or self._browser_use.get_active_handoff_cdp_url(action_id)
        bound_tab = (
            await self._shared_browser.get_bound_tab_for_action(action_id)
            if self._settings.shared_browser_enabled and self._shared_browser is not None and not active_cdp
            else None
        )
        bound_tab_id = str(bound_tab["id"]) if bound_tab and bound_tab.get("id") else None

        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                status=BacklinkActionStatus.APPROVED.value,
                needs_human_reason=None,
            )
            await uow.backlinks.append_log(
                action_id,
                {
                    "event": "resumed_after_handoff",
                    "actor": actor_id,
                    "live_cdp_attached": bool(active_cdp),
                    "tab_id": bound_tab_id,
                },
            )
            if enqueue_execution and not active_cdp:
                now = utcnow()
                resume_payload: dict[str, Any] = {"action_id": action_id}
                if bound_tab_id:
                    resume_payload["tab_id"] = bound_tab_id
                job, _ = await uow.jobs.enqueue(
                    job_type="backlink_execute_action",
                    payload_json=json.dumps(resume_payload),
                    priority=35,
                    idempotency_key=f"backlink_resume:{action_id}:{now.strftime('%Y%m%d%H%M%S')}",
                )
                await uow.outbox.emit(
                    "ws.broadcast",
                    {"type": "backlink_action.updated", "payload": updated},
                )
                return {"action": (await self._enrich_actions([updated]))[0] if updated else action, "job": job}

        try:
            executed = await self.execute_action(
                action_id,
                actor_id=actor_id,
                actor_scopes=actor_scopes,
                correlation_id=correlation_id,
                cdp_url=active_cdp,
                preferred_tab_id=bound_tab_id,
            )
            return {"action": executed, "job": None}
        finally:
            if active_cdp and cdp_url is None:
                await self._browser_use.close_interactive_handoff(action_id)

    async def clear_domain_session(
        self,
        target_domain: str,
        *,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Delete stored encrypted browser cookies/credentials and disk profile for a domain."""
        clean_dom = target_domain.strip().lower().removeprefix("www.")
        if not clean_dom:
            raise ValidationError("Invalid domain")
        self._browser_use.clear_domain_profile(clean_dom)
        async with self._uow_factory() as uow:
            deleted = await uow.backlink_sessions.delete_by_domain(clean_dom)
            td_row = await uow.target_domains.get_by_domain(clean_dom)
            if td_row is not None and td_row.get("auth_state") == SiteAuthState.LOGGED_IN.value:
                await uow.target_domains.update_fields(
                    int(td_row["id"]),
                    auth_state=SiteAuthState.LOGIN_REQUIRED.value,
                    auto_run_supported=False,
                    auth_checked_at=utcnow(),
                )
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="backlink_session.cleared",
                entity_type="backlink_browser_session",
                entity_id=clean_dom,
                after={"deleted": deleted},
            )
        return {"target_domain": clean_dom, "deleted": deleted}

    async def reveal_portal_credentials(
        self,
        action_id: int,
        *,
        actor_id: str,
        actor_scopes: set[str],
        correlation_id: str,
    ) -> dict[str, Any]:
        """Owner-only reveal of auto-generated portal credentials stored in VaultCrypto."""
        if "agent:mcp" in actor_scopes or "outreach:approve" not in actor_scopes:
            raise PolicyDeniedError(
                "OWNER_CREDENTIALS_FORBIDDEN",
                "Only owner/dashboard principals may reveal portal credentials",
            )
        action = await self.get_action(action_id)
        async with self._uow_factory() as uow:
            cred_row = await uow.portal_credentials.find_by_backlink_action_id(action_id)
        if cred_row is not None and self._credentials is not None:
            revealed = await self._credentials.reveal_credential(
                int(cred_row["id"]),
                actor_id=actor_id,
                actor_scopes=actor_scopes,
                correlation_id=correlation_id,
            )
            if revealed.get("password"):
                return {
                    "target_domain": action["target_domain"],
                    "username": revealed.get("username") or revealed.get("login_email") or "",
                    "password": revealed["password"],
                }
        _, username, password = await self._load_domain_session(
            target_domain=str(action["target_domain"]),
            workspace_account_id=None,
        )
        if not password:
            raise NotFoundError(f"No stored portal credentials for {action['target_domain']}")
        async with self._uow_factory() as uow:
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=",".join(sorted(actor_scopes)),
                action="backlink_session.credentials_revealed",
                entity_type="backlink_browser_session",
                entity_id=str(action["target_domain"]),
                after={"action_id": action_id},
            )
        return {
            "target_domain": action["target_domain"],
            "username": username or "",
            "password": password,
        }

    async def retry_failed_actions(
        self,
        *,
        action_ids: list[int] | None = None,
        funnel: str | None = None,
        include_approved: bool = True,
        execute_now: bool = False,
        actor_id: str = "dashboard:owner",
        actor_scopes: set[str] | None = None,
        correlation_id: str = "backlink-retry-failed",
    ) -> dict[str, Any]:
        """Reset failed (and optionally stalled approved) actions and re-queue/execute them."""
        scopes = actor_scopes or {"dashboard:write", "outreach:approve"}
        if action_ids:
            candidates = [await self.get_action(int(aid)) for aid in action_ids]
            candidates = [
                row
                for row in candidates
                if row["status"] == BacklinkActionStatus.FAILED.value
                or (include_approved and row["status"] == BacklinkActionStatus.APPROVED.value)
            ]
        else:
            failed_rows, _ = await self.list_actions(
                funnel=funnel or "all",
                status=BacklinkActionStatus.FAILED.value,
                limit=100,
            )
            approved_rows: list[dict[str, Any]] = []
            if include_approved:
                approved_rows, _ = await self.list_actions(
                    funnel=funnel or "all",
                    status=BacklinkActionStatus.APPROVED.value,
                    limit=100,
                )
            candidates = [*failed_rows, *approved_rows]

        paused_funnels: set[str] = set()
        if not action_ids and not funnel:
            async with self._uow_factory() as uow:
                paused_funnels = await self._active_paused_funnels_in_uow(uow)

        retried_ids: list[int] = []
        executed_count = 0
        errors: list[dict[str, Any]] = []
        now = utcnow()

        for row in candidates:
            aid = int(row["id"])
            if paused_funnels and str(row.get("funnel") or "") in paused_funnels:
                continue
            try:
                if row["status"] == BacklinkActionStatus.FAILED.value:
                    async with self._uow_factory() as uow:
                        updated = await uow.backlinks.update_fields(
                            aid,
                            status=BacklinkActionStatus.APPROVED.value,
                            needs_human_reason=None,
                            approved_by=row.get("approved_by") or actor_id,
                            approved_at=row.get("approved_at") or now,
                        )
                        await uow.backlinks.append_log(
                            aid,
                            {"event": "retry_reset", "actor": actor_id},
                        )
                        if not execute_now:
                            await uow.jobs.enqueue(
                                job_type="backlink_execute_action",
                                payload_json=json.dumps({"action_id": aid}),
                                priority=40,
                                idempotency_key=f"backlink_retry:{aid}:{now.strftime('%Y%m%d%H%M%S')}",
                            )
                        await uow.outbox.emit(
                            "ws.broadcast",
                            {"type": "backlink_action.updated", "payload": updated},
                        )
                elif not execute_now:
                    async with self._uow_factory() as uow:
                        await uow.jobs.enqueue(
                            job_type="backlink_execute_action",
                            payload_json=json.dumps({"action_id": aid}),
                            priority=40,
                            idempotency_key=f"backlink_requeue:{aid}:{now.strftime('%Y%m%d%H%M%S')}",
                        )
                retried_ids.append(aid)

                if execute_now:
                    await self.execute_action(
                        aid,
                        actor_id=actor_id,
                        actor_scopes=scopes,
                        correlation_id=correlation_id,
                    )
                    executed_count += 1
            except Exception as exc:
                errors.append({"action_id": aid, "error": str(exc)})

        return {
            "retried_count": len(retried_ids),
            "executed_count": executed_count,
            "retried_ids": retried_ids,
            "errors": errors,
        }

    async def retry_transient_failures(
        self,
        *,
        max_retries: int = 3,
        actor_id: str = "worker:retry_transient",
    ) -> dict[str, Any]:
        """Re-queue transient LLM/network/timeout failures while never retrying permanent blocks or CAPTCHAs."""
        async with self._uow_factory() as uow:
            failed_rows, _ = await uow.backlinks.list_filtered(
                status=BacklinkActionStatus.FAILED.value, limit=100
            )
            human_rows, _ = await uow.backlinks.list_filtered(
                status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value, limit=100
            )

        permanent_markers = (
            "captcha",
            "turnstile",
            "oauth_login",
            "robots_disallowed",
            "dead_404",
            "manual_form_review",
            "reciprocal_link_required",
        )
        retried_ids: list[int] = []
        skipped_permanent = 0
        now = utcnow()
        for idx, row in enumerate([*failed_rows, *human_rows]):
            aid = int(row["id"])
            reason = str(row.get("needs_human_reason") or "").lower()
            retries = int(row.get("retry_count") or 0)
            if retries >= max_retries or any(pm in reason for pm in permanent_markers):
                skipped_permanent += 1
                continue
            if not is_transient_llm_error(reason) and row.get("status") != BacklinkActionStatus.FAILED.value:
                skipped_permanent += 1
                continue
            async with self._uow_factory() as uow:
                updated = await uow.backlinks.update_fields(
                    aid,
                    status=BacklinkActionStatus.APPROVED.value,
                    needs_human_reason=None,
                    retry_count=retries + 1,
                    approved_by=row.get("approved_by") or actor_id,
                    approved_at=row.get("approved_at") or now,
                )
                await uow.backlinks.append_log(
                    aid, {"event": "transient_retry_requeued", "retry_count": retries + 1}
                )
                await uow.jobs.enqueue(
                    job_type="backlink_execute_action",
                    payload_json=json.dumps({"action_id": aid}),
                    priority=45,
                    scheduled_at=now + timedelta(seconds=20 * idx),
                    idempotency_key=f"transient_retry:{aid}:{retries + 1}",
                )
                await uow.outbox.emit(
                    "ws.broadcast", {"type": "backlink_action.updated", "payload": updated}
                )
                await uow.commit()
            retried_ids.append(aid)

        return {
            "retried_count": len(retried_ids),
            "retried_ids": retried_ids,
            "skipped_permanent": skipped_permanent,
        }

    async def build_and_send_human_digest(self) -> dict[str, Any]:
        """Emit one consolidated daily digest of needs_human_action and pending_approval actions."""
        async with self._uow_factory() as uow:
            human_rows, human_total = await uow.backlinks.list_filtered(
                status=BacklinkActionStatus.NEEDS_HUMAN_ACTION.value, limit=25
            )
            pending_rows, pending_total = await uow.backlinks.list_filtered(
                status=BacklinkActionStatus.PENDING_APPROVAL.value, limit=25
            )
            if human_total == 0 and pending_total == 0:
                return {"sent": False, "reason": "empty_queue", "human_total": 0, "pending_total": 0}

            base = self._settings.public_base_url.rstrip("/")
            lines: list[str] = [
                f"Needs Human ({human_total}) | Pending Approval ({pending_total})",
            ]
            for r in human_rows[:10]:
                aid = int(r["id"])
                lines.append(
                    f"- [HUMAN #{aid}] {r.get('target_domain')} ({r.get('needs_human_reason') or 'review'}) -> {base}/backlinks?action={aid}"
                )
            for r in pending_rows[:10]:
                aid = int(r["id"])
                lines.append(
                    f"- [APPROVE #{aid}] {r.get('target_domain')} ({r.get('funnel')}) -> {base}/backlinks?action={aid}"
                )

            await uow.outbox.emit(
                "telegram.alert",
                {
                    "severity": "info",
                    "title": "OAS Daily Backlink Human Digest",
                    "details": "\n".join(lines),
                },
            )
            await uow.commit()
        return {"sent": True, "human_total": human_total, "pending_total": pending_total}

    async def run_automation_cycle(
        self,
        *,
        funnels: list[str] | None = None,
        seed_topic: str = "online converter utilities",
        tool_slug: str | None = None,
        limit_per_funnel: int = 5,
        discovery_source: str = "auto",
        preview_new: bool | None = None,
        approve_eligible: bool = False,
        execute_approved: bool | None = None,
        retry_failed: bool = False,
        actor_id: str = "worker:backlinks",
        actor_scopes: set[str] | None = None,
        correlation_id: str = "backlink-automation",
    ) -> dict[str, Any]:
        """Run end-to-end funnel automation: rotate seed -> discover -> preflight -> preview -> approve -> fan-out."""
        cfg = await self._config_service.get_runtime_config()
        scopes = actor_scopes or {"worker"}
        scope_str = ",".join(sorted(scopes))
        eff_seed_topic = seed_topic
        eff_tool_slug = tool_slug
        if eff_seed_topic.strip().lower() == "auto":
            rot_topic, rot_slug = await self._next_seed_context()
            eff_seed_topic = rot_topic
            if eff_tool_slug is None:
                eff_tool_slug = rot_slug

        target_funnels = funnels or [
            BacklinkFunnel.BRAND_PROFILE.value,
            BacklinkFunnel.DIRECTORY_LAUNCHPAD.value,
            BacklinkFunnel.CONTACT_FORM.value,
            BacklinkFunnel.GITHUB_AWESOME.value,
            BacklinkFunnel.LISTICLE_ROUNDUP.value,
            BacklinkFunnel.EMBED_WIDGET.value,
            BacklinkFunnel.DIGITAL_PR.value,
            BacklinkFunnel.SYNDICATION_RECLAIM.value,
            BacklinkFunnel.DEV_MARKETPLACE.value,
            BacklinkFunnel.WIKI_CITATION.value,
            BacklinkFunnel.DATASET_MAGNET.value,
        ]

        retried_summary: dict[str, Any] | None = None
        if retry_failed:
            retried_summary = await self.retry_failed_actions(
                execute_now=False,
                actor_id=actor_id,
                actor_scopes=scopes,
                correlation_id=correlation_id,
            )

        discovered_total = 0
        dedup_total = 0
        new_browser_ids: list[int] = []
        new_action_ids: list[int] = []
        discover_results: list[dict[str, Any]] = []

        for fn_name in target_funnels:
            try:
                res = await self.discover_funnel(
                    funnel=fn_name,
                    seed_topic=eff_seed_topic,
                    limit=limit_per_funnel,
                    tool_slug=eff_tool_slug,
                    discovery_source=discovery_source,
                    actor_id=actor_id,
                    actor_scope=scope_str,
                    correlation_id=correlation_id,
                )
                discovered_total += int(res.get("created") or 0)
                dedup_total += int(res.get("deduplicated") or 0)
                discover_results.append(
                    {
                        "funnel": fn_name,
                        "created": res.get("created", 0),
                        "deduplicated": res.get("deduplicated", 0),
                    }
                )
                for act in res.get("actions") or []:
                    aid = int(act["id"])
                    new_action_ids.append(aid)
                    if (
                        act.get("status")
                        in {
                            BacklinkActionStatus.DISCOVERED.value,
                            BacklinkActionStatus.PENDING_APPROVAL.value,
                        }
                        and act.get("action_type") in _BROWSER_ACTION_TYPES
                    ):
                        new_browser_ids.append(aid)
            except Exception as exc:
                discover_results.append({"funnel": fn_name, "error": str(exc)})

        preflighted_count = 0
        if self._funnel_checker is not None:
            for aid in new_action_ids[: max(10, limit_per_funnel * 2)]:
                try:
                    await self._funnel_checker.check_funnel_preflight(aid)
                    preflighted_count += 1
                except Exception:
                    continue

        do_preview = cfg.funnel_auto_preview_enabled if preview_new is None else bool(preview_new)
        previewed_count = 0
        preview_errors: list[dict[str, Any]] = []
        browser_llm_unavailable = False
        if do_preview and cfg.browser_use_enabled and (
            cfg.browser_use_driver in {"human", "hermes"} or self._browser_use.is_available()
        ):
            llm_probe = await self._browser_use.probe_llm_health()
            if not llm_probe.get("ok"):
                browser_llm_unavailable = True
            else:
                for aid in new_browser_ids[:limit_per_funnel]:
                    try:
                        await self.prepare_browser_preview(
                            aid,
                            actor_id=actor_id,
                            actor_scope=scope_str,
                            actor_scopes=scopes,
                            is_auto_cycle=True,
                            correlation_id=correlation_id,
                        )
                        previewed_count += 1
                    except PolicyDeniedError:
                        continue
                    except Exception as exc:
                        preview_errors.append({"action_id": aid, "error": str(exc)})

        approved_count = 0
        if (
            approve_eligible
            or cfg.autonomy_tier.value == "full_autopilot"
            or (
                cfg.autonomy_tier.value in {"tier2", "tier3"}
                and (cfg.funnel_auto_approve_safe_directories or cfg.auto_execute_awesome_draft_prs)
            )
        ):
            disc_rows, _ = await self.list_actions(
                status=BacklinkActionStatus.DISCOVERED.value,
                limit=max(10, limit_per_funnel * 2),
            )
            pending_rows, _ = await self.list_actions(
                status=BacklinkActionStatus.PENDING_APPROVAL.value,
                limit=max(10, limit_per_funnel * 3),
            )
            for row in [*disc_rows, *pending_rows]:
                try:
                    await self.approve_action(
                        int(row["id"]),
                        enqueue_execution=False,
                        actor_id=actor_id,
                        actor_scopes=scopes,
                        is_auto_cycle=True,
                        correlation_id=correlation_id,
                    )
                    approved_count += 1
                except PolicyDeniedError:
                    continue
                except Exception:
                    continue

        do_exec = cfg.funnel_auto_execute_approved if execute_approved is None else bool(execute_approved)
        executed_count = 0
        exec_errors: list[dict[str, Any]] = []
        if do_exec:
            approved_rows, _ = await self.list_actions(
                status=BacklinkActionStatus.APPROVED.value,
                limit=max(5, limit_per_funnel * 2),
            )
            now_exec = utcnow()
            day_slot = now_exec.strftime("%Y%m%d")
            async with self._uow_factory() as uow:
                paused_funnels = await self._active_paused_funnels_in_uow(uow)
                for idx, row in enumerate(approved_rows[: max(5, limit_per_funnel)]):
                    aid = int(row["id"])
                    if str(row.get("funnel") or "") in paused_funnels:
                        continue
                    if str(row.get("funnel_check_status") or "") in {
                        "dead_404",
                        "blocked",
                        "robots_disallowed",
                        "toxic_link_farm",
                        "github_fork_disabled",
                    }:
                        continue
                    try:
                        await uow.jobs.enqueue(
                            job_type="backlink_execute_action",
                            payload_json=json.dumps({"action_id": aid}),
                            priority=45,
                            scheduled_at=now_exec + timedelta(seconds=15 * idx),
                            idempotency_key=f"auto_exec:{aid}:{day_slot}",
                        )
                        executed_count += 1
                    except Exception as exc:
                        exec_errors.append({"action_id": aid, "error": str(exc)})
                await uow.commit()

        return {
            "funnels": target_funnels,
            "seed_topic": eff_seed_topic,
            "tool_slug": eff_tool_slug,
            "discovered_created": discovered_total,
            "deduplicated": dedup_total,
            "preflighted": preflighted_count,
            "previewed": previewed_count,
            "browser_llm_unavailable": browser_llm_unavailable,
            "approved": approved_count,
            "executed": executed_count,
            "retried": retried_summary,
            "funnel_breakdown": discover_results,
            "errors": [*preview_errors, *exec_errors],
        }

    async def browse_free(
        self,
        *,
        queries: list[str] | None = None,
        seed_urls: list[str] | None = None,
        target_url: str | None = None,
        task_prompt: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Run browser-use LLM agent browsing for discovery or single-page inspection."""
        cfg = await self._config_service.get_runtime_config()
        if not cfg.browser_use_enabled:
            raise PolicyDeniedError(
                "BROWSER_USE_DISABLED",
                "Enable browser_use in Backlink Funnels or Settings before running browser tools.",
            )
        if queries or seed_urls:
            return await self._browser_use.discover_with_browser(
                queries=queries,
                seed_urls=seed_urls,
                limit=limit,
                enabled=cfg.browser_use_enabled,
                headless=cfg.browser_use_headless,
            )
        if target_url:
            kit = await self.get_brand_kit()
            res = await self._browser_use.run_task(
                action_id=0,
                target_url=target_url,
                task_prompt=task_prompt or f"Inspect {target_url} and list form fields and submission requirements.",
                dry_run=True,
                enabled=cfg.browser_use_enabled,
                headless=cfg.browser_use_headless,
                form_data=kit,
            )
            return {
                "available": res.available,
                "success": res.success,
                "needs_human_action": res.needs_human_action,
                "human_reason": res.human_reason,
                "detected_fields": res.detected_fields,
                "requires_reciprocal_link": res.requires_reciprocal_link,
                "extracted_url": res.extracted_url,
                "summary": res.summary,
                "screenshot_path": res.screenshot_path,
                "error": res.error,
            }
        raise ValidationError("Provide either queries/seed_urls for discovery or target_url for page inspection")

    async def hermes_browser_open(
        self,
        *,
        url: str | None = None,
        action_id: int | None = None,
        actor_id: str = "mcp:hermes",
    ) -> dict[str, Any]:
        """Open a direct CDP browser session for Hermes MCP (zero extra .env LLM calls)."""
        if self._hermes_browser is None:
            raise ValidationError("Hermes browser driver is not initialized")

        cfg = await self._config_service.get_runtime_config()
        if not cfg.browser_use_enabled:
            raise PolicyDeniedError(
                "BROWSER_USE_DISABLED",
                "Enable browser_use in Backlink Funnels or Settings before running browser tools.",
            )

        action: dict[str, Any] | None = None
        if action_id is not None:
            action = await self.get_action(int(action_id))
            if cfg.browser_use_daily_limit > 0:
                day_pt = current_pacific_date_str()
                async with self._uow_factory() as uow:
                    b_ok, b_used = await uow.config.consume_daily_quota(
                        "browser_use",
                        day_pt,
                        limit=cfg.browser_use_daily_limit,
                        actor_id=actor_id,
                    )
                if not b_ok:
                    raise PolicyDeniedError(
                        "BROWSER_USE_DAILY_CAP_REACHED",
                        f"Daily browser-use quota ({b_used}/{cfg.browser_use_daily_limit}) reached",
                    )

        target_url = (url or (str(action["target_url"]) if action else "")).strip()
        if not target_url:
            raise ValidationError("Provide either 'url' or a valid 'action_id'")
        target_domain = str(action["target_domain"]) if action else canonical_domain(target_url)

        acct_id: int | None = None
        if cfg.browser_use_otp_enabled and self._otp_broker is not None:
            otp_acct = await self._otp_broker.resolve_otp_account(
                preferred_label=cfg.browser_use_otp_account_label
            )
            if otp_acct is not None:
                acct_id = otp_acct.account_id

        storage_state_json, _, _ = await self._load_domain_session(
            target_domain=target_domain,
            workspace_account_id=acct_id,
        )
        opened = await self._hermes_browser.open_session(
            url=target_url,
            action_id=action_id,
            target_domain=target_domain,
            runtime_config=cfg,
            storage_state_json=storage_state_json,
            workspace_account_id=acct_id,
        )
        session_id = str(opened["session_id"])
        self._hermes_session_meta[session_id] = {
            "action_id": action_id,
            "target_domain": target_domain,
            "workspace_account_id": acct_id,
            "actor_id": actor_id,
        }
        kit = await self.get_brand_kit()
        form_hints = (
            self._build_browser_form_data(dict(action.get("payload") or {}), kit)
            if action is not None
            else kit
        )
        return {**opened, "form_data": form_hints}

    async def hermes_browser_inspect(
        self, session_id: str, *, capture_screenshot: bool = False
    ) -> dict[str, Any]:
        """Inspect DOM controls, text, and CAPTCHA indicators on an active Hermes browser session."""
        if self._hermes_browser is None:
            raise ValidationError("Hermes browser driver is not initialized")
        return await self._hermes_browser.inspect_session(
            session_id,
            capture_screenshot=capture_screenshot,
        )

    async def hermes_browser_act(
        self,
        session_id: str,
        *,
        action: str,
        selector: str | None = None,
        value: str | None = None,
        x: int | None = None,
        y: int | None = None,
        key: str | None = None,
        url: str | None = None,
        wait_seconds: float = 1.0,
    ) -> dict[str, Any]:
        """Execute one guarded action (goto/fill/select/click/press/scroll/wait) on a Hermes session."""
        if self._hermes_browser is None:
            raise ValidationError("Hermes browser driver is not initialized")
        return await self._hermes_browser.act(
            session_id,
            action=action,
            selector=selector,
            value=value,
            x=x,
            y=y,
            key=key,
            url=url,
            wait_seconds=wait_seconds,
        )

    async def hermes_browser_fetch_otp(
        self, session_id: str, *, hint: str = ""
    ) -> dict[str, Any]:
        """Poll Workspace Gmail OTP/verification email for the active Hermes browser session."""
        if self._hermes_browser is None:
            raise ValidationError("Hermes browser driver is not initialized")
        cfg = await self._config_service.get_runtime_config()
        return await self._hermes_browser.fetch_otp(
            session_id,
            hint=hint,
            runtime_config=cfg,
        )

    async def hermes_browser_finish(
        self,
        session_id: str,
        *,
        outcome: str = "completed",
        result_url: str | None = None,
        needs_human_reason: str | None = None,
        summary: str | None = None,
        detected_fields: list[str] | None = None,
        actor_id: str = "mcp:hermes",
        actor_scopes: set[str] | None = None,
        correlation_id: str = "hermes-browser-finish",
    ) -> dict[str, Any]:
        """Close a Hermes browser session, persist cookies/screenshot, and enforce Tier 1 RBAC."""
        if self._hermes_browser is None:
            raise ValidationError("Hermes browser driver is not initialized")

        outcome_norm = (outcome or "completed").strip().lower()
        allowed_outcomes = {"completed", "previewed", "submitted", "needs_human", "failed", "aborted"}
        if outcome_norm not in allowed_outcomes:
            raise ValidationError(
                f"Invalid browser_session_close outcome '{outcome}'. Allowed: {sorted(allowed_outcomes)}"
            )

        meta = self._hermes_session_meta.get(session_id) or {}
        action_id_raw = meta.get("action_id")
        action: dict[str, Any] | None = None
        policy_error: PolicyDeniedError | None = None
        scopes = actor_scopes or {"agent:mcp"}

        if outcome_norm == "submitted":
            if action_id_raw is None:
                raise ValidationError("Cannot mark outcome='submitted' without a bound action_id")
            action = await self.get_action(int(action_id_raw))
            cfg = await self._config_service.get_runtime_config()
            ctx = await self._build_policy_context(
                action=action,
                actor_id=actor_id,
                actor_scopes=scopes,
            )
            decision = GuardrailPolicyEngine.evaluate("backlink_action.execute", ctx, cfg)
            if not decision.allowed:
                policy_error = PolicyDeniedError(decision.code, decision.reason)
        elif action_id_raw is not None:
            action = await self.get_action(int(action_id_raw))

        closed = await self._hermes_browser.close_session(
            session_id,
            capture_proof=(
                action_id_raw is not None
                or outcome_norm in {"completed", "previewed", "submitted"}
            ),
        )
        self._hermes_session_meta.pop(session_id, None)

        effective_action_id = action_id_raw if action_id_raw is not None else closed.get("action_id")
        if effective_action_id is not None and action is None:
            action = await self.get_action(int(effective_action_id))

        target_domain = str(
            (action["target_domain"] if action is not None else meta.get("target_domain"))
            or closed.get("target_domain")
            or ""
        )
        acct_id = meta.get("workspace_account_id") or closed.get("workspace_account_id")
        storage_state_json = closed.get("storage_state_json")
        if storage_state_json and target_domain:
            await self._save_domain_session(
                target_domain=target_domain,
                workspace_account_id=acct_id,
                ttl_hours=self._settings.browser_use_session_ttl_hours,
                storage_state_json=str(storage_state_json),
            )

        if policy_error is not None:
            if effective_action_id is not None:
                async with self._uow_factory() as uow:
                    await uow.backlinks.append_log(
                        int(effective_action_id),
                        {
                            "event": "hermes_browser_submit_denied",
                            "code": policy_error.code,
                            "reason": policy_error.reason,
                            "driver": "hermes",
                        },
                    )
            raise policy_error

        updated: dict[str, Any] | None = None
        if action is not None:
            aid = int(action["id"])
            now = utcnow()
            captcha_hit = bool(closed.get("captcha_detected"))
            new_status = str(action["status"])
            reason_val: str | None = action.get("needs_human_reason")
            paused_url: str | None = action.get("last_paused_url")
            resolved_result_url: str | None = result_url or action.get("result_url")

            if outcome_norm == "submitted":
                new_status = BacklinkActionStatus.SUBMITTED.value
                reason_val = None
                paused_url = None
                resolved_result_url = (
                    result_url or closed.get("last_url") or action.get("result_url") or action["target_url"]
                )
            elif outcome_norm == "needs_human" or (captcha_hit and outcome_norm != "failed"):
                new_status = BacklinkActionStatus.NEEDS_HUMAN_ACTION.value
                reason_val = needs_human_reason or ("captcha" if captcha_hit else "manual_verification")
                paused_url = result_url or closed.get("last_url") or action["target_url"]
                resolved_result_url = action.get("result_url")
            elif outcome_norm == "failed":
                new_status = BacklinkActionStatus.FAILED.value
                reason_val = (needs_human_reason or summary or "hermes_browser_failed")[:80]
                paused_url = None
                resolved_result_url = action.get("result_url")

            judgement_payload = action.get("judgement_json")
            if summary or detected_fields:
                judgement_payload = json.dumps(
                    {
                        "driver": "hermes",
                        "summary": summary or "",
                        "detected_fields": detected_fields or [],
                        "outcome": outcome_norm,
                    }
                )

            async with self._uow_factory() as uow:
                updated = await uow.backlinks.update_fields(
                    aid,
                    status=new_status,
                    screenshot_path=closed.get("screenshot_path") or action.get("screenshot_path"),
                    judgement_json=judgement_payload,
                    result_url=resolved_result_url,
                    needs_human_reason=reason_val,
                    last_paused_url=paused_url,
                    submitted_at=now if new_status == BacklinkActionStatus.SUBMITTED.value else action.get("submitted_at"),
                    steps_taken=int(action.get("steps_taken") or 0) + int(closed.get("steps_taken") or 0),
                )
                await uow.backlinks.append_log(
                    aid,
                    {
                        "event": "hermes_browser_session",
                        "driver": "hermes",
                        "outcome": outcome_norm,
                        "status": new_status,
                        "needs_human_reason": reason_val,
                        "detected_fields": detected_fields or [],
                        "summary": summary,
                    },
                )
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=",".join(sorted(scopes)),
                    action=f"backlink_action.hermes_{outcome_norm}",
                    entity_type="backlink_action",
                    entity_id=aid,
                    after={"status": new_status, "driver": "hermes"},
                )
                if new_status == BacklinkActionStatus.SUBMITTED.value:
                    await schedule_backlink_action_checks_in_uow(
                        uow, action_id=aid, submitted_at=now
                    )
                elif new_status == BacklinkActionStatus.NEEDS_HUMAN_ACTION.value:
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "info",
                            "title": f"Owner Handoff Needed (Hermes): {action['target_domain']}",
                            "details": (
                                f"Hermes paused Action #{aid} ('{reason_val}'). Open Live Browser to assist."
                            ),
                        },
                    )
                await uow.outbox.emit(
                    "ws.broadcast",
                    {"type": "backlink_action.updated", "payload": updated},
                )

        return {
            **{k: v for k, v in closed.items() if k != "storage_state_json"},
            "session_saved": bool(storage_state_json),
            "outcome": outcome_norm,
            "action": (await self._enrich_actions([updated]))[0] if updated else None,
        }

    @staticmethod
    async def _active_paused_funnels_in_uow(uow: Any) -> set[str]:
        entries = await uow.agents.list_context_entries(categories=["funnel_cooldown"], limit=25)
        paused: set[str] = set()
        for entry in entries:
            try:
                parsed = json.loads(entry.get("payload_json") or "{}")
            except ValueError:
                continue
            if isinstance(parsed, dict) and parsed.get("funnel"):
                paused.add(str(parsed["funnel"]))
        return paused

    async def _handle_github_pr_execution_block(
        self,
        *,
        action: dict[str, Any],
        payload: dict[str, Any],
        slug: str,
        file_path: str,
        exc: Exception,
        now: Any,
    ) -> dict[str, Any]:
        """Transition blocked GitHub PR actions out of 'approved' so Atlas/workers never retry-loop."""
        action_id = int(action["id"])
        default_branch = (
            getattr(exc, "default_branch", None)
            or str(payload.get("default_branch") or "main")
        )
        clean_file = file_path.lstrip("/")
        manual_edit_url = f"https://github.com/{slug}/edit/{default_branch}/{clean_file}"

        err_code = str(getattr(exc, "code", "") or "")
        http_status = (
            exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        )
        is_unavailable = err_code == "GITHUB_REPO_ARCHIVED" or http_status in {404, 410}

        if is_unavailable:
            new_status = BacklinkActionStatus.REJECTED.value
            reason_key = "github_repo_unavailable"
            paused_url = None
        else:
            new_status = BacklinkActionStatus.NEEDS_HUMAN_ACTION.value
            if err_code == "GITHUB_FORK_FORBIDDEN" or http_status == 403:
                reason_key = "github_fork_forbidden"
            elif err_code == "GITHUB_FORK_DISABLED":
                reason_key = "github_fork_disabled"
            else:
                reason_key = "github_pr_manual_required"
            paused_url = manual_edit_url

        updated_payload = {
            **payload,
            "manual_edit_url": manual_edit_url,
            "fork_error": str(exc)[:300],
        }
        async with self._uow_factory() as uow:
            updated = await uow.backlinks.update_fields(
                action_id,
                status=new_status,
                needs_human_reason=reason_key[:80],
                last_paused_url=paused_url,
                payload_json=json.dumps(updated_payload),
            )
            await uow.backlinks.append_log(
                action_id,
                {
                    "event": "github_pr_blocked",
                    "status": new_status,
                    "reason": reason_key,
                    "error": str(exc)[:300],
                    "manual_edit_url": manual_edit_url,
                },
            )
            if reason_key == "github_fork_forbidden":
                paused_funnels = await self._active_paused_funnels_in_uow(uow)
                if BacklinkFunnel.GITHUB_AWESOME.value not in paused_funnels:
                    await uow.agents.add_context_entry(
                        author_agent_slug="forge",
                        category="funnel_cooldown",
                        entity_type="backlink_action",
                        entity_id=action_id,
                        summary_text=(
                            "Paused automated github_awesome PR execution for 24h: GitHub token "
                            "returned 403 on /forks (use a classic PAT with public_repo scope)."
                        ),
                        payload_json=json.dumps(
                            {
                                "funnel": BacklinkFunnel.GITHUB_AWESOME.value,
                                "reason": "github_fork_forbidden",
                            }
                        ),
                        importance=9,
                        expires_at=now + timedelta(hours=24),
                    )
                    await uow.outbox.emit(
                        "telegram.alert",
                        {
                            "severity": "warning",
                            "title": "GitHub Awesome PRs Paused (403 Forbidden on /forks)",
                            "details": (
                                f"Action #{action_id} ({slug}) moved to Human Gate. "
                                "Update OAS_GITHUB_TOKEN to a classic PAT with 'public_repo' scope "
                                "to re-enable automatic forks."
                            ),
                        },
                    )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "backlink_action.updated", "payload": updated},
            )
        return (await self._enrich_actions([updated]))[0] if updated else action
