"""Atomic SQLite backup service with integrity verification and retention pruning."""

from __future__ import annotations

import asyncio
import secrets
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

from oas.config import Settings
from oas.db.models import utcnow
from oas.observability import get_logger

logger = get_logger(__name__)


def _sqlite_path_from_url(database_url: str) -> Path | None:
    low = database_url.strip()
    if not low.startswith("sqlite"):
        return None
    if ":memory:" in low:
        return None
    if ":///" in low:
        raw_path = low.split(":///", 1)[1].split("?", 1)[0]
        return Path(raw_path)
    return None


def _run_sqlite_vacuum_backup(src_path: Path, backups_dir: Path, keep_days: int) -> dict[str, Any]:
    if not src_path.exists():
        return {"skipped": True, "reason": "source_db_missing", "path": str(src_path)}

    backups_dir.mkdir(parents=True, exist_ok=True)
    now = utcnow()
    date_str = now.strftime("%Y%m%d")
    stamp = now.strftime("%Y%m%d-%H%M%S")
    tmp_path = backups_dir / f"oas-{stamp}-{secrets.token_hex(4)}.tmp.db"
    final_path = backups_dir / f"oas-{date_str}.db"

    try:
        src_conn = sqlite3.connect(str(src_path), timeout=30.0)
        try:
            src_conn.execute("VACUUM INTO ?", (str(tmp_path),))
        finally:
            src_conn.close()

        chk_conn = sqlite3.connect(str(tmp_path), timeout=10.0)
        try:
            row = chk_conn.execute("PRAGMA quick_check").fetchone()
            check_val = str(row[0]) if row else "failed"
        finally:
            chk_conn.close()

        if check_val.lower() != "ok":
            raise RuntimeError(f"SQLite backup integrity check failed: {check_val}")

        tmp_path.replace(final_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    cutoff = now - timedelta(days=max(1, keep_days))
    pruned: list[str] = []
    for p in backups_dir.glob("oas-*.db"):
        if p == final_path:
            continue
        try:
            mtime = p.stat().st_mtime
            if mtime < cutoff.timestamp():
                p.unlink()
                pruned.append(p.name)
        except OSError:
            continue

    return {
        "skipped": False,
        "backup_path": str(final_path),
        "size_bytes": final_path.stat().st_size,
        "quick_check": "ok",
        "pruned": pruned,
    }


class BackupService:
    """Performs safe online atomic SQLite backups."""

    def __init__(self, *, settings: Settings, backups_dir: Path | None = None) -> None:
        self._settings = settings
        self._backups_dir = backups_dir or Path("backups")

    async def run_daily_backup(self, *, keep_days: int = 14) -> dict[str, Any]:
        """Run an atomic VACUUM INTO snapshot for SQLite; cleanly skip non-SQLite engines."""
        src_path = _sqlite_path_from_url(self._settings.database_url)
        if src_path is None:
            return {"skipped": True, "reason": "non_sqlite_engine"}
        return await asyncio.to_thread(
            _run_sqlite_vacuum_backup, src_path, self._backups_dir, keep_days
        )
