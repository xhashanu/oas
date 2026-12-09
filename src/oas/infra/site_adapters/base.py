"""Protocols for target site catalog and repository adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class CatalogMatch:
    """Matched replacement page on the target site."""

    slug: str
    url: str
    title: str
    score: float


class SiteCatalogAdapter(Protocol):
    """Abstract interface over target site tool/page catalog (MariaDB or static JSON)."""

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
        ...

    async def get_crawl_budget_stats(self) -> dict[str, Any]:
        ...

    async def ping(self) -> dict[str, Any]:
        ...
