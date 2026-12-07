"""Optional read-only MariaDB adapter querying tools_registry and crawl-budget stats."""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from oas.infra.site_adapters.base import CatalogMatch
from oas.infra.site_adapters.static_catalog import rank_catalog_items
from oas.observability import get_logger

logger = get_logger(__name__)


class MariaDBCatalogAdapter:
    """Read-only adapter for production MariaDB tools_registry."""

    def __init__(self, *, prod_db_url: str, base_url: str) -> None:
        self._base_url = base_url
        self._engine: AsyncEngine = create_async_engine(
            prod_db_url,
            pool_size=3,
            max_overflow=5,
            pool_pre_ping=True,
            pool_recycle=1800,
        )
        self._cached_items: list[dict[str, Any]] = []
        self._cache_expires_at: float = 0.0

    async def close(self) -> None:
        await self._engine.dispose()

    async def _load_items(self) -> list[dict[str, Any]]:
        if self._cached_items and time.monotonic() < self._cache_expires_at:
            return self._cached_items

        async with self._engine.connect() as conn:
            res = await conn.execute(
                text(
                    "SELECT slug, title, COALESCE(category, '') AS category "
                    "FROM tools_registry WHERE is_indexable = 1 LIMIT 5000"
                )
            )
            items = [
                {
                    "slug": str(r["slug"]),
                    "title": str(r["title"] or r["slug"]),
                    "tags": [str(r["category"])] if r["category"] else [],
                }
                for r in res.mappings().all()
            ]
        self._cached_items = items
        self._cache_expires_at = time.monotonic() + 300.0
        return items

    async def search(
        self,
        *,
        anchor_text: str | None,
        page_section: str | None,
        broken_url: str | None,
        limit: int = 3,
    ) -> list[CatalogMatch]:
        items = await self._load_items()
        return rank_catalog_items(
            items,
            base_url=self._base_url,
            anchor_text=anchor_text,
            page_section=page_section,
            broken_url=broken_url,
            limit=limit,
        )

    async def get_crawl_budget_stats(self) -> dict[str, Any]:
        async with self._engine.connect() as conn:
            res = await conn.execute(
                text(
                    "SELECT COUNT(*) AS total_routes, "
                    "SUM(CASE WHEN is_indexable = 1 THEN 1 ELSE 0 END) AS indexable_routes "
                    "FROM tools_registry"
                )
            )
            row = res.mappings().first()
            total = int(row["total_routes"] or 0) if row else 0
            indexable = int(row["indexable_routes"] or 0) if row else 0
            pct = round((indexable / total * 100.0), 2) if total > 0 else 0.0
            return {
                "source": "mariadb_prod",
                "total_routes": total,
                "indexable_routes": indexable,
                "indexable_pct": pct,
            }

    async def ping(self) -> dict[str, Any]:
        try:
            async with self._engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return {"status": "ok"}
        except Exception as exc:
            logger.warning("mariadb_ping_failed", error=str(exc))
            return {"status": "error", "error": str(exc)}
