"""Optional read-only MariaDB adapter querying tools_registry and crawl-budget stats."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from oas.infra.site_adapters.base import CatalogMatch
from oas.infra.site_adapters.static_catalog import _CatalogBM25Index
from oas.observability import get_logger

logger = get_logger(__name__)


class MariaDBCatalogAdapter:
    """Read-only adapter for production MariaDB tools_registry (full 118k+ catalog)."""

    def __init__(
        self,
        *,
        prod_db_url: str,
        base_url: str,
        cache_ttl_seconds: float = 2700.0,
    ) -> None:
        self._base_url = base_url
        self._cache_ttl_seconds = cache_ttl_seconds
        self._engine: AsyncEngine = create_async_engine(
            prod_db_url,
            pool_size=3,
            max_overflow=5,
            pool_pre_ping=True,
            pool_recycle=1800,
        )
        self._cached_items: list[dict[str, Any]] = []
        self._index: _CatalogBM25Index = _CatalogBM25Index([])
        self._cache_expires_at: float = 0.0
        self._load_lock = asyncio.Lock()

    async def close(self) -> None:
        await self._engine.dispose()

    async def refresh_catalog(self) -> int:
        """Force reload of the full MariaDB catalog and rebuild BM25 index off-thread."""
        self._cache_expires_at = 0.0
        items, _index = await self._load_items_and_index(force=True)
        return len(items)

    async def _load_items_and_index(
        self, *, force: bool = False
    ) -> tuple[list[dict[str, Any]], _CatalogBM25Index]:
        if not force and self._cached_items and time.monotonic() < self._cache_expires_at:
            return self._cached_items, self._index

        async with self._load_lock:
            if not force and self._cached_items and time.monotonic() < self._cache_expires_at:
                return self._cached_items, self._index

            async with self._engine.connect() as conn:
                res = await conn.execute(
                    text(
                        "SELECT slug, title, COALESCE(category, '') AS category, is_indexable "
                        "FROM tools_registry"
                    )
                )
                items = [
                    {
                        "slug": str(r["slug"]),
                        "title": str(r["title"] or r["slug"]),
                        "tags": [str(r["category"])] if r["category"] else [],
                        "is_indexable": bool(r["is_indexable"]),
                    }
                    for r in res.mappings().all()
                ]
            built_index = await asyncio.to_thread(_CatalogBM25Index, items)
            self._cached_items = items
            self._index = built_index
            self._cache_expires_at = time.monotonic() + self._cache_ttl_seconds
            return items, built_index

    async def _load_items(self) -> list[dict[str, Any]]:
        items, _ = await self._load_items_and_index()
        return items

    async def search(
        self,
        *,
        anchor_text: str | None,
        page_section: str | None,
        broken_url: str | None,
        page_title: str | None = None,
        context_text: str | None = None,
        limit: int = 3,
    ) -> list[CatalogMatch]:
        _, index = await self._load_items_and_index()
        return index.search(
            base_url=self._base_url,
            anchor_text=anchor_text,
            page_section=page_section,
            broken_url=broken_url,
            page_title=page_title,
            context_text=context_text,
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

    async def list_indexable_urls(self) -> set[str]:
        """Return indexable tool URLs from tools_registry (is_indexable = 1)."""
        items = await self._load_items()
        clean_base = self._base_url.rstrip("/")
        return {
            f"{clean_base}/{str(item['slug']).lstrip('/')}"
            for item in items
            if item.get("slug") and item.get("is_indexable", True)
        }

    def has_slug(self, slug: str) -> dict[str, Any] | bool | None:
        """Synchronously check cached items for `slug`; returns None if cache is empty."""
        clean = slug.strip("/").lower()
        if not clean or not self._cached_items:
            return None if not self._cached_items else False
        for item in self._cached_items:
            if str(item.get("slug") or "").strip("/").lower() == clean:
                return item
        return False

    async def get_catalog_summary(self) -> dict[str, Any]:
        stats = await self.get_crawl_budget_stats()
        ping = await self.ping()
        async with self._engine.connect() as conn:
            res = await conn.execute(
                text(
                    "SELECT COALESCE(category, '') AS category, COUNT(*) AS cnt "
                    "FROM tools_registry WHERE category IS NOT NULL AND category != '' "
                    "GROUP BY category ORDER BY cnt DESC LIMIT 120"
                )
            )
            cats = [{"value": str(r["category"]), "count": int(r["cnt"])} for r in res.mappings().all()]
        return {
            "site_base_url": self._base_url.rstrip("/"),
            "catalog_path": None,
            "stats": stats,
            "ping": ping,
            "scrape_stats": {},
            "facets": {"route_types": [], "categories": cats},
        }

    async def list_routes(
        self,
        *,
        q: str | None = None,
        route_type: str | None = None,
        category: str | None = None,
        is_indexable: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        _ = route_type
        clauses: list[str] = []
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if is_indexable is not None:
            clauses.append("is_indexable = :is_indexable")
            params["is_indexable"] = 1 if is_indexable else 0
        if category:
            clauses.append("LOWER(COALESCE(category, '')) = :category")
            params["category"] = category.strip().lower()
        if q:
            clauses.append(
                "(LOWER(slug) LIKE :q OR LOWER(COALESCE(title, '')) LIKE :q "
                "OR LOWER(COALESCE(category, '')) LIKE :q)"
            )
            params["q"] = f"%{q.strip().lower()}%"

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        clean_base = self._base_url.rstrip("/")
        async with self._engine.connect() as conn:
            total_res = await conn.execute(
                text(f"SELECT COUNT(*) AS cnt FROM tools_registry {where_sql}"),
                params,
            )
            total = int(total_res.scalar() or 0)
            rows_res = await conn.execute(
                text(
                    f"SELECT slug, title, COALESCE(category, '') AS category, is_indexable "
                    f"FROM tools_registry {where_sql} "
                    f"ORDER BY is_indexable DESC, slug ASC LIMIT :limit OFFSET :offset"
                ),
                params,
            )
            rows = [
                {
                    "slug": str(r["slug"]).strip("/"),
                    "url": f"{clean_base}/{str(r['slug']).lstrip('/')}",
                    "title": str(r["title"] or r["slug"]),
                    "route_type": "converter_pair" if "-to-" in str(r["slug"]) else "tool",
                    "category": str(r["category"]) or None,
                    "is_indexable": bool(r["is_indexable"]),
                    "tags": [str(r["category"])] if r["category"] else [],
                }
                for r in rows_res.mappings().all()
            ]
        return {"items": rows, "total": total, "limit": limit, "offset": offset}

    async def ping(self) -> dict[str, Any]:
        try:
            async with self._engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return {"status": "ok"}
        except Exception as exc:
            logger.warning("mariadb_ping_failed", error=str(exc))
            return {"status": "error", "error": str(exc)}
