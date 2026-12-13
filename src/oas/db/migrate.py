"""Automatic, cross-process-safe Alembic schema verification and upgrade helpers."""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from oas.db.models import Base
from oas.observability import get_logger

logger = get_logger(__name__)

_PROCESS_MIGRATION_LOCK = threading.Lock()


def _resolve_repo_root() -> Path | None:
    """Locate repository root containing alembic.ini and migrations/."""
    candidates = [
        Path(__file__).resolve().parents[3],
        Path.cwd(),
    ]
    for candidate in candidates:
        if (candidate / "alembic.ini").is_file() and (candidate / "migrations").is_dir():
            return candidate
    return None


def _build_alembic_config(repo_root: Path, database_url: str) -> AlembicConfig:
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def _extract_sqlite_path(database_url: str) -> Path | None:
    """Return filesystem Path for file-backed SQLite URLs, or None otherwise."""
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if database_url.startswith(prefix):
            raw = database_url[len(prefix) :].split("?", 1)[0]
            if not raw or raw == ":memory:" or raw.startswith("file::memory:"):
                return None
            return Path(raw)
    return None


def _to_sync_url(database_url: str) -> str:
    """Convert async SQLAlchemy URLs to sync equivalents for inspection/repair."""
    if database_url.startswith("sqlite+aiosqlite:///"):
        return "sqlite:///" + database_url[len("sqlite+aiosqlite:///") :]
    if database_url.startswith("postgresql+asyncpg://"):
        return "postgresql://" + database_url[len("postgresql+asyncpg://") :]
    return database_url


@contextlib.contextmanager
def _sqlite_migration_lock(db_path: Path, timeout_seconds: float = 30.0) -> Iterator[None]:
    """Serialize schema inspections/upgrades across concurrent local processes."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = db_path.with_name(f"{db_path.name}.migrate.lock")
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if sys.platform == "win32":
            import msvcrt

            if lock_path.stat().st_size == 0:
                os.write(fd, b"1")
            deadline = time.monotonic() + timeout_seconds
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"Timed out waiting for SQLite migration lock {lock_path}"
                        ) from None
                    time.sleep(0.1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        yield
    finally:
        if locked and sys.platform == "win32":
            import msvcrt

            with contextlib.suppress(OSError):
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        elif locked and sys.platform != "win32":
            import fcntl

            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _run_alembic_upgrade(cfg: AlembicConfig, revision: str = "head") -> None:
    """Execute Alembic upgrade safely whether or not an asyncio loop is active on this thread."""
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False

    if not in_loop:
        command.upgrade(cfg, revision)
        return

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(command.upgrade, cfg, revision).result()


def _inspect_sqlite(db_path: Path) -> tuple[bool, set[str], set[str]]:
    if not db_path.exists():
        return False, set(), set()
    with sqlite3.connect(str(db_path), timeout=15.0) as conn:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        has_alembic = "alembic_version" in tables
        current_revs: set[str] = set()
        if has_alembic:
            current_revs = {
                str(r[0]) for r in conn.execute("SELECT version_num FROM alembic_version").fetchall()
            }
    return has_alembic, current_revs, tables


def _inspect_generic(database_url: str) -> tuple[bool, set[str], set[str]]:
    sync_engine = create_engine(_to_sync_url(database_url))
    try:
        with sync_engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            has_alembic = "alembic_version" in tables
            current_revs: set[str] = set()
            if has_alembic:
                rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
                current_revs = {str(r[0]) for r in rows}
        return has_alembic, current_revs, tables
    finally:
        sync_engine.dispose()


def _create_missing_model_tables(database_url: str, missing_names: list[str]) -> list[str]:
    if not missing_names:
        return []
    target_tables = [Base.metadata.tables[name] for name in missing_names if name in Base.metadata.tables]
    if not target_tables:
        return []
    sync_engine = create_engine(_to_sync_url(database_url))
    try:
        with sync_engine.begin() as conn:
            Base.metadata.create_all(conn, tables=target_tables, checkfirst=True)
        return [t.name for t in target_tables]
    finally:
        sync_engine.dispose()


def ensure_database_migrated(database_url: str, *, auto_upgrade: bool = True) -> dict[str, Any]:
    """Ensure the configured database is migrated to Alembic head and has all ORM tables.

    Safe across concurrent worker/API startups on file-backed SQLite via an inter-process
    file lock, and safe for unmanaged test databases created via ``Base.metadata.create_all``.
    """
    if database_url.startswith("sqlite") and ":memory:" in database_url:
        return {"status": "skipped_memory"}

    sqlite_path = _extract_sqlite_path(database_url)
    repo_root = _resolve_repo_root()
    if repo_root is None:
        return {"status": "skipped_no_alembic_dir"}

    cfg = _build_alembic_config(repo_root, database_url)
    head_revs = set(ScriptDirectory.from_config(cfg).get_heads())

    def _run_locked() -> dict[str, Any]:
        if sqlite_path is not None:
            has_alembic, current_revs, tables = _inspect_sqlite(sqlite_path)
        else:
            has_alembic, current_revs, tables = _inspect_generic(database_url)

        user_tables = tables - {"alembic_version", "sqlite_sequence"}
        missing_tables = sorted(t for t in Base.metadata.tables if t not in tables)

        if has_alembic and current_revs == head_revs:
            if missing_tables:
                repaired = _create_missing_model_tables(database_url, missing_tables)
                logger.warning("database_missing_tables_repaired", tables=repaired)
                return {
                    "status": "repaired_missing_tables",
                    "repaired": repaired,
                    "heads": sorted(head_revs),
                }
            return {
                "status": "up_to_date",
                "current": sorted(current_revs),
                "heads": sorted(head_revs),
            }

        if (has_alembic and current_revs != head_revs) or (not has_alembic and not user_tables):
            if not auto_upgrade:
                return {
                    "status": "behind_head",
                    "current": sorted(current_revs),
                    "heads": sorted(head_revs),
                }
            _run_alembic_upgrade(cfg, "head")
            if sqlite_path is not None:
                _, after_revs, after_tables = _inspect_sqlite(sqlite_path)
            else:
                _, after_revs, after_tables = _inspect_generic(database_url)
            still_missing = sorted(t for t in Base.metadata.tables if t not in after_tables)
            repaired = _create_missing_model_tables(database_url, still_missing) if still_missing else []
            logger.info(
                "database_migrated_to_head",
                previous=sorted(current_revs),
                current=sorted(after_revs),
                repaired=repaired,
            )
            return {
                "status": "upgraded",
                "previous": sorted(current_revs),
                "current": sorted(after_revs),
                "heads": sorted(head_revs),
                "repaired": repaired,
            }

        # Unmanaged populated DB (e.g., pytest fixtures using Base.metadata.create_all)
        repaired = _create_missing_model_tables(database_url, missing_tables) if missing_tables else []
        return {
            "status": "unmanaged_schema_verified",
            "missing_created": repaired,
        }

    with _PROCESS_MIGRATION_LOCK:
        if sqlite_path is not None:
            with _sqlite_migration_lock(sqlite_path):
                return _run_locked()
        return _run_locked()
