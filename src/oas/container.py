"""Application composition root wiring DB, infra adapters, and services."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from oas.agents.oas_db_accessor import OasDbToolAccessor
from oas.config import DynamicConfigStore, Settings, get_settings
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.uow import UoWFactory, make_uow_factory
from oas.infra.browser_use_adapter import BrowserUseAdapter
from oas.infra.cdp_browser_driver import CdpBrowserDriver
from oas.infra.email_verifier import EmailVerifier, MxProbeLimiter
from oas.infra.embedding_client import EmbeddingClient
from oas.infra.ga4_client import Ga4Client
from oas.infra.github_sync import GitHubSyncClient
from oas.infra.gmail_client import WorkspaceApiClient
from oas.infra.google_keyword_planner_client import GoogleKeywordPlannerClient
from oas.infra.gsc_client import GscClient
from oas.infra.http_safe import SafeHttpClient
from oas.infra.llm_gateway import LlmGateway
from oas.infra.lychee_adapter import LycheeAdapter
from oas.infra.pagespeed_client import PageSpeedClient
from oas.infra.politeness import DomainPolitenessLimiter
from oas.infra.redis_client import EventBusClient
from oas.infra.search_providers import SearchRouter
from oas.infra.seo_auditor import SeoAuditor
from oas.infra.seo_intel_provider import SeoIntelProvider, build_seo_intel_provider
from oas.infra.shared_browser_manager import SharedBrowserManager
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.infra.site_adapters.git_updater import GitUpdaterAdapter
from oas.infra.site_adapters.mariadb_catalog import MariaDBCatalogAdapter
from oas.infra.site_adapters.static_catalog import StaticJsonCatalogAdapter
from oas.infra.site_adapters.toolbox24_api import Toolbox24AdminApiClient
from oas.infra.spa_renderer import SpaRenderer
from oas.infra.telegram_client import TelegramHttpClient
from oas.infra.toolbox24_db_api import Toolbox24DbApiClient
from oas.infra.vault import VaultCrypto
from oas.infra.workspace_ops_sync import WorkspaceOpsSyncClient
from oas.services.analytics_service import AnalyticsService
from oas.services.auth_service import AuthService
from oas.services.backlink_funnel_service import BacklinkFunnelService
from oas.services.backup_service import BackupService
from oas.services.closed_loop_service import ClosedLoopService
from oas.services.config_service import ConfigService
from oas.services.credential_service import CredentialService
from oas.services.discovery_service import DiscoveryService
from oas.services.domain_prospect_service import DomainProspectService
from oas.services.draft_service import DraftService
from oas.services.email_verification_service import EmailVerificationService
from oas.services.engineering_service import EngineeringService
from oas.services.funnel_checker_service import FunnelCheckerService
from oas.services.goal_service import GoalService
from oas.services.health_service import HealthService
from oas.services.inbox_service import InboxService
from oas.services.job_service import JobService
from oas.services.keyword_research_service import KeywordResearchService
from oas.services.meeting_service import MeetingService
from oas.services.memory_rag_service import MemoryRagService
from oas.services.orchestrator_service import OrchestratorService
from oas.services.outreach_service import OutreachService
from oas.services.prospect_service import ProspectService
from oas.services.reporting_service import ReportingService
from oas.services.seo_audit_service import SeoAuditService
from oas.services.shared_browser_service import SharedBrowserService
from oas.services.shared_context_service import SharedContextService
from oas.services.suppression_service import SuppressionService
from oas.services.sync_guard import SyncGuard
from oas.services.system_update_service import SystemUpdateService
from oas.services.tool_orchestration_service import ToolPageOrchestrationService
from oas.services.updater_service import UpdaterService
from oas.services.watchdog_service import WatchdogService
from oas.services.workspace_service import WorkspaceService
from oas.services.workspace_sync_service import WorkspaceSyncService


@dataclass
class ServiceContainer:
    """Explicit dependency graph shared across API, MCP, Worker, and Telegram."""

    settings: Settings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    uow_factory: UoWFactory
    config_store: DynamicConfigStore
    bus: EventBusClient
    vault: VaultCrypto
    catalog: SiteCatalogAdapter
    telegram: TelegramHttpClient
    gmail: WorkspaceApiClient
    ga4: Ga4Client
    gsc: GscClient
    google_keyword_planner: GoogleKeywordPlannerClient
    pagespeed: PageSpeedClient
    search_router: SearchRouter
    seo_intel: SeoIntelProvider
    email_verifier: EmailVerifier
    lychee: LycheeAdapter
    seo_auditor: SeoAuditor
    ops_sync: WorkspaceOpsSyncClient
    github: GitHubSyncClient
    browser_use: BrowserUseAdapter
    cdp_browser: CdpBrowserDriver
    shared_browser: SharedBrowserService
    auth: AuthService
    config: ConfigService
    workspaces: WorkspaceService
    suppression: SuppressionService
    domains: DomainProspectService
    credentials: CredentialService
    prospects: ProspectService
    email_verification: EmailVerificationService
    discovery: DiscoveryService
    backlinks: BacklinkFunnelService
    drafts: DraftService
    outreach: OutreachService
    updater: UpdaterService
    inbox: InboxService
    reporting: ReportingService
    analytics: AnalyticsService
    seo_audits: SeoAuditService
    keyword_research: KeywordResearchService
    goals: GoalService
    engineering: EngineeringService
    workspace_sync: WorkspaceSyncService
    sync_guard: SyncGuard
    jobs: JobService
    health: HealthService
    system_updates: SystemUpdateService
    llm_gateway: LlmGateway
    memory_rag: MemoryRagService
    shared_context: SharedContextService
    funnel_checker: FunnelCheckerService
    meetings: MeetingService
    orchestrator: OrchestratorService
    toolbox24_api: Toolbox24AdminApiClient
    tool_orchestration: ToolPageOrchestrationService
    toolbox24_db: Toolbox24DbApiClient
    oas_db_accessor: OasDbToolAccessor
    closed_loop: ClosedLoopService
    backup: BackupService
    watchdog: WatchdogService

    async def close(self) -> None:
        await self.cdp_browser.close_all()
        await self.shared_browser.manager.shutdown()
        if isinstance(self.catalog, MariaDBCatalogAdapter):
            await self.catalog.close()
        await self.bus.close()
        await self.engine.dispose()


def _unwrap_secret(val: object) -> str | None:
    if val is None:
        return None
    if hasattr(val, "get_secret_value"):
        return str(val.get_secret_value())
    return str(val)


def build_container(
    settings: Settings | None = None,
    *,
    can_spawn_local_browser: bool = True,
) -> ServiceContainer:
    """Build wired ServiceContainer from Settings."""
    cfg = settings or get_settings()
    engine = create_db_engine(cfg.database_url, echo=False)
    session_factory = create_session_factory(engine)
    uow_factory = make_uow_factory(session_factory)
    config_store = DynamicConfigStore()
    bus = EventBusClient(cfg.redis_url)
    vault = VaultCrypto(cfg.vault_keys_list)

    catalog: SiteCatalogAdapter
    if cfg.prod_db_url:
        catalog = MariaDBCatalogAdapter(prod_db_url=cfg.prod_db_url, base_url=cfg.site_base_url)
    else:
        catalog = StaticJsonCatalogAdapter(
            base_url=cfg.site_base_url, json_path=cfg.catalog_json_path
        )

    telegram = TelegramHttpClient(cfg)
    gmail = WorkspaceApiClient(settings=cfg, uow_factory=uow_factory, vault=vault, bus=bus)
    safe_http = SafeHttpClient()
    discovery_politeness = DomainPolitenessLimiter(
        bus=bus,
        http_client=safe_http,
        uow_factory=uow_factory,
        default_delay_seconds=2.0,
    )
    mx_limiter = MxProbeLimiter(bus=bus)
    search_router = SearchRouter(cfg, uow_factory=uow_factory)
    github_token_str = cfg.github_token.get_secret_value() if cfg.github_token else None
    git_updater = GitUpdaterAdapter(
        repo_path=cfg.repo_path,
        github_repo=cfg.github_repo,
        github_token=github_token_str,
    )
    toolbox24_api_client = Toolbox24AdminApiClient(
        base_url=cfg.site_base_url,
        api_key=_unwrap_secret(cfg.toolbox24_admin_api_key),
    )
    toolbox24_db_client = Toolbox24DbApiClient(
        base_url=cfg.toolbox24_db_api_url,
        token=_unwrap_secret(cfg.toolbox24_db_api_token),
        hmac_secret=_unwrap_secret(cfg.toolbox24_db_api_hmac_secret),
        daily_edit_cap=cfg.onpage_daily_edit_cap,
    )
    oas_db_accessor = OasDbToolAccessor(uow_factory)
    ga4_client = Ga4Client(gmail)
    gsc_client = GscClient(
        gmail,
        uow_factory=uow_factory,
        inspect_daily_limit=cfg.gsc_inspect_daily_limit,
        indexing_daily_limit=cfg.google_indexing_daily_limit,
    )
    gkp_client = GoogleKeywordPlannerClient(
        gmail,
        settings=cfg,
        uow_factory=uow_factory,
        cache_ttl_seconds=cfg.search_cache_ttl_hours * 3600,
    )
    seo_intel = build_seo_intel_provider(
        cfg,
        uow_factory=uow_factory,
        gkp_client=gkp_client,
        search_router=search_router,
    )
    email_verifier = EmailVerifier(
        reoon_api_key=_unwrap_secret(cfg.reoon_api_key),
        zerobounce_api_key=_unwrap_secret(cfg.zerobounce_api_key),
        emailverify_api_key=_unwrap_secret(cfg.emailverify_api_key),
        smtp_control_probe=cfg.verify_smtp_control_probe,
        mx_limiter=mx_limiter,
    )
    pagespeed_client = PageSpeedClient(
        api_key=_unwrap_secret(cfg.pagespeed_api_key),
        enabled=cfg.pagespeed_enabled,
        daily_limit=cfg.pagespeed_daily_limit,
        uow_factory=uow_factory,
    )
    spa_renderer = SpaRenderer()
    lychee_adapter = LycheeAdapter(
        binary=cfg.lychee_bin,
        cache_dir=cfg.lychee_cache_dir,
        http_client=safe_http,
        max_links_per_page=cfg.lychee_max_links_per_page,
    )
    seo_auditor = SeoAuditor(
        http_client=safe_http,
        lychee_adapter=lychee_adapter,
        pagespeed_client=pagespeed_client,
        spa_renderer=spa_renderer,
    )
    ops_sync_client = WorkspaceOpsSyncClient(gmail)
    github_client = GitHubSyncClient(
        github_repo=cfg.github_repo,
        github_token=github_token_str,
    )
    llm_gateway = LlmGateway(
        settings=cfg,
        uow_factory=uow_factory,
        telegram=telegram,
    )
    embedding_client = EmbeddingClient(cfg)
    memory_rag_svc = MemoryRagService(
        uow_factory=uow_factory,
        embedding_client=embedding_client,
    )
    shared_context_svc = SharedContextService(
        uow_factory=uow_factory,
        bus=bus,
    )
    tool_orchestration_svc = ToolPageOrchestrationService(
        api_client=toolbox24_api_client,
        shared_context=shared_context_svc,
    )
    browser_use_adapter = BrowserUseAdapter(
        settings=cfg,
        politeness=discovery_politeness,
        llm_gateway=llm_gateway,
    )
    shared_browser_mgr = SharedBrowserManager(cfg, can_spawn_local=can_spawn_local_browser)
    shared_browser_svc = SharedBrowserService(
        settings=cfg,
        uow_factory=uow_factory,
        manager=shared_browser_mgr,
        bus=bus,
        vault=vault,
    )
    cdp_browser_driver = CdpBrowserDriver(
        settings=cfg,
        uow_factory=uow_factory,
        browser_use=browser_use_adapter,
        politeness=discovery_politeness,
        shared_browser_manager=shared_browser_mgr,
        shared_browser_service=shared_browser_svc,
        gmail_client=gmail,
    )

    auth_svc = AuthService(cfg, bus)
    config_svc = ConfigService(uow_factory, config_store, bus, settings=cfg)
    sync_guard = SyncGuard(uow_factory=uow_factory, bus=bus)
    workspace_svc = WorkspaceService(
        settings=cfg, uow_factory=uow_factory, vault=vault, api_client=gmail
    )
    suppression_svc = SuppressionService(uow_factory)
    credential_svc = CredentialService(
        settings=cfg,
        uow_factory=uow_factory,
        vault=vault,
        http_client=safe_http,
        lychee=lychee_adapter,
    )
    prospect_svc = ProspectService(uow_factory)
    email_verif_svc = EmailVerificationService(
        settings=cfg, uow_factory=uow_factory, verifier=email_verifier
    )
    discovery_svc = DiscoveryService(
        uow_factory=uow_factory,
        http_client=safe_http,
        search_router=search_router,
        catalog=catalog,
        bus=bus,
        settings=cfg,
        lychee_adapter=lychee_adapter,
        email_verification=email_verif_svc,
        seo_intel=seo_intel,
        politeness_limiter=discovery_politeness,
    )
    domain_svc = DomainProspectService(
        settings=cfg,
        uow_factory=uow_factory,
        discovery_service=discovery_svc,
        credential_service=credential_svc,
        shared_browser=shared_browser_svc,
    )
    funnel_checker_svc = FunnelCheckerService(
        uow_factory=uow_factory,
        http_client=safe_http,
        politeness=discovery_politeness,
        shared_context=shared_context_svc,
        memory_rag=memory_rag_svc,
        github_sync=github_client,
    )
    backlinks_svc = BacklinkFunnelService(
        settings=cfg,
        uow_factory=uow_factory,
        config_service=config_svc,
        search_router=search_router,
        http_client=safe_http,
        lychee=lychee_adapter,
        catalog=catalog,
        browser_use=browser_use_adapter,
        cdp_browser=cdp_browser_driver,
        github_sync=github_client,
        politeness=discovery_politeness,
        gmail_client=gmail,
        vault=vault,
        shared_browser=shared_browser_svc,
        credential_service=credential_svc,
        memory_rag=memory_rag_svc,
        funnel_checker=funnel_checker_svc,
    )
    draft_svc = DraftService(
        settings=cfg,
        uow_factory=uow_factory,
        config_service=config_svc,
        http_client=safe_http,
        llm_gateway=llm_gateway,
        shared_context=shared_context_svc,
        memory_rag=memory_rag_svc,
    )
    outreach_svc = OutreachService(
        settings=cfg,
        uow_factory=uow_factory,
        config_service=config_svc,
        gmail_client=gmail,
        email_verifier=email_verif_svc,
    )
    updater_svc = UpdaterService(
        settings=cfg,
        uow_factory=uow_factory,
        config_service=config_svc,
        git_adapter=git_updater,
        bus=bus,
    )
    inbox_svc = InboxService(
        settings=cfg,
        uow_factory=uow_factory,
        gmail_client=gmail,
        config_service=config_svc,
        updater_service=updater_svc,
        bus=bus,
    )
    reporting_svc = ReportingService(
        uow_factory=uow_factory,
        catalog=catalog,
        settings=cfg,
        sync_guard=sync_guard,
        outreach_service=outreach_svc,
        workspace_service=workspace_svc,
        telegram_client=telegram,
        shared_context_service=shared_context_svc,
    )
    analytics_svc = AnalyticsService(
        settings=cfg,
        uow_factory=uow_factory,
        workspace_service=workspace_svc,
        ga4_client=ga4_client,
        gsc_client=gsc_client,
        seo_intel=seo_intel,
        catalog=catalog,
        sync_guard=sync_guard,
    )
    keyword_research_svc = KeywordResearchService(
        settings=cfg,
        uow_factory=uow_factory,
        gkp_client=gkp_client,
        gsc_client=gsc_client,
        search_router=search_router,
        shared_context=shared_context_svc,
    )
    goal_svc = GoalService(
        settings=cfg,
        uow_factory=uow_factory,
        workspace_service=workspace_svc,
        ops_sync_client=ops_sync_client,
    )
    seo_audit_svc = SeoAuditService(
        settings=cfg,
        uow_factory=uow_factory,
        auditor=seo_auditor,
        catalog=catalog,
        analytics=analytics_svc,
        updater=updater_svc,
        sync_guard=sync_guard,
        goal_service=goal_svc,
    )
    engineering_svc = EngineeringService(
        settings=cfg,
        uow_factory=uow_factory,
        github_sync=github_client,
        goal_service=goal_svc,
        sync_guard=sync_guard,
        analytics_service=analytics_svc,
    )
    workspace_sync_svc = WorkspaceSyncService(
        settings=cfg,
        uow_factory=uow_factory,
        workspace_service=workspace_svc,
        ops_sync=ops_sync_client,
        sync_guard=sync_guard,
    )
    job_svc = JobService(uow_factory)
    health_svc = HealthService(
        settings=cfg,
        uow_factory=uow_factory,
        bus=bus,
        catalog=catalog,
        config_service=config_svc,
        pagespeed_client=pagespeed_client,
        spa_renderer=spa_renderer,
        lychee=lychee_adapter,
        browser_use=browser_use_adapter,
        search_router=search_router,
    )
    backup_svc = BackupService(settings=cfg)
    watchdog_svc = WatchdogService(
        settings=cfg,
        uow_factory=uow_factory,
        config_service=config_svc,
        browser_use=browser_use_adapter,
        search_router=search_router,
    )
    system_updates_svc = SystemUpdateService(uow_factory=uow_factory)
    closed_loop_svc = ClosedLoopService(
        uow_factory=uow_factory,
        memory_rag=memory_rag_svc,
        shared_context=shared_context_svc,
        toolbox24_db=toolbox24_db_client,
        funnel_checker=funnel_checker_svc,
        site_base_url=cfg.site_base_url,
    )
    meeting_svc = MeetingService(
        uow_factory=uow_factory,
        llm=llm_gateway,
        shared_context=shared_context_svc,
        memory_rag=memory_rag_svc,
    )
    orchestrator_svc = OrchestratorService(
        uow_factory=uow_factory,
        llm=llm_gateway,
        shared_context=shared_context_svc,
        meeting_service=meeting_svc,
        funnel_checker=funnel_checker_svc,
        memory_rag=memory_rag_svc,
        closed_loop=closed_loop_svc,
    )

    container = ServiceContainer(
        settings=cfg,
        engine=engine,
        session_factory=session_factory,
        uow_factory=uow_factory,
        config_store=config_store,
        bus=bus,
        vault=vault,
        catalog=catalog,
        telegram=telegram,
        gmail=gmail,
        ga4=ga4_client,
        gsc=gsc_client,
        google_keyword_planner=gkp_client,
        pagespeed=pagespeed_client,
        search_router=search_router,
        seo_intel=seo_intel,
        email_verifier=email_verifier,
        lychee=lychee_adapter,
        seo_auditor=seo_auditor,
        ops_sync=ops_sync_client,
        github=github_client,
        browser_use=browser_use_adapter,
        cdp_browser=cdp_browser_driver,
        shared_browser=shared_browser_svc,
        auth=auth_svc,
        config=config_svc,
        workspaces=workspace_svc,
        suppression=suppression_svc,
        domains=domain_svc,
        credentials=credential_svc,
        prospects=prospect_svc,
        email_verification=email_verif_svc,
        discovery=discovery_svc,
        backlinks=backlinks_svc,
        drafts=draft_svc,
        outreach=outreach_svc,
        updater=updater_svc,
        inbox=inbox_svc,
        reporting=reporting_svc,
        analytics=analytics_svc,
        seo_audits=seo_audit_svc,
        keyword_research=keyword_research_svc,
        goals=goal_svc,
        engineering=engineering_svc,
        workspace_sync=workspace_sync_svc,
        sync_guard=sync_guard,
        jobs=job_svc,
        health=health_svc,
        system_updates=system_updates_svc,
        llm_gateway=llm_gateway,
        memory_rag=memory_rag_svc,
        shared_context=shared_context_svc,
        funnel_checker=funnel_checker_svc,
        meetings=meeting_svc,
        orchestrator=orchestrator_svc,
        toolbox24_api=toolbox24_api_client,
        tool_orchestration=tool_orchestration_svc,
        toolbox24_db=toolbox24_db_client,
        oas_db_accessor=oas_db_accessor,
        closed_loop=closed_loop_svc,
        backup=backup_svc,
        watchdog=watchdog_svc,
    )
    orchestrator_svc._container = container
    reporting_svc._orchestrator = orchestrator_svc
    return container
