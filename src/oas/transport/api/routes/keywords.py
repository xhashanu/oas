"""Google Keyword Planner, SERP Competitor, and Fast Indexing REST API routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from oas.domain.errors import PolicyDeniedError
from oas.services.auth_service import Principal
from oas.transport.api.deps import get_container, require_scope

router = APIRouter(prefix="/keywords", tags=["keywords"])


class KeywordResearchRequest(BaseModel):
    seed_keywords: list[str] = Field(default_factory=list, max_length=20)
    page_url: str | None = None
    geo_target_id: str = "2840"
    language_id: str = "1000"
    include_serp: bool = False
    serp_top_n: int = Field(default=5, ge=1, le=5)
    limit: int = Field(default=30, ge=1, le=200)
    account_id: int | None = None
    bypass_cache: bool = False


class IndexNowRequest(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=25)
    request_indexing: bool = True
    inspect_first: bool = True
    account_id: int | None = None


class QueueKeywordsRequest(BaseModel):
    keywords: list[dict[str, Any]] = Field(min_length=1, max_length=25)
    delegate_to_agent: str | None = Field(default=None, pattern="^(sage|scout)$")


@router.get("/status")
async def get_keyword_status(
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:read")),
) -> dict[str, Any]:
    return await get_container(request).keyword_research.get_status()


@router.post("/research")
async def research_keywords(
    body: KeywordResearchRequest,
    request: Request,
    _principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    return await get_container(request).keyword_research.research_keywords(
        seed_keywords=body.seed_keywords,
        page_url=body.page_url,
        geo_target_id=body.geo_target_id,
        language_id=body.language_id,
        include_serp=body.include_serp,
        serp_top_n=body.serp_top_n,
        limit=body.limit,
        account_id=body.account_id,
        bypass_cache=body.bypass_cache,
    )


@router.post("/index-now")
async def index_urls_now(
    body: IndexNowRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    if "agent:mcp" in principal.scopes or principal.sub.startswith("mcp:"):
        raise PolicyDeniedError(
            "indexing_api_rbac",
            "MCP/external agents cannot trigger /api/v1/keywords/index-now directly",
        )
    return await get_container(request).keyword_research.request_indexing(
        urls=body.urls,
        request_indexing=body.request_indexing,
        inspect_first=body.inspect_first,
        account_id=body.account_id,
    )


@router.post("/queue-agent")
async def queue_keywords_for_agent(
    body: QueueKeywordsRequest,
    request: Request,
    principal: Principal = Depends(require_scope("dashboard:write")),
) -> dict[str, Any]:
    c = get_container(request)
    res = await c.keyword_research.queue_keywords_for_pipeline(
        keywords=body.keywords,
        actor_id=principal.sub,
    )
    delegated_task = None
    if body.delegate_to_agent:
        top = [str(k.get("keyword") or "") for k in body.keywords[:5] if k.get("keyword")]
        delegated_task = await c.orchestrator.delegate_task(
            agent_slug=body.delegate_to_agent,
            title=f"Target queued keywords: {', '.join(top[:2])}",
            objective=f"Act on queued low-hanging keywords: {', '.join(top)}",
            input_data={"seed_keywords": top, "funnel": "directory_launchpad", "limit": 5},
            priority=75,
            created_by=principal.sub,
        )
    return {**res, "delegated_task": delegated_task}
