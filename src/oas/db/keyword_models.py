"""SQLAlchemy 2.0 models for Keyword Planner tables."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from oas.db.models import Base, utcnow


class KeywordIdeaDB(Base):
    """Keyword research ideas derived from seed keywords or competitor analysis."""

    __tablename__ = "keyword_ideas"
    __table_args__ = (
        UniqueConstraint(
            "keyword", "seed_keyword", name="uq_keyword_ideas_keyword_seed"
        ),
        Index("idx_keyword_ideas_seed", "seed_keyword"),
        Index("idx_keyword_ideas_status", "status"),
        Index("idx_keyword_ideas_category", "category"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    keyword: Mapped[str] = mapped_column(String(255), nullable=False)
    seed_keyword: Mapped[str | None] = mapped_column(
        String(255), nullable=True, index=True
    )
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    intent: Mapped[str | None] = mapped_column(String(40), nullable=True)
    difficulty_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    suggested_tool_slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    suggested_tool_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="new", server_default="new"
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    search_volume: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cpc_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    competition: Mapped[str | None] = mapped_column(String(40), nullable=True)
    competition_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    metric_source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    metrics_fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )

    def to_domain(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "keyword": self.keyword,
            "seed_keyword": self.seed_keyword,
            "category": self.category,
            "intent": self.intent,
            "difficulty_score": self.difficulty_score,
            "suggested_tool_slug": self.suggested_tool_slug,
            "suggested_tool_url": self.suggested_tool_url,
            "status": self.status,
            "notes": self.notes,
            "metric": {
                "keyword": self.keyword,
                "search_volume": self.search_volume,
                "cpc_usd": self.cpc_usd,
                "competition": self.competition,
                "competition_index": self.competition_index,
                "source": self.metric_source,
                "fetched_at": self.metrics_fetched_at.isoformat()
                if self.metrics_fetched_at
                else None,
            },
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


class KeywordMetricDB(Base):
    """Historical keyword metric snapshots for trend tracking."""

    __tablename__ = "keyword_metrics"
    __table_args__ = (
        Index("idx_keyword_metrics_keyword", "keyword"),
        Index("idx_keyword_metrics_fetched", "fetched_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    keyword: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    search_volume: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cpc_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    competition: Mapped[str | None] = mapped_column(String(40), nullable=True)
    competition_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    low_top_of_page_bid_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    high_top_of_page_bid_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(
        String(40), nullable=False, default="serpapi", server_default="serpapi"
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=text("CURRENT_TIMESTAMP")
    )
