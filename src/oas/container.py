"""Application composition root wiring DB, infra adapters, and services."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from oas.config import DynamicConfigStore, Settings, get_settings
from oas.db.engine import create_db_engine, create_session_factory
from oas.db.uow import UoWFactory, make_uow_factory
from oas.infra.gmail_client import WorkspaceApiClient
from oas.infra.http_safe import SafeHttpClient
from oas.infra.redis_client import EventBusClient
from oas.infra.search_providers import SearchRouter
from oas.infra.site_adapters.base import SiteCatalogAdapter
from oas.infra.site_adapters.git_updater import GitUpdaterAdapter
from oas.infra.site_adapters.mariadb_catalog import MariaDBCatalogAdapter
from oas.infra.site_adapters.static_catalog import StaticJsonCatalogAdapter
from oas.infra.telegram_client import TelegramHttpClient
from oas.infra.vault import VaultCrypto
from oas.services.auth_service import AuthService
from oas.services.config_service import ConfigService
from oas.services.discovery_service import DiscoveryService
from oas.services.draft_service import DraftService
from oas.services.health_service import HealthService
from oas.services.inbox_service import InboxService
from oas.services.job_service import JobService
from oas.services.keyword_planner_service import KeywordPlannerService
from oas.services.outreach_service import OutreachService
from oas.services.prospect_service import ProspectService
from oas.services.reporting_service import ReportingService
from oas.services.suppression_service import SuppressionService
from oas.services.updater_service import UpdaterService
from oas.services.workspace_service import WorkspaceService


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
    auth: AuthService
    config: ConfigService
    workspaces: WorkspaceService
    suppression: SuppressionService
    prospects: ProspectService
    discovery: DiscoveryService
    drafts: DraftService
    keyword_planner: KeywordPlannerService
    outreach: OutreachService
    updater: UpdaterService
    inbox: InboxService
    reporting: ReportingService
    jobs: JobService
    health: HealthService

    async def close(self) -> None:
        if isinstance(self.catalog, MariaDBCatalogAdapter):
            await self.catalog.close()
        await self.bus.close()
        await self.engine.dispose()


def build_container(settings: Settings | None = None) -> ServiceContainer:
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
    search_router = SearchRouter(cfg, uow_factory=uow_factory)
    git_updater = GitUpdaterAdapter(
        repo_path=cfg.repo_path,
        github_repo=cfg.github_repo,
        github_token=cfg.github_token.get_secret_value() if cfg.github_token else None,
    )

    auth_svc = AuthService(cfg, bus)
    config_svc = ConfigService(uow_factory, config_store, bus)
    workspace_svc = WorkspaceService(
        settings=cfg, uow_factory=uow_factory, vault=vault, api_client=gmail
    )
    suppression_svc = SuppressionService(uow_factory)
    prospect_svc = ProspectService(uow_factory)
    discovery_svc = DiscoveryService(
        uow_factory=uow_factory,
        http_client=safe_http,
        search_router=search_router,
        catalog=catalog,
        bus=bus,
        settings=cfg,
    )
    draft_svc = DraftService(settings=cfg, uow_factory=uow_factory, config_service=config_svc)
    keyword_planner_svc = KeywordPlannerService(uow_factory=uow_factory)
    outreach_svc = OutreachService(
        settings=cfg, uow_factory=uow_factory, config_service=config_svc, gmail_client=gmail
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
    )
    reporting_svc = ReportingService(uow_factory=uow_factory, catalog=catalog)
    job_svc = JobService(uow_factory)
    health_svc = HealthService(
        settings=cfg,
        uow_factory=uow_factory,
        bus=bus,
        catalog=catalog,
        config_service=config_svc,
    )

    return ServiceContainer(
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
        auth=auth_svc,
        config=config_svc,
        workspaces=workspace_svc,
        suppression=suppression_svc,
        prospects=prospect_svc,
        discovery=discovery_svc,
        drafts=draft_svc,
        keyword_planner=keyword_planner_svc,
        outreach=outreach_svc,
        updater=updater_svc,
        inbox=inbox_svc,
        reporting=reporting_svc,
        jobs=job_svc,
        health=health_svc,
    )
