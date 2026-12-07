#!/usr/bin/env python3
"""
OAS Database Layer - SQLite (ops) + MariaDB (prod) with SQLAlchemy
"""

import os
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator, Optional

from sqlalchemy.ext.asyncio import (
    create_async_engine,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)
from sqlalchemy.pool import NullPool
from sqlalchemy import text, event
from sqlalchemy.exc import OperationalError

from oas.config import settings


# SQLite engine (ops database)
sqlite_engine: Optional[AsyncEngine] = None
sqlite_session_factory: Optional[async_sessionmaker] = None

# MariaDB engine (production toolbox24 database)
mariadb_engine: Optional[AsyncEngine] = None
mariadb_session_factory: Optional[async_sessionmaker] = None


def get_sqlite_url() -> str:
    """Get SQLite async URL."""
    path = settings.SQLITE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+aiosqlite:///{path}"


def get_mariadb_url() -> str:
    """Get MariaDB async URL."""
    return (
        f"mysql+aiomysql://{settings.MARIADB_USER}:{settings.MARIADB_PASSWORD}"
        f"@{settings.MARIADB_HOST}:{settings.MARIADB_PORT}/{settings.MARIADB_DATABASE}"
        f"?charset=utf8mb4"
    )


async def init_db() -> None:
    """Initialize database connections and create tables."""
    global sqlite_engine, sqlite_session_factory, mariadb_engine, mariadb_session_factory
    
    # SQLite (ops)
    sqlite_engine = create_async_engine(
        get_sqlite_url(),
        echo=settings.ENV == "development",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    
    # Enable WAL mode for better concurrency
    @event.listens_for(sqlite_engine.sync_engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA cache_size=10000")
        cursor.execute("PRAGMA temp_store=MEMORY")
        cursor.close()
    
    sqlite_session_factory = async_sessionmaker(
        sqlite_engine, class_=AsyncSession, expire_on_commit=False
    )
    
    # Create SQLite tables
    await create_sqlite_tables()
    
    # MariaDB (production) - optional, may not be available in dev
    try:
        mariadb_engine = create_async_engine(
            get_mariadb_url(),
            echo=settings.ENV == "development",
            pool_size=5,
            max_overflow=10,
            pool_pre_ping=True,
            pool_recycle=3600,
        )
        mariadb_session_factory = async_sessionmaker(
            mariadb_engine, class_=AsyncSession, expire_on_commit=False
        )
        # Test connection
        async with mariadb_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as e:
        print(f"Warning: MariaDB connection failed: {e}")
        mariadb_engine = None
        mariadb_session_factory = None


async def create_sqlite_tables() -> None:
    """Create all SQLite tables for OAS operations."""
    if not sqlite_engine:
        return
    
    async with sqlite_engine.begin() as conn:
        # Prospects table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS prospects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                domain TEXT NOT NULL,
                contact_email TEXT NOT NULL,
                contact_name TEXT,
                source TEXT NOT NULL,
                source_url TEXT NOT NULL,
                broken_url TEXT,
                target_toolbox_url TEXT NOT NULL,
                anchor_text TEXT,
                page_section TEXT,
                status TEXT DEFAULT 'new',
                priority INTEGER DEFAULT 50,
                domain_contact_count_90d INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(domain, contact_email)
            )
        """))
        
        # Drafts table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL REFERENCES prospects(id),
                step_number INTEGER NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                body_hash TEXT NOT NULL,
                recipient_email TEXT NOT NULL,
                sender_domain TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                approved_at TIMESTAMP,
                approved_by TEXT,
                UNIQUE(prospect_id, step_number)
            )
        """))
        
        # Emails sent table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS emails_sent (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                draft_id INTEGER NOT NULL REFERENCES drafts(id),
                prospect_id INTEGER NOT NULL REFERENCES prospects(id),
                message_id TEXT,
                sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                bounced BOOLEAN DEFAULT FALSE,
                bounce_reason TEXT,
                opened_at TIMESTAMP,
                clicked_at TIMESTAMP
            )
        """))
        
        # Replies table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS replies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prospect_id INTEGER NOT NULL REFERENCES prospects(id),
                email_sent_id INTEGER REFERENCES emails_sent(id),
                received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                from_email TEXT NOT NULL,
                subject TEXT,
                body TEXT NOT NULL,
                sentiment TEXT,
                action_needed TEXT,
                suggested_site_change TEXT,
                handled BOOLEAN DEFAULT FALSE,
                handled_at TIMESTAMP,
                handled_by TEXT
            )
        """))
        
        # Suppression list table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS suppression_list (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email_or_domain TEXT NOT NULL,
                reason TEXT NOT NULL,
                source TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(email_or_domain)
            )
        """))
        
        # Query queue table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS query_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query TEXT NOT NULL,
                last_run_at TIMESTAMP,
                run_count INTEGER DEFAULT 0,
                active BOOLEAN DEFAULT TRUE,
                priority INTEGER DEFAULT 50
            )
        """))
        
        # Metrics snapshots table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS metrics_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                metric_name TEXT NOT NULL,
                value REAL NOT NULL,
                period_start TIMESTAMP NOT NULL,
                period_end TIMESTAMP NOT NULL,
                recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        
        # Job queue table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS job_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                priority INTEGER DEFAULT 50,
                scheduled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                started_at TIMESTAMP,
                completed_at TIMESTAMP,
                result_json TEXT,
                error_text TEXT,
                retry_count INTEGER DEFAULT 0,
                max_retries INTEGER DEFAULT 3
            )
        """))
        
        # Audit log table
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id INTEGER NOT NULL,
                old_state_json TEXT,
                new_state_json TEXT,
                metadata_json TEXT
            )
        """))
        
        # Indexes
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_prospects_status ON prospects(status)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_prospects_domain ON prospects(domain)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_emails_sent_prospect ON emails_sent(prospect_id)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_replies_prospect ON replies(prospect_id)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_replies_sentiment ON replies(sentiment)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_job_queue_status ON job_queue(status)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_audit_log_entity ON audit_log(entity_type, entity_id)"))
        await conn.execute(text("CREATE INDEX IF NOT EXISTS idx_metrics_period ON metrics_snapshots(metric_name, period_start)"))


async def close_db() -> None:
    """Close database connections."""
    global sqlite_engine, mariadb_engine
    
    if sqlite_engine:
        await sqlite_engine.dispose()
        sqlite_engine = None
    
    if mariadb_engine:
        await mariadb_engine.dispose()
        mariadb_engine = None


@asynccontextmanager
async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Get SQLite database session (for ops data)."""
    if not sqlite_session_factory:
        await init_db()
    async with sqlite_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


@asynccontextmanager
async def get_prod_db() -> AsyncGenerator[AsyncSession, None]:
    """Get MariaDB database session (for production toolbox24 data)."""
    if not mariadb_session_factory:
        raise RuntimeError("MariaDB not configured or unavailable")
    async with mariadb_session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def check_db_health() -> bool:
    """Check if SQLite database is healthy."""
    try:
        async with get_db() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def execute_raw(sql: str, params: dict = None) -> list:
    """Execute raw SQL and return results."""
    async with get_db() as session:
        result = await session.execute(text(sql), params or {})
        return result.fetchall()


async def execute_scalar(sql: str, params: dict = None):
    """Execute raw SQL and return single scalar."""
    async with get_db() as session:
        result = await session.execute(text(sql), params or {})
        return result.scalar()