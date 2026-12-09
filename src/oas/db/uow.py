"""Async UnitOfWork managing transactional boundaries and repository access."""

from __future__ import annotations

from collections.abc import Callable
from types import TracebackType

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from oas.db.repositories import (
    AuditRepository,
    ConfigRepository,
    DraftRepository,
    JobRepository,
    KeywordIdeasRepository,
    MetricsRepository,
    OAuthStateRepository,
    OutboxRepository,
    OutreachRepository,
    ProspectRepository,
    QueryRepository,
    ReplyRepository,
    SuppressionRepository,
    WorkerHeartbeatRepository,
    WorkspaceAccountRepository,
)


class AsyncUnitOfWork:
    """Transactional database unit of work binding all typed repositories to one session."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None

        self.workspaces: WorkspaceAccountRepository
        self.oauth_states: OAuthStateRepository
        self.prospects: ProspectRepository
        self.drafts: DraftRepository
        self.outreach: OutreachRepository
        self.replies: ReplyRepository
        self.suppression: SuppressionRepository
        self.queries: QueryRepository
        self.jobs: JobRepository
        self.workers: WorkerHeartbeatRepository
        self.config: ConfigRepository
        self.metrics: MetricsRepository
        self.audit: AuditRepository
        self.outbox: OutboxRepository

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("UnitOfWork must be entered via 'async with uow:'")
        return self._session

    async def __aenter__(self) -> AsyncUnitOfWork:
        self._session = self._session_factory()
        s = self._session
        self.workspaces = WorkspaceAccountRepository(s)
        self.oauth_states = OAuthStateRepository(s)
        self.prospects = ProspectRepository(s)
        self.drafts = DraftRepository(s)
        self.outreach = OutreachRepository(s)
        self.replies = ReplyRepository(s)
        self.suppression = SuppressionRepository(s)
        self.queries = QueryRepository(s)
        self.jobs = JobRepository(s)
        self.workers = WorkerHeartbeatRepository(s)
        self.config = ConfigRepository(s)
        self.metrics = MetricsRepository(s)
        self.keyword_ideas = KeywordIdeasRepository(s)
        self.audit = AuditRepository(s)
        self.outbox = OutboxRepository(s)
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
