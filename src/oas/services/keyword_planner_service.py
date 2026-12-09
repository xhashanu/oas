"""Keyword Planner service for keyword research, metrics, and idea management."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update

from oas.db.keyword_models import KeywordIdeaDB, KeywordMetricDB
from oas.db.uow import UoWFactory
from oas.domain.keyword_models import (
    KeywordIdea,
    KeywordMetric,
    KeywordResearchResult,
)
from oas.domain.errors import ConflictError, NotFoundError
from oas.observability import get_logger

logger = get_logger(__name__)

_SEED_TO_CATEGORY = {
    "unit conversion": "unit_conversion",
    "converter": "unit_conversion",
    "calculator": "math_stats",
    "physics": "physics_engineering",
    "engineering": "physics_engineering",
    "finance": "finance_business",
    "construction": "construction",
}

_COMMON_TOOL_SLUGS = {
    "unit conversion": "unit-conversion-calculator",
    "converter": "unit-conversion-calculator",
    "calculator": "basic-calculator",
    "scientific": "scientific-calculator",
    "graphing": "graphing-calculator",
    "ohms law": "ohms-law-calculator",
    "reynolds number": "reynolds-number-calculator",
    "decibel": "decibel-calculator",
    "ideal gas": "ideal-gas-law-calculator",
    "molarity": "molarity-calculator",
    "beam deflection": "beam-deflection-calculator",
    "projectile motion": "projectile-motion-calculator",
    "wire gauge": "wire-gauge-calculator",
    "voltage drop": "voltage-drop-calculator",
    "btu": "btu-calculator",
    "area": "area-calculator",
    "volume": "volume-calculator",
    "compound interest": "compound-interest-calculator",
    "emi": "emi-calculator",
    "loan amortization": "loan-amortization-calculator",
    "profit margin": "profit-margin-calculator",
    "tip": "tip-calculator",
    "gpa": "gpa-calculator",
    "cgpa": "cgpa-to-percentage-calculator",
    "pressure": "pressure-converter",
    "temperature": "temperature-converter",
    "length": "length-converter",
}


def _infer_category(keyword: str) -> str | None:
    kw = keyword.lower()
    for seed, cat in _SEED_TO_CATEGORY.items():
        if seed in kw:
            return cat
    return None


def _infer_intent(keyword: str) -> str | None:
    kw = keyword.lower()
    if any(w in kw for w in ("buy", "price", "cost", "quote", "purchase")):
        return "transactional"
    if any(w in kw for w in ("vs", "compare", "review", "best", "alternative")):
        return "commercial"
    if any(w in kw for w in ("how to", "what is", "formula", "definition", "calculate")):
        return "informational"
    return None


def _match_tool(keyword: str) -> tuple[str | None, str | None]:
    kw = keyword.lower()
    for seed, slug in _COMMON_TOOL_SLUGS.items():
        if seed in kw:
            return slug, f"https://toolbox24.org/{slug}"
    return None, None


class KeywordPlannerService:
    """Manage keyword research ideas, metrics, and enqueueing as discovery queries."""

    def __init__(self, uow_factory: UoWFactory) -> None:
        self._uow_factory = uow_factory

    async def list_ideas(
        self,
        *,
        status: str | None = None,
        seed_keyword: str | None = None,
        category: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        async with self._uow_factory() as uow:
            return await uow.keyword_ideas.list_ideas(
                status=status,
                seed_keyword=seed_keyword,
                category=category,
                search=search,
                limit=limit,
                offset=offset,
            )

    async def get_idea(self, idea_id: int) -> dict[str, Any] | None:
        async with self._uow_factory() as uow:
            return await uow.keyword_ideas.get_by_id(idea_id)

    async def create_idea(
        self,
        *,
        keyword: str,
        seed_keyword: str | None = None,
        category: str | None = None,
        intent: str | None = None,
        difficulty_score: int | None = None,
        suggested_tool_slug: str | None = None,
        suggested_tool_url: str | None = None,
        notes: str | None = None,
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        kw_norm = keyword.strip().lower()
        category = category or _infer_category(kw_norm)
        intent = intent or _infer_intent(kw_norm)
        tool_slug, tool_url = _match_tool(kw_norm)
        suggested_tool_slug = suggested_tool_slug or tool_slug
        suggested_tool_url = suggested_tool_url or tool_url

        async with self._uow_factory() as uow:
            existing = await uow.keyword_ideas.get_by_id(0)  # placeholder to open txn
            # Check duplicate by keyword + seed_keyword
            from sqlalchemy import select

            stmt = select(KeywordIdeaDB).where(
                KeywordIdeaDB.keyword == kw_norm,
                KeywordIdeaDB.seed_keyword == (seed_keyword.strip().lower() if seed_keyword else None),
            )
            row = (await uow.session.execute(stmt)).scalar_one_or_none()
            if row is not None:
                raise ConflictError(
                    f"Keyword idea already exists (#{row.id})"
                )

            idea = KeywordIdeaDB(
                keyword=kw_norm,
                seed_keyword=seed_keyword.strip().lower() if seed_keyword else None,
                category=category,
                intent=intent,
                difficulty_score=difficulty_score,
                suggested_tool_slug=suggested_tool_slug,
                suggested_tool_url=suggested_tool_url,
                status="new",
                notes=notes,
            )
            created = await uow.keyword_ideas.create(idea)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="keyword.idea.created",
                entity_type="keyword_idea",
                entity_id=str(created["id"]),
                after=created,
            )
            await uow.outbox.emit(
                "ws.broadcast",
                {"type": "keyword.idea.created", "payload": created},
            )
        return created

    async def upsert_metrics(
        self,
        *,
        keyword: str,
        search_volume: int | None = None,
        cpc_usd: float | None = None,
        competition: str | None = None,
        competition_index: int | None = None,
        low_top_of_page_bid_usd: float | None = None,
        high_top_of_page_bid_usd: float | None = None,
        source: str = "manual",
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        kw_norm = keyword.strip().lower()
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        async with self._uow_factory() as uow:
            # Upsert into keyword_ideas metric columns
            stmt = select(KeywordIdeaDB).where(KeywordIdeaDB.keyword == kw_norm)
            row = (await uow.session.execute(stmt)).scalar_one_or_none()
            if row is None:
                raise NotFoundError(f"Keyword idea '{kw_norm}' not found")

            await uow.session.execute(
                update(KeywordIdeaDB)
                .where(KeywordIdeaDB.id == row.id)
                .values(
                    search_volume=search_volume,
                    cpc_usd=cpc_usd,
                    competition=competition,
                    competition_index=competition_index,
                    metric_source=source,
                    metrics_fetched_at=now,
                    updated_at=now,
                )
            )

            # Append metric snapshot
            snapshot = KeywordMetricDB(
                keyword=kw_norm,
                search_volume=search_volume,
                cpc_usd=cpc_usd,
                competition=competition,
                competition_index=competition_index,
                low_top_of_page_bid_usd=low_top_of_page_bid_usd,
                high_top_of_page_bid_usd=high_top_of_page_bid_usd,
                source=source,
                fetched_at=now,
            )
            await uow.keyword_ideas.upsert_metric(snapshot)
            await uow.audit.record(
                correlation_id=correlation_id,
                actor_id=actor_id,
                actor_scope=actor_scope,
                action="keyword.metric.upserted",
                entity_type="keyword_idea",
                entity_id=str(row.id),
                after={
                    "keyword": kw_norm,
                    "search_volume": search_volume,
                    "source": source,
                },
            )
        return {
            "keyword": kw_norm,
            "search_volume": search_volume,
            "cpc_usd": cpc_usd,
            "competition": competition,
            "source": source,
            "fetched_at": now.isoformat(),
        }

    async def research(
        self,
        *,
        seed_keyword: str,
        limit: int = 20,
        actor_id: str,
        actor_scope: str,
        correlation_id: str | None = None,
    ) -> KeywordResearchResult:
        """Generate keyword ideas from a seed keyword using heuristic expansion."""
        seed_norm = seed_keyword.strip().lower()
        correl = correlation_id or hashlib.sha256(
            f"research:{seed_norm}:{datetime.utcnow().isoformat()}".encode()
        ).hexdigest()[:16]

        modifiers = [
            "", "calculator", "converter", "online", "free", "formula",
            "how to calculate", "best", "tool", "app", "generator",
            "conversion chart", "table", "examples", "definition",
        ]

        ideas: list[KeywordIdea] = []
        seen: set[str] = set()

        for mod in modifiers:
            phrase = f"{seed_norm} {mod}".strip() if mod else seed_norm
            if phrase in seen:
                continue
            seen.add(phrase)

            category = _infer_category(phrase)
            intent = _infer_intent(phrase)
            tool_slug, tool_url = _match_tool(phrase)
            difficulty = min(95, max(10, len(phrase) * 3 + (len(mod) * 2)))

            ideas.append(
                KeywordIdea(
                    keyword=phrase,
                    seed_keyword=seed_norm,
                    category=category,
                    intent=intent,
                    difficulty_score=difficulty,
                    suggested_tool_slug=tool_slug,
                    suggested_tool_url=tool_url,
                    status="new",
                    notes=f"Generated from seed '{seed_norm}' with modifier '{mod or 'base'}'",
                )
            )
            if len(ideas) >= limit:
                break

        result = KeywordResearchResult(
            seed_keyword=seed_norm,
            total_ideas=len(ideas),
            ideas=ideas,
            fetched_with_metrics=0,
            source="heuristic",
            correlation_id=correl,
        )
        return result

    async def enqueue_ideas_as_queries(
        self,
        *,
        idea_ids: list[int],
        actor_id: str,
        actor_scope: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """Convert keyword ideas into discovery queries in query_queue."""
        from oas.db.models import QueryItem

        enqueued = 0
        skipped = 0
        queries_created: list[dict[str, Any]] = []

        async with self._uow_factory() as uow:
            for idea_id in idea_ids:
                idea = await uow.keyword_ideas.get_by_id(idea_id)
                if idea is None:
                    skipped += 1
                    continue

                kw = idea["keyword"]
                query_text = f"site:.edu \"{kw}\" resource OR calculator OR converter"
                existing = await uow.queries.get_by_text(query_text)
                if existing is not None:
                    skipped += 1
                    continue

                q = await uow.queries.create(
                    query_text=query_text,
                    category="keyword_research",
                    provider_hint=None,
                    priority=60,
                    cadence_hours=168,
                )
                await uow.keyword_ideas.update_fields(
                    idea_id, status="queued"
                )
                await uow.audit.record(
                    correlation_id=correlation_id,
                    actor_id=actor_id,
                    actor_scope=actor_scope,
                    action="keyword.idea.enqueued",
                    entity_type="keyword_idea",
                    entity_id=str(idea_id),
                    after={"query_id": q["id"], "query_text": query_text},
                )
                queries_created.append(
                    {"idea_id": idea_id, "query_id": q["id"], "query_text": query_text}
                )
                enqueued += 1

        return {
            "enqueued": enqueued,
            "skipped": skipped,
            "queries_created": queries_created,
            "correlation_id": correlation_id,
        }
