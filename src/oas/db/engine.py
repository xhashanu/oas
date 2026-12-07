"""Async SQLAlchemy 2.0 engine and session factory configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, StaticPool


def _prepare_sqlite_path(database_url: str) -> bool:
    """Create parent directory for file-backed SQLite URLs; return True if in-memory."""
    if not database_url.startswith("sqlite"):
        return False
    if ":memory:" in database_url:
        return True
    prefix = "sqlite+aiosqlite:///"
    if database_url.startswith(prefix):
        raw_path = database_url[len(prefix) :]
        if raw_path and not raw_path.startswith(":"):
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
    return False


def create_db_engine(database_url: str, *, echo: bool = False) -> AsyncEngine:
    """Create configured AsyncEngine for SQLite WAL or PostgreSQL."""
    is_sqlite = database_url.startswith("sqlite")
    is_memory = _prepare_sqlite_path(database_url)

    kwargs: dict[str, Any] = {"echo": echo}
    if is_sqlite:
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
        kwargs["poolclass"] = StaticPool if is_memory else NullPool
    else:
        kwargs["pool_size"] = 10
        kwargs["max_overflow"] = 20
        kwargs["pool_pre_ping"] = True
        kwargs["pool_recycle"] = 1800

    engine = create_async_engine(database_url, **kwargs)

    if is_sqlite:

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
            cursor = dbapi_conn.cursor()
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

    return engine


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Create typed async sessionmaker."""
    return async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
