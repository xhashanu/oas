"""Async UnitOfWork managing transactional boundaries and repository access."""

from __future__ import annotations

from collections.abc import Callable
from types import TracebackType

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from oas.db.repositories import (
    AgentRepository,
    AnalyticsRepository,
    ApiCacheRepository,
    AuditRepository,
    BacklinkActionRepository,
    BacklinkBrowserSessionRepository,
    BugReportRepository,
    CodebasePrRepository,
    ConfigRepository,
    DomainEmailIntelRepository,
    DraftRepository,
    GoalRepository,
    JobRepository,
    MetricsRepository,
    OAuthStateRepository,
    OutboxRepository,
    OutreachRepository,
    PortalCredentialRepository,
    ProspectRepository,
    QueryRepository,
    ReplyRepository,
    SeoAuditRepository,
    SeoPrLiftRepository,
    SharedBrowserLeaseRepository,
    SuppressionRepository,
    SyncStateRepository,
    TargetDomainRepository,
    WorkerHeartbeatRepository,
    WorkspaceAccountRepository,
    WorkspaceSyncBindingRepository,
)


class AsyncUnitOfWork:
    """Transactional database unit of work binding all typed repositories to one session."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None

        self.workspaces: WorkspaceAccountRepository
        self.agents: AgentRepository
        self.oauth_states: OAuthStateRepository
        self.sync_bindings: WorkspaceSyncBindingRepository
        self.backlinks: BacklinkActionRepository
        self.backlink_sessions: BacklinkBrowserSessionRepository
        self.prospects: ProspectRepository
        self.domain_intel: DomainEmailIntelRepository
        self.drafts: DraftRepository
        self.outreach: OutreachRepository
        self.replies: ReplyRepository
        self.suppression: SuppressionRepository
        self.queries: QueryRepository
        self.jobs: JobRepository
        self.workers: WorkerHeartbeatRepository
        self.config: ConfigRepository
        self.metrics: MetricsRepository
        self.analytics: AnalyticsRepository
        self.goals: GoalRepository
        self.bugs: BugReportRepository
        self.prs: CodebasePrRepository
        self.audit: AuditRepository
        self.outbox: OutboxRepository
        self.sync_state: SyncStateRepository
        self.api_cache: ApiCacheRepository
        self.seo_audits: SeoAuditRepository
        self.pr_lift: SeoPrLiftRepository
        self.shared_browser: SharedBrowserLeaseRepository
        self.target_domains: TargetDomainRepository
        self.portal_credentials: PortalCredentialRepository

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("UnitOfWork must be entered via 'async with uow:'")
        return self._session

    async def __aenter__(self) -> AsyncUnitOfWork:
        self._session = self._session_factory()
        s = self._session
        self.workspaces = WorkspaceAccountRepository(s)
        self.agents = AgentRepository(s)
        self.oauth_states = OAuthStateRepository(s)
        self.sync_bindings = WorkspaceSyncBindingRepository(s)
        self.backlinks = BacklinkActionRepository(s)
        self.backlink_sessions = BacklinkBrowserSessionRepository(s)
        self.prospects = ProspectRepository(s)
        self.domain_intel = DomainEmailIntelRepository(s)
        self.drafts = DraftRepository(s)
        self.outreach = OutreachRepository(s)
        self.replies = ReplyRepository(s)
        self.suppression = SuppressionRepository(s)
        self.queries = QueryRepository(s)
        self.jobs = JobRepository(s)
        self.workers = WorkerHeartbeatRepository(s)
        self.config = ConfigRepository(s)
        self.metrics = MetricsRepository(s)
        self.analytics = AnalyticsRepository(s)
        self.goals = GoalRepository(s)
        self.bugs = BugReportRepository(s)
        self.prs = CodebasePrRepository(s)
        self.audit = AuditRepository(s)
        self.outbox = OutboxRepository(s)
        self.sync_state = SyncStateRepository(s)
        self.api_cache = ApiCacheRepository(s)
        self.seo_audits = SeoAuditRepository(s)
        self.pr_lift = SeoPrLiftRepository(s)
        self.shared_browser = SharedBrowserLeaseRepository(s)
        self.target_domains = TargetDomainRepository(s)
        self.portal_credentials = PortalCredentialRepository(s)
        return self

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            if exc_type is not None:
                await self.rollback()
            else:
                await self.commit()
        finally:
            await self.session.close()
            self._session = None


UoWFactory = Callable[[], AsyncUnitOfWork]


def make_uow_factory(session_factory: async_sessionmaker[AsyncSession]) -> UoWFactory:
    """Create a callable returning a fresh AsyncUnitOfWork instance."""

    def _factory() -> AsyncUnitOfWork:
        return AsyncUnitOfWork(session_factory)

    return _factory
