"""Keyword Planner domain result models for OAS v2.0.

Pure Pydantic models used by KeywordPlannerService and MCP tools.
No SQLAlchemy here — kept separate from DB layer for testability.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from pydantic import BaseModel, Field


class KeywordMetric(BaseModel):
    """Search-volume, CPC, and competition data for a single keyword."""

    keyword: str = Field(..., description="The keyword phrase")
    search_volume: int | None = Field(
        default=None, ge=0, description="Monthly search volume (exact or bucketed)"
    )
    cpc_usd: float | None = Field(
        default=None, ge=0, description="Estimated cost-per-click in USD"
    )
    competition: str | None = Field(
        default=None,
        description="LOW | MEDIUM | HIGH competition label from provider",
    )
    competition_index: int | None = Field(
        default=None, ge=0, le=100, description="Numeric competition score (0-100)"
    )
    low_top_of_page_bid_usd: float | None = Field(
        default=None, ge=0, description="Low top-of-page bid estimate"
    )
    high_top_of_page_bid_usd: float | None = Field(
        default=None, ge=0, description="High top-of-page bid estimate"
    )
    source: str = Field(
        default="serpapi", description="serpapi | brave | ddg_estimated | manual"
    )
    fetched_at: datetime | None = Field(
        default=None, description="When metrics were last refreshed"
    )

    class Config:
        json_schema_extra = {
            "example": {
                "keyword": "unit conversion calculator",
                "search_volume": 22200,
                "cpc_usd": 3.45,
                "competition": "MEDIUM",
                "competition_index": 58,
                "source": "serpapi",
            }
        }


class KeywordIdea(BaseModel):
    """A keyword research idea with optional metrics."""

    keyword: str = Field(..., description="The keyword phrase")
    seed_keyword: str | None = Field(
        default=None, description="The seed keyword this idea was derived from"
    )
    category: str | None = Field(
        default=None,
        description="e.g. unit_conversion, physics_engineering, finance_business",
    )
    intent: str | None = Field(
        default=None,
        description="informational | commercial | transactional | navigational",
    )
    difficulty_score: int | None = Field(
        default=None, ge=0, le=100, description="Estimated ranking difficulty (0-100)"
    )
    metric: KeywordMetric | None = Field(
        default=None, description="Live metrics if fetched"
    )
    suggested_tool_slug: str | None = Field(
        default=None,
        description="Matching toolbox24.org tool slug if a catalog match exists",
    )
    suggested_tool_url: str | None = Field(
        default=None, description="Matching toolbox24.org tool URL if catalog match"
    )
    status: str = Field(
        default="new",
        description="new | queued | drafted | contacted | suppressed",
    )
    notes: str | None = Field(
        default=None, description="Free-form researcher notes"
    )

    class Config:
        json_schema_extra = {
            "example": {
                "keyword": "pressure unit conversion bar to psi",
                "seed_keyword": "pressure converter",
                "category": "physics_engineering",
                "intent": "transactional",
                "difficulty_score": 42,
                "status": "new",
            }
        }


class KeywordResearchResult(BaseModel):
    """Result of a keyword research job."""

    seed_keyword: str
    total_ideas: int
    ideas: list[KeywordIdea]
    fetched_with_metrics: int
    source: str
    correlation_id: str | None = None

    class Config:
        json_schema_extra = {
            "example": {
                "seed_keyword": "unit converter",
                "total_ideas": 18,
                "fetched_with_metrics": 12,
                "source": "serpapi",
            }
        }


class KeywordEnqueueResult(BaseModel):
    """Result of enqueueing keyword ideas as discovery queries."""

    enqueued: int
    skipped: int
    queries_created: list[dict[str, Any]]
    correlation_id: str | None = None
